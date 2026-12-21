"""Offline /pesquisa contract. Only MCP translation, market pages and clocks are fixtures."""
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

SYFRA = Path(__file__).resolve().parents[2]
SYMBOL = "BTCUSDT"
WALLET = "00-paper-wallet"
CUT = 1767225600000
STEP = 900000
EXCLUSIONS = (
    "Não utilize indicadores adicionais, piramidagem, stop loss,\n"
    "take profit ou saída temporal."
)
TEXT = (
    "Use OCC EMA V1 da QuantInsight com QI_OCC_EMA no AlgoMaker. Teste BTCUSDT da Bybit Linear "
    "USDT em candles LAST fechados de 15m, EMA 726. Opere LONG e SHORT apenas por cruzamento confirmado, "
    f"com saída e inversão por sinal oposto. {EXCLUSIONS}\nUse 100 USDT por backtest independente "
    "e dimensionamento pelo patrimônio disponível após custos. Reserve 90 dias UTC completos fora da "
    "amostra, além do aquecimento. Exija PF líquido > 1,20 e drawdown máximo < 10% após taxas, "
    "slippage e funding da Bybit. Use dois workers e apenas uma carteira Paper de teste isolada."
)


def candle(t, o, c):
    return list(map(str, (t, o, max(o,c), min(o,c), c, 20, 20*c)))


def page(route, **params):
    if route == "funding/history":
        span = 8 * 3600000
        first = (params["startTime"] + span - 1) // span * span
        items = [{"symbol": SYMBOL, "fundingRate": "0.0001", "fundingRateTimestamp": str(t)}
                 for t in range(first, params["endTime"] + 1, span)]
    else:
        special = {7: (100,101), 6: (100,100), 5: (102,100), 4: (104,104),
                   3: (104,106), 2: (105,105), 1: (105,105)}
        items = [candle(t, *special.get((CUT-t)//STEP, (100,100)))
                 for t in range(params["start"], params["end"]+1, STEP)][::-1]
    return {"kind": "recorded_bybit_rest_response", "received_at_ms": CUT + 1000,
            "url": "https://api.bybit.com/v5/market/" + route + "?" + urlencode(dict(category="linear", **params)),
            "response": {"retCode": 0, "time": CUT + 1000,
                         "result": {"category": "linear", "symbol": SYMBOL, "list": items}}}


def research_and_factory(state):
    import campaign
    from market import load, save
    from monitor.wallets import command
    from ops.control import dispatch
    from ops.control_state import ControlGate
    from prepare_research import prepare
    from research import journal, mcp, service
    from research.controller import Controller
    from research_profile import OCC_PRESET, SELECTED_UNIVERSE
    from test_sma_research import catalog

    pinned = datetime.fromtimestamp(CUT / 1000, UTC)
    snapshot = catalog(SYMBOL, CUT)
    save(state / "catalogs" / (pinned.date().isoformat() + ".json.gz"), snapshot.to_dict())
    command(state / "monitor", {"action":"paper-create", "walletId":WALLET, "requestId":str(uuid4()),
                                "expectedRevision":0, "initialCapitalUsdt":"100"})
    task = {"requestId":str(uuid4()), "expectedRevision":0, "target":{"venue":"paper","accountId":WALLET},
            "text":TEXT}
    with patch("research.journal.datetime", wraps=datetime) as clock:
        clock.now.return_value = pinned
        submitted = journal.submit(state, task)
    requests = []
    changed = False

    def controller(verb, args=None):
        if verb == "prepare":
            code, body = Controller(state, Path(campaign.__file__).parents[1])(verb, args)
            if changed:
                original = body["model"]["modelsHash"]
                body["model"]["modelsHash"] = original[:-1] + ("1" if original[-1]=="0" else "0")
            return code, body
        return dispatch(state, verb, args, manager=lambda: None, ensure=lambda _, role: requests.append(role))

    @contextmanager
    def endpoint(schema, send, explore, require_motor):
        yield lambda packet: mcp.invoke(packet, schema, send, explore), None

    def agent(manifest, request, transport, token):
        assert request["body"] == TEXT
        assert manifest["registeredStrategies"][OCC_PRESET]["signal"] == "QI_OCC_EMA"
        p = dict(preset=OCC_PRESET, symbolUniverse=SELECTED_UNIVERSE, symbols=[SYMBOL],
                 strategyParameters={"ema_period":726}, factoryCpuCores=2)
        response = transport({"jsonrpc":"2.0", "id":1, "method":"tools/call", "params":{
            "name":mcp.NAME, "arguments":{"profile":p, "explicitFields":list(p)}}})["result"]
        if not manifest.get("positionPolicyIssues"):
            assert not response["isError"] and "awaitingPaperConfirmation" in str(response), response
        return {"outcome":"tool_called"}

    with patch.object(service,"endpoint",endpoint), patch("ops.control_state.time.time_ns",return_value=(CUT+1000)*1000000):
        with patch("ops.control.active_lock", return_value=True), patch.object(Controller, "__call__") as compiler:
            blocked = service.interpret(state, task["requestId"], submitted["version"], controller, agent)
            assert blocked["status"] == "blocked" and "Monitor Paper" in blocked["message"], blocked
            assert "controlador" in blocked["message"] and "protocol=2" in blocked["message"] and not requests
            compiler.assert_not_called()
        retry = dict(task, version=blocked["version"])
        del retry["target"]
        submitted = journal.submit(state, retry)
        preview = service.interpret(state, task["requestId"], submitted["version"], controller, agent)
        assert "stop_and_reverse@1.1.0" in preview["message"], preview
        assert preview["status"] == "clarification" and "3630" in preview["message"] and not requests, preview
        follow = dict(task, version=preview["version"], answer="confirmo")
        del follow["target"]
        submitted = journal.submit(state, follow)
        changed = True
        refused = service.interpret(state, task["requestId"], submitted["version"], controller, agent)
        assert refused["status"] == "blocked" and "modelo" in refused["message"] and not requests, refused
        changed = False
        submitted = journal.submit(state, dict(retry, version=refused["version"]))
        service.interpret(state, task["requestId"], submitted["version"], controller, agent)
    receipt = service.read_request(state, task["requestId"], controller)
    assert receipt["status"] == "accepted" and requests == ["control"], receipt
    gate = ControlGate(state)
    profile = gate.policy()["researchProfile"]
    assert profile["factoryCpuCores"] == 2 and gate.policy()["paperWalletId"] == WALLET
    with patch("market.page", side_effect=page):
        campaign.start_campaign(state, 2)
    report = load(state / "factory.json")
    assert report["status"] == "completed" and report["approved_count"] == 1, report["recent"]
    assert report["recent"][0]["bars"] == 12270
    assert receipt["receipt"]["model"] == report["profile"]["model"]
    assert "execution_policy" not in report["profile"]
    assert profile["exitMode"] == "stop_and_reverse" and profile["maxPositions"] == 1
    assert report["approved"][0]["series_sha256"].keys() == {"last", "mark", "funding"}
    assert gate.policy()["modelHash"] == receipt["receipt"]["model"]["modelsHash"]
    with patch("quantinsight.strategies.open_close_cross_ema.algomaker.register_indicator", return_value=None), \
            patch("factory.stop_and_reverse.simulate", side_effect=AssertionError):
        unavailable = campaign.run_symbol(state, SYMBOL, report["profile"], state / "campaigns" / report["campaign_id"])
        assert unavailable["status"] == "unavailable" and not unavailable["strategies"]
    # Same tape, tighter gate. No promotion or fallback to a previously approved row.
    other = dict(profile, minProfitFactorExclusive=999, runId=str(uuid4()))
    mismatch = dict(gate.policy(), researchProfile=other)
    with patch.object(gate, "policy", return_value=mismatch):
        try:
            campaign.research(state, 2, gate, "2026-01-01", state / "error.json")
        except ValueError as exc:
            assert "confirmed model" in str(exc)
        else:
            raise AssertionError("A changed profile must not reuse the confirmed receipt")
    mismatch["modelHash"] = prepare(other)["model"]["modelsHash"]
    with patch.object(gate, "policy", return_value=mismatch), patch("market.page", side_effect=page):
        campaign.research(state, 2, gate, "2026-01-01", state / "error.json")
    negative = load(state / "factory.json")
    assert negative["approved_count"] == 0 and negative["recent"][0]["strategies"][0]["outcome"] == "FAIL"
    save(state / "factory.json", report)


def monitor(state, *, suspend_before_reverse=False):
    import market
    import paper
    import wallets
    from ops.control_state import ControlGate
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot

    import position_producers as producers
    gate = ControlGate(state)
    report = json.loads((state/"factory.json").read_text())
    assert producers.verified(report["profile"])
    tampered = json.loads(json.dumps(report["profile"]))
    tampered["model"]["provenance"]["sources"]["position_policy.py"] = "0"*64
    assert not producers.verified(tampered)
    ledger = wallets.db_path(state / "monitor", WALLET)
    import gzip
    with gzip.open(state / "catalogs/2026-01-01.json.gz", "rt") as stream:
        snapshot = BybitUniverseSnapshot.from_dict(json.load(stream))

    def cycle(i, fault=False, blocked=False, late=False):
        now = CUT + i*STEP + (31000 if late else 1000)
        tick = dict(at=now, event=now, last="101", mark="101", bid="101", ask="101", next_funding=CUT+86400000)
        with closing(sqlite3.connect(ledger)) as db, closing(market.Feed(db)) as feed:
            feed.catalog = snapshot
            history = feed.occ_history
            with db:
                db.executemany(f"INSERT OR IGNORE INTO {history.table} VALUES(?,?,?,?)",
                               ((SYMBOL, CUT+j*STEP, json.dumps(candle(CUT+j*STEP,100,c)), CUT+(j+1)*STEP+250)
                                for j,c in enumerate([97,105,94,108,90][:i])))
            policy = dict(gate.policy(), monitorPaused=blocked)
            with patch.object(gate, "policy", return_value=policy), patch("paper.quote",return_value=tick), \
                    patch("market.milliseconds",return_value=now), patch("paper.milliseconds",return_value=now), \
                    patch("market.public",side_effect=AssertionError), \
                    patch("paper.enter",side_effect=RuntimeError("interrupted") if fault else paper.enter):
                result = paper.cycle(db, feed, state, gate, wallet_id=WALLET)
                assert db.execute("SELECT COUNT(*) FROM live_signals.live_signal_events").fetchone()[0] == 0
                if not fault:
                    assert not result["errors"], result["errors"]
                return result

    assert not cycle(0)["positions"]
    assert cycle(1)["positions"][0]["side"] == "short"
    interrupted = cycle(2, fault=True)
    assert not interrupted["positions"] and len(interrupted["fills"]) == 2 and interrupted["errors"]
    resumed = cycle(2)
    assert resumed["positions"][0]["side"] == "long" and len(resumed["fills"]) == 3
    assert len(cycle(2)["fills"]) == 3
    with closing(sqlite3.connect(ledger)) as db, db:
        st = paper.ledger(db)
        st["positions"][SYMBOL]["closed_quantity"] = "0.01"
        paper.save(db, st)
    partial = cycle(3, fault=True)
    assert partial["errors"] and len(partial["fills"]) == 3
    with closing(sqlite3.connect(ledger)) as db, db:
        st = paper.ledger(db)
        del st["positions"][SYMBOL]["closed_quantity"]
        paper.save(db, st)
    paused = cycle(3, blocked=True)
    assert not paused["positions"] and len(paused["fills"]) == 4
    assert not cycle(3)["positions"]
    assert cycle(4)["positions"][0]["side"] == "long"
    if suspend_before_reverse:
        from execution import strategy_health as h
        from execution.tests.test_strategy_health import command

        at = CUT + 4*STEP + 2000
        with closing(sqlite3.connect(ledger)) as db:
            key = h.paper_scope(WALLET), report["campaign_id"]
            member = h.report(db, key[0], at, key[1])["items"][0]
            command(db, key, 1, at, policy=dict(mode="paper"))
            command(db, key, 2, at, "pause", strategy=member["strategy"], identity=member["id"])
        for _ in range(2):
            result = cycle(5)
            assert not result["errors"] and not result["positions"]
            assert result["observations"][0]["reversal_reason"] == "admission_blocked"
            assert len(result["fills"]) == 6
        return
    # The close remains valid when the entry window has elapsed.
    expired = cycle(5, late=True)
    assert not expired["positions"] and expired["observations"][0]["reversal_reason"] == "entry_window_expired"
    assert len(expired["fills"]) == 6
    final = cycle(5, late=True)
    assert not final["positions"]
    from execution.signal_tape import read_page
    (state/"monitor/status.json").write_text(json.dumps(dict(campaign_id=final["campaign_id"],
                                                           heartbeat_at=final["heartbeat_at"])))
    page = read_page(state)
    assert len(page["events"]) == 5, page
    for event in page["events"]:
        query = dict(view="detail", campaign=page["campaignId"], symbol=SYMBOL, barEnd=event["barEnd"],
                     entryKey=event["entryKey"], id=event["id"], venue="paper", account=WALLET)
        outcome = read_page(state, query=query)["outcomes"][0]
        assert "reversal" in outcome, outcome
        trace = outcome["reversal"]
        if event["barEnd"] == CUT+5*STEP:
            assert trace["reason"] == "entry_window_expired" and trace["actual"] == "flat"
            assert [leg["leg"] for leg in trace["legs"]] == ["close"]
        if event["barEnd"] == CUT+2*STEP:
            assert trace["actual"] == trace["desired"] == "long"
            assert [leg["leg"] for leg in trace["legs"]] == ["close","open"]
        assert "reversal" not in read_page(state, query=dict(query, account="elsewhere"))["outcomes"][0]



class OccText(unittest.TestCase):
    def setUp(self):
        from research import occ
        self.profile = dict(preset=occ.PRESET, timeframe="15m", strategyParameters={"ema_period":726},
                            factoryCpuCores=2, initialCapitalUsdt=100, feeBps=5.5, slippageBps=2, oosDays=90,
                            minProfitFactorExclusive=1.2, maxDrawdownPctInclusive=10, drawdownComparison="lt",
                            symbolUniverse="selected_crypto_usdt_perpetuals", symbols=[SYMBOL],
                            exitMode=occ.EXIT, backtestSizing="available_equity")

    def check(self, text, **overrides):
        from research.validation import text_guard
        return text_guard(text, [], dict(self.profile, **overrides), supports_strict_dd=True)

    def test_position_policy_is_explicit(self):
        from research import position_policy as policy
        self.assertIsNone(self.check("OCC EMA V1. Mantenha LONG ou SHORT até o sinal contrário e inverta a posição."))
        self.assertEqual(self.check("OCC EMA V1. Feche no sinal contrário e aguarde.")[0], "unsupported")
        self.assertIsNone(policy.guard(["opere long e short"], {}))
        self.assertEqual(policy.guard(["feche no sinal contrario e aguarde"], {})[0], "unsupported")
        self.assertEqual(policy.guard(["inverta a posicao"], {})[0], "unsupported")
        conflict = "feche no sinal contrario e aguarde ou inverta"
        self.assertEqual(policy.guard([conflict],self.profile)[0], "clarification")
        self.assertEqual(policy.guard([conflict,"apenas encerrar"],self.profile)[0], "unsupported")
        self.assertIsNone(policy.guard([conflict,"inverta"],self.profile))
        self.assertEqual(self.check("OCC EMA V1. Backtest a 10x.")[0],"unsupported")
        self.assertEqual(policy.preflight(self.profile, {})[0],"blocked")

    def test_original_and_explicit_periods(self):
        self.assertIsNone(self.check(TEXT))
        self.assertIsNone(self.check("OCC EMA Original. EMA de 726 períodos. "
                                     "Desative piramidagem, saída temporal, take profit e stop loss."))
        self.assertIsNone(self.check("OCC EMA V1. EMA 121 × 6."))
        self.assertIsNone(self.check("OCC EMA V1. EMA 1200, 726 e 1200.",
                                     strategyParameters={"ema_period":[1200,726]}))

    def test_disabled_options_in_wrapped_portuguese_lists(self):
        for exclusion in (EXCLUSIONS, EXCLUSIONS.replace("\n", " "),
                          "Não use piramidagem, TP,\nSL nem saída temporal.",
                          "Sem piramidagem, stop loss,\ntake profit ou saída temporal.",
                          "Não utilizar stop loss ou\ntake profit.",
                          "Desative a piramidagem, o take profit e o stop loss.",
                          "Piramidagem, TP e SL desativados."):
            with self.subTest(exclusion=exclusion):
                self.assertIsNone(self.check("OCC EMA V1. " + exclusion))

    def test_exclusion_does_not_hide_an_affirmative_request(self):
        for clause in ("Sem piramidagem, use TP.", "Não utilize SL, mas ative TP.",
                       "Não utilize piramidagem,\nutilize stop loss.",
                       "Sem TP e com SL.", "Utilize saída temporal sem piramidagem.",
                       "Sem TP.\nUse SL.", "Não use piramidagem e aplique take profit.",
                       "Use TP e desative SL.", "Com stop-loss de 2%."):
            with self.subTest(clause=clause):
                issue = self.check("OCC EMA V1. " + clause)
                self.assertIsNotNone(issue)
                self.assertEqual(issue[0], "unsupported")

    def test_wrapped_oos_period_preserves_requested_days(self):
        from research.journal import ResearchError
        request = "OCC EMA V1. Reserve os últimos 90 dias UTC completos para avaliação\nfora da amostra."
        self.assertIsNone(self.check(request))
        with self.assertRaises(ResearchError):
            self.check(request, oosDays=30)

    def test_mistranslation_and_unsupported_contracts(self):
        from research.journal import ResearchError
        for override in (dict(strategyParameters={"ema_period":1200}), dict(symbols=["ETHUSDT"]),
                         dict(factoryCpuCores=4), dict(oosDays=30), dict(initialCapitalUsdt=1000),
                         dict(drawdownComparison="lte"), dict(preset="zustmme.bybit.pivot_sweep.v5")):
            with self.assertRaises(ResearchError):
                self.check(TEXT, **override)
        for text in ("OCC SMMA", "OCC EMA V2", "OCC EMA Original Live", "OCC EMA V1 com TP",
                     "OCC EMA V1 em candles LAST 5m", "OCC EMA V1 com piramidagem", "OCC EMA 10 a 30"):
            self.assertEqual(self.check(text)[0], "unsupported", text)


class OccPipeline(unittest.TestCase):
    def test_console_factory_approval_paper_fill_and_restart(self):
        from research.databank import motor_python

        worker = Path(os.environ.get("SYFRA_STRATEGY_RUNTIME_DIR", SYFRA.parent / "zustmme")).resolve()
        engine = motor_python()
        if not (worker / "occ_signal.py").is_file() or not Path(engine).is_file():
            self.skipTest("Requires the OCC worker and the AlgoMaker interpreter")
        from research.alg_runtime import quantinsight_root
        qi = quantinsight_root()
        extra = os.environ.get("QI_EXTRA_PACKAGES",
                               str(Path.home() / "Projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages"))
        paths = [str(SYFRA), str(worker), extra, os.environ.get("PYTHONPATH", "")]
        with TemporaryDirectory() as directory:
            # Each worker owns a different module named market. Match the deployed
            # import paths by running the Factory and Monitor in separate processes.
            for stage in ("factory", "monitor"):
                env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(qi / "src"), str(worker / stage), *paths]),
                           OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", SYFRA_CAMPAIGN_SCOPE="paper",
                           SYFRA_EXECUTION_DIR=str(Path(directory) / "unused-execution"))
                process = subprocess.run([engine, "-B", __file__, stage, directory], cwd=SYFRA,
                                         env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(process.returncode, 0, process.stdout + process.stderr)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] in ("factory", "monitor"):
        stage = research_and_factory if sys.argv[1] == "factory" else monitor
        stage(Path(sys.argv[2]))
    else:
        unittest.main()
