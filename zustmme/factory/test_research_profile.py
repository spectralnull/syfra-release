"""Campaign identity, independent capital and historical catalogs for /pesquisa."""
import hashlib
import json
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from campaign import DAY, campaign_profile, run_symbol, capture_catalog, publish_completed_policy, research, start_campaign, sweep_strategy, when
from ledger import campaign_screen, simulate
from market import STEP, load, save
from research_profile import DEFAULT_PROFILE, capabilities, normalize_profile

SNAPSHOT = SimpleNamespace(snapshot_id="e" * 64, available_at_ms=1795867200000)
PROFILE = dict(DEFAULT_PROFILE, initialCapitalUsdt=2500, minProfitFactorExclusive=1.5, maxDrawdownPctInclusive=10)


class ResearchProfileTest(unittest.TestCase):
    def test_normalization_and_stable_identity(self):
        legacy = campaign_profile(SNAPSHOT)
        same = campaign_profile(SNAPSHOT, dict(DEFAULT_PROFILE, initialCapitalUsdt=1000.0))
        self.assertEqual(same["campaign_id"], legacy["campaign_id"])
        changed = campaign_profile(SNAPSHOT, PROFILE)
        self.assertNotEqual(changed["campaign_id"], same["campaign_id"])
        self.assertEqual(changed["campaign_id"], campaign_profile(SNAPSHOT, dict(reversed(PROFILE.items())))["campaign_id"])
        self.assertEqual(changed["initial_equity"], 2500)
        self.assertEqual(changed["research_profile"], PROFILE)
        self.assertEqual(capabilities()["defaults"], {**DEFAULT_PROFILE, "livePolicyVersion": 2})
        self.assertEqual(capabilities()["inherited"]["maxLeverage"], 10)
        for extra in ({"factoryCpuCores": True}, {"initialCapitalUsdt":1.2345678}, {"minProfitFactorExclusive":0},
                      {"maxDrawdownPctInclusive":101}, {"venue":"bingx"}, {"profile":"surprise"}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                normalize_profile(dict(PROFILE, **extra))

    def test_sixty_day_oos_capture_and_legacy_digest(self):
        legacy = {k: v for k, v in PROFILE.items() if k not in ("fixedQuoteUsdt", "oosDays", "entryWindowSeconds")}
        wire = json.dumps(legacy, sort_keys=True, separators=(",", ":")).encode()
        old_digest = "-p" + hashlib.sha256(wire).hexdigest()[:24]
        self.assertTrue(campaign_profile(SNAPSHOT, PROFILE)["campaign_id"].endswith(old_digest))
        self.assertEqual(normalize_profile(legacy), PROFILE)
        extended = dict(PROFILE, oosDays=60, entryWindowSeconds=15)
        p = campaign_profile(SNAPSHOT, extended)
        end = SNAPSHOT.available_at_ms // DAY * DAY
        self.assertEqual((p["oos_start"], p["oos_end_exclusive"], p["entry_window_seconds"]),
                         (when(end-60*DAY), when(end), 15))
        ids = {campaign_profile(SNAPSHOT, dict(PROFILE, **change))["campaign_id"]
               for change in [{}, {"oosDays":60}, {"entryWindowSeconds":15}, {"oosDays":60, "entryWindowSeconds":15}]}
        self.assertEqual(len(ids), 4)
        with patch("campaign.load"), patch(
            "quantinsight.market_data.bybit_universe.BybitUniverseSnapshot.from_dict",
            return_value=SimpleNamespace(available_at_ms=SNAPSHOT.available_at_ms, contract_at=Mock())
        ), patch("campaign.capture", side_effect=InterruptedError) as fetch:
            with self.assertRaises(InterruptedError):
                run_symbol(Path("state"), "BTCUSDT", p, Path("campaign_cache"))
            fetch.assert_called_once_with(Path("campaign_cache"), "BTCUSDT", end-64*DAY, end)
        for change in ({"oosDays": 0}, {"oosDays":366}, {"entryWindowSeconds":True}, {"entryWindowSeconds":0}, {"entryWindowSeconds":1.5}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                normalize_profile(dict(PROFILE, **change))

    def test_requested_entry_windows_reach_factory_without_clamping(self):
        self.assertEqual(capabilities()["profileSchema"]["properties"]["entryWindowSeconds"],
                         {"type": "integer", "minimum": 1})
        campaigns = set()
        for seconds in (41, 120, 3600):
            profile = dict(PROFILE, entryWindowSeconds=seconds)
            run = campaign_profile(SNAPSHOT, profile)
            self.assertEqual(run["research_profile"], profile)
            self.assertEqual(run["entry_window_seconds"], seconds)
            campaigns.add(run["campaign_id"])
        self.assertEqual(len(campaigns), 3)

    def test_variable_capital_reaches_ledger_and_exact_screen(self):
        spec = SimpleNamespace(tick_size=Decimal(".01"), quantity_step=Decimal(".01"),
                               minimum_quantity=Decimal(".01"), minimum_notional=Decimal(5))
        prices = {i*STEP:(Decimal(100), Decimal(100)) for i in range(12)}
        report = simulate({}, (prices,prices,{},100*STEP), {0:1}, spec, 8, 0, 12*STEP, profile=PROFILE)
        self.assertEqual(report["equity"][0], "2500")
        self.assertEqual(report["trades"], 1)
        self.assertEqual(Decimal(report["final_equity"]), Decimal(2500)+Decimal(report["trade_ledger"][0]["net_usdt"]))
        for gains, low, result in [("15", "2250", "FAIL"), ("15.000000000000000000000000001", "2250", "PASS"),
                                   ("16", "2249.999999999999999999999999999", "FAIL")]:
            verdict = campaign_screen([gains, "-10"], [2500, low], complete=True, profile=PROFILE)
            self.assertEqual(verdict["outcome"], result)
            if result == "PASS":
                self.assertEqual(verdict["max_drawdown_fraction"], [1, 10])

    def test_requested_live_slots_bind_to_campaign_without_multiplying_exposure(self):
        original = campaign_profile(SNAPSHOT, PROFILE)
        report = campaign_profile(SNAPSHOT, dict(PROFILE, maxPositions=3))
        limits = report["execution_policy"]["limits"]
        self.assertEqual(report["research_profile"]["maxPositions"], 3)
        self.assertEqual(limits, dict(original["execution_policy"]["limits"], maxPositions=3))
        self.assertNotEqual(report["campaign_id"], original["campaign_id"])
        self.assertNotIn("maxPositions", original["research_profile"])
        self.assertEqual(original["execution_policy"]["limits"]["maxPositions"], 1)
        self.assertEqual(capabilities()["profileSchema"]["properties"]["maxPositions"]["maximum"], 256)
        for invalid in (True, 0, -2, 257, "3", 1.5):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                normalize_profile(dict(PROFILE, maxPositions=invalid))

    def test_native_order_size_reaches_scientific_ledger_and_execution_policy(self):
        custom = dict(PROFILE, fixedQuoteUsdt=62.5)
        report = campaign_profile(SNAPSHOT, custom)
        policy = report["execution_policy"]
        self.assertEqual((policy["source"], policy["sizing"], policy["campaignId"]),
                         ("algomaker", "fixed_quote", report["campaign_id"]))
        self.assertEqual((policy["limits"]["orderCapUsdt"], policy["limits"]["budgetUsdt"],
                          policy["limits"]["maxPositions"], policy["balanceCap"], policy["limits"]["maxLeverage"]),
                         ("62.5", "62.5", 1, "availableAtAuthorization", "10"))
        self.assertEqual(sweep_strategy("BTCUSDT", 8, report["fixed_quote_usdt"]).risk.fixed_quote, 62.5)
        self.assertNotEqual(report["campaign_id"], campaign_profile(SNAPSHOT, PROFILE)["campaign_id"])
        self.assertEqual(policy["limits"], campaign_profile(SNAPSHOT, dict(custom, initialCapitalUsdt=3982))["execution_policy"]["limits"])
        old_profile = {k:v for k,v in PROFILE.items() if k != "fixedQuoteUsdt"}
        self.assertEqual(campaign_profile(SNAPSHOT, old_profile)["campaign_id"], campaign_profile(SNAPSHOT, PROFILE)["campaign_id"])
        for bad in (False, 0, -1, float("nan"), 0.0000001):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalize_profile(dict(PROFILE, fixedQuoteUsdt=bad))
        spec = SimpleNamespace(tick_size=Decimal(".01"), quantity_step=Decimal(".001"),
                               minimum_quantity=Decimal(".001"), minimum_notional=Decimal(5))
        prices = {i*STEP:(Decimal(100), Decimal(100)) for i in range(12)}
        trades = simulate({}, (prices, prices, {}, 100*STEP), {0:1}, spec, 8, 0, 12*STEP, profile=custom)["trade_ledger"]
        self.assertEqual(len(trades), 1)
        self.assertEqual(abs(Decimal(trades[0]["signed_quantity"])), Decimal(".624"))

    def test_research_uses_fresh_default_and_preserves_published_terms_across_resumes(self):
        snapshot = SimpleNamespace(**vars(SNAPSHOT), members=[])
        gate = Mock()
        gate.policy.return_value = {"revision": 1}
        def finish(state, workers, gate, profile, data_root, cache, symbols, rows, publish):
            publish([], "completed", 1)

        with TemporaryDirectory() as temp, patch("campaign.capture_catalog", return_value={}), patch(
            "quantinsight.market_data.bybit_universe.BybitUniverseSnapshot.from_dict", return_value=snapshot
        ), patch("campaign.schedule", side_effect=finish):
            state = Path(temp)
            target = state / "factory.json"
            def run():
                research(state, 1, gate, None, state / "error.json")
                return load(target)

            report = run()
            fresh = report["profile"]["execution_policy"]
            self.assertEqual(fresh["limits"]["maxLeverage"], "10")
            self.assertEqual(run()["profile"]["execution_policy"], fresh)
            legacy = {**fresh, "limits": {**fresh["limits"], "maxLeverage": "1"}}
            report["profile"]["execution_policy"] = legacy
            save(target, report)
            self.assertEqual(run()["profile"]["execution_policy"], legacy)
            target.unlink()
            self.assertEqual(run()["profile"]["execution_policy"], legacy)
            # Identical scientific parameters sent as a fresh request under the new manifest.
            gate.policy.return_value = {"revision": 2, "researchProfile": capabilities()["defaults"]}
            new = run()
            self.assertNotEqual(new["campaign_id"], legacy["campaignId"])
            self.assertEqual(new["profile"]["execution_policy"]["limits"]["maxLeverage"], "10")
            self.assertEqual(load(state / "campaigns" / legacy["campaignId"] / "factory.json")["profile"]["execution_policy"], legacy)
            proposed = new["profile"]["execution_policy"]
            for stored in ({}, {"execution_policy": {**proposed, "limits": {**proposed["limits"], "maxLeverage": "1"}}}):
                with self.subTest(stored=stored):
                    damaged = {key: value for key, value in new["profile"].items() if key != "execution_policy"}
                    save(target, {**new, "profile": {**damaged, **stored}})
                    with self.assertRaisesRegex(ValueError, "policy has changed"):
                        run()
            save(target, new)
            gate.policy.return_value = {"revision": 3}
            self.assertEqual(run()["profile"]["execution_policy"], legacy)
            report["profile"]["execution_policy"] = {**legacy, "limits": {**legacy["limits"], "budgetUsdt": "5000"}}
            save(target, report)
            with self.assertRaisesRegex(ValueError, "policy has changed"):
                run()

    def test_policy_backfill_reconstructs_every_native_risk_and_preserves_results(self):
        from strategy_rules import RULE_ID, SOURCE, required_source
        snapshot = SimpleNamespace(**vars(SNAPSHOT), members=[SimpleNamespace(symbol="BTCUSDT")])
        p = campaign_profile(snapshot)
        policy = p.pop("execution_policy")
        policy["limits"]["maxLeverage"] = "1"  # This report predates publication of live limits.
        p.pop("entry_window_seconds")
        p["entry_rule_parameters"].pop("entry_window_seconds")
        cid = p["campaign_id"]
        native = sweep_strategy("BTCUSDT", 8, 250)
        row = dict(symbol="BTCUSDT", hold_bars=8, campaign_id=cid, rule_version=RULE_ID, source=SOURCE,
                   zone_source=required_source("BTCUSDT"), outcome="PASS", ledger_complete=True, fixed_quote_usdt=250,
                   fee_bps=5.5, slippage_bps=2, strategy_id=native.name, strategy_def=native.model_dump(mode="json"))
        report = dict(status="completed", campaign_id=cid, profile=p, completed=1, universe_total=1,
                      approved_count=1, approved=[row])
        with TemporaryDirectory() as temp, patch("quantinsight.market_data.bybit_universe.BybitUniverseSnapshot.from_dict", return_value=snapshot):
            state = Path(temp)
            save(state/"catalog.json.gz", {"catalog":"pinned"})
            changed = dict(row, strategy_def={**row["strategy_def"], "risk": {**row["strategy_def"]["risk"], "fixed_quote":500}})
            save(state/"factory.json", dict(report, approved=[changed]))
            with self.assertRaisesRegex(ValueError, "risk model"):
                publish_completed_policy(state)
            self.assertNotIn("execution_policy", load(state/"factory.json")["profile"])
            save(state/"factory.json", report)
            publish_completed_policy(state)
            frozen = (state/"factory.json").stat().st_mtime_ns
            current = load(state/"factory.json")
            self.assertEqual(current, load(state/"campaigns"/cid/"factory.json"))
            self.assertEqual(current["profile"].pop("execution_policy"), policy)
            self.assertEqual(current, report)
            publish_completed_policy(state)
            self.assertEqual((state/"factory.json").stat().st_mtime_ns, frozen)

    def test_legacy_catalog_on_the_selected_date_and_mismatched_launch(self):
        with TemporaryDirectory() as temp:
            state = Path(temp)
            wire = {"available_at_ms": SNAPSHOT.available_at_ms, "snapshot_id": SNAPSHOT.snapshot_id}
            save(state / "catalog.json.gz", wire)
            fetch = Mock(side_effect=AssertionError("existing dated archive must be reused"))
            with patch("quantinsight.market_data.bybit_universe.BybitUniverseSnapshot.from_dict", return_value=SNAPSHOT):
                first = capture_catalog(state, when(SNAPSHOT.available_at_ms)[:10], fetch)
                self.assertEqual(capture_catalog(state, when(SNAPSHOT.available_at_ms)[:10], fetch), first)
            fetch.assert_not_called()
            with patch("campaign.ControlGate.policy", return_value={"intent":"start", "researchProfile":PROFILE}), patch("campaign.research") as run:
                start_campaign(state, 2)
            run.assert_not_called()
