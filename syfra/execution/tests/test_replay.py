import unittest
from decimal import Decimal as D

from execution.engine import BAR
from execution.replay import replay

T = BAR * 100
SPAN = 40 * BAR


def receipt(bar, side, bars):
    return {
        "schema_version": 1,
        "campaign_id": "sample",
        "signal_venue": "bybit",
        "price_basis": "LAST",
        "signal_product": "linear_perpetual_usdt",
        "signal_symbol": "BTCUSDT",
        "perspective": "as_known",
        "side": side,
        "entry_receipt_id": f"receipt-{bar}",
        "side_receipt_id": f"{bar}-{side}",
        "bybit_reference_price": "100",
        "bybit_reference_at_ms": bar,
        "listing_version": [None, 100],
        "bar_end_ms": bar,
        "available_at_ms": bar + 100,
        "valid_until_ms": bar + 60100,
        "eligible_strategies": [
            {
                "strategy_id": f"BTCUSDT:t{bars}",
                "hold_bars": bars,
                "net_gains_usdt": "4",
                "net_losses_usdt": "1",
                "enrolled_at_ms": T - 1000,
            }
        ],
    }


def book(venue, at, bid, ask, latency=0):
    symbol = "BTCUSDT" if venue == "bybit" else "BTC-USDT"
    return {
        "kind": "book",
        "venue": venue,
        "symbol": symbol,
        "receivedAt": at + latency,
        "time": at,
        "bids": [[bid, "5"]],
        "asks": [[ask, "5"]],
    }


def paired(at):
    return [book("bybit", at + 101, "99", "100"), book("bingx", at + 111, "99", "100")]


def config():
    return {
        "campaignId": "sample",
        "initialCapitalUsdt": "1000",
        "subscribedAfterMs": T - 10,
        "latencyMs": 10,
        "maxExitWaitMs": 5000,
        "takerFeeRate": "0.001",
        "policy": {
            "budgetUsdt": "500",
            "orderCapUsdt": "200",
            "maxPositions": 1,
            "maxLeverage": "1",
            "maxSpreadBps": "150",
            "maxBasisBps": "120",
            "maxSlippageBps": "10",
            "maxQuoteAgeMs": 2000,
            "symbols": ["BTCUSDT"],
        },
        "instruments": {
            "BTCUSDT": {
                "symbol": "BTC-USDT",
                "version": "demo-listing",
                "sourceListing": [None, 100],
                "canOpen": True,
                "canClose": True,
                "tick": "0.01",
                "step": "0.01",
                "minQty": "0.01",
                "minNotional": "1",
                "maxQty": None,
                "validFromMs": 0,
                "validUntilMs": T + SPAN,
            }
        },
        "fundingCoverage": {"BTC-USDT": [T, T + SPAN]},
    }


class PairedReplayTests(unittest.TestCase):
    def test_margin_replay_requires_recorded_contract_leverage(self):
        cfg = config()
        cfg["policy"]["positionSizing"] = "margin_per_slot"
        with self.assertRaisesRegex(ValueError, "alavancagem histórica"):
            replay([], [], cfg)

    def test_ioc_depth_replay_does_not_invent_passive_fills(self):
        cfg = config()
        cfg["policy"]["bingxEntryMode"] = "passive_gtc_chase"
        with self.assertRaisesRegex(ValueError, "fila de ordens GTC"):
            replay([], [], cfg)

    def test_bingx_book_prices_entry_independently_of_bybit_basis_and_depth(self):
        settings = config()
        settings["policy"]["maxBasisBps"] = "1"
        settings["policy"]["maxSpreadBps"] = "4"
        local = book("bingx", T + 111, "85", "86")
        for side, price in (("long", D(86)), ("short", D(85))):
            for observations in ([local], [local, book("bybit", T + 900, "99", "100")]):
                with self.subTest(side=side, observations=len(observations)):
                    report = replay([receipt(T, side, 8)], observations, settings)
                    self.assertEqual(report["entries"], 1)
                    decision = report["decisions"][0]
                    self.assertEqual((decision["entryAtMs"], decision["entryPrice"]), (T + 111, price))
                    self.assertEqual(decision["basisBps"], (price / D(100) - 1) * 10000)
                    self.assertEqual(decision["spreadBps"], D(20000) / D(171))
                    self.assertTrue(decision["spreadWarning"])

    def test_intersection_replay_uses_only_contemporaneous_recorded_equivalents(self):
        settings = config()
        settings["policy"].update(universe="intersection", symbols=[])
        inst = settings["instruments"].pop("BTCUSDT")
        inst.update(symbol="LINK-USDT", version="pair-v1:LINKUSDT:100:25:200")
        settings["instruments"]["LINKUSDT"] = inst
        settings["fundingCoverage"]["LINK-USDT"] = [T, T + SPAN]
        books = [
            {**b, "symbol": "LINKUSDT" if b["venue"] == "bybit" else "LINK-USDT"}
            for b in [*paired(T), book("bingx", T + 8 * BAR + 20, "105", "106")]
        ]
        signal = receipt(T, "long", 8)
        signal["signal_symbol"] = "LINKUSDT"
        signal["eligible_strategies"][0]["strategy_id"] = "LINKUSDT:t8"
        result = replay([signal], books, settings)
        self.assertEqual((result["entries"], result["decisions"][0]["native"]), (1, "LINK-USDT"))
        for field, value, reason in [
            ("contractId", "other", "listing"),
            ("launchTimeMs", 201, "listing"),
            ("base", "1000LINK", "equivalent"),
        ]:
            with self.subTest(field=field):
                inst[field] = value
                result = replay([signal], books, settings)
                self.assertIn(reason, result["decisions"][0]["reason"])
                del inst[field]
        inst["version"] = f"pair-v1:LINKUSDT:100:25:{T + 1000}"
        result = replay([signal], books, settings)
        self.assertIn("listing", result["decisions"][0]["reason"])
        inst["symbol"] = "1000LINK-USDT"
        result = replay([signal], books, settings)
        self.assertEqual(result["entries"], 0)
        self.assertIn("equivalent", result["decisions"][0]["reason"])

    def test_relisting_stays_separate_even_if_the_ticker_matches(self):
        original = receipt(T, "long", 8)
        original["listing_version"] = [None, 99]
        report = replay([original], paired(T), config())
        self.assertEqual(report["entries"], 0)
        self.assertIn("listing", report["decisions"][0]["reason"].lower())

    def test_t8_t16_market_costs_settlements_and_missing_coverage(self):
        later = T + 10 * BAR
        events = [
            receipt(T, "long", 8),
            receipt(T, "long", 8),
            receipt(later, "short", 16),
            receipt(T + 30 * BAR, "long", 8),
        ]
        funding = {
            "kind": "funding",
            "venue": "bingx",
            "symbol": "BTC-USDT",
            "time": T + BAR,
            "rate": "0.001",
            "mark": "100",
        }
        market = [
            *paired(T),
            funding,
            dict(funding),
            book("bingx", T + 8 * BAR + 20, "105", "105.2"),
            *paired(later),
            {**funding, "time": later + BAR},
            book("bingx", later + 16 * BAR + 40, "104", "105"),
        ]
        report = replay(events, market, config())
        self.assertEqual((report["entries"], report["coveredRoundTrips"], report["skipped"]), (2, 2, 2))
        long, duplicate, short, missing = report["decisions"]
        self.assertEqual(duplicate["reason"], "Position, count or bar already reserved.")
        self.assertIn("No BingX depth", missing["reason"])
        self.assertEqual(long["exitDueMs"] - long["barEndMs"], 8 * BAR)
        self.assertEqual(short["exitDueMs"] - short["barEndMs"], 16 * BAR)
        self.assertEqual(long["entryPrice"], D(100))
        self.assertEqual(long["qty"], D("1.99"))
        self.assertEqual(long["observedFundingUsdt"], D("-.199"))
        self.assertEqual(short["observedFundingUsdt"], D("0.201"))
        self.assertGreater(report["coveredProfitFactor"], 0)
        self.assertGreater(report["sampledMaxDrawdownPct"], 0)
        self.assertEqual(report["coveragePct"], D(50))

    def test_exit_and_funding_gaps_are_reported_without_invented_net_result(self):
        c = config()
        c["fundingCoverage"] = {}
        market = [*paired(T), book("bingx", T + 8 * BAR + 10, "105", "106")]
        result = replay([receipt(T, "long", 8)], market, c)
        self.assertEqual(result["decisions"][0]["status"], "closed")
        self.assertIsNone(result["decisions"][0]["netPnlUsdt"])
        self.assertIsNone(result["sampledMaxDrawdownPct"])
        result = replay([receipt(T, "long", 8)], market[:2], c)
        self.assertIsNone(result["coveredNetPnlUsdt"])
        self.assertEqual(result["unresolvedPositions"], 1)
        # A quote generated before the simulated trip cannot price an execution,
        # even if its late receipt timestamp would fall after arrival.
        result = replay([receipt(T, "long", 8)], [market[0], book("bingx", T + 100, "99", "100", 20)], c)
        self.assertEqual(result["entries"], 0)
