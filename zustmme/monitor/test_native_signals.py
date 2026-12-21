import json
import sqlite3
import unittest
from contextlib import nullcontext
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from factory.candidates import technical_strategy
from market import Feed, STEP
from strategy_rules import Decision, NATIVE_HISTORY_BARS


class NativeMonitorTest(unittest.TestCase):
    def test_reuses_sweep_and_reads_rolling_indicator_inputs_as_known_at_decision(self):
        end = 2000 * STEP
        at = end + 100
        first = end - NATIVE_HISTORY_BARS * STEP
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        feed = Feed(db)
        self.addCleanup(feed.close)
        prices = [100+i for i in range(NATIVE_HISTORY_BARS)]
        for i, price in enumerate(prices):
            opened = first + i*STEP
            row = [str(opened), *[str(price)]*4, "1"]
            db.execute("INSERT INTO observed_bars VALUES(?,?,?,?)", ("BTCUSDT", opened, json.dumps(row), at))
        c = Decimal(prices[-1])
        candle = SimpleNamespace(start_ms=end-STEP, end_ms=end, open=c, high=c, low=c, close=c)
        model = {"journal": object(), "identity": ("btc_listing", 0), "candle": candle, "volume": 1}
        feed.catalog = SimpleNamespace(activate=lambda *_, **kw: nullcontext())
        raw = {s: Decision("PASS" if s=="long" else "FAIL", (), "sweep"+s, at, end+40001, (), {})
               for s in ("long", "short")}

        def evaluate(indicator):
            rule = {"indicator": indicator, "period": 9}
            strat = technical_strategy("BTCUSDT", 8, 250, **rule)
            return feed.signals({"symbol": "BTCUSDT", "campaign_id": "test", "entry_window_seconds": 40,
                                 "entry_key": indicator, "technical_rule": rule, "strategy_def": strat.model_dump(mode="json")})

        with (patch("market.milliseconds", return_value=at), patch.object(feed, "capture"),
              patch.object(feed, "advance_model", return_value=model),
              patch("strategy_rules.evaluate_pair", return_value=raw) as sweep):
            ema = evaluate("EMA")
            self.assertEqual(ema["side"], "long")
            self.assertEqual(ema["receipts"]["long"]["features"]["sweep_receipt_id"], "sweeplong")
            # Undefined native RSI for this one-sided history is distinguishable from a failed condition.
            rsi = evaluate("RSI")
            self.assertIsNone(rsi["side"])
            self.assertEqual(rsi["receipts"]["long"]["reasons"], ["native_indicator_history_unavailable"])
            stamp = end - 2*STEP
            db.execute("UPDATE observed_bars SET payload=? WHERE opened=?",
                       (json.dumps([str(stamp), *(["10000"]*4), "1"]), stamp))
            rejected = evaluate("EMA")
            self.assertIsNone(rejected["side"])
            self.assertEqual(rejected["receipts"]["long"]["outcome"], "FAIL")
            self.assertEqual(rejected["receipts"]["long"]["reasons"], ["native_indicator_condition_failed"])
            # A missing historical candle received later cannot be used when interpreting this receipt.
            db.execute("UPDATE observed_bars SET received=? WHERE opened=?", (at+1, first))
            gap = evaluate("EMA")
            self.assertEqual(gap["receipts"]["long"]["outcome"], "UNAVAILABLE")
            self.assertNotEqual(ema["receipts"]["long"]["id"], gap["receipts"]["long"]["id"])
            sweep.assert_called_once()
