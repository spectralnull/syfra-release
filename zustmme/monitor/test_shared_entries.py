"""Integration regressions for entry receipts at the paper monitor's cycle boundary."""
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mm_engine.strategy.ast import RiskConfig, SeriesNode, StrategyDef, cmp_gt, const

import market
import paper
from strategy_rules import RULE_ID, SOURCE, bind_entries, required_source


CATALOG = "e" * 64
CAMPAIGN = f"bybit-{CATALOG[:16]}-{RULE_ID}-pf12"
END = 2_000 * market.STEP


def spec(symbol="BTCUSDT", hold=8, threshold=0):
    name = f"{symbol}:level{threshold}:t{hold}"
    entry = cmp_gt(SeriesNode(field="close"), const(threshold))
    definition = bind_entries(StrategyDef(
        name=name, long_only=False, entry_long=entry, entry_short=entry,
        risk=RiskConfig(sizing="fixed_quote", fixed_quote=250, exit_after_bars=hold),
    ))
    return dict(symbol=symbol, hold_bars=hold, strategy_id=name, campaign_id=CAMPAIGN,
                strategy_def=definition.model_dump(mode="json"), rule_version=RULE_ID,
                outcome="PASS", ledger_complete=True, source=SOURCE, zone_source=required_source(symbol),
                net_gains_usdt="2", net_losses_usdt="1", max_drawdown_fraction=[1,100], trades=3,
                tick_size="0.1", quantity_step="0.001", minimum_quantity="0.001",
                minimum_notional_usdt="5", fixed_quote_usdt=250, fee_bps=5.5, slippage_bps=2)


class Feed:
    def __init__(self):
        self.calls = []
        self.now = END + 800
        self.return_bar_delta = 0

    def prepare(self, symbols, *, sweep_minutes=15):
        list(symbols)

    def signals(self, strategy):
        self.calls.append((strategy["symbol"], strategy["strategy_id"]))
        bar = self.now // market.STEP * market.STEP + self.return_bar_delta
        receipts = {side: dict(id=f"{strategy['strategy_id']}:{bar}:{self.now}:{side}",
                               available_at=self.now, valid_until=self.now+60_000,
                               outcome="PASS" if side=="long" else "FAIL", reasons=[], evidence_ids=[])
                    for side in ("long", "short")}
        return {"bar_end":bar, "side":"long", "receipts":receipts}


class SharedEntriesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.feed = Feed()
        self.open_db()

    def open_db(self):
        self.db = sqlite3.connect(self.root/"paper.sqlite3")
        self.addCleanup(self.db.close)

    def cycle(self, approvals, now):
        (self.root/"factory.json").write_text(json.dumps({
            "campaign_id": CAMPAIGN, "profile":{"rule_version":RULE_ID,"catalog_id":CATALOG},
            "approved":approvals,
        }))
        self.feed.now = now
        tick = {"at":now, "event":now, "mark":"100", "last":"100", "next_funding":now+8*market.STEP}
        with patch.object(paper, "milliseconds", return_value=now), patch.object(paper,"quote",return_value=tick):
            return paper.cycle(self.db,self.feed,self.root)

    def test_variants_share_native_entry_within_bar_but_other_books_and_rules_are_independent(self):
        a, b, other_book, other_rule = spec(), spec(hold=16), spec("ETHUSDT"), spec(threshold=1)
        group = [a,b,other_book,other_rule]
        enrollment = self.cycle(group, END+800)
        self.assertFalse(enrollment["errors"])
        self.assertFalse(enrollment["observations"])
        self.assertFalse(enrollment["positions"])
        self.assertFalse(self.feed.calls)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM entry_decisions").fetchone(), (0,))
        self.cycle(group, END+10_000)
        self.assertFalse(self.feed.calls)

        closed = END + market.STEP
        first = self.cycle(group, closed+500)
        self.assertFalse(first["errors"])
        self.assertEqual(len(self.feed.calls), 3)
        observations = {row["strategy_id"]:row for row in first["observations"]}
        self.assertEqual(set(observations), {s["strategy_id"] for s in group})
        ar = observations[a["strategy_id"]]["receipts"]
        self.assertEqual(ar, observations[b["strategy_id"]]["receipts"])
        for separate in (other_book,other_rule):
            self.assertNotEqual(ar, observations[separate["strategy_id"]]["receipts"])
        self.cycle(group, closed+10_000)
        self.assertEqual(len(self.feed.calls), 3)
        self.assertEqual({p["symbol"] for p in first["positions"]},{"BTCUSDT","ETHUSDT"})
        self.assertEqual(len(first["fills"]), 2)
        second = self.cycle(group, closed+market.STEP+500)
        self.assertEqual(len(self.feed.calls), 6)
        current = [r for r in second["observations"] if r["bar_end"]==closed+market.STEP]
        self.assertEqual(len(current), 4)
        self.assertNotIn(ar, [row["receipts"] for row in current])

    def test_paper_reason_records_admission_without_changing_shared_receipt_or_fill(self):
        variants = [spec(), spec(hold=16)]
        self.cycle(variants, END-market.STEP+500)
        result = self.cycle(variants, END+500)
        self.assertFalse(result["errors"])
        opened, = result["fills"]
        observations = result["observations"]
        self.assertEqual(len(observations), 2)
        self.assertEqual(observations[0]["receipts"], observations[1]["receipts"])
        for row in observations:
            if row["strategy_id"] == opened["strategy_id"]:
                self.assertNotIn("paper_entry_reason", row)
            else:
                self.assertEqual(row["paper_entry_reason"], "position_already_open")

    def test_later_enrollment_after_restart_waits_despite_persisted_sibling_receipt(self):
        a,b = spec(),spec(hold=16)
        self.cycle([a],END-market.STEP+800)
        first=self.cycle([a],END+800)
        original, = first["observations"]
        self.db.close()
        self.open_db()
        self.feed = Feed()
        resumed=self.cycle([a,b],END+15_000)
        self.assertFalse(resumed["errors"])
        self.assertEqual(self.feed.calls, [])
        self.assertEqual(resumed["observations"],[original])
        self.assertEqual(resumed["fills"],first["fills"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM entry_decisions").fetchone(), (1,))
        self.db.close()
        self.open_db()
        self.assertEqual(self.cycle([a,b],END+18_000)["observations"],[original])
        next_close = END + market.STEP
        next_status = self.cycle([a,b],next_close+150)
        new_rows = [r for r in next_status["observations"] if r["bar_end"] == next_close]
        self.assertEqual({r["strategy_id"] for r in new_rows}, {a["strategy_id"],b["strategy_id"]})
        self.assertEqual(new_rows[0]["entry_receipt_id"],new_rows[1]["entry_receipt_id"])
        self.assertEqual(len(self.feed.calls),1)

    def test_existing_enrollment_receipt_is_labeled_without_modifying_stored_observation(self):
        strategy = spec()
        self.cycle([strategy], END+500)
        stored = json.dumps({"strategy_id": strategy["strategy_id"], "campaign_id": CAMPAIGN,
                             "bar_end": END, "receipts": {"long": {"outcome": "UNAVAILABLE",
                             "reasons": ["last_candle_unavailable_by_deadline"]}}})
        with self.db:
            self.db.execute("INSERT INTO observations(value) VALUES(?)", (stored,))
        self.db.close()
        self.open_db()
        status = self.cycle([strategy], END+10_000)
        original, = status["observations"]
        self.assertTrue(original["enrollment_bar"])
        self.assertEqual(original["receipts"], json.loads(stored)["receipts"])
        self.assertEqual(self.db.execute("SELECT value FROM observations").fetchone(), (stored,))
        self.assertFalse(self.feed.calls)

    def test_exit_only_indicator_and_stop_do_not_change_the_entry(self):
        from mm_engine.strategy.ast import IndicatorDecl, ref
        first, second = spec(), spec(hold=16)
        native = StrategyDef.model_validate(second["strategy_def"])
        native = native.model_copy(update={
            "indicators": [*native.indicators, IndicatorDecl(id="exit_rsi", code="RSI")],
            "exit_long": cmp_gt(ref("exit_rsi"), const(75)),
            "risk": native.risk.model_copy(update={"stop_loss_pct": 2.0}),
        })
        second["strategy_def"] = native.model_dump(mode="json")
        self.cycle([first, second], END-market.STEP+800)
        status = self.cycle([first, second], END+800)
        self.assertFalse(status["errors"])
        self.assertEqual(len(self.feed.calls), 1)
        self.assertEqual(len(status["observations"]), 2)

    def test_expired_shared_receipt_cannot_create_position_for_eligible_sibling(self):
        a,b = spec(),spec(hold=16)
        self.cycle([a,b],END-market.STEP+700)
        with patch.object(paper, "enter", return_value=False):
            self.cycle([a], END+700)
        expired = self.cycle([a,b],END+122_000)
        self.assertEqual(len(self.feed.calls),1)
        current=[r for r in expired["observations"] if r["bar_end"]==END]
        self.assertEqual(len(current),2)
        self.assertEqual(current[0]["receipts"],current[1]["receipts"])
        self.assertEqual(expired["positions"],[])
        self.assertEqual(expired["fills"],[])

    def test_rollover_never_associates_another_close_with_requested_close(self):
        a=spec()
        self.cycle([a], END-market.STEP+700)
        self.feed.return_bar_delta=market.STEP
        invalid=self.cycle([a],END+700)
        self.assertEqual(invalid["fills"],[])
        self.assertEqual(invalid["observations"],[])
        self.feed.return_bar_delta=0
        retry=self.cycle([a],END+1000)
        self.assertEqual([r["bar_end"] for r in retry["observations"]],[END])
        self.assertFalse(retry["errors"])

    def test_pending_closed_price_retries_before_deadline_and_shares_the_final_receipt(self):
        a, b = spec(), spec(hold=16)
        self.cycle([a, b], END+700)
        bars_before, = self.db.execute("SELECT COUNT(*) FROM entry_decisions").fetchone()
        with patch.object(self.feed, "signals", side_effect=market.CapturePending) as signals:
            waiting = self.cycle([a, b], END+market.STEP+1000)
        self.assertEqual(signals.call_count, 1)
        self.assertFalse(waiting["errors"])
        self.assertFalse(waiting["fills"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM entry_decisions").fetchone(),(bars_before,))
        completed = self.cycle([a, b], END+market.STEP+15_000)
        recent = [r for r in completed["observations"] if r["bar_end"] == END+market.STEP]
        self.assertEqual(len(recent), 2)
        self.assertEqual(recent[0]["entry_receipt_id"], recent[1]["entry_receipt_id"])
        self.assertEqual(len(completed["fills"]), 1)

    def test_v4_paper_heatmap_position_and_exit_remain_in_existing_wallet(self):
        old = dict(spec("BTCUSDT"), campaign_id="v4", strategy_id="btc-heatmap",
                   zone_source="heatmap_estimated", rule_version="zustmme.bybit.wick_heatmap.v4",
                   source="quantinsight.structure_flow/heatmap_or_pivot_wick")
        st = paper.ledger(self.db)
        receipt = dict(id="v4-original", available_at=END, valid_until=END+30_000,
                       features={"zone_source": "heatmap_estimated"})
        tick = dict(event=END+1, at=END+2, last="100", mark="101", next_funding=END+15*market.STEP)
        signal = dict(side="short", bar_end=END, receipts={"short":receipt})
        with self.db:
            self.assertTrue(paper.enter(self.db, st, old, signal, tick))
            paper.save(self.db, st)
        saved = st["positions"]["BTCUSDT"]
        self.db.close()
        self.open_db()
        running = self.cycle([], END+200)
        position, = running["positions"]
        for key in ("campaign_id", "zone_source", "strategy_id", "side", "quantity", "price", "opened_ms", "exit_ms"):
            self.assertEqual(position[key], saved[key])
        finished = self.cycle([], saved["exit_ms"]+1)
        self.assertFalse(finished["positions"])
        trade, = finished["trades"]
        self.assertEqual((trade["zone_source"],trade["strategy_id"],trade["campaign_id"]),
                         ("heatmap_estimated","btc-heatmap","v4"))

    def test_restart_services_legacy_funding_and_exit_before_new_campaign_feed(self):
        from decimal import Decimal
        st = paper.ledger(self.db)
        old = dict(spec("POWRUSDT", hold=8), campaign_id="legacy", strategy_id="old-mss", fixed_quote_usdt=200,
                   fee_bps=0, slippage_bps=0, quantity_step="1")
        opened = END - 8*market.STEP
        due = END - market.STEP
        q = dict(event=opened+10, at=opened+15, mark="100", last="100", next_funding=due)
        signal = dict(side="short", bar_end=opened, receipts={"short":dict(
            available_at=opened+5, valid_until=opened+30000, id="legacy-1")})
        self.assertTrue(paper.enter(self.db,st,old,signal,q))
        with self.db:
            paper.save(self.db,st)
        self.db.close()
        self.open_db()

        def broken_feed(symbols, *, sweep_minutes=15):
            self.assertEqual(list(symbols), ["BTCUSDT"])
            persisted = paper.ledger(self.db)
            self.assertEqual(persisted["positions"], {})
            self.assertEqual(Decimal(persisted["cash"]), Decimal("1002"))
            raise RuntimeError("simulated collection failure")

        with patch.object(self.feed,"prepare",side_effect=broken_feed), patch.object(
                market,"public",return_value=({"list":[{"symbol":"POWRUSDT","fundingRateTimestamp":str(due)}]},
                                              None,None,None)), patch.object(
                paper,"funding_record",return_value=(Decimal(".01"),Decimal("100"))):
            status = self.cycle([spec()], END+700)
        self.assertEqual(status["approved_count"],1)
        self.assertEqual(status["equity_usdt"],1002)
        self.assertEqual(status["positions"],[])
        self.assertEqual(status["errors"],["Coleta de entradas: simulated collection failure"])
        self.assertEqual(status["pending_funding_count"],0)
        self.assertEqual([f["action"] for f in status["fills"]], ["funding","close","open"])
        for f in status["fills"]:
            self.assertEqual((f["campaign_id"], f["strategy_id"], f["quantity"]), ("legacy","old-mss","2"))
