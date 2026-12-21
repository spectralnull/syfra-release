from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlencode

import campaign
import mss_signal as mss
from market import DAY, load, save
from prepare_research import prepare
from research_profile import DEFAULT_PROFILE, MSS_DEFAULTS, MSS_PRESET, SELECTED_UNIVERSE, capabilities
from test_mss_signal import FIRST, rows
from test_sma_research import catalog


class MssResearchTest(TestCase):
    def test_pinned_bybit_history_evaluates_compounding_for_each_timed_strategy(self):
        history = rows(7 * DAY // mss.STEP_MS)
        cut = FIRST + len(history) * mss.STEP_MS
        symbol = "BTCUSDT"
        snapshot = catalog(symbol, cut)
        request = {**DEFAULT_PROFILE, **MSS_DEFAULTS, "oosDays": 3, "minProfitFactorExclusive": 0.000001,
                   "maxDrawdownPctInclusive": 98, "drawdownComparison": "lt", "symbolUniverse": SELECTED_UNIVERSE,
                   "symbols": [symbol]}
        request.pop("fixedQuoteUsdt")
        prepared = prepare(request)
        profile = campaign.campaign_profile(snapshot, prepared["profile"])
        self.assertEqual(profile["execution_policy"]["sizing"], "margin_per_slot")
        self.assertEqual(profile["execution_policy"]["limits"]["maxPositions"], 5)
        self.assertNotIn("fixed_quote_usdt", profile)
        self.assertNotIn("fixedQuoteUsdt", profile["research_profile"])
        self.assertEqual(profile["initial_equity"], 100)
        self.assertEqual(profile["max_drawdown_pct"], 98)
        self.assertEqual(profile["oos_days"], 3)
        self.assertEqual(profile["drawdown_comparison"], "lt")
        self.assertEqual(prepared["model"]["ruleHash"], mss.rule_hash())
        self.assertEqual(capabilities()["registeredStrategies"][MSS_PRESET]["destinations"], ["paper", "bingx"])

        def endpoint(route, **params):
            if route == "funding/history":
                hour8 = 8 * 3_600_000
                items = [{"symbol": symbol, "fundingRate": "0", "fundingRateTimestamp": str(stamp)}
                         for stamp in range(params["startTime"], params["endTime"] + 1, hour8)]
            else:
                items = [row for row in reversed(history) if params["start"] <= int(row[0]) <= params["end"]]
            return {"kind": "recorded_bybit_rest_response", "received_at_ms": cut + 1000,
                    "url": "https://api.bybit.com/v5/market/" + route + "?" + urlencode(dict(category="linear", **params)),
                    "response": {"retCode": 0, "time": cut + 1000,
                                 "result": {"category": "linear", "symbol": symbol, "list": items}}}

        with TemporaryDirectory() as folder, patch("market.page", side_effect=endpoint):
            state = Path(folder)
            archive = state / "campaigns" / profile["campaign_id"]
            save(archive / "catalog.json.gz", snapshot.to_dict())
            result = campaign.run_symbol(state, symbol, profile, archive)
            self.assertEqual(result["status"], "evaluated", result)
            self.assertEqual([row["hold_bars"] for row in result["strategies"]], [8, 16])
            self.assertGreater(result["coverage"]["bullish_mss"], 0)
            self.assertGreater(result["coverage"]["bearish_mss"], 0)
            evidence = load(archive / "evidence" / (symbol + ".json.gz"))
            for row in result["strategies"]:
                with self.subTest(hold=row["hold_bars"]):
                    self.assertTrue(row["ledger_complete"], row)
                    self.assertGreater(row["trades"], 2)
                    ledger = evidence["accounting"][row["strategy_id"]]
                    self.assertEqual(Decimal(ledger["equity"][0]), Decimal(100))
                    self.assertEqual(row["history_sha256"], evidence["history_sha256"])
                    self.assertNotIn("fixed_quote_usdt", row)
