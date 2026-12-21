"""A live sweep admits only the exact Factory exit and persists the signal-bar wick."""
from contextlib import nullcontext
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from factory.candidates import build_candidate
from market import Feed, STEP
import paper
from ops.control_state import DEFAULT
from research_profile import DEFAULT_PROFILE, campaign_id
import signal_outbox
from strategy_rules import Decision
from test_shared_entries import CATALOG, END, Feed as FixtureFeed, spec


MODE = "sweep_wick_3r"


def bracket_row():
    row = dict(spec(), hold_bars=None, exit_mode=MODE, entry_window_seconds=120)
    strategy = build_candidate(row["symbol"], None, row["fixed_quote_usdt"], None, None)
    return dict(row, strategy_id=strategy.name, strategy_def=strategy.model_dump(mode="json"))


class MonitorBracketTest(unittest.TestCase):
    def test_rejects_timed_or_altered_strategy_and_paper_entry(self):
        research = dict(DEFAULT_PROFILE, exitMode=MODE)
        row = bracket_row()
        self.assertTrue(paper.approval(row, row["campaign_id"], research))
        self.assertFalse(paper.approval(row, row["campaign_id"], DEFAULT_PROFILE))
        for change in ({"strategy_id": "other"}, {"strategy_def": spec()["strategy_def"]},
                       {"hold_bars": 8}, {"exit_mode": None}, {"technical_rule": {"indicator": "EMA"}}):
            with self.subTest(change=change):
                self.assertFalse(paper.approval({**row, **change}, row["campaign_id"], research))
        observation = {}
        self.assertFalse(paper.enter(None, {}, row, {}, {}, observation))
        self.assertEqual(observation["paper_entry_reason"], "sweep_bracket_requires_bybit_live")

    def test_live_profile_enrolls_and_paper_profile_cannot_enroll(self):
        profile = dict(DEFAULT_PROFILE, exitMode=MODE, entryWindowSeconds=120)
        ident = campaign_id(CATALOG, profile)
        row = dict(bracket_row(), campaign_id=ident)
        snapshot = dict(campaign_id=ident, approved=[row], profile=dict(
            catalog_id=CATALOG, rule_version=row["rule_version"], research_profile=profile))
        for paper_entries in (False, True):
            with self.subTest(paper_entries=paper_entries), TemporaryDirectory() as folder:
                root = Path(folder)
                db = sqlite3.connect(":memory:")
                self.addCleanup(db.close)
                (root / "factory.json").write_text(json.dumps(snapshot))
                policy = dict(DEFAULT, researchProfile=profile, paperEntries=paper_entries)
                with patch.object(paper, "DEFAULT", policy), patch.object(paper, "milliseconds", return_value=END+500):
                    status = paper.cycle(db, FixtureFeed(), root)
                self.assertEqual(status["errors"], [])
                self.assertEqual(status["sweep_bracket_protocol"], 1)
                self.assertEqual(status["approved_count"], int(not paper_entries))
                self.assertEqual(db.execute("SELECT count(*) FROM live_signals.producer_enrollment").fetchone()[0],
                                 int(not paper_entries))

    def test_candle_extreme_is_bound_to_receipt_and_published_once_for_each_direction(self):
        row = bracket_row()
        at = END + 120_000
        model = {"journal": object(), "identity": ("listing", 0), "volume": 1,
                 "candle": SimpleNamespace(start_ms=END-STEP, end_ms=END,
                                           open=Decimal("100.2"), high=Decimal("107.0"),
                                           low=Decimal("94.1"), close=Decimal("100.0"))}
        member = signal_outbox.variant(row, END-1)
        for side, wick in (("long", "94.1"), ("short", "107.0")):
            with self.subTest(side=side), TemporaryDirectory() as folder:
                db = sqlite3.connect(":memory:")
                self.addCleanup(db.close)
                paper.ledger(db)
                signal_outbox.attach(db, Path(folder))
                feed = Feed(db)
                self.addCleanup(feed.close)
                feed.catalog = SimpleNamespace(activate=lambda *_, **kw: nullcontext())
                db.execute("INSERT INTO observed_bars VALUES(?,?,?,?)", (row["symbol"], END-STEP, "[]", at-1))
                raw = {s: Decision("PASS" if s == side else "FAIL", (), "upstream-" + s, at, at+1, (), {})
                       for s in ("long", "short")}
                fake_model = dict(model)
                key, definition = paper.entry_definition(row)
                with (patch("market.milliseconds", return_value=at), patch.object(feed, "capture"),
                      patch.object(feed, "advance_model", return_value=fake_model),
                      patch("strategy_rules.evaluate_pair", return_value=raw) as sweep):
                    producer = dict(row, strategy_def=definition)
                    signal = paper.shared_signal(db, feed, producer, END, key, [member], paper_entries=False)
                    self.assertEqual(signal, paper.shared_signal(db, feed, producer, END, key, [member], paper_entries=False))
                    sweep.assert_called_once()
                event, = [json.loads(payload) for payload, in db.execute("SELECT payload FROM live_signals.live_signal_events")]
                receipt = signal["receipts"][side]
                self.assertEqual((event["exit_mode"], event["sweep_stop_price"], event["side"]), (MODE, wick, side))
                self.assertEqual(event["bybit_reference_price"], "100.0")
                self.assertEqual((event["valid_until_ms"], event["entry_receipt_id"], event["side_receipt_id"]),
                                 (at+1, signal["entry_receipt_id"], receipt["id"]))
                self.assertEqual(receipt["features"]["sweep_receipt_id"], "upstream-" + side)
                self.assertNotEqual(receipt["id"], "upstream-" + side)
                self.assertEqual((event["eligible_strategies"][0]["exit_mode"], member["hold_bars"]), (MODE, None))
                for invalid in ("100.0", "94.15" if side == "long" else "107.02", "NaN"):
                    with self.assertRaises(ValueError):
                        signal_outbox.exit_terms(row, signal, dict(receipt, features={"exit_mode": MODE,
                                                 "sweep_stop_price": invalid}), [member])
                with self.assertRaises(ValueError):
                    signal_outbox.exit_terms(row, signal, receipt, [dict(member, hold_bars=8)])
