"""Run with the Monitor directory first on PYTHONPATH."""

import json
import sqlite3
from contextlib import closing
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from export_sweep_validation import stream

from research.sweep_validation.portfolio import (
    MINUTE,
    STEP,
    order,
    plan,
    wallet,
    window,
)


class Portfolio(TestCase):
    def setUp(self):
        self.start = window(3)[1]
        self.bars = {
            t: (D(10), D("10.05"), D("9.95"), D(10)) for t in range(self.start, self.start + 40 * STEP, STEP)
        }
        self.marks = {t: (D(10), D(10)) for t in self.bars}
        self.prices = lambda symbol: (self.bars, self.marks, {})
        self.row = lambda s, label: dict(symbol=s, id=s + "-" + label, exit=label)
        self.event = lambda s: dict(symbol=s, id=s, side="long", t=self.start, a=True, band="below_075")

    def test_preference_preserves_other_ranks(self):
        rows = [self.row("ETHUSDT", "T8"), self.row("DOGEUSDT", "T16"), self.row("ETHUSDT", "sweep_wick_3r")]
        ranked = order(rows, True)
        self.assertEqual(ranked[1], rows[1])
        self.assertEqual(ranked[0], rows[2])
        self.assertEqual(rows[0]["exit"], "T8")

    def test_single_symbol_wallet(self):
        s = "ETHUSDT"
        rows = [self.row(s, "T8"), self.row(s, "sweep_wick_3r")]
        for policy in (False, True):
            with closing(sqlite3.connect(":memory:")) as db:
                case = wallet(db, 3, rows, [self.event(s)], self.prices, "v6a", prefer=policy)
            self.assertEqual(case["summary"]["conflicts"], 1)
            self.assertEqual(case["summary"]["admitted"], 1)
            self.assertEqual(case["summary"]["position_already_open"], 1)
            self.assertEqual(case["closed"][0]["exit"], rows[int(policy)]["exit"])
            self.assertEqual(sum(case["daily"]), case["summary"]["net"])

    def test_same_clock_shared_capital(self):
        symbols = ["ETHUSDT", "DOGEUSDT", "SOLUSDT", "LINKUSDT", "XRPUSDT", "BTCUSDT"]
        rows = [self.row(s, "T8") for s in symbols]
        with closing(sqlite3.connect(":memory:")) as db:
            case = wallet(db, 3, rows, [self.event(s) for s in symbols], self.prices, "v6a")
        self.assertEqual(case["summary"]["initial"], 100)
        self.assertLessEqual(case["summary"]["peak_margin"], 100)
        self.assertEqual(case["summary"]["admitted"], 5)
        self.assertGreaterEqual(len([r for r in case["attempts"] if r["result"] != "admitted"]), 1)

    def test_delayed_fill_and_expiration(self):
        s = "ETHUSDT"
        close = self.start + STEP
        rows = [self.row(s, "T8")]
        with patch(
            "research.sweep_validation.portfolio.minutes", return_value={close + MINUTE: self.bars[close]}
        ):
            for delay, expected in [(1, True), (120001, False)]:
                result, blocked = plan(
                    rows, [self.event(s)], "v6a", True, window(3)[2], {s: dict(received_ms=close + delay)}
                )
                if expected:
                    self.assertEqual(result[close][0][0], close + MINUTE)
                else:
                    self.assertEqual(blocked[0]["reason"], "expired")


class Export(TestCase):
    def test_logger_read_only(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "paper.sqlite3"
            cid = "test-zustmme.bybit.pivot_sweep.v6-123"
            with closing(sqlite3.connect(path)) as db:
                db.executescript(
                    "CREATE TABLE observations(id,value); CREATE TABLE fills(id,value); CREATE TABLE observed_bars(symbol,opened,payload,received);"
                )
                db.execute("INSERT INTO observed_bars VALUES (?,?,?,?)", ("TEST", 0, "[0,1,2,1,1]", STEP + 5))
                audit = dict(open_ms=0, event_id="e", v6a=True, v5=True)
                features = dict(sweep_v6=audit, bar_received_ms=STEP + 5)
                receipt = dict(id="r", available_at=STEP + 10, features=features, outcome="PASS", reasons=[])
                obs = dict(
                    symbol="TEST", bar_end=STEP, campaign_id=cid, strategy_id="s", receipts=dict(long=receipt)
                )
                db.execute("INSERT INTO observations VALUES (1,?)", (json.dumps(obs),))
                fill = dict(campaign_id=cid, strategy_id="s", action="open", receipt_id="r", at_ms=STEP + 11)
                db.execute("INSERT INTO fills VALUES (1,?)", (json.dumps(fill),))
                db.commit()
                before = path.read_bytes()
                (record,) = stream(path, path, cid)
                self.assertEqual(record["status"], "recorded")
                self.assertEqual(path.read_bytes(), before)
                db.execute("UPDATE fills SET value=?", (json.dumps(dict(fill, at_ms=STEP)),))
                db.commit()
                with self.assertRaises(ValueError):
                    list(stream(path, path, cid))


if __name__ == "__main__":
    import unittest

    unittest.main()
