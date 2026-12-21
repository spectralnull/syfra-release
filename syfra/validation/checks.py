"""Trusted adapters only. Input documents cannot supply commands, modules or test names."""
import ast
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from . import discovery, event_checks, family_checks, formation, history_checks, native_lab, selection_checks, study, timing  # noqa: F401
from .core import Check, register
from .experiment import Unsupported, experiment, paired
from .health import assess
from .sweep_archive import Inconsistent
from .sources import QI, QI_WORKER_TESTS, ROOT, WORKER, digest, safe


def suite(name, modules, *, caps=(), effects=(), sources=(), folder=None, seconds=8, version=1, requires=()):
    if any(module.startswith("validation.tests.") for module in modules):
        sources = (*sources, "validation")
    @register(Check(name, version, caps, effects, requires, seconds, ("tests", "count"), sources=sources))
    def run(change, context):
        loader = unittest.TestLoader()
        if folder:
            sys.path.insert(0, str(ROOT / folder))
        tests = loader.loadTestsFromNames(modules)
        class Recorded(unittest.TextTestResult):
            def addSuccess(self, test):
                passed.append(test.id())
                super().addSuccess(test)

        passed = []
        from contextlib import redirect_stdout
        with redirect_stdout(io.StringIO()):
            result = unittest.TextTestRunner(stream=io.StringIO(), resultclass=Recorded).run(tests)
        failures = [t.id() for t, _ in result.errors + result.failures]
        return dict(tests=modules, cases=passed, count=result.testsRun, failures=failures, skipped=len(result.skipped),
                    status="fail" if not result.wasSuccessful() or not result.testsRun
                    else "pending" if result.skipped else "pass")
    return run


suite("strategy-health", ["execution.tests.test_strategy_health", "execution.tests.test_observe", "execution.tests.test_capital",
                          "execution.tests.test_health_study", "execution.tests.test_shadow_portfolio", "execution.tests.test_system_view",
                          "execution.tests.test_system_cycle", "execution.tests.test_venue_worker"],
      caps=("strategy-monitor",), sources=("execution", "ranking", "runtime", "broker", "experiments"), seconds=90, version=5)
suite("health-runtime", ["validation.tests.health_runtime"], caps=("strategy-monitor",), requires=("motorPython",),
      sources=("execution","runtime","ranking"), seconds=30)
suite("quantinsight-runtime", ["validation.tests.quantinsight_runtime", *QI_WORKER_TESTS,
                              "research.tests.test_account_runtime.ScopedServiceArguments",
                              "execution.tests.test_venues.Adapters.test_bingx_book_uses_local_environment_and_exchange_time"],
      caps=("worker",), requires=("motorPython", "quantinsight"), seconds=60,
      sources=("runtime", "execution", "research", "experiments"))

suite("margin-roi", ["research.tests.test_roi_policy", "research.tests.test_destination",
                     "research.tests.test_backtest_leverage", "execution.tests.test_roi_protection"],
      caps=("profile", "worker", "strategy-monitor"), requires=("motorPython",),
      sources=("research","runtime","execution","broker","strategy-monitor"), seconds=120, version=2)

suite("whatif-ledger", ["research.tests.test_whatif"], caps=("profile","worker","whatif-test"), requires=("motorPython",),
      sources=("research","runtime","broker"), seconds=90)


@register(Check("position-policy", 2, ("profile", "worker", "strategy-monitor"), (), ("motorPython",), 90,
                ("tests", "count"), sources=("research", "runtime", "broker", "strategy-monitor")))
def position_policy(change, context):
    """Same in-process fixtures under the offline child. Do not authorize subprocesses."""
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import redirect_stdout
    from functools import partial
    import os
    from unittest.mock import patch
    from research.tests.test_occ_pipeline import research_and_factory, monitor

    root = Path.cwd()
    sys.path.insert(0, str(WORKER / "factory"))
    import campaign
    from prepare_research import prepare

    def compile_local(controller, verb, args):
        assert verb == "prepare"
        return 200, prepare(args["profile"])

    os.environ.update(SYFRA_CAMPAIGN_SCOPE="paper", SYFRA_EXECUTION_DIR=str(root / "unused-execution"))
    with redirect_stdout(io.StringIO()), patch("research.controller.Controller.__call__", compile_local), patch.object(
            campaign, "schedule", partial(campaign.schedule, pool_type=ThreadPoolExecutor)):
        research_and_factory(root)
    # These workers normally have separate module namespaces.
    sys.path.insert(0, str(WORKER / "monitor"))
    sys.modules.pop("market", None)
    sys.modules.pop("stop_and_reverse", None)
    # Replay the same Factory selection from a clean ledger in both modes.
    suspended = root / "suspended"
    shutil.copytree(root, suspended, ignore=shutil.ignore_patterns("suspended"))
    monitor(root)
    monitor(suspended, suspend_before_reverse=True)
    tests = unittest.defaultTestLoader.loadTestsFromName("test_position_policy")
    results = unittest.TextTestRunner(stream=io.StringIO()).run(tests)
    failures = [t.id() for t, _ in results.errors + results.failures]
    return dict(tests=["research_and_factory", "monitor", "suspended-reversal", "test_position_policy"], count=results.testsRun+3,
                failures=failures, skipped=len(results.skipped),
                status="fail" if failures or not results.testsRun else "pending" if results.skipped else "pass")


@register(Check("native-composition", 1, ("profile","worker"), (), ("motorPython",), 120,
                ("tests","count"), sources=("research","runtime","broker")))
def native_composition(change,context):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import redirect_stdout
    from functools import partial
    from unittest.mock import patch
    import os
    from research.tests import test_composition as fixture

    root = Path.cwd()
    sys.path.insert(0,str(WORKER/"factory"))
    import campaign
    from prepare_research import prepare
    from native_entries import grammar,catalog

    def compile_local(controller,verb,args):
        assert verb in ("grammar","prepare")
        return 200, grammar(args["codes"]) if verb=="grammar" else prepare(args["profile"])

    os.environ.update(SYFRA_CAMPAIGN_SCOPE="paper",SYFRA_EXECUTION_DIR=str(root/"unused"))
    tests = unittest.defaultTestLoader.loadTestsFromTestCase(fixture.Composition)
    with redirect_stdout(io.StringIO()),patch("research.controller.Controller.__call__",compile_local),patch.object(
            campaign,"schedule",partial(campaign.schedule,pool_type=ThreadPoolExecutor)):
        results = unittest.TextTestRunner(stream=io.StringIO()).run(tests)
        reports = [fixture.factory(root/"both"),fixture.single_side_factory(root/"one")]
        sys.path.insert(0,str(WORKER/"monitor"))
        sys.modules.pop("market",None)
        sys.modules.pop("stop_and_reverse",None)
        fills = [fixture.monitor(root/name) for name in ("both","one")]
    failures = [t.id() for t,_ in results.errors+results.failures]
    return dict(tests=["Composition","both","one","paper"],count=results.testsRun+4,
                indicators=len(catalog()),outputs=sum(len(m["outputs"]) for m in catalog().values()),
                plans=[r["mining"]["planHash"] for r in reports],fills=fills,failures=failures,
                status="fail" if failures else "pending" if results.skipped else "pass")


@register(Check("parametric-mining", 1, ("profile", "worker"), (), ("motorPython",), 90,
                ("tests", "count"), sources=("research", "runtime", "broker")))
def parametric_mining(change, context):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import redirect_stdout
    from functools import partial
    import os
    from unittest.mock import patch
    from research.tests.test_mining import Protocol, pipeline
    from research.tests.test_occ_pipeline import monitor

    root = Path.cwd()
    sys.path.insert(0, str(WORKER / "factory"))
    import campaign
    from prepare_research import prepare

    def compile_local(controller, verb, args):
        assert verb == "prepare"
        return 200, prepare(args["profile"])

    os.environ.update(SYFRA_CAMPAIGN_SCOPE="paper", SYFRA_EXECUTION_DIR=str(root/"unused"))
    tests = unittest.defaultTestLoader.loadTestsFromTestCase(Protocol)
    with redirect_stdout(io.StringIO()), patch("research.controller.Controller.__call__", compile_local), patch.object(
            campaign, "schedule", partial(campaign.schedule,pool_type=ThreadPoolExecutor)):
        results = unittest.TextTestRunner(stream=io.StringIO()).run(tests)
        pipeline(root/"preview",preview_only=True)
        report = pipeline(root)
        sys.path.insert(0, str(WORKER / "monitor"))
        sys.modules.pop("market",None)
        sys.modules.pop("stop_and_reverse",None)
        monitor(root)
    failures = [t.id() for t,_ in results.errors+results.failures]
    return dict(tests=["Protocol","preview","pipeline","monitor"], count=results.testsRun+3,
                failures=failures, skipped=len(results.skipped), planHash=report["mining"]["planHash"],
                status="fail" if failures else "pending" if results.skipped else "pass")


@register(Check("sweep-pipeline", 1, ("profile", "worker"), (), ("motorPython", "quantinsight"), 60,
                ("tests", "count"), sources=("research", "runtime", "campaign", "broker", "strategy-monitor")))
def sweep_pipeline(change, context):
    """Run both stages with the sandbox's motor and a temporary Paper ledger."""
    from contextlib import redirect_stdout
    import os
    from research.tests.test_sweep_v6_pipeline import factory, monitor

    root = Path.cwd()
    os.environ.update(SYFRA_CAMPAIGN_SCOPE="paper", SYFRA_EXECUTION_DIR=str(root / "unused"))
    with redirect_stdout(io.StringIO()):
        sys.path.insert(0, str(WORKER / "factory"))
        factory(root)
        sys.path.insert(0, str(WORKER / "monitor"))
        # Factory and Monitor each supply their own market module.
        sys.modules.pop("market", None)
        monitor(root)
    return dict(tests=["factory", "monitor"], cases=["factory", "monitor"], count=2)


suite("stock-perpetuals", ["research.tests.test_stock_universe", "research.tests.test_stock_mixed.Mixed",
                          "execution.tests.test_stock_orders",
                          "research.tests.test_stock_history", "research.tests.test_bingx_tradfi"],
      caps=("stock-universe",), requires=("motorPython", "quantinsight"),
      sources=("stock-perpetuals", "research", "runtime", "execution", "broker", "strategy-monitor"), seconds=120)

suite("profile-contract", ["research.tests.test_validation", "research.tests.test_occ_pipeline.OccText",
                           "research.tests.test_campaign_results"],
      caps=("profile", "worker"), sources=("research", "campaign"), version=4)
suite("account-admission", ["research.tests.test_account_admission"], caps=("routing",),
      effects=("destination",), sources=("campaign", "research", "broker"))
suite("history-contract", ["validation.tests.test_historical"], caps=("historical-panel", "validation"))
suite("intelligence-contract", ["validation.tests.test_intelligence"], caps=("validation", "intelligence"))
suite("family-contract", ["validation.tests.test_families"], caps=("validation", "family-study"))
suite("opportunity-contract", ["validation.tests.test_opportunities"], caps=("validation", "event-study"))
suite("documentation", ["validation.tests.test_documentation"], caps=("documents",),
      sources=("stock-perpetuals", "experiments"))
suite("alg-portfolio", ["research.tests.test_alg_portfolio", "research.tests.test_imported_campaigns"], caps=("native",), version=2,
      sources=("databank","runtime","strategy-monitor","validation"), seconds=30)
suite("native-report", ["research.tests.test_databank_factory"], caps=("native",), sources=("databank",))
suite("study-contract", ["research.tests.test_omex_evaluation", "research.tests.test_omex_reactions",
                         "validation.tests.test_study"], caps=("study",), sources=("experiments", "filter-study"))
suite("accounting", ["validation.tests.test_accounting"], caps=("ledger", "selection"), sources=("execution",))
suite("position-notifications", ["execution.tests.test_notifications", "execution.tests.test_position_view",
      "execution.tests.test_venues.Adapters.test_bybit_uta_cash_margin_and_per_symbol_mode",
      "execution.tests.test_venues.Adapters.test_bingx_preflight_reads_flat_permission_codes_and_realized_profit"],
      caps=("notifications",), sources=("execution", "runtime", "broker", "service-control"), seconds=25)
suite("capacity", ["execution.tests.test_allocation", "execution.tests.test_engine.EngineTest."
                   "test_active_order_allows_committed_next_signal_without_waiting_or_overallocating"],
      effects=("risk",), sources=("execution",))
suite("delivery", ["execution.tests.test_quote_retries",
                   "execution.tests.test_engine.EngineTest.test_duplicate_receipts_exact_variant_and_timeout_recovery",
                   "execution.tests.test_engine.EngineTest.test_pre_dispatch_deadline_is_checked_after_the_publisher_read",
                   "execution.tests.test_engine.EngineTest.test_signal_expiring_while_waiting_for_stream_is_not_dispatched",
                   "execution.tests.test_engine.EngineTest.test_slow_bingx_signal_batch_resumes_from_last_decided_receipt"],
      caps=("ledger", "timing"), sources=("execution",), seconds=20, version=2)
suite("entry-clock", ["execution.tests.test_entry_window", "validation.tests.test_timing"], caps=("timing",), sources=("execution",))
suite("ledger-replay", ["execution.tests.test_replay"], caps=("ledger", "selection"), sources=("execution",))
suite("manual", ["execution.tests.test_tickets", "execution.tests.test_manual_quote",
                 "execution.tests.test_manual_chase", "execution.tests.test_position_close", "execution.tests.test_net_paper",
                 "execution.tests.test_external_closes"],
      effects=("risk",), sources=("execution",), seconds=75, version=3)
suite("position-sizing", [
    "research.tests.test_sizing_terms",
    "research.tests.test_targets.ResearchRoutingTests.test_equal_monitor_slots_with_negated_backtest_nominal_and_wrapped_fraction",
    "research.tests.test_targets.ResearchRoutingTests.test_compound_interpreter_omits_fixed_default_and_scopes_leverage",
    "research.tests.test_targets.ResearchRoutingTests.test_equal_monitor_margin_is_a_live_term_separate_from_backtest_nominal",
    "research.tests.test_targets.ResearchRoutingTests.test_sweep_equity_receipt_preserves_limits_and_separate_venue_terms",
    "research.tests.test_targets.ResearchRoutingTests.test_sweep_equity_retry_with_unchanged_venue_leverage",
    "execution.tests.test_research_activation.ResearchActivationTest.test_bybit_one_way_leverage_uses_the_contract_cap_and_dedicated_share",
    "execution.tests.test_research_activation.ResearchActivationTest.test_sweep_equity_binds_venue_leverage_and_window_to_consent",
    "execution.tests.test_research_activation.ResearchActivationTest.test_mss_bingx_admission_uses_dedicated_margin_side_leverage_and_inclusive_limits",
], caps=("profile",), effects=("risk",), sources=("research", "broker", "execution", "campaign"), seconds=45, version=3)
suite("bingx-orders", ["execution.tests.test_bingx_recovery", "execution.tests.test_monitor_methods", "execution.tests.test_monitor_gtc_flow",
                       "execution.tests.test_bingx_sweep_transport", "execution.tests.test_bingx_exit_chase",
                       "execution.tests.test_signal_outcomes", "execution.tests.test_bingx_sweep_flow"],
      effects=("risk",), sources=("execution", "campaign"), seconds=90, version=2)
suite("recovery", ["execution.tests.test_campaign_policy",
                   "execution.tests.test_venues.Adapters.test_bingx_income_paces_transfers_and_funding_per_uid_and_defers_without_sleeping",
                   "execution.tests.test_engine.EngineTest.test_income_quota_keeps_live_fills_and_external_target_then_recovers_once",
                   "execution.tests.test_engine.EngineTest.test_income_quota_does_not_expire_another_contract_or_replay_late_signals",
                   "execution.tests.test_engine.EngineTest.test_income_quota_allows_timed_reduction_but_missing_fills_still_block",
                   "execution.tests.test_bingx_monitor_protection.BingXMonitorProtectionTests.test_income_throttle_keeps_native_stop_and_processes_roi_target",
                   "execution.tests.test_venues.Adapters.test_bingx_invalid_timestamp_resigns_the_same_income_window_once",
                   "execution.tests.test_venues.Adapters.test_bingx_invalid_timestamp_read_recovery_is_bounded_and_fails_closed",
                   "execution.tests.test_venues.Adapters.test_bingx_invalid_timestamp_does_not_replay_or_reclassify_writes",
                   "execution.tests.test_engine.EngineTest.test_bingx_archived_rotation_survives_restart_and_recovers_original_range",
                   "execution.tests.test_engine.EngineTest.test_partial_then_disarm_and_timed_exit_without_signal_producer",
                   "execution.tests.test_engine.EngineTest.test_registry_changes_keep_orders_and_funding_on_the_original_account",
                   "execution.tests.test_engine.EngineTest.test_bingx_reconnect_reconciles_before_entry",
                   "execution.tests.test_engine.EngineTest.test_new_worker_migrates_old_ledger_and_read_only_status_needs_no_migration",
                   "execution.tests.test_engine.EngineTest.test_new_paper_research_keeps_live_exits_and_requires_a_new_subscription"],
      effects=("risk",), sources=("execution",), version=4)
suite("retention", ["diagnostics.test_retention", "validation.tests.test_health"], caps=("health",), effects=("monitor",))
suite("launcher", ["test_launcher"], caps=("startup",), folder="bin/tests")
suite("service-control", ["research.tests.test_power", "research.tests.test_account_runtime.ScopedServiceArguments"],
      caps=("lifecycle",), sources=("service-control", "runtime", "execution"), seconds=20)
suite("zip", ["test_build_zip"], caps=("package",), effects=("release",), folder="packaging/macos",
      sources=("distribution",))
suite("planner", ["validation.tests.test_core", "validation.tests.test_adapters", "validation.tests.test_matrix",
                  "validation.tests.test_windows_archive"],
      caps=("validation",))


def frontend(name, files, *, caps=(), effects=(), sources=(), assets=(), version=1):
    @register(Check(name, version, caps, effects, ("vitest",), 20, ("tests", "count"), sources=("frontend", *sources)))
    def run(change, context):
        # Run only reviewed suites in a disposable project, without the terminal's Vite
        # config, .env loader, bridges, credential files, state folders or dev server.
        for f in (ROOT / "src").rglob("*"):
            if (f.suffix in {".ts", ".tsx", ".css"} and f.is_file() and f.resolve() == f
                    and safe(f.relative_to(ROOT).as_posix())):
                target = Path(f.relative_to(ROOT))
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, target)
        # Include only public inputs explicitly imported by the reviewed suites.
        for relative in assets:
            f = ROOT / relative
            if not f.is_relative_to(ROOT) or f.resolve() != f or not safe(relative) or not f.is_file():
                raise ValueError("Arquivo de teste ausente ou fora da árvore pública.")
            target = Path(f.relative_to(ROOT))
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, target)
        Path("node_modules").symlink_to(ROOT / "node_modules", target_is_directory=True)
        Path("vitest.config.mjs").write_text(
            "export default {envDir:false,cacheDir:'.cache',esbuild:{jsx:'automatic'},test:{maxWorkers:1}}")
        for side in ("base", "candidate"):
            mode = change[side].get("orbit", {}).get("compiled", {}).get("mode")
            if mode is not None and mode not in ("still", "coasting", "mining"):
                raise Unsupported("modo visual desconhecido")
        proc = subprocess.run(["node", "--disable-wasm-trap-handler", "node_modules/vitest/vitest.mjs", "run", "--pool=threads",
                               "--reporter=json", "--outputFile=result.json", *files],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        result = json.loads(Path("result.json").read_text()) if Path("result.json").exists() else {}
        count = result.get("numPassedTests", 0)
        passed = proc.returncode == 0 and count and count == result["numTotalTests"] and all(
            any(r["name"].endswith(f) for r in result["testResults"]) for f in files)
        cases = [r["name"].split("/src/")[-1] for r in result.get("testResults", [])
                 if r["status"] == "passed" and r.get("assertionResults")]
        return dict(tests=files, cases=cases, count=count, status="pass" if passed else "fail",
                    failures=[r["name"].split("/src/")[-1] for r in result.get("testResults", [])
                              if r["status"] != "passed"])
    return run


frontend("evidence-reader", ["src/validation/Evidence.test.tsx"], caps=("evidence-view",))
frontend("notifications-ui", ["src/server/notifications.test.ts", "src/server/localPeer.test.ts",
                              "src/flow/positions/observation.test.ts"],
         caps=("notifications", "notification-settings"), sources=("console", "service-control", "trading-ui"))
frontend("service-buttons", ["src/shell/PowerControls.test.tsx", "src/server/power.test.ts",
                             "src/server/localPeer.test.ts", "src/execution/bridge.test.ts"],
         caps=("lifecycle",), sources=("service-control", "console", "trading-ui"))
frontend("render", ["src/strategies/visual/StrategyOrb.test.tsx", "src/strategies/visual/orbitModel.test.ts",
                    "src/strategies/visual/approvalColor.test.ts", "src/workspace/model.test.ts",
                    "src/flow/flowLayout.test.ts", "src/strategies/strategyLayout.test.ts"],
         caps=("workspace", "orbit", "build"), effects=("visual",), sources=("orbit", "layout"))
frontend("destination", ["src/strategies/SweepV6.test.tsx", "src/research/MiningReport.test.tsx", "src/research/submitResearch.test.ts", "src/strategies/control/campaignStart.test.ts",
                         "src/research/example.test.ts", "src/research/session.test.ts",
                         "src/execution/CampaignAuthorization.test.tsx", "src/research/StockReport.test.tsx"],
         assets=("docs/exemplos/paper-bybit-v6a-cripto-acoes-2000-usdt.txt",),
         caps=("routing",), effects=("destination",), sources=("console", "trading-ui", "stock-perpetuals"), version=5)
frontend("risk-ui", ["src/flow/netClose.test.ts", "src/system/health.test.ts", "src/flow/positions/visual/fieldRenderer.test.ts", "src/flow/signals/SignalTape.test.tsx",
                     "src/flow/positions/visual/constellation.test.ts", "src/flow/positions/observation.test.ts",
                     "src/flow/positions/projection.test.ts", "src/flow/wallet/impacts.test.ts",
                     "src/flow/wallet/telemetry.test.ts", "src/flow/wallet/walletRenderer.test.ts",
                     "src/flow/wallet/magneticField.test.ts",
                     "src/execution/ManualTrading.test.tsx", "src/execution/ExecutionOrders.test.tsx",
                     "src/execution/manualQuoteBridge.test.ts", "src/execution/bridge.test.ts",
                     "src/strategies/control/monitorMethods.test.ts", "src/system/system.test.ts"],
         caps=("risk-ui","strategy-monitor"), sources=("trading-ui","strategy-monitor","evidence-reader"), version=4)


@register(Check("integrity", 1, ("documents",), ("technical", "decision", "destination", "risk", "visual",
                 "monitor", "release"), (), 4, ("parsed", "stages")))
def integrity(change, context):
    parsed = []
    for path in context["files"]:
        if path.startswith("@") or not safe(path):
            continue
        file = ROOT / path
        if file.is_file() and file.resolve() == file and path.endswith((".py", ".json")):
            (ast.parse if path.endswith(".py") else json.loads)(file.read_bytes())
            parsed.append(path)
    stages = []
    for side in ("base", "candidate"):
        for name, row in change[side].items():
            for stage in ("interpreted", "evaluated", "published"):
                if stage in row and digest(row[stage]) != digest(row.get("compiled")):
                    stages.append([side, name, stage])
    return dict(status="fail" if stages else "pass", parsed=parsed, stages=stages)


@register(Check("screen", 1, ("profile",), (), ("pair", "workerProfile", "workerLedger", "quantinsight",
                "motorPython"), 15, ("trace", "producer"), axis="quantitative", direct=True, sources=("runtime",)))
def profile(change, context):
    import research_profile
    from ledger import campaign_screen
    from research.validation import check_profile

    if len(context["subjects"]) != 1:
        raise Unsupported("separe os pares de perfis")
    name, = context["subjects"]
    rows = [change[side].get(name, {}) for side in ("base", "candidate")]
    profiles = [row.get("compiled") for row in rows]
    if not all(profiles):
        raise Unsupported("sem os dois perfis compilados do Factory")
    fields = ("minProfitFactorExclusive", "maxDrawdownPctInclusive", "drawdownComparison")
    if any({k: v for k, v in p.items() if k not in fields} !=
           {k: v for k, v in profiles[0].items() if k not in fields} for p in profiles):
        raise Unsupported("comparação implementada apenas para limites de seleção")
    if any(rows[0].get(k) != rows[1].get(k) for k in ("model", "data", "policy", "destination", "scope", "version")):
        raise Unsupported("mudança de contexto exige outro replay")
    manifest = research_profile.capabilities()
    if change["kind"] == "snapshot" and not all(
            all(row.get(k) for k in ("data", "model", "policy", "destination")) for row in rows):
        raise Unsupported("faltam modelo, dados, política ou destino do perfil efetivo")
    trace = []
    for p in profiles:
        check_profile(p, list(p), manifest)
        if research_profile.normalize_profile(p) != p:
            raise ValueError("not the compiled profile")
    for gain in (12, 13, 14):
        capital = profiles[0]["initialCapitalUsdt"]
        equity = [capital, capital + gain, capital + gain - 10]
        event = dict(id=f"closed-{gain}", net=[gain, -10], equity=equity)
        for side, p in zip(("base", "candidate"), profiles):
            event[side] = campaign_screen(event["net"], equity, complete=True, profile=p)
        trace.append(event)
    return dict(trace=trace, producer="zustmme.factory.ledger.campaign_screen + QuantInsight.screen_oos",
                manifest=digest(manifest), limits=[{k: p[k] for k in fields if k in p} for p in profiles],
                firstDifference=next((r["id"] for r in trace if r["base"]["outcome"] != r["candidate"]["outcome"]), None),
                limitation="PnLs líquidos sintéticos, sem geração de sinal ou backtest do AlgoMaker.")


@register(Check("native-coverage", 1, ("native",), (), ("pair",), 4, ("producer", "trace"),
                axis="quantitative", direct=True))
def native(change, context):
    from research.databank_factory import _summary

    trace = []
    for name in context["subjects"]:
        event = {"component": name}
        for side in ("base", "candidate"):
            state = change[side].get(name, {})
            member = state.get("compiled", {})
            report = state.get("data")
            if (not isinstance(report, dict) or not state.get("version") or not member.get("interval")
                    or not member.get("definitionHash")):
                raise Unsupported("forneça versão, definição, intervalo e relatório nativo sanitizado")
            result = _summary(member, report)
            event[side] = dict(version=digest(state["version"]), definition=digest(member["definitionHash"]),
                               coverage=result["coverage"], status=result["status"], metrics=result["metrics"])
        trace.append(event)
    return dict(trace=trace, producer="AlgoMaker.run_backtest_rpc → research.databank_factory._summary",
                status="pending" if any(r[x]["status"] != "completed" for r in trace for x in ("base", "candidate")) else "pass",
                limitation="Somente recibo fornecido. Cobertura ou precisão parcial impede conclusão. "
                           "Não confirma licença, inspeção do genoma nem compatibilidade com o Monitor.")


@register(Check("selection", 1, ("selection",), (), ("pair",), 5, ("trace", "producer"),
                axis="quantitative", direct=True, sources=("execution",)))
def selection(change, context):
    if change["kind"] != "synthetic" or len(context["subjects"]) != 1:
        raise Unsupported("replay de desempate limitado aos recibos sintéticos")
    return paired(change, next(iter(context["subjects"])))


@register(Check("net", 1, ("selection",), (), ("protocol", "pair"), 6, ("outcome",),
                axis="economic", direct=True, sources=("execution",)))
def net(change, context):
    if len(context["subjects"]) != 1:
        raise Unsupported("separe as hipóteses de seleção")
    return experiment(change, next(iter(context["subjects"])))


@register(Check("preservation", 2, (), ("monitor", "decision", "risk", "destination"),
                ("observations",), 3, ("outcome", "covered"), axis="operational", ttl=3600))
def preservation(change, context):
    monitored = [(k, r) for k, r in change["candidate"].items() if "review" in r]
    if not monitored and change["kind"] == "synthetic":
        return assess(change["observations"])
    if len(monitored) != 1 or monitored[0][0] not in context["subjects"]:
        raise Unsupported("especifique um componente afetado e sua política de revisão")
    name, revision = monitored[0]
    return assess(change["observations"], revision["review"], name, revision["version"])


@register(Check("distribution", 2, ("package",), ("release",), ("archive",), 20, ("differences", "members"), ttl=0))
def distribution(change, context):
    path = Path(context["archive"])
    if path.name.startswith("syfra-windows-"):
        from .windows_archive import inspect_archive
        manifest = inspect_archive(path)
        return dict(status="pass", differences={}, members=len(manifest["files"]), manifest=digest(manifest))
    sys.path.insert(0, str(ROOT / "packaging/macos"))
    import build_zip as kit
    inputs = kit.files(ROOT, WORKER, QI, kit.WHEEL_KIT / kit.WHEEL)
    differences = kit.compare(path, inputs)
    for name in context["files"]:
        if name.startswith(("src/", "research/", "execution/", "diagnostics/")) and kit.project_file("syfra", name):
            member = "payload/syfra/" + name
            if (ROOT / name).exists() and member not in inputs:
                differences[member] = {"expected": "registrar fonte no Git", "packaged": None}
    return dict(status="fail" if differences else "pass", differences=differences,
                members=len(inputs), manifest=digest({k: kit.digest(v) for k, v in inputs.items()}))
