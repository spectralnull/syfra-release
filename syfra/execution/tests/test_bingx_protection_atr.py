from decimal import Decimal
import unittest
from urllib.parse import parse_qs, urlsplit

from execution.bingx import BingX
from execution.bingx_protection_atr import ATR_CANDLES, BAR_MS, signal_levels
from execution.store import ExecutionError


SYMBOL = "BTCUSDT"
BAR_END = BAR_MS * 2_000_000


def candles(count):
    return [[str(BAR_END - n * BAR_MS), "100", "101", "99", "100", "4", "400"]
            for n in range(1, count + 1)]


class Source:
    def __init__(self, rows, symbol=SYMBOL):
        self.rows, self.symbol, self.calls = rows, symbol, []

    def clock(self):
        return BAR_END + 2_000

    def bybit_market(self, path, params):
        self.calls.append((path, params))
        return {"symbol": self.symbol, "category": "linear", "list": self.rows}


class BingXProtectionAtrTest(unittest.TestCase):
    def test_wilder_uses_signal_close_and_previous_close_for_gap(self):
        rows = candles(ATR_CANDLES)
        rows[0][1:5] = ["110", "113", "109", "112"]
        source = Source(rows)
        wick, atr = signal_levels(source, SYMBOL, BAR_END, need_atr=True, buying=False)
        self.assertEqual(wick, 113)
        self.assertAlmostEqual(atr, Decimal(2) + Decimal(11) / 14, places=25)
        self.assertEqual(source.calls, [("kline", {
            "category": "linear", "symbol": SYMBOL, "interval": "15",
            "start": BAR_END - ATR_CANDLES * BAR_MS, "end": BAR_END - 1, "limit": ATR_CANDLES,
        })])

    def test_wick_only_requests_one_closed_candle(self):
        source = Source(candles(1))
        self.assertEqual(signal_levels(source, SYMBOL, BAR_END, need_atr=False, buying=True), (99, None))
        self.assertEqual(source.calls[0][1]["start"], BAR_END - BAR_MS)
        self.assertEqual(source.calls[0][1]["limit"], 1)

    def test_bingx_adapter_reads_only_the_public_bybit_endpoint(self):
        calls = []

        def transport(method, host, path, headers, body):
            calls.append((method, host, urlsplit(path), headers, body))
            return {"retCode": 0, "result": {"category": "linear", "symbol": SYMBOL, "list": candles(1)}}

        venue = BingX("bingx", "mainnet", "key", "secret", False, transport=transport, clock=lambda: BAR_END)
        self.assertEqual(signal_levels(venue, SYMBOL, BAR_END, need_atr=False, buying=True), (99, None))
        (method, host, route, headers, body), = calls
        self.assertEqual((method, host, route.path, headers, body), ("GET", "api.bybit.com", "/v5/market/kline", {}, None))
        self.assertEqual(parse_qs(route.query)["end"], [str(BAR_END - 1)])

    def test_reject_missing_or_future_candle_duplicate_bad_ohlc_and_wrong_symbol(self):
        gap = candles(ATR_CANDLES)
        gap[5][0] = gap[6][0]
        future = candles(ATR_CANDLES)
        future[0][0] = str(BAR_END)
        invalid = candles(ATR_CANDLES)
        invalid[0][3] = "NaN"
        inverted = candles(ATR_CANDLES)
        inverted[0][2] = "98"
        for source in (Source(gap), Source(future), Source(invalid), Source(inverted),
                       Source(candles(ATR_CANDLES - 1)), Source(candles(ATR_CANDLES), "ETHUSDT")):
            with self.subTest(rows=source.rows[:1], symbol=source.symbol):
                with self.assertRaises(ExecutionError):
                    signal_levels(source, SYMBOL, BAR_END, need_atr=True, buying=True)

    def test_reject_future_signal_before_querying(self):
        source = Source(candles(1))
        with self.assertRaises(ExecutionError):
            signal_levels(source, SYMBOL, BAR_END + BAR_MS, need_atr=False, buying=True)
        self.assertFalse(source.calls)
