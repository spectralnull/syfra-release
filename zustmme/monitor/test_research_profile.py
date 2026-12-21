"""An earlier campaign cannot open a position after a same-day profile switch."""
import json
import sqlite3
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import paper
from market import STEP
from ops.control_state import DEFAULT
from research_profile import DEFAULT_PROFILE, campaign_id
from test_shared_entries import CATALOG, END, Feed, spec


class VariableProfileMonitor(unittest.TestCase):
    def test_live_only_publication_paper_lock_and_quote_deadline(self):
        profile = dict(DEFAULT_PROFILE, oosDays=60, entryWindowSeconds=15)
        ident = campaign_id(CATALOG, profile)
        row = dict(spec(), campaign_id=ident)
        policy = dict(DEFAULT, intent="start", researchProfile=profile)
        class Gate:
            lock = staticmethod(nullcontext)
            def policy(self):
                return dict(policy)
        class ReferenceFeed(Feed):
            def signals(self, strategy):
                return {**super().signals(strategy), "bybit_reference_price": "100"}

        for mode in ("live", "switch_during_quote", "on_time", "quote_late", "received_late"):
            with self.subTest(mode=mode), TemporaryDirectory() as temp, sqlite3.connect(":memory:") as db:
                root, gate, feed = Path(temp), Gate(), ReferenceFeed()
                policy["paperEntries"] = mode != "live"
                (root / "factory.json").write_text(json.dumps({
                    "profile": {"rule_version": paper.RULE_ID, "catalog_id": CATALOG, "research_profile": profile},
                    "campaign_id": ident, "approved": [row]}))
                now = END + 500
                feed.now = now
                with patch.object(paper, "milliseconds", side_effect=lambda: now):
                    paper.cycle(db, feed, root, gate)
                    closed = END + STEP
                    now = feed.now = closed + 10_000
                    def quote(symbol):
                        nonlocal now
                        if mode == "switch_during_quote":
                            policy["paperEntries"] = False
                        now = closed + (15001 if mode == "quote_late" else 15000)
                        received = closed + 15001 if mode == "received_late" else now
                        return dict(at=received, event=received, last="100", mark="100", next_funding=closed+20*STEP)
                    with patch.object(paper, "quote", side_effect=quote) as quotes:
                        result = paper.cycle(db, feed, root, gate)
                    self.assertFalse(result["errors"])
                    self.assertEqual(result["decision_delay_ms"], 15_000)
                    self.assertEqual(quotes.call_count, int(mode != "live"))
                    self.assertEqual(len(result["fills"]), int(mode == "on_time"))
                    if mode in ("live", "switch_during_quote"):
                        self.assertEqual(result["admission_state"], "signals_only")
                    rows = db.execute("SELECT payload FROM live_signals.live_signal_events").fetchall()
                    self.assertEqual(len(rows), 1)
                    original, = db.execute("SELECT original FROM live_signals.decisions WHERE bar_end=?", (closed,)).fetchone()
                    self.assertIs(json.loads(original)["paperEntries"], mode != "live")
                    self.assertEqual(json.loads(rows[0][0])["valid_until_ms"], closed+15001)
                    if mode in ("quote_late", "received_late"):
                        with patch.object(paper, "quote") as second_quote:
                            paper.cycle(db, feed, root, gate)
                        second_quote.assert_not_called()

    def test_paper_slot_limit_preserves_live_receipts_and_legacy_admission(self):
        class ReferenceFeed(Feed):
            def signals(self, strategy):
                return dict(super().signals(strategy), bybit_reference_price="100")

        for settings, expected in (({}, 4), ({"maxPositions": 3}, 3)):
            with self.subTest(settings=settings), TemporaryDirectory() as temp, sqlite3.connect(":memory:") as db:
                root, feed = Path(temp), ReferenceFeed()
                profile = dict(DEFAULT_PROFILE, **settings)
                ident = campaign_id(CATALOG, profile)
                class Gate:
                    lock = staticmethod(nullcontext)
                    def policy(self):
                        return dict(DEFAULT, intent="start", researchProfile=profile)
                approved = [dict(spec(symbol), campaign_id=ident) for symbol in
                            ("BTCUSDT", "ETHUSDT", "XRPUSDT", "SOLUSDT")]
                (root / "factory.json").write_text(json.dumps({
                    "campaign_id": ident, "approved": approved,
                    "profile": {"rule_version": paper.RULE_ID, "catalog_id": CATALOG, "research_profile": profile}}))
                with patch.object(paper, "milliseconds", return_value=feed.now):
                    paper.cycle(db, feed, root, Gate())
                feed.now += STEP
                quote = dict(event=feed.now, at=feed.now, last="100", mark="100", next_funding=END+20*STEP)
                with patch.object(paper, "milliseconds", return_value=feed.now), patch.object(paper, "quote", return_value=quote):
                    final = paper.cycle(db, feed, root, Gate())
                self.assertFalse(final["errors"])
                self.assertEqual(len(final["positions"]), expected)
                self.assertEqual(sum(row.get("paper_entry_reason") == "position_limit_reached"
                                     for row in final["observations"]), 4 - expected)
                self.assertEqual(db.execute("SELECT count(*) FROM live_signals.live_signal_events").fetchone()[0], 4)

    def test_strict_drawdown_and_combined_definition_must_match(self):
        from factory.candidates import build_candidate
        plan = {"emaPeriods": [9], "rsiPeriods": [], "trainingDays": 30, "compareSweep": True}
        research = dict(DEFAULT_PROFILE, maxDrawdownPctInclusive=15, drawdownComparison="lt", technicalSearch=plan)
        row = dict(spec(), max_drawdown_fraction=[15,100], technical_rule={"indicator":"EMA","period":9})
        ident = row["campaign_id"]
        strat = build_candidate(row["symbol"], row["hold_bars"], 250, row["technical_rule"], plan)
        row.update(strategy_id=strat.name, strategy_def=strat.model_dump(mode="json"))
        self.assertFalse(paper.approval(row, ident, research))
        row["max_drawdown_fraction"] = [1499999, 10000000]
        self.assertTrue(paper.approval(row, ident, research))
        self.assertFalse(paper.approval(dict(row, strategy_def=spec()["strategy_def"]), ident, research))
        self.assertFalse(paper.approval(dict(row, technical_rule=None), ident, research))

    def test_order_size_comes_from_research_for_every_wallet(self):
        profile = dict(DEFAULT_PROFILE, fixedQuoteUsdt=1500)
        ident = campaign_id(CATALOG, profile)
        row = dict(spec(), campaign_id=ident, fixed_quote_usdt=1500)
        self.assertTrue(paper.approval(row, ident, profile))
        self.assertFalse(paper.approval(dict(row, fixed_quote_usdt=250), ident, profile))

    def test_exact_approval_incremental_enrollment_and_same_day_switch(self):
        profile = dict(DEFAULT_PROFILE, initialCapitalUsdt=2500, minProfitFactorExclusive=1.5, maxDrawdownPctInclusive=10)
        ident = campaign_id(CATALOG, profile)
        row = dict(spec(), campaign_id=ident, net_gains_usdt="1.500000000000000000000001", max_drawdown_fraction=[1,10])
        self.assertTrue(paper.approval(row, ident, profile))
        self.assertFalse(paper.approval(dict(row, net_gains_usdt="1.5"), ident, profile))
        self.assertFalse(paper.approval(dict(row, max_drawdown_fraction=[11,100]), ident, profile))
        policy = dict(DEFAULT, intent="start", researchProfile=profile)
        class Gate:
            lock = staticmethod(nullcontext)
            def policy(self):
                return dict(policy)
        gate, feed = Gate(), Feed()
        with TemporaryDirectory() as temp, sqlite3.connect(":memory:") as db:
            root = Path(temp)
            snapshot = {"profile":{"rule_version":paper.RULE_ID, "catalog_id":CATALOG, "research_profile":profile},
                        "campaign_id":ident, "status":"running", "approved":[row]}
            file = root / "factory.json"
            file.write_text(json.dumps(snapshot))
            feed.now = END+500
            with patch.object(paper, "milliseconds", return_value=feed.now):
                first = paper.cycle(db,feed,root,gate)
            self.assertEqual((first["approved_count"], first["initial_balance_usdt"], first["cash_usdt"]), (1,1000,1000))
            self.assertEqual(first["research_protocol"], 1)
            snapshot["status"] = "completed"
            file.write_text(json.dumps(snapshot))
            def switch(_):
                policy.update(revision=1, researchProfile=DEFAULT_PROFILE)
                return dict(at=feed.now,event=feed.now,last="100",mark="100",next_funding=END+20*STEP)
            feed.now = END + STEP + 500
            with patch.object(paper, "milliseconds", return_value=feed.now), patch.object(paper, "quote", side_effect=switch) as quote:
                second = paper.cycle(db,feed,root,gate)
            quote.assert_called_once()
            self.assertFalse(second["fills"])
            self.assertEqual(second["cash_usdt"], 1000)
            with patch.object(paper,"milliseconds",return_value=feed.now):
                waiting = paper.cycle(db,feed,root,gate)
            self.assertEqual(waiting["approved_count"], 0)
            self.assertTrue(waiting["heartbeat_at"])
