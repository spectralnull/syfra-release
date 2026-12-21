"""Deterministic contract checks. No exchange or native motor required."""
from datetime import datetime, timezone
from decimal import Decimal
from importlib import import_module, util
from pathlib import Path
import pkgutil
import runpy
from unittest import TestCase
from unittest.mock import Mock

import quantinsight
from quantinsight.data.providers.bingx_rest import BingXNormalizedProvider
from quantinsight.data.providers.normalized_rest import BybitNormalizedProvider
from quantinsight.exchange_types import Exchange, ExchangeProduct
from quantinsight.strategies import (
    InvalidStrategyDataError, StrategyNotFoundError, build_builtin_strategy_registry,
)
from quantinsight.strategies.open_close_cross_ema import SignalReplay
from quantinsight.structure_flow.bybit_factory import screen_oos
from quantinsight.structure_flow.bybit_history import recorded_bybit_klines
from quantinsight.trade_flow.capture import ADAPTERS

ROOT = Path(__file__).resolve().parents[1]
OCC = runpy.run_path(str(ROOT / "scripts/occ_ema_example.py"))
NOW = 1767225600000


class Edition(TestCase):
    def test_standalone_package_and_registry(self):
        self.assertEqual(quantinsight.__edition__, "lite")
        package = Path(quantinsight.__file__).resolve().parent
        for mod in pkgutil.walk_packages([str(package)], "quantinsight."):
            self.assertTrue(Path(import_module(mod.name).__file__).resolve().is_relative_to(package))
        for name in ("hedge", "hyperliquid", "market_intelligence", "onchain", "visualization"):
            self.assertIsNone(util.find_spec("quantinsight." + name))
        self.assertEqual(set(ADAPTERS), {"bybit"})
        registry = build_builtin_strategy_registry()
        self.assertEqual([(s.id, s.version) for s in registry.definitions()],
                         [("open_close_cross_ema_15m", "1.0.0"), ("sma_crossover_long_rsima", "1.0.0")])
        with self.assertRaises(StrategyNotFoundError):
            registry.definition("open_close_cross_ema_15m", "2.0.0")

    def test_warmup_confirmation_rejected_block_and_retry(self):
        request, bars = OCC["fixture"]()
        batch = build_builtin_strategy_registry().run(request, bars)
        self.assertEqual([s.metadata["cross"] for s in batch.signals], [1, 1, -1, 1, -1])
        self.assertEqual(batch.signals[0].event_id,
                         "open_close_cross_ema_15m:1.0.0:d18dea848f8fe1b6c0dfa4435d71bbe5")
        self.assertEqual(batch.signals[0].time, bars.index[16])
        self.assertFalse(batch.trades)
        stream = SignalReplay(request.context, **request.parameters)
        self.assertFalse(stream.consume(bars.iloc[:15], history_only=True)[1])
        for bad in (bars.iloc[16:], bars.iloc[14:], bars.iloc[15:].assign(is_closed=False)):
            with self.assertRaises(InvalidStrategyDataError):
                stream.consume(bad)
        first = stream.consume(bars.iloc[15:18])[1]
        self.assertEqual(first, batch.signals[:2])
        self.assertEqual(first + stream.consume(bars.iloc[18:])[1], batch.signals)

    def test_screen_boundaries_missing_and_invalid(self):
        for gains, low, complete, outcome in [
            ("13", 800, True, "FAIL"), ("13.0000001", 800, True, "PASS"),
            ("14", "799.99999", True, "FAIL"), ("14", 800, False, "UNAVAILABLE"),
        ]:
            result = screen_oos([gains, -10], [1000, low], complete=complete)
            self.assertEqual(result["outcome"], outcome)
        with self.assertRaises(ValueError):
            screen_oos(["NaN"], [1000, 999], complete=True)


class MarketData(TestCase):
    def test_bybit_closed_and_provisional_candles(self):
        for minutes in (15, 120):
            close = NOW + minutes * 60000
            payload = {"retCode": 0, "time": close - 1,
                       "result": {"symbol": "BTCUSDT", "category": "linear",
                                  "list": [[str(NOW), "10", "11", "9", "10.5", "2", "21"]]}}
            page = {"kind": "recorded_bybit_rest_response", "received_at_ms": close,
                    "url": f"https://api.bybit.com/v5/market/kline?category=linear&symbol=BTCUSDT&interval={minutes}",
                    "response": payload}
            self.assertFalse(recorded_bybit_klines(page, sweep_minutes=minutes)[0].closed)
            payload["time"] = close
            self.assertTrue(recorded_bybit_klines(page, sweep_minutes=minutes)[0].closed)
            payload["time"] += 1
            with self.assertRaises(ValueError):
                recorded_bybit_klines(page, sweep_minutes=minutes)

    def test_open_interest_and_funding_preserve_native_units(self):
        provider = BybitNormalizedProvider()
        def result(**row):
            return {"retCode": 0, "time": NOW, "result": {"category": "linear", "list": [row]}}
        provider._get = Mock(side_effect=[
            result(timestamp=str(NOW), openInterest="20"),
            result(symbol="BTCUSDT", fundingRateTimestamp=str(NOW), fundingRate="-0.0001"),
            result(symbol="BTCUSDT", fundingRate="0.0003", fundingIntervalHour="8",
                   nextFundingTime=str(NOW + 28800000)),
        ])
        market = dict(exchange=Exchange.BYBIT, symbol="BTCUSDT", product=ExchangeProduct.PERPETUALS)
        oi, = provider.get_open_interest_history(**market, interval="15m", limit=1).records
        self.assertEqual((oi.open_interest_base, oi.open_interest_usd), (10, None))
        past, = provider.get_funding_rate_history(**market, limit=1).records
        ticker, = provider.get_funding_rate(**market)
        self.assertEqual((past.settled, past.funding_rate), (True, Decimal("-0.0001")))
        self.assertEqual((ticker.settled, ticker.funding_rate), (False, Decimal("0.0003")))

    def test_bingx_mark_depth_and_identity(self):
        provider = BingXNormalizedProvider(clock=lambda: datetime.fromtimestamp(NOW / 1000, timezone.utc))
        market = dict(exchange=Exchange.BINGX, product=ExchangeProduct.USDS_M_FUTURES, symbol="BTC-USDT")
        provider._get = Mock(side_effect=[
            {"code": 0, "data": {"symbol": "BTC-USDT", "markPrice": "12.34", "updateTime": NOW}},
            {"code": 0, "data": {"bids": [["11", "1"], ["12", "2"]], "asks": [["13", "3"]], "T": NOW}},
            {"code": 0, "data": {"symbol": "ETH-USDT", "markPrice": "12.34", "updateTime": NOW}},
        ])
        self.assertEqual(provider.get_mark_price(**market)[0].mark_price, Decimal("12.34"))
        book = provider.get_order_book(**market, depth=1)
        self.assertEqual((book.bids[0].price, book.asks[0].price), (12, 13))
        self.assertEqual(book.source_metadata.metadata["timestamp_basis"], "T")
        with self.assertRaises(ValueError):
            provider.get_mark_price(**market)
