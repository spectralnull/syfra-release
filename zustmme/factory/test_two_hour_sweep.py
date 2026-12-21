from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from quantinsight.market_data.bybit_universe import capture_bybit_universe

from bracket_ledger import simulate_bracket
from campaign import campaign_profile, run_symbol
from ledger import simulate
from market import DAY, STEP, capture_sweep_candles, load, save
from paper_replay import simulate_paper
from prepare_research import prepare, prior_15m_definition
from research_profile import DEFAULT_PROFILE, capabilities, normalize_profile
from strategy_rules import column, rule_hash

SIGNAL_STEP = 120 * 60_000
BASE = dict(DEFAULT_PROFILE, timeframe="2h")
PAPER = dict(BASE, paperExecution={"entryMode": "market", "exitMode": "market"})
SPEC = SimpleNamespace(tick_size=D(".01"), quantity_step=D(".01"),
                       minimum_quantity=D(".01"), minimum_notional=D("1"))


class TwoHourSweep(unittest.TestCase):
    def test_campaign_and_native_rules_separate_timeframes(self):
        legacy = dict(DEFAULT_PROFILE)
        self.assertEqual(normalize_profile(dict(legacy, timeframe="15m")), normalize_profile(legacy))
        self.assertEqual(capabilities()["profileSchema"]["properties"]["timeframe"]["enum"], ["15m", "2h"])
        for bad in (120, "1h", "120", False, None):
            with self.assertRaises(ValueError):
                normalize_profile(dict(legacy, timeframe=bad))
        snapshot = SimpleNamespace(snapshot_id="e"*64, available_at_ms=1795867200000)
        old, new = campaign_profile(snapshot, legacy), campaign_profile(snapshot, BASE)
        self.assertEqual(new["warmup_days"], 32)
        self.assertEqual(new["entry_rule_parameters"]["sweep_minutes"], 120)
        self.assertNotEqual(old["campaign_id"], new["campaign_id"])
        old_model, new_model = prepare(legacy)["model"], prepare(BASE)["model"]
        self.assertEqual(new_model["ruleHash"], rule_hash(120))
        self.assertNotEqual(new_model["ruleHash"], old_model["ruleHash"])
        self.assertNotEqual(new_model["modelsHash"], old_model["modelsHash"])
        self.assertNotEqual(column("long"), column("long", 120))

    def test_legacy_restoration_reproduces_specific_models_only(self):
        cases = [
            (dict(technicalSearch=dict(emaPeriods=[7], rsiPeriods=[], trainingDays=10, compareSweep=True)),
             "5526dbeeefef308a355ba4488aa075aee0970aed03d84ffcb58d91e9fae6d679"),
            (dict(exitMode="sweep_wick_3r"),
             "7c24d5710da95eefa91416f20c77691a65ec8b0a0118a657560acace8cf6c7df"),
            (dict(exitMode="sweep_wick_3r", paperExecution=PAPER["paperExecution"]),
             "b445fb77f451828f0144a852140768d567036f44a79295990b2b0fc2ef79bc82"),
        ]
        for options, archived in cases:
            current = prepare({**DEFAULT_PROFILE, **options})
            expected = [archived]
            if "exitMode" in options:
                expected.append("e0c5562f39c25fe847ed87df6754c52d1c596933eb547906d5ae9365842c181f"
                                if "paperExecution" in options else
                                "8c7af9445d732c6d5e5b6af46efcef78a92f134966e04c747331393fc12258e0")
            self.assertEqual(current["compatibleModels"],
                             [{**current["model"], "modelsHash": value} for value in expected])
            self.assertNotEqual(current["model"]["modelsHash"], archived)
        self.assertEqual([m["modelsHash"] for m in prepare(PAPER)["compatibleModels"]],
                         ["4e9cbdbbfea7366a4f1514e09b68802eb10c66191af7cbae23c0486651b845e4"])
        self.assertIsNone(prior_15m_definition({"kernel": "changed"}))

    def test_legacy_receipt_refused_after_an_imported_accounting_helper_changes(self):
        import inspect
        import ledger
        original = inspect.getsource
        def changed(source):
            text = original(source)
            if source is ledger:
                text = text.replace("slipped = price *", "slipped = price * 2 *")
            return text
        policy = {**DEFAULT_PROFILE, "paperExecution": PAPER["paperExecution"]}
        self.assertTrue(prepare(policy)["compatibleModels"])
        with patch("inspect.getsource", side_effect=changed):
            self.assertNotIn("compatibleModels", prepare(policy))

    def test_native_klines_paginate_with_120m_and_cache_separately(self):
        with TemporaryDirectory() as root, patch("market.page", return_value={"ok": True}) as page:
            end = 1001 * SIGNAL_STEP
            path, records = capture_sweep_candles(Path(root), "XRPUSDT", 0, end, 120)
            self.assertEqual(len(records), 2)
            self.assertEqual([call.kwargs["interval"] for call in page.call_args_list], ["120", "120"])
            self.assertEqual([call.kwargs["end"] for call in page.call_args_list],
                             [1000 * SIGNAL_STEP - 1, end - 1])
            self.assertEqual(capture_sweep_candles(Path(root), "XRPUSDT", 0, end, 120)[0], path)
            self.assertEqual(page.call_count, 2)

    def test_replay_holds_two_hour_bars_and_accounts_for_hourly_settlements(self):
        end = 3 * SIGNAL_STEP
        clock = range(0, end, STEP)
        prices = {t: (D("100"), D("100")) for t in clock}
        extrema = {t: (D("101"), D("99")) for t in clock}
        rates = {t: D(".001") for t in range(0, end, SIGNAL_STEP//2)}
        markets = prices, prices, rates, SIGNAL_STEP//2
        for side in (1, -1):
            timed = simulate(None, markets, {0: side}, SPEC, 1, 0, end, profile=BASE)
            paper = simulate_paper(markets, extrema, {0: side}, SPEC, 0, end, profile=PAPER, hold=1)
            for result in (timed, paper):
                self.assertTrue(result["ledger_complete"])
                trade, = result["trade_ledger"]
                self.assertEqual((trade["entry_ms"], trade["exit_ms"]), (SIGNAL_STEP, 2 * SIGNAL_STEP))
                self.assertEqual([f["settlement_ms"] for f in result["funding_ledger"]],
                                 [SIGNAL_STEP + SIGNAL_STEP//2, 2*SIGNAL_STEP])

    def test_bracket_uses_signal_wick_and_detects_intrabar_exit(self):
        end = 2 * SIGNAL_STEP
        for direction, stop in ((1, D("97")), (-1, D("103"))):
            prices = {t: (D(100), D(100)) for t in range(0, end, STEP)}
            extrema = {t: (D(101), D(99)) for t in prices}
            extrema[SIGNAL_STEP + STEP] = (D(104), D(96))
            markets = prices, prices, {}, 8 * SIGNAL_STEP
            signal_extrema = {0: (D(103), D(97))}
            results = [
                simulate_paper(markets, extrema, {0:direction}, SPEC, 0, end, profile=PAPER, hold=None,
                               signal_extrema=signal_extrema),
                simulate_bracket(markets, extrema, {0:direction}, SPEC, 0, end, profile=BASE,
                                 signal_extrema=signal_extrema),
            ]
            for result in results:
                trade, = result["trade_ledger"]
                self.assertEqual((trade["signal_bar_open_ms"], trade["entry_ms"]), (0, SIGNAL_STEP))
                self.assertEqual((trade["exit_reason"], D(trade["stop"])), ("stop_loss", stop))
                self.assertEqual(trade["exit_bar_open_ms"], SIGNAL_STEP + STEP)

    def test_closed_native_2h_wicks_reach_paper_through_factory(self):
        cut = 1_795_820_832_572
        symbol = "XRPUSDT"
        instrument = dict(symbol=symbol, baseCoin="XRP", quoteCoin="USDT", settleCoin="USDT",
                          symbolType="", contractType="LinearPerpetual", status="Trading", fundingInterval=60,
                          isPreListing=False, deliveryTime="0", launchTime="1620898440000",
                          priceFilter={"tickSize":"0.0001"},
                          lotSizeFilter={"qtyStep":"0.1", "minOrderQty":"0.1", "minNotionalValue":"5"})
        provider = Mock()
        provider.instrument_pages.return_value = [("", {"time": cut, "retCode": 0,
            "result": {"category": "linear", "list": [instrument], "nextPageCursor": ""}})]
        snapshot = capture_bybit_universe(provider, clock_ms=lambda: cut)
        profile = campaign_profile(snapshot, dict(PAPER, oosDays=2, entryWindowSeconds=120))
        first = cut // DAY * DAY - (32 + 2) * DAY

        for side in ("long", "short"):
            def kline(t):
                i = (t-first) // SIGNAL_STEP
                drift = D(".0001") * i  # Distinct adjacent highs and lows.
                op, hi, lo, cl = [D(n)+drift for n in ("14", "14.15", "13.97", "14")]
                if i == 360:    # Pivot confirmed before the sweep after 20 right bars.
                    hi, lo, cl = map(D, ("14.10", "13.70", "13.90"))
                if i == 388:
                    hi, lo = D("14.20"), D("13.66")
                if side == "short":
                    op, hi, lo, cl = 30-op, 30-lo, 30-hi, 30-cl
                return [str(t), str(op), str(hi), str(lo), str(cl), "20", str(20*cl)]

            def capture(route, **query):
                if route == "funding/history":
                    rows = [dict(fundingRate="0.0001", fundingRateTimestamp=str(t), symbol=symbol)
                            for t in range(query["startTime"], query["endTime"]+1, 60*60_000)]
                else:
                    rows = [kline(t) for t in reversed(range(query["start"], query["end"]+1,
                                                            int(query["interval"])*60_000))]
                url = "https://api.bybit.com/v5/market/" + route + "?" + urlencode(dict(category="linear", **query))
                return {"kind": "recorded_bybit_rest_response", "url": url, "received_at_ms": cut,
                        "response": {"retCode": 0, "time": cut,
                                     "result": {"symbol": symbol, "category": "linear", "list": rows}}}

            with self.subTest(side=side), TemporaryDirectory() as scratch, patch("market.page", side_effect=capture):
                root = Path(scratch)
                folder = root / "campaigns" / profile["campaign_id"]
                save(folder / "catalog.json.gz", snapshot.to_dict())
                result = run_symbol(root, symbol, profile, root)
                self.assertEqual(result["bars"], 408)
                opposite = "short" if side == "long" else "long"
                self.assertEqual((result["coverage"][side]["pass"], result["coverage"][opposite]["pass"]), (1, 0))
                audit = load(folder / "evidence" / (symbol + ".json.gz"))
                self.assertEqual(audit["decisions"][388][side]["outcome"], "PASS")
                for model in result["strategies"]:
                    trade, = audit["accounting"][model["strategy_id"]]["trade_ledger"]
                    self.assertEqual((model["sweep_minutes"], trade["entry_ms"]), (120, first + 389 * SIGNAL_STEP))
                    self.assertEqual(D(trade["signed_quantity"]) > 0, side == "long")
