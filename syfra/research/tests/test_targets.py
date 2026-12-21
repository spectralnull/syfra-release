import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing, contextmanager
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from execution.store import open_ledger
from research import journal
from research.campaigns import campaigns, export_campaign, queue_restore
from research.service import dispatch_research, interpret, read_request
from research.mss import PRESET as MSS_PRESET
from research.targets import PAPER, fold
from research.tests.test_service import PaperController, manifest
from research.validation import text_guard


class RoutingController(PaperController):
    def __call__(self, verb, payload=None):
        status, result = super().__call__(verb, payload)
        if verb == "capabilities":
            return status, routing_manifest()
        if verb == "research" and status == 202:
            result["campaignId"] = "bybit-immutable-campaign"
            result["paperEntries"] = payload.get("paperEntries", True)
            if "paperWalletId" in payload:
                result["paperWalletId"] = payload["paperWalletId"]
                if payload["profile"]["preset"] == MSS_PRESET:
                    result["mssPaperExecution"] = True
            self.receipts[payload["requestId"]] = result
        return status, result


def routing_manifest():
    result = deepcopy(manifest())
    result["executionRoutingVersion"] = 1
    for name, bounds in (("oosDays", {"maximum": 365}), ("entryWindowSeconds", {})):
        result["defaults"][name] = 30
        result["profileSchema"]["properties"][name] = {"type": "integer", "minimum": 1, **bounds}
        result["profileSchema"]["required"].append(name)
    return result


def research_example():
    # Exercise the actual multi-line placeholder sent by the editor's example action.
    path = Path(__file__).resolve().parents[2] / "src/research/example.ts"
    return path.read_text().split("`")[1]


class ResearchRoutingTests(unittest.TestCase):
    def test_bingx_fixed_margin_thesis_and_backtest_notional_are_independent(self):
        self.schema["profileSchema"]["properties"]["maxPositions"] = {
            "type": "integer", "minimum": 1, "maximum": 256,
        }
        self.profile.update(initialCapitalUsdt=100, fixedQuoteUsdt=20)
        command = {
            "requestId": str(uuid4()), "expectedRevision": 0, "target": self.bingx,
            "text": (
                "Use 100 USDT de capital inicial por backtest e nominal fixo de 20 USDT por entrada no backtest.\n"
                "Use o AlgoMaker com o Liquidity Sweep da QuantInsight como único sinal de entrada, "
                "em candles fechados de 15 minutos dos perpétuos cripto Bybit Linear liquidados em USDT.\n"
                "Use a conta BingX selecionada para o Monitor. Execute somente contratos com equivalente USDT-M na BingX. "
                "Use 20 USDT de margem fixa por posição, até cinco posições simultâneas. "
                "Use a alavancagem vigente por contrato e lado, respeitando o teto da política. "
                "Exija spread máximo de 15 bps no livro da BingX."
            ),
        }
        journal.submit(self.root, command)
        result = self.dispatch(command)
        self.assertEqual(result["status"], "accepted", result)
        self.assertEqual(result["marginPerSlotUsdt"], "20")
        self.assertEqual(result["profile"]["maxPositions"], 5)
        self.assertEqual(result["profile"]["fixedQuoteUsdt"], 20)
        self.assertEqual(result["profile"]["initialCapitalUsdt"], 100)
        self.assertEqual(result["bingxEntrySpreadCapBps"], "15")

    def test_bingx_fixed_margin_free_text_resolves_the_existing_question(self):
        from research import mcp, service
        from research.interpreter import agent_prompt
        from research.sizing_terms import QUESTION

        self.schema["profileSchema"]["properties"]["maxPositions"] = {"type": "integer", "minimum": 1, "maximum": 256}
        command = self.submit(self.bingx, "Use a margem dedicada ao Monitor para cada posição.")
        with journal.session(self.root) as db:
            db.execute("UPDATE requests SET status='clarification', message=? WHERE id=?",
                       (QUESTION, command["requestId"]))
        answer = ("20 USDT para cada posição. No máximo, 5 vagas. "
                  "Ou seja, abrir 5 posições no máximo, usando 20 USDT de margem cada.")
        continuation = {**command, "version": 1, "answer": answer}
        continuation.pop("target")
        journal.submit(self.root, continuation)

        def controller(verb, payload=None):
            return (200, self.schema) if verb == "capabilities" else self.ctrl(verb, payload)

        @contextmanager
        def local_endpoint(schema, dispatch, explore, require_motor):
            yield lambda value: mcp.invoke(value, schema, dispatch, explore), None

        def translated_profile(manifest, row, call, _token):
            self.assertEqual(json.loads(agent_prompt(manifest, row))["condicoesLiveSyfra"], {
                "positionSizing": "margin_per_slot", "marginPerSlotUsdt": "20", "maxPositions": 5,
            })
            # Even a translation that omits the optional slot field gets the user's exact count.
            response = call({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": mcp.NAME, "arguments": {"profile": self.profile, "explicitFields": list(self.profile)},
            }})
            self.assertFalse(response["result"]["isError"], response)
            return {"outcome": "tool_called"}

        with patch.object(service, "endpoint", local_endpoint):
            interpret(self.root, command["requestId"], 2, controller, translated_profile)
        result = read_request(self.root, command["requestId"], controller)
        self.assertEqual(result["status"], "accepted", result)
        self.assertEqual(result["version"], 2)
        self.assertEqual(result["marginPerSlotUsdt"], "20")
        self.assertEqual(result["positionSizing"], "margin_per_slot")
        self.assertEqual(result["profile"]["maxPositions"], 5)
        self.assertEqual(result["profile"]["fixedQuoteUsdt"], self.profile["fixedQuoteUsdt"])
        self.assertIn("maxPositions", result["explicitFields"])
        saved, = campaigns(self.root)["campaigns"]
        self.assertEqual(saved["marginPerSlotUsdt"], "20")
        self.assertFalse(self.ctrl.calls[-1]["paperEntries"])

    def test_two_hour_sweep_binds_the_paper_wallet_even_with_default_order_methods(self):
        self.schema["profileSchema"]["properties"].update(timeframe={"enum": ["15m", "2h"]},
                                                         paperExecution={"type": "object"})
        self.profile["timeframe"] = "2h"
        wallet = "00-paper-wallet"
        (self.root / "monitor").mkdir(exist_ok=True)
        with closing(sqlite3.connect(self.root / "monitor" / "wallet-registry.sqlite3")) as db:
            db.execute("CREATE TABLE selection(id INTEGER PRIMARY KEY, active TEXT)")
            db.execute("INSERT INTO selection VALUES(1,?)", (wallet,))
            db.commit()
        cmd = dict(text="Use o Liquidity Sweep em candles fechados de 2 horas.",
                   requestId=str(uuid4()), expectedRevision=0, target={"venue": "paper", "accountId": wallet})
        journal.submit(self.root, cmd)
        result = self.dispatch(cmd)
        self.assertEqual(result["status"], "accepted", result)
        self.assertEqual(self.ctrl.calls[-1]["paperWalletId"], wallet)
        self.assertEqual(self.ctrl.calls[-1]["profile"]["timeframe"], "2h")
        restore = dict(sourceId=cmd["requestId"], resetId=str(uuid4()), requestId=str(uuid4()),
                       expectedRevision=self.ctrl.revision)
        queue_restore(self.root, restore)
        self.assertEqual(interpret(self.root, restore["requestId"], 1, self.ctrl)["status"], "accepted")
        self.assertEqual(self.restore_with_legacy_model(cmd["requestId"])["status"], "blocked")
        live = dict(cmd, requestId=str(uuid4()), expectedRevision=self.ctrl.revision, target=self.bingx)
        journal.submit(self.root, live)
        self.assertEqual(self.dispatch(live)["status"], "unsupported")
        self.assertEqual(len(self.ctrl.calls), 2)

    def restore_with_legacy_model(self, source):
        def controller(verb, payload=None):
            code, result = self.ctrl(verb, payload)
            if verb == "prepare":
                result["compatibleModels"] = [result["model"]]
                result["model"] = {**result["model"], "modelsHash": "f" * 64}
            return code, result

        restore = dict(sourceId=source, resetId=str(uuid4()), requestId=str(uuid4()),
                       expectedRevision=self.ctrl.revision)
        queue_restore(self.root, restore)
        return interpret(self.root, restore["requestId"], 1, controller)

    def test_saved_15m_model_can_be_restored_after_compatible_worker_update(self):
        original = self.dispatch(self.submit(PAPER))
        restored = self.restore_with_legacy_model(original["requestId"])
        self.assertEqual(restored["status"], "accepted", restored)

    def test_identical_new_theses_have_distinct_runs_while_saved_selection_keeps_its_run(self):
        self.schema["campaignRunVersion"] = 1
        first = self.dispatch(self.submit(PAPER))
        second = self.dispatch(self.submit(PAPER))
        self.assertEqual(first["profile"]["runId"], first["requestId"])
        self.assertEqual(second["profile"]["runId"], second["requestId"])
        self.assertNotEqual(first["profile"]["runId"], second["profile"]["runId"])
        cmd = dict(sourceId=first["requestId"], resetId=str(uuid4()), requestId=str(uuid4()), expectedRevision=2)
        queue_restore(self.root, cmd)
        restored = interpret(self.root, cmd["requestId"], 1, self.ctrl)
        self.assertEqual(restored["status"], "accepted")
        self.assertEqual(restored["profile"]["runId"], first["requestId"])

    def test_saved_campaign_switch_keeps_period_profile_and_original_live_account(self):
        old = self.submit(self.bingx)
        with journal.session(self.root) as db:
            db.execute("UPDATE requests SET period_end='2026-02-03' WHERE id=?", (old["requestId"],))
        original = self.dispatch(old)
        saved, = campaigns(self.root)["campaigns"]
        self.assertEqual(saved["target"], self.bingx)
        cmd = dict(sourceId=saved["sourceId"], resetId=str(uuid4()), requestId=str(uuid4()), expectedRevision=1)
        self.assertEqual(queue_restore(self.root, cmd), queue_restore(self.root, cmd))
        resets = []
        def busy(verb, data=None):
            if verb == "research" and not resets:
                return 409, {"error": "Factory is busy with another research selection."}
            if verb == "command":
                resets.append(data)
                self.ctrl.revision += 1
                return 202, {"revision": self.ctrl.revision}
            if verb == "status":
                return 200, {"available": True, "revision": self.ctrl.revision, "factory": {"state": "idle"}}
            return self.ctrl(verb, data)
        result = interpret(self.root, cmd["requestId"], 1, busy, model=lambda *_: self.fail("unexpected Codex call"))
        self.assertEqual(resets, [dict(action="reset", requestId=cmd["resetId"], expectedRevision=1)])
        self.assertEqual((result["status"], result["profile"], result["target"], result["periodEnd"]),
                         ("accepted", original["profile"], self.bingx, "2026-02-03"))
        self.assertEqual(result["receipt"]["revision"], 3)
        self.assertFalse(self.ctrl.calls[-1]["paperEntries"])
        self.assertEqual(queue_restore(self.root, cmd)["receipt"], result["receipt"])
        self.assertEqual(len(campaigns(self.root)["campaigns"]), 1)
        with self.assertRaises(journal.ResearchError):
            queue_restore(self.root, {**cmd, "resetId": str(uuid4())})

    def test_replaced_account_blocks_restore_before_changing_workers(self):
        original = self.dispatch(self.submit(self.bybit))
        with closing(open_ledger(self.live)) as db, db:
            db.execute("UPDATE accounts SET uid='replacement' WHERE id=?", (self.bybit["accountId"],))
        cmd = dict(sourceId=original["requestId"], resetId=str(uuid4()), requestId=str(uuid4()), expectedRevision=1)
        queue_restore(self.root, cmd)
        result = interpret(self.root, cmd["requestId"], 1, self.ctrl)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(self.ctrl.revision, 1)

    def test_saved_live_campaign_cannot_replace_selection_with_zero_monitor_balance(self):
        original = self.dispatch(self.submit(self.bingx))
        cmd = dict(sourceId=original["requestId"], resetId=str(uuid4()), requestId=str(uuid4()), expectedRevision=1)
        queue_restore(self.root, cmd)
        with closing(open_ledger(self.live)) as db:
            db.execute("UPDATE balance_allocations SET monitor='0' WHERE account=?", (self.bingx["accountId"],))
        result = interpret(self.root, cmd["requestId"], 1, self.ctrl)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("maior que zero", result["message"])
        self.assertEqual(len(self.ctrl.calls), 1)
        self.assertEqual(self.ctrl.revision, 1)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.live = self.root / "live"
        override = patch.dict(os.environ, {"SYFRA_EXECUTION_DIR": str(self.live)})
        override.start()
        self.addCleanup(override.stop)
        self.registry = []
        self.ctrl = RoutingController()
        self.schema = routing_manifest()
        self.profile = dict(self.schema["defaults"], oosDays=60, entryWindowSeconds=15)
        self.bingx = self.account("desk-east", "bingx", "vst", "Atlas")
        self.bybit = self.account("desk-west", "bybit", "testnet", "Orion")

    def account(self, ident, venue, env, alias, connected=True):
        self.registry.append(
            {
                "id": ident,
                "venue": venue,
                "environment": env,
                "alias": alias,
                "api_key_ref": "TEST_KEY",
                "secret_key_ref": "TEST_SECRET",
            }
        )
        with closing(open_ledger(self.live)) as db:
            db.execute(
                "INSERT INTO accounts(id,venue,env,alias,uid) VALUES(?,?,?,?,?)",
                (ident, venue, env, alias, "fixture-" + ident if connected else None),
            )
            if connected:
                from execution.store import account_binding
                row = db.execute("SELECT * FROM accounts WHERE id=?", (ident,)).fetchone()
                db.execute("INSERT INTO balance_allocations VALUES(?,?,?,?)", (ident, account_binding(row), "10", "25"))
        (self.live / "accounts.json").write_text(json.dumps(self.registry))
        return {"accountId": ident, "venue": venue, "environment": env}

    def submit(self, target, suffix=""):
        cmd = {
            "requestId": str(uuid4()),
            "text": research_example() + "\n" + suffix,
            "expectedRevision": self.ctrl.revision,
            "target": target,
        }
        journal.submit(self.root, cmd)
        return cmd

    def dispatch(self, cmd, evidence=None, schema=None):
        with journal.session(self.root) as db:
            db.execute("UPDATE requests SET status='interpreting' WHERE id=?", (cmd["requestId"],))
            row = journal.get(db, cmd["requestId"])
        return dispatch_research(
            self.root,
            row,
            self.ctrl,
            self.schema if schema is None else schema,
            self.profile,
            list(self.profile),
            evidence,
        )

    def test_equal_monitor_slots_with_negated_backtest_nominal_and_wrapped_fraction(self):
        from decimal import Decimal
        from execution.campaign_policy import funded_policy
        from research import mcp, service
        from research.interpreter import agent_prompt
        from research.sizing_terms import BINGX_QUESTION
        from research.validation import V6_PRESET

        text = """Utilize capital inicial de 100 USDT por backtest independente.

Utilize dimensionamento dinâmico pelo patrimônio disponível
(backtestSizing = available_equity), com reinvestimento
dos resultados e sem alavancagem no backtest.

Em cada entrada, utilize 100% do patrimônio disponível,
reservando os custos necessários para abertura e respeitando
a precisão, o lote mínimo e o valor mínimo do contrato.

Recalcule o nominal após cada operação, incorporando
lucros, prejuízos, taxas e funding.

Não utilize nominal fixo por entrada.

Esse dimensionamento aplica-se exclusivamente ao backtest
do Factory e não deve alterar a gestão de capital do
Monitor live.

Analise candles LAST fechados de 15 minutos de todos os perpétuos cripto da Bybit Linear liquidados em USDT.

Preserve os parâmetros originais do detector V6-A, incluindo o filtro de contradição direcional.

Para compra, exija mínima abaixo da borda inferior da zona de liquidez e fechamento acima da borda superior dessa mesma zona.

Para venda, exija máxima acima da borda superior da zona de liquidez e fechamento abaixo da borda inferior dessa mesma zona.

Não utilize indicadores técnicos adicionais.

Teste as modalidades de saída por tempo T8 e T16.

Reserve os últimos 90 dias UTC completos para o teste fora da amostra.

Aprove somente estratégias com Profit Factor líquido > 1,20 e drawdown máximo < 10%, após taxas, slippage e funding da Bybit.

Utilize a alavancagem vigente de cada contrato e lado
na BingX, sem modificar a alavancagem configurada na exchange.

A margem de cada posição deve corresponder a, no máximo,
1/27 da margem dedicada ao Monitor.

Execute somente sinais de contratos com equivalente USDT-M ativo na BingX.

Divida a margem dedicada ao Monitor em 27 parcelas iguais. Utilize no máximo uma parcela por posição e até 27 posições simultâneas.

Utilize a alavancagem vigente de cada contrato e lado na BingX.

Exija spread máximo de 15 bps no livro da BingX para novas entradas.

Avalie e admita entradas em até 120 segundos após o fechamento do candle de sinal. Vencido o prazo, descarte a entrada daquela barra.

Utilize 4 núcleos de CPU no Factory."""
        self.schema.update(campaignRunVersion=1, positionSizingVersion=1,
                           registeredStrategies={V6_PRESET: {"destinations": ["paper", "bingx"]}})
        fields = self.schema["profileSchema"]
        fields["required"].remove("fixedQuoteUsdt")
        fields["properties"].update(
            preset={"const": V6_PRESET}, sweepExits={"enum": ["timed"]}, technicalSearch={"type": "object"},
            livePolicyVersion={"const": 2}, drawdownComparison={"enum": ["lt", "lte"]},
            maxPositions={"type": "integer", "minimum": 1, "maximum": 256},
            backtestSizing={"const": "available_equity"})
        translated = dict(preset=V6_PRESET, livePolicyVersion=2, sweepExits="timed", factoryCpuCores=4,
                          initialCapitalUsdt=100, entryWindowSeconds=120, oosDays=90, minProfitFactorExclusive=1.2,
                          drawdownComparison="lt", maxDrawdownPctInclusive=10)

        def controller(verb, payload=None):
            return (200, self.schema) if verb == "capabilities" else self.ctrl(verb, payload)

        @contextmanager
        def endpoint(schema, dispatch, explore, require_motor):
            yield lambda packet: mcp.invoke(packet, schema, dispatch, explore), None

        prompts = []
        def agent(manifest, row, call, _token):
            prompts.append(json.loads(agent_prompt(manifest, row))["condicoesLiveSyfra"])
            response = call({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": mcp.NAME, "arguments": {"profile": translated, "explicitFields": list(translated)}}})
            self.assertFalse(response["result"]["isError"], response)
            return {"outcome": "tool_called"}

        reply = ("Para o monitor a ideia é ter a margem dedicada ao Monitor em 27 parcelas iguais. "
                 "Utilizando no máximo uma parcela por posição e até 27 posições simultâneas. "
                 "Ou seja, dividir a margem dedicada em 27 parcelas iguais para cada posição aberta.")
        for answer in (None, reply):
            cmd = dict(text=text, target=self.bingx, requestId=str(uuid4()), expectedRevision=self.ctrl.revision)
            journal.submit(self.root, cmd)
            if answer:
                with journal.session(self.root) as db:
                    db.execute("UPDATE requests SET status='clarification', message=? WHERE id=?",
                               (BINGX_QUESTION, cmd["requestId"]))
                cmd.pop("target")
                journal.submit(self.root, dict(cmd, version=1, answer=answer))
            with patch.object(service, "endpoint", endpoint):
                interpret(self.root, cmd["requestId"], 2 if answer else 1, controller, agent)
            result = read_request(self.root, cmd["requestId"], controller)
            self.assertEqual(result["status"], "accepted", result.get("message"))
            self.assertEqual(prompts[-1], dict(positionSizing="margin_per_slot", maxPositions=27, useVenueLeverage=True))
            self.assertEqual(result["positionSizing"], "margin_per_slot")
            self.assertNotIn("marginPerSlotUsdt", result)
            self.assertEqual(result["bingxEntrySpreadCapBps"], "15")
            self.assertTrue(result["useVenueLeverage"])
            profile = self.ctrl.calls[-1]["profile"]
            self.assertEqual(profile["backtestSizing"], "available_equity")
            self.assertNotIn("fixedQuoteUsdt", profile)
            for key, expected in {**translated, "maxPositions": 27}.items():
                self.assertEqual(profile[key], expected)
            self.assertIn("maxPositions", result["explicitFields"])
            policy = dict(budgetUsdt="100", orderCapUsdt="100", reviewedMarginUsdt="100",
                          positionSizing=result["positionSizing"], useVenueLeverage=result["useVenueLeverage"],
                          maxPositions=profile["maxPositions"])
            for room in (100, 76):
                bound = funded_policy(policy, Decimal(room))
                self.assertEqual(Decimal(bound["orderCapUsdt"]), Decimal("3.70370370"))
        self.assertEqual(len(self.ctrl.calls), 2)

    def test_compound_interpreter_omits_fixed_default_and_scopes_leverage(self):
        from research import mcp, service
        from research.interpreter import agent_prompt
        self.schema["positionSizingVersion"] = 1
        self.schema["defaults"] = dict(self.schema["defaults"],
                                       backtestLeverage={"mode":"fixed_leverage", "multiplier":10})
        fields = self.schema["profileSchema"]
        fields["required"].remove("fixedQuoteUsdt")
        fields["properties"].update(backtestSizing={"const": "available_equity"},
                                    maxPositions={"type": "integer", "minimum": 1, "maximum": 256},
                                    technicalSearch={"type": "object"})
        cmd = dict(text="Use 100 USDT de capital inicial. No backtest use todo o patrimônio disponível em cada operação. "
                        "Monitor BingX. positionSizing=margin_per_slot. maxPositions=5. useVenueLeverage=true.",
                   expectedRevision=0, requestId=str(uuid4()), target=self.bingx)
        journal.submit(self.root, cmd)
        def controller(verb, payload=None):
            return (200, self.schema) if verb == "capabilities" else self.ctrl(verb, payload)
        @contextmanager
        def endpoint(schema, dispatch, explore, require_motor):
            yield lambda request: mcp.invoke(request, schema, dispatch, explore), None
        def agent(manifest, row, call, _token):
            self.assertTrue(json.loads(agent_prompt(manifest, row))["condicoesLiveSyfra"]["useVenueLeverage"])
            response = call({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": mcp.NAME, "arguments": {"profile": {"initialCapitalUsdt": 100},
                                               "explicitFields": ["initialCapitalUsdt"]}}})
            self.assertFalse(response["result"]["isError"], response)
            return {"outcome": "tool_called"}
        with patch.object(service, "endpoint", endpoint):
            interpret(self.root, cmd["requestId"], 1, controller, agent)
        result = read_request(self.root, cmd["requestId"], controller)
        self.assertEqual(result["status"], "accepted", result)
        self.assertTrue(result["useVenueLeverage"])
        self.assertEqual(result["receipt"]["defaultBacktestLeverage"], 1)
        self.assertNotIn("backtestLeverage", result["profile"])
        self.assertEqual(result["profile"]["maxPositions"], 5)
        self.assertEqual(result["profile"]["backtestSizing"], "available_equity")
        self.assertNotIn("fixedQuoteUsdt", result["profile"])
        self.assertNotIn("useVenueLeverage", result["profile"])
        self.assertIn("backtestSizing", result["explicitFields"])

    def equity_sweep(self):
        from research.validation import V6_PRESET
        self.schema.update(campaignRunVersion=1, positionSizingVersion=1,
                           registeredStrategies={V6_PRESET: {"destinations": ["paper", "bingx"]}})
        fields = self.schema["profileSchema"]
        fields["required"].remove("fixedQuoteUsdt")
        fields["properties"].update(preset={"const": V6_PRESET}, sweepExits={"enum": ["timed"]},
            livePolicyVersion={"const": 2}, drawdownComparison={"enum": ["lt", "lte"]},
            maxPositions={"type": "integer", "minimum": 1, "maximum": 256},
            backtestSizing={"const": "available_equity"})
        self.profile.pop("fixedQuoteUsdt")
        self.profile.update(preset=V6_PRESET, livePolicyVersion=2, sweepExits="timed",
                            entryWindowSeconds=45, initialCapitalUsdt=100, backtestSizing="available_equity",
                            oosDays=43, drawdownComparison="lt", maxDrawdownPctInclusive=4.25)

    def test_sweep_equity_receipt_preserves_limits_and_separate_venue_terms(self):
        from research.validation import check_profile, requested_venue_leverage, requested_equity
        self.equity_sweep()
        text = ("Sweep V6-A. Use capital inicial de 100 USDT. backtestSizing=available_equity. "
                "No backtest reinvista 100% do patrimônio disponível em cada operação. "
                "Divida a margem dedicada ao Monitor em 5 parcelas iguais. Até 5 posições simultâneas. "
                "Use alavancagem nativa da BingX. useVenueLeverage=true. "
                "Use os últimos 43 dias UTC completos para o teste fora da amostra. Drawdown máximo < 4,25%.")
        cmd = dict(text=text, target=self.bingx, requestId=str(uuid4()), expectedRevision=0)
        journal.submit(self.root, cmd)
        result = self.dispatch(cmd)
        self.assertEqual(result["status"], "accepted", result)
        self.assertEqual((result["positionSizing"], result["useVenueLeverage"]), ("margin_per_slot", True))
        profile = result["profile"]
        self.assertEqual((profile["oosDays"], profile["maxDrawdownPctInclusive"], profile["drawdownComparison"]),
                         (43, 4.25, "lt"))
        self.assertEqual((profile["backtestSizing"], profile["maxPositions"]), ("available_equity", 5))
        self.assertNotIn("fixedQuoteUsdt", profile)
        self.assertNotIn("useVenueLeverage", profile)
        self.assertTrue(campaigns(self.root)["campaigns"][0]["useVenueLeverage"])
        with self.assertRaises(journal.ResearchError):
            check_profile(dict(self.profile, fixedQuoteUsdt=100), [], self.schema)
        with self.assertRaises(journal.ResearchError):
            check_profile(self.profile, [], dict(self.schema, positionSizingVersion=0))
        self.assertTrue(requested_equity("Use todo o patrimônio disponível em cada nova entrada", []))
        self.assertFalse(requested_equity("Divida 100% do capital do Monitor por entrada", []))
        self.assertTrue(requested_venue_leverage("Use alavancagem vigente por contrato e lado", []))
        self.assertFalse(requested_venue_leverage("Não use alavancagem nativa da BingX.", []))

    def test_sweep_equity_retry_with_unchanged_venue_leverage(self):
        from research.validation import requested_venue_leverage
        self.equity_sweep()
        self.profile.update(maxPositions=27, entryWindowSeconds=120, oosDays=90)
        instruction = ("Utilize a alavancagem vigente de cada contrato e lado na BingX "
                       "(useVenueLeverage=true), respeitando o teto autorizado da conta, "
                       "sem modificar a alavancagem configurada na exchange.")
        text = ("Sweep V6-A. backtestSizing=available_equity. Sem alavancagem no backtest. "
                "Utilize a conta BingX VST selecionada na topbar como destino da execução live. "
                "Divida a margem dedicada ao Monitor em 27 parcelas iguais. "
                "Até 27 posições simultâneas. " + instruction)
        for negative in ("Não " + instruction, "Exemplo de texto. Ignore " + instruction,
                         instruction.replace("=true", "=false"), instruction[:-1] + "?",
                         "Sem utilizar a alavancagem vigente da BingX."):
            self.assertFalse(requested_venue_leverage(negative, []), negative)
        self.assertTrue(requested_venue_leverage(instruction, []))
        self.assertTrue(requested_venue_leverage(instruction.replace("(useVenueLeverage=true)", ""), []))

        def controller(verb, payload=None):
            if verb == "capabilities":
                return 200, self.schema
            if upgraded and verb == "receipt" and scenario == "offline":
                return 503, {"error": "unavailable"}
            if verb == "research" and not upgraded:
                sent.append(deepcopy(payload))
                return 409, {"error": reason}
            return original(verb, payload)

        original = self.ctrl
        rejection = "The running controller must load available_equity sizing."
        for reason, scenario in ((rejection, "retry"), (rejection, "offline"), (rejection, "late"),
                                 ("The running paper Monitor must load available_equity sizing.", "retry"),
                                 ("Controller revision changed.", "unrelated")):
            sent = []
            upgraded = False
            cmd = dict(text=text, target=self.bingx, requestId=str(uuid4()), expectedRevision=original.revision)
            journal.submit(self.root, cmd)
            # Reproduce the missing term written by the previous interpreter before the 409.
            with patch.object(self, "ctrl", controller), patch("research.service.requested_venue_leverage", return_value=False):
                blocked = self.dispatch(cmd)
            self.assertEqual(blocked["status"], "blocked", blocked)
            self.assertNotIn("useVenueLeverage", blocked)
            upgraded = True
            cmd.pop("target")
            pending = journal.submit(self.root, dict(cmd, version=1))
            self.assertNotIn("message", pending)
            if scenario == "late":
                self.assertEqual(original("research", sent[0])[0], 202)
            calls = len(original.calls)
            result = interpret(self.root, cmd["requestId"], 2, controller)
            self.assertEqual(len(original.calls) - calls, int(scenario in ("retry", "unrelated")))
            self.assertEqual(result["status"], "failed" if scenario == "offline" else "accepted", result)
            self.assertEqual(result["target"], blocked["target"])
            self.assertEqual(result["profile"], blocked["profile"])
            self.assertEqual(result["profile"]["maxPositions"], 27)
            self.assertEqual(result["positionSizing"], "margin_per_slot")
            self.assertEqual(result.get("useVenueLeverage"), True if scenario == "retry" else None)
            if scenario == "offline":
                continue
            with self.assertRaises(journal.ResearchError):
                journal.submit(self.root, dict(cmd, version=2))
        self.assertEqual(len(original.calls), 4)

    def test_sweep_v6_bingx_editor_example_pins_live_terms_and_rejects_mixed_exits(self):
        from research.validation import V6_PRESET
        self.schema["campaignRunVersion"] = 1
        self.schema["registeredStrategies"] = {V6_PRESET: {"destinations": ["paper", "bingx"]}}
        self.schema["profileSchema"]["properties"].update(
            preset={"const": V6_PRESET}, sweepExits={"enum": ["timed", "all", "3R"]},
            livePolicyVersion={"const": 2}, drawdownComparison={"enum": ["lt", "lte"]},
            maxPositions={"type": "integer", "minimum": 1, "maximum": 256})
        self.profile.update(preset=V6_PRESET, livePolicyVersion=2, sweepExits="timed", maxPositions=5,
                            entryWindowSeconds=120, initialCapitalUsdt=100, fixedQuoteUsdt=20,
                            factoryCpuCores=4, oosDays=30, drawdownComparison="lt", maxDrawdownPctInclusive=5)
        source = (Path(__file__).resolve().parents[2] / "src/research/example.ts").read_text()
        text = source.split("const sweepV6BingxExample = `")[1].split("`")[0]
        cmd = dict(text=text, target=self.bingx, requestId=str(uuid4()), expectedRevision=0)
        journal.submit(self.root, cmd)
        result = self.dispatch(cmd)
        self.assertEqual(result["status"], "accepted", result)
        self.assertEqual((result["profile"]["sweepExits"], result["marginPerSlotUsdt"], result["bingxEntrySpreadCapBps"]),
                         ("timed", "20", "15"))
        self.assertFalse(self.ctrl.calls[-1]["paperEntries"])
        self.assertNotIn("paperExecution", self.ctrl.calls[-1]["profile"])
        self.profile["sweepExits"] = "all"
        mixed = dict(cmd, requestId=str(uuid4()), expectedRevision=1)
        journal.submit(self.root, mixed)
        self.assertEqual(self.dispatch(mixed)["status"], "clarification")
        self.assertEqual(len(self.ctrl.calls), 1)

    def test_bingx_fok_and_gtc_are_not_chase_or_market(self):
        for tif, mode in (("FOK", "fok"), ("GTC", "limit_gtc")):
            result = self.dispatch(self.submit(self.bingx, f"Use entrada Limit {tif} na BingX."))
            self.assertEqual(result["status"], "accepted", result)
            self.assertEqual(result["bingxEntryMode"], mode)
        self.assertEqual(self.dispatch(self.submit(self.bingx, "Entrada FOK ou IOC."))["status"], "clarification")
        self.assertEqual(self.dispatch(self.submit(self.bingx, "Entrada Market na BingX."))["bingxEntryMode"], "market")

    def test_wick_exit_is_bound_to_the_selected_live_destination(self):
        self.profile["exitMode"] = "sweep_wick_3r"
        self.schema["profileSchema"]["properties"]["exitMode"] = {"const": "sweep_wick_3r"}
        for target in (PAPER, self.bingx, self.bybit):
            with self.subTest(target=target):
                reply = self.dispatch(self.submit(target, "Use stop no pavio do sweep e alvo a 3R."))
                self.assertEqual(reply["status"], "unsupported" if target == PAPER else "accepted")
        self.assertEqual(len(self.ctrl.calls), 2)
        self.assertFalse(self.ctrl.calls[0]["paperEntries"])

    def test_mss_receipt_preserves_oos_and_drawdown_and_binds_bingx_terms(self):
        schema = self.schema["profileSchema"]
        schema["required"].remove("fixedQuoteUsdt")
        schema["properties"].update(
            preset={"enum": [MSS_PRESET]}, timeframe={"enum": ["15m"]},
            backtestSizing={"enum": ["available_equity"]}, maxPositions={"type": "integer"},
            drawdownComparison={"enum": ["lt", "lte"]},
        )
        self.profile.pop("fixedQuoteUsdt", None)
        self.profile.update(
            preset=MSS_PRESET, timeframe="15m", backtestSizing="available_equity",
            initialCapitalUsdt=100, maxPositions=5, entryWindowSeconds=120, oosDays=47,
            maxDrawdownPctInclusive=12.5, drawdownComparison="lt",
        )
        text = (
            f"Use {MSS_PRESET} independente com candles de 15m. "
            "Capital inicial: 100 USDT. Use todo o capital disponível por operação. "
            "Um nominal fixo de 100 USDT só coincide na primeira operação. "
            "Use período OOS de 47 dias e DD < 12,5%.\n"
            "No Monitor BingX, use até cinco posições, uma quinta parte da margem dedicada por posição, "
            "alavancagem vigente por contrato e lado, spread ≤ 15 bps e prazo de 120 segundos."
        )
        command = {"requestId": str(uuid4()), "text": text, "expectedRevision": 0, "target": self.bingx}
        original = journal.submit(self.root, command)
        result = self.dispatch(command)
        self.assertEqual(result["status"], "accepted", result)
        self.assertEqual(result["periodEnd"], original["periodEnd"])
        self.assertEqual((result["profile"]["oosDays"], result["profile"]["maxDrawdownPctInclusive"],
                          result["profile"]["drawdownComparison"]), (47, 12.5, "lt"))
        self.assertNotIn("fixedQuoteUsdt", result["profile"])
        self.assertEqual((result["positionSizing"], result["bingxEntrySpreadCapBps"], result["useVenueLeverage"]),
                         ("margin_per_slot", "15", True))
        self.assertFalse(self.ctrl.calls[-1]["paperEntries"])

    def test_mss_paper_routes_requested_orders_and_preserves_reference_only_requests(self):
        schema = self.schema["profileSchema"]
        schema["required"].remove("fixedQuoteUsdt")
        schema["properties"].update(
            preset={"enum": [MSS_PRESET]}, timeframe={"enum": ["15m"]},
            backtestSizing={"enum": ["available_equity"]}, maxPositions={"type": "integer"},
        )
        self.schema["registeredStrategies"] = {MSS_PRESET: {"paperExecutionVersion": 1}}
        self.profile.pop("fixedQuoteUsdt")
        self.profile.update(preset=MSS_PRESET, timeframe="15m", backtestSizing="available_equity",
                            initialCapitalUsdt=100, maxPositions=5, entryWindowSeconds=120)
        wallet = "00-paper-wallet"
        folder = self.root / "monitor"
        folder.mkdir(exist_ok=True)
        with closing(sqlite3.connect(folder / "wallet-registry.sqlite3")) as db, db:
            db.execute("CREATE TABLE selection(id INTEGER PRIMARY KEY, active TEXT)")
            db.execute("INSERT INTO selection VALUES(1,?)", (wallet,))
        target = {"venue": "paper", "accountId": wallet}
        for instructions, expects_orders in (
            ("No destino Paper, faça o backtest e acompanhe os sinais de referência.", False),
            ("Simule as entradas do backtest. No destino Paper, apenas sinais de referência.", False),
            ("No destino Paper, simule as ordens do Monitor na carteira selecionada.", True),
        ):
            with self.subTest(instructions=instructions):
                command = dict(text=f"Use {MSS_PRESET} em candles de 15m. {instructions}",
                               requestId=str(uuid4()), expectedRevision=self.ctrl.revision, target=target)
                journal.submit(self.root, command)
                result = self.dispatch(command)
                self.assertEqual(result["status"], "accepted", result)
                self.assertEqual(self.ctrl.calls[-1].get("paperWalletId"), wallet if expects_orders else None)
                self.assertEqual(result["receipt"].get("paperWalletId"), wallet if expects_orders else None)
                self.assertNotIn("paperExecution", result["profile"])

    def test_research_does_not_dispatch_a_fallback_for_custom_atr_or_roi(self):
        for target, expected in ((self.bingx, "Actions"), (self.bybit, "3R"), (PAPER, "sweep Paper")):
            for text in ("Stop Loss: encerre quando atingir 25.5% de ROI.", "Use Take Profit a 2,5 × ATR14."):
                with self.subTest(target=target, text=text):
                    result = self.dispatch(self.submit(target, text))
                    self.assertEqual(result["status"], "unsupported")
                    self.assertIn(expected, result["message"])
        self.assertFalse(self.ctrl.calls)

    def test_sweep_bracket_research_preserves_execution_terms_and_selected_bybit(self):
        fields = self.schema["profileSchema"]["properties"]
        fields.update(exitMode={"const": "sweep_wick_3r"}, maxPositions={"type": "integer", "minimum": 1},
                      drawdownComparison={"enum": ["lt", "lte"]})
        self.profile.update(exitMode="sweep_wick_3r", maxPositions=8, entryWindowSeconds=120, oosDays=30,
                            factoryCpuCores=2, drawdownComparison="lt", maxDrawdownPctInclusive=15)
        text = """Use o motor do AlgoMaker com o Liquidity Sweep da QuantInsight como único sinal de entrada.
Analise candles fechados de 15 minutos de todos os perpétuos cripto da Bybit Linear liquidados em USDT.
Entrada comprada: exija que a mínima do candle atravesse a borda inferior da zona de liquidez e que o candle feche acima da borda superior dessa mesma zona.
Entrada vendida: exija que a máxima do candle atravesse a borda superior da zona de liquidez e que o candle feche abaixo da borda inferior dessa mesma zona.
Substitua a saída por tempo pela saída por stop loss ou take profit, com relação risco/retorno fixa de 1:3 em cada operação.
Compra: coloque o stop na mínima do candle que confirmou o sweep. Calcule 1R = entrada − stop. Coloque o take profit em entrada + 3 × 1R.
Venda: coloque o stop na máxima do candle que confirmou o sweep. Calcule 1R = stop − entrada. Coloque o take profit em entrada − 3 × 1R.
Mantenha o stop e o alvo fixos. Encerre a posição quando um deles for atingido e cancele a ordem de saída restante após o encerramento.
Aplique a mesma lógica no backtest e no Monitor live, sem saída por número de candles.
Divida a margem dedicada ao Monitor em 8 parcelas iguais e use no máximo uma parcela por posição, com até 8 posições simultâneas.
Use a alavancagem vigente de cada contrato na Bybit para dimensionar a posição.
Avalie e admita novas entradas até 120 segundos após o fechamento do candle de sinal. Vencido o prazo, descarte a entrada dessa barra.
Para cada nova entrada, exija spread máximo de 20 bps no livro da Bybit.
Reserve os últimos 30 dias UTC completos para o teste fora da amostra.
Encaminhe ao Monitor somente as estratégias que, nesse período, apresentarem profit factor líquido > 1,20 e drawdown máximo < 15%, após contabilizar taxas, slippage e funding da Bybit.
Use 2 núcleos de CPU no Factory e a conta Bybit selecionada na topbar como destino da execução live."""
        cmd = dict(text=text, requestId=str(uuid4()), expectedRevision=self.ctrl.revision, target=self.bybit)
        journal.submit(self.root, cmd)
        result = self.dispatch(cmd)
        self.assertEqual(result["status"], "accepted", result)
        self.assertEqual(result["target"], self.bybit)
        self.assertEqual((result["positionSizing"], result["bybitEntrySpreadCapBps"]), ("margin_per_slot", "20"))
        self.assertEqual(result["profile"], self.profile)
        self.assertNotIn("exactLeverage", result)

    def test_paper_sweep_request_keeps_selected_named_wallet_and_risk_on_restore(self):
        self.schema["profileSchema"]["properties"].update(
            exitMode={"const": "sweep_wick_3r"}, maxPositions={"type": "integer", "minimum": 1},
            drawdownComparison={"enum": ["lt", "lte"]}, paperExecution={"type": "object"},
            riskRewardMultiple={"type": "number", "minimum": 0.01},
        )
        wallet = "00-paper-wallet"
        folder = self.root / "monitor"
        folder.mkdir(exist_ok=True)
        with closing(sqlite3.connect(folder / "wallet-registry.sqlite3")) as db, db:
            db.execute("CREATE TABLE selection(id INTEGER PRIMARY KEY, active TEXT)")
            db.execute("INSERT INTO selection VALUES(1,?)", (wallet,))
        target = dict(venue="paper", accountId=wallet)
        profile = dict(entryMode="market", exitMode="market", positionSizing="margin_per_slot",
                       maxSpreadBps=15, leverage=10)
        self.profile.update(paperExecution=profile, riskRewardMultiple=3, exitMode="sweep_wick_3r", maxPositions=20,
                            entryWindowSeconds=120, oosDays=30, factoryCpuCores=2, drawdownComparison="lt",
                            maxDrawdownPctInclusive=3)
        text = """Use o motor do AlgoMaker com o Liquidity Sweep da QuantInsight como único sinal de entrada.
Analise candles fechados de 15 minutos de todos os perpétuos cripto da Bybit Linear liquidados em USDT.
Entrada comprada: exija que a mínima do candle atravesse a borda inferior da zona de liquidez e que o candle feche acima da borda superior dessa mesma zona.
Entrada vendida: exija que a máxima do candle atravesse a borda superior da zona de liquidez e que o candle feche abaixo da borda inferior dessa mesma zona.
Substitua a saída por tempo pela saída por stop loss ou take profit, com relação risco/retorno fixa de 1:3 em cada operação.
Compra: coloque o stop na mínima do candle que confirmou o sweep. Calcule 1R = entrada − stop. Coloque o take profit em entrada + 3 × 1R.
Venda: coloque o stop na máxima do candle que confirmou o sweep. Calcule 1R = stop − entrada. Coloque o take profit em entrada − 3 × 1R.
Mantenha o stop e o alvo fixos. Encerre a posição quando um deles for atingido e cancele a ordem de saída restante após o encerramento. Aplique a mesma lógica no backtest e no Monitor live, sem saída por número de candles.
Divida a margem dedicada ao Monitor em 20 parcelas iguais e use no máximo uma parcela por posição, com até 20 posições simultâneas. Use a alavancagem de 10x para todos os ativos.
Avalie e admita novas entradas até 120 segundos após o fechamento do candle de sinal. Vencido o prazo, descarte a entrada dessa barra. Para cada nova entrada, exija spread máximo de 15 bps no livro da Bybit.
Reserve os últimos 30 dias UTC completos para o teste fora da amostra. Encaminhe ao Monitor somente as estratégias que, nesse período, apresentarem profit factor líquido > 1,20 e drawdown máximo < 3%, após contabilizar taxas, slippage e funding da Bybit.
Use 2 núcleos de CPU no Factory e a conta 00-paper-wallet selecionada na topbar como destino da execução live."""
        for multiple, stop in ((3, None), (6, ("GTC", "limit_gtc")), (10, ("Chase único", "chase_once")),
                               (20, ("Chase Order contínuo", "chase_continuous"))):
            self.profile["riskRewardMultiple"] = multiple
            request = text.replace("1:3", f"1:{multiple}").replace("3 × 1R", f"{multiple} × 1R")
            if stop:
                request += "\nNo Paper, use Market Order para a entrada e Limit Order GTC para a saída."
                profile["exitMode"] = "limit_gtc"
                request += f" Stop com {stop[0]} no Paper."
                profile["stopMode"] = stop[1]
            cmd = dict(text=request, requestId=str(uuid4()), expectedRevision=self.ctrl.revision, target=target)
            journal.submit(self.root, cmd)
            result = self.dispatch(cmd)
            self.assertEqual((result["status"], result["target"]), ("accepted", target), result)
            sent = self.ctrl.calls[-1]
            self.assertEqual((sent["paperWalletId"], sent["profile"], sent.get("paperEntries", True)),
                             (wallet, self.profile, True))
        restore = dict(sourceId=cmd["requestId"], resetId=str(uuid4()), requestId=str(uuid4()),
                       expectedRevision=self.ctrl.revision)
        queue_restore(self.root, restore)
        self.assertEqual(interpret(self.root, restore["requestId"], 1, self.ctrl)["status"], "accepted")
        self.assertEqual(self.ctrl.calls[-1]["paperWalletId"], wallet)
        wrong = dict(cmd, text=request.replace(wallet, "01-paper-wallet"), requestId=str(uuid4()),
                     expectedRevision=self.ctrl.revision)
        journal.submit(self.root, wrong)
        self.assertEqual(self.dispatch(wrong)["status"], "blocked")

    def test_exact_example_uses_selected_account_and_its_own_limits(self):
        for selected in (self.bybit, self.bingx, PAPER):
            with self.subTest(selected=selected):
                cmd = self.submit(selected)
                result = self.dispatch(
                    cmd, "Bybit"
                )  # A bare mention of the universe cannot override execution.
                self.assertEqual(result["status"], "accepted", result)
                self.assertEqual(result["target"], selected)
                self.assertEqual(self.ctrl.calls[-1].get("paperEntries", True), selected["venue"] == "paper")
                stored = journal.execution_binding(self.root, cmd["requestId"])
                self.assertEqual(stored["receipt"]["campaignId"], "bybit-immutable-campaign")
                self.assertEqual("identity" in stored["target"], selected["venue"] != "paper")
                self.assertNotIn("identity", json.dumps(result))
                self.assertEqual(
                    read_request(self.root, cmd["requestId"], self.ctrl)["profile"], self.profile
                )

    def test_bingx_spread_cap_survives_restore_without_altering_the_native_research_model(self):
        # The fixture returns the same native campaign ID for both requests.
        limited = self.dispatch(self.submit(self.bingx, "Use a conta BingX VST com 6bps de spread máximo."))
        info = self.dispatch(self.submit(self.bingx, "Spread da BingX apenas registrar. Aviso acima de 5 bps."))
        self.assertEqual([limited["status"], info["status"]], ["accepted", "accepted"])
        self.assertEqual(limited["profile"], info["profile"])
        saved = campaigns(self.root)["campaigns"]
        self.assertEqual({c["bingxEntrySpreadCapBps"] for c in saved}, {"6", None})
        cmd = dict(sourceId=limited["requestId"], resetId=str(uuid4()), requestId=str(uuid4()), expectedRevision=2)
        queue_restore(self.root, cmd)
        restored = interpret(self.root, cmd["requestId"], 1, self.ctrl)
        self.assertEqual(restored["status"], "accepted", restored)
        binding = journal.execution_binding(self.root, cmd["requestId"])["target"]
        self.assertEqual(binding["bingxEntrySpreadCapBps"], "6")
        self.assertEqual(binding["accountId"], self.bingx["accountId"])
        self.assertNotIn("bingxEntrySpreadCapBps", self.ctrl.calls[-1]["profile"])
        self.assertEqual(len(campaigns(self.root)["campaigns"]), 2)

    def test_clarify_conflicting_bingx_spread_caps_before_start(self):
        record = self.dispatch(self.submit(self.bingx, "Use spread máximo de 6 bps na BingX. Spread até 4 bps."))
        self.assertEqual(record["status"], "clarification")
        self.assertIn("Qual spread máximo", record["message"])
        self.assertFalse(self.ctrl.calls)
        from research.spread_terms import requested_maximum
        self.assertEqual(requested_maximum("spread maximo 6 bps. spread ate 4 bps.",
                                           [("qual spread maximo?", "6 bps.")]), "6")
        self.assertEqual(requested_maximum("spread maximo de 15 bps no livro da bingx.", [
            ("O spread e de 15 bps. Qual conta deve executar?",
             "100 usdt por backtest. Monitor na bingx com teto de 15 bps no livro da bingx. "
             "No maximo, 5 vagas."),
        ]), "15")
        for mixed in ("use spread maximo de 6 bps e slippage de 2 bps na bingx",
                      "spread maximo de 6 bps e slippage de 2 bps na bybit",
                      "spread maximo 6 bps e apenas registrar o desvio de preco bybit e bingx"):
            with self.subTest(mixed=mixed), self.assertRaisesRegex(ValueError, "Qual spread"):
                requested_maximum(mixed)

    def test_bybit_cap_is_an_execution_term_and_only_persisted_terms_survive_restore(self):
        default = self.dispatch(self.submit(self.bybit, "Use slippage de 2 bps no backtest."))
        cmd = self.submit(self.bybit, "Use spread máximo de 20 bps no livro da Bybit para novas entradas do Monitor.")
        accepted = self.dispatch(cmd)
        self.assertEqual((accepted["status"], accepted["bybitEntrySpreadCapBps"]), ("accepted", "20"))
        self.assertEqual(default["profile"], accepted["profile"])
        source = cmd["requestId"]
        bound = journal.execution_binding(self.root, source)
        self.assertEqual(bound["target"]["bybitEntrySpreadCapBps"], "20")
        self.assertEqual({c["bybitEntrySpreadCapBps"] for c in campaigns(self.root)["campaigns"]}, {None, "20"})
        restore = dict(sourceId=source, resetId=str(uuid4()), requestId=str(uuid4()), expectedRevision=2)
        queue_restore(self.root, restore)
        self.assertEqual(interpret(self.root, restore["requestId"], 1, self.ctrl)["status"], "accepted")
        self.assertEqual(journal.execution_binding(self.root, restore["requestId"])["target"], bound["target"])

        with journal.session(self.root) as db:
            db.execute("""UPDATE request_targets SET resolved=json_remove(resolved,'$.bybitEntrySpreadCapBps')
                WHERE request_id=?""", (source,))
        legacy = journal.execution_binding(self.root, source)
        self.assertNotIn("bybitEntrySpreadCapBps", legacy["target"])
        self.assertNotIn("bybitEntrySpreadCapBps", read_request(self.root, source, self.ctrl))
        restore = dict(sourceId=source, resetId=str(uuid4()), requestId=str(uuid4()), expectedRevision=3)
        queue_restore(self.root, restore)
        self.assertEqual(interpret(self.root, restore["requestId"], 1, self.ctrl)["status"], "accepted")
        self.assertEqual(journal.execution_binding(self.root, restore["requestId"])["target"], legacy["target"])
        self.assertEqual(journal.execution_binding(self.root, source), legacy)

    def test_book_name_cannot_redirect_account_and_clarification_can_specify_bybit_cap(self):
        cmd = self.submit(self.bybit, "Use spread máximo de 20 bps no livro da BingX para novas entradas do Monitor.")
        result = self.dispatch(cmd)
        self.assertEqual(result["status"], "clarification")
        self.assertIn("spread máximo do livro da Bybit", result["message"])
        self.assertFalse(self.ctrl.calls)
        corrected = {k: v for k, v in cmd.items() if k != "target"}
        journal.submit(self.root, dict(corrected, version=1, answer="20,50 bps na Bybit."))
        result = self.dispatch(cmd)
        self.assertEqual((result["status"], result["target"], result["bybitEntrySpreadCapBps"]),
                         ("accepted", self.bybit, "20.5"))

    def test_bybit_cap_uses_only_the_requested_live_spread(self):
        from research.spread_terms import requested_maximum
        for body in ("Spread máximo de 20 bps no livro da BingX.", "Use spread máximo de 20 bps, no livro da BingX.",
                     "Use spread máximo de 20 bps. Use spread máximo de 4 bps.", "Use spread máximo de 10000 bps.",
                     "Use spread máximo de 20 bps nas entradas e saídas do Monitor.",
                     "Spread máximo de 20 bps no fechamento da posição."):
            with self.subTest(body=body), self.assertRaises(ValueError):
                requested_maximum(fold(body), venue="bybit")
        for body in ("use spread maximo de 20 bps no backtest.", "spread maximo de 20 bps no trading manual live."):
            self.assertIsNone(requested_maximum(body, venue="bybit"))
        self.assertEqual(requested_maximum("considere 20 bps de spread.", venue="bybit"), "20")

    def test_execution_destination_before_or_after_spread_is_respected(self):
        for text in ("Use 20 bps de spread e execute na Bybit.", "Execute live na Bybit com spread máximo de 20 bps."):
            with self.subTest(text=text):
                result = self.dispatch(self.submit(self.bingx, text))
                self.assertEqual((result["status"], result["target"], result["bybitEntrySpreadCapBps"]),
                                 ("accepted", self.bybit, "20"))

    def test_passive_monitor_chase_is_pinned_to_bingx_and_survives_same_campaign_restore(self):
        first = self.dispatch(self.submit(self.bingx, "Use spread máximo de 6 bps na BingX."))
        second = self.dispatch(self.submit(self.bingx, "Use spread máximo de 6 bps na BingX. "
                                           "Use GTC passiva com Chase nas entradas do Monitor na BingX."))
        self.assertEqual((first["status"], second["status"]), ("accepted", "accepted"))
        self.assertEqual(first["profile"], second["profile"])
        self.assertNotIn("bingxEntryMode", self.ctrl.calls[-1]["profile"])
        self.assertEqual({row["bingxEntryMode"] for row in campaigns(self.root)["campaigns"]}, {None, "passive_gtc_chase"})
        cmd = dict(sourceId=second["requestId"], resetId=str(uuid4()), requestId=str(uuid4()), expectedRevision=2)
        queue_restore(self.root, cmd)
        restored = interpret(self.root, cmd["requestId"], 1, self.ctrl)
        self.assertEqual(restored["status"], "accepted", restored)
        target = journal.execution_binding(self.root, cmd["requestId"])["target"]
        self.assertEqual((target["bingxEntryMode"], target["bingxEntrySpreadCapBps"], target["venue"]),
                         ("passive_gtc_chase", "6", "bingx"))

    def test_bybit_market_entries_survive_restore_as_an_execution_term(self):
        ioc = self.dispatch(self.submit(self.bybit, "Use entradas limite IOC no Monitor."))
        market = self.dispatch(self.submit(self.bybit, "Use entradas a mercado no Monitor da Bybit."))
        self.assertEqual((ioc["status"], market["status"]), ("accepted", "accepted"))
        self.assertEqual(ioc["profile"], market["profile"])
        self.assertNotIn("bybitEntryMode", self.ctrl.calls[-1]["profile"])
        self.assertEqual({c["bybitEntryMode"] for c in campaigns(self.root)["campaigns"]}, {None, "market"})
        cmd = dict(sourceId=market["requestId"], resetId=str(uuid4()), requestId=str(uuid4()), expectedRevision=2)
        queue_restore(self.root, cmd)
        self.assertEqual(interpret(self.root, cmd["requestId"], 1, self.ctrl)["status"], "accepted")
        target = journal.execution_binding(self.root, cmd["requestId"])["target"]
        self.assertEqual((target["bybitEntryMode"], target["accountId"]), ("market", self.bybit["accountId"]))

    def test_equal_monitor_margin_is_a_live_term_separate_from_backtest_nominal(self):
        self.schema["profileSchema"]["properties"]["maxPositions"] = {"type": "integer", "minimum": 1, "maximum": 256}
        self.profile["maxPositions"] = 10
        request = "Divida a margem dedicada ao Monitor entre até 10 posições e aplique a alavancagem de cada contrato."
        legacy = self.dispatch(self.submit(self.bybit, "Abra até 10 posições simultâneas."))
        for target in (self.bybit, self.bingx):
            with self.subTest(venue=target["venue"]):
                result = self.dispatch(self.submit(target, request))
                self.assertEqual(result["status"], "accepted", result)
                self.assertEqual(result["target"], target)
                self.assertEqual(result["positionSizing"], "margin_per_slot")
                self.assertEqual(result["profile"], legacy["profile"])
                self.assertEqual(self.ctrl.calls[-1]["profile"]["fixedQuoteUsdt"], self.profile["fixedQuoteUsdt"])
                self.assertEqual(export_campaign(self.root, result["requestId"])["executionTerms"]["positionSizing"],
                                 "margin_per_slot")
        self.assertNotIn("positionSizing", legacy)
        self.assertNotIn("positionSizing", export_campaign(self.root, legacy["requestId"])["executionTerms"])
        cmd = dict(sourceId=result["requestId"], resetId=str(uuid4()), requestId=str(uuid4()),
                   expectedRevision=self.ctrl.revision)
        queue_restore(self.root, cmd)
        restored = interpret(self.root, cmd["requestId"], 1, self.ctrl)
        self.assertEqual(restored["positionSizing"], "margin_per_slot")
        self.assertEqual(restored["profile"]["maxPositions"], 10)
        # A receipt from an older version can contain the same prose without a sizing term.
        # Selecting it again must keep its originally bound nominal policy.
        with journal.session(self.root) as db:
            db.execute("UPDATE request_targets SET resolved=json_remove(resolved,'$.positionSizing') WHERE request_id=?",
                       (result["requestId"],))
        cmd = dict(sourceId=result["requestId"], resetId=str(uuid4()), requestId=str(uuid4()),
                   expectedRevision=self.ctrl.revision)
        queue_restore(self.root, cmd)
        old = interpret(self.root, cmd["requestId"], 1, self.ctrl)
        self.assertEqual(old["status"], "accepted")
        self.assertNotIn("positionSizing", old)
        wrong_count = self.submit(self.bybit, request)
        self.schema["profileSchema"]["properties"]["requireLeverage10x"] = {"type": "boolean"}
        self.profile["requireLeverage10x"] = True
        with self.assertRaisesRegex(journal.ResearchError, "requireLeverage10x"):
            self.dispatch(wrong_count)
        del self.profile["requireLeverage10x"]
        self.profile["maxPositions"] = 3
        with self.assertRaisesRegex(journal.ResearchError, "maxPositions=10"):
            self.dispatch(wrong_count)
        invalid_count = self.submit(self.bybit, request.replace("10 posições", "300 posições"))
        self.profile["maxPositions"] = 300
        with self.assertRaisesRegex(journal.ResearchError, "fora dos limites"):
            self.dispatch(invalid_count)

    def test_margin_sizing_requires_an_explicit_live_choice(self):
        from research.sizing_terms import QUESTION, requested_position_sizing
        question = fold(QUESTION)
        positive = "Distribua 100% da margem dedicada ao Monitor em dez vagas."
        for text in (positive, "Divida a margem dedicada ao Monitor em 8 parcelas iguais e use no máximo uma parcela por posição, com até 8 posições simultâneas.", "Use toda a margem dedicada ao Monitor. Divida em até 10 posições.",
                     "Use 100% da margem dedicada ao Monitor. Divida em 10 vagas.",
                     "Use 100% da margem disponível ao Monitor. Divida em 10 vagas.",
                     positive + " Use nominal por entrada de 20 USDT no backtest."):
            with self.subTest(text=text):
                self.assertEqual(requested_position_sizing(fold(text), []), "margin_per_slot")
        for text in ("Use a alavancagem de cada contrato. Abra até dez posições simultâneas.",
                     "Divida a margem por dez posições no backtest.",
                     "No backtest do Monitor, divida a margem entre dez posições.",
                     "Divida a margem do Manual Trading entre três vagas."):
            self.assertIsNone(requested_position_sizing(fold(text), []), text)
        for text in ("Não divida a margem do Monitor em 10 posições.",
                     positive.replace("100%", "50%"), positive.replace("100%", "100,5%"),
                     positive.replace("100%", "50 por cento"), positive.replace("100%", "cinquenta por cento"),
                     positive.replace("100%", "0%"), positive.replace("100%", "-100%"),
                     "Use 100% da margem dedicada ao Monitor, para cada posição abra 20 de USDT da margem.",
                     positive + " Use apenas 50% dela.",
                     "Use 50 por cento da margem dedicada ao Monitor. Divida em dez vagas.",
                     "Divida a margem disponível ao Monitor a cada entrada entre dez vagas.",
                     positive + " Use nominal fixo por ordem no Monitor.",
                     positive + " Use 20 USDT por posição.",
                     "Talvez divida a margem por 10 vagas."):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "Como dimensionar"):
                requested_position_sizing(fold(text), [])
        self.assertIsNone(requested_position_sizing(fold(positive), [(question, "nominal")]))
        self.assertEqual(requested_position_sizing("", [(question, "margem por vaga")]), "margin_per_slot")
        self.assertEqual(self.dispatch(self.submit(PAPER, "Divida a margem entre as vagas do Monitor."))["status"],
                         "clarification")
        unsupported = self.dispatch(self.submit(self.bybit, "Use a margem do Monitor com 20 USDT por entrada."))
        self.assertEqual((unsupported["status"], unsupported["message"]), ("clarification", QUESTION))

    def test_market_entry_requires_a_live_account_and_an_explicit_entry_instruction(self):
        from research.entry_terms import BYBIT_QUESTION, requested_entry_mode
        result = self.dispatch(self.submit(PAPER, "Abra posições a mercado no Monitor."))
        self.assertEqual(result["status"], "clarification")
        self.assertIn("BingX", result["message"])
        selected = self.dispatch(self.submit(PAPER, "Use a conta selecionada na topbar. Abra posições a mercado no Monitor."))
        self.assertEqual(selected["status"], "clarification")
        self.assertFalse(self.ctrl.calls)
        local = self.dispatch(self.submit(self.bingx, "Abra posições a mercado no Monitor."))
        self.assertEqual((local["status"], local["target"], local["bingxEntryMode"]), ("accepted", self.bingx, "market"))
        saved = self.dispatch(self.submit(self.bingx, "Use entradas a mercado no Monitor da Bybit."))
        self.assertEqual((saved["status"], saved["target"]), ("accepted", self.bybit))
        simulated = self.dispatch(self.submit(self.bingx, "Simule entradas a mercado na Bybit no backtest."))
        self.assertEqual((simulated["status"], simulated["target"]), ("accepted", self.bingx))
        self.assertEqual(requested_entry_mode("use ordens a mercado no monitor da bybit", []), "market")
        for text in ("use dados de mercado da bybit", "feche as posicoes a mercado", "entrada manual a mercado",
                     "simule a entrada a mercado no backtest"):
            self.assertIsNone(requested_entry_mode(text, []))
        for text in ("nao abra a mercado", "talvez use entradas a mercado", "entradas a mercado ou limite ioc",
                     "abra a mercado. use ioc."):
            with self.assertRaisesRegex(ValueError, "Como o Monitor"):
                requested_entry_mode(text, [])
        self.assertEqual(requested_entry_mode("entradas a mercado ou limite ioc",
                         [(BYBIT_QUESTION.lower(), "a mercado")]), "market")
        self.assertIsNone(requested_entry_mode("entradas a mercado ou limite ioc",
                          [(BYBIT_QUESTION.lower(), "limite ioc")]))

    def test_bingx_market_entry_and_continuous_target_chase_are_distinct_bound_terms(self):
        self.profile["exitMode"] = "sweep_wick_3r"
        self.schema["profileSchema"]["properties"]["exitMode"] = {"const": "sweep_wick_3r"}
        thesis = ("Use o stop no pavio da Bybit e alvo a 3R. "
                  "Use Market Entry (entrada a mercado) e saída usando GTC com Chase contínuo.")
        original = self.submit(self.bingx, thesis)
        result = self.dispatch(original)
        self.assertEqual(result["status"], "accepted", result)
        self.assertEqual((result["target"], result["bingxEntryMode"], result["bingxExitMode"]),
                         (self.bingx, "market", "gtc_chase"))
        self.assertNotIn("bingxExitMode", self.ctrl.calls[-1]["profile"])
        self.assertEqual(export_campaign(self.root, result["requestId"])["executionTerms"],
                         {"bingxEntryMode": "market", "bingxExitMode": "gtc_chase"})
        cmd = dict(sourceId=result["requestId"], resetId=str(uuid4()), requestId=str(uuid4()),
                   expectedRevision=self.ctrl.revision)
        queue_restore(self.root, cmd)
        restored = interpret(self.root, cmd["requestId"], 1, self.ctrl)
        self.assertEqual((restored["status"], restored["bingxEntryMode"], restored["bingxExitMode"]),
                         ("accepted", "market", "gtc_chase"))
        # A replay evaluates the terms already reviewed, even if the same text would now request Chase.
        with journal.session(self.root) as db:
            db.execute("UPDATE request_targets SET resolved=json_remove(resolved,'$.bingxExitMode') WHERE request_id=?",
                       (original["requestId"],))
        cmd = dict(sourceId=original["requestId"], resetId=str(uuid4()), requestId=str(uuid4()),
                   expectedRevision=self.ctrl.revision)
        queue_restore(self.root, cmd)
        fixed = interpret(self.root, cmd["requestId"], 1, self.ctrl)
        self.assertEqual((fixed["status"], fixed["bingxEntryMode"]), ("accepted", "market"))
        self.assertNotIn("bingxExitMode", fixed)
        retry = self.dispatch(original)
        self.assertEqual(retry["status"], "blocked")
        self.assertIn("modo de saída", retry["message"])
        self.assertEqual(self.dispatch(self.submit(self.bingx, "Use GTC passiva com Chase nas entradas."))["status"],
                         "unsupported")
        self.assertEqual(self.dispatch(self.submit(self.bybit, thesis))["status"], "clarification")
        del self.profile["exitMode"]
        self.assertEqual(self.dispatch(self.submit(self.bingx, "Saída GTC com Chase contínuo."))["status"], "unsupported")

    def test_bingx_chase_at_target_never_enables_an_entry_chase_or_a_chased_stop(self):
        from research.entry_terms import EXIT_QUESTION, requested_entry_mode, requested_exit_mode
        terms = fold("Stop a mercado e Chase no alvo.")
        self.assertIsNone(requested_entry_mode(terms, []))
        self.assertEqual(requested_exit_mode(terms, []), "gtc_chase")
        self.assertEqual(requested_exit_mode(fold("Stop a mercado e take profit GTC com Chase contínuo."), []), "gtc_chase")
        self.assertEqual(requested_exit_mode(fold("Stop a mercado e GTC com Chase contínuo no alvo."), []), "gtc_chase")
        self.assertIsNone(requested_exit_mode(fold("Stop a mercado e alvo limite GTC fixo."), []))
        with self.assertRaisesRegex(ValueError, "Como executar o alvo"):
            requested_exit_mode(fold("Use alvo de 3R a mercado."), [], bingx_bracket=True)
        for text in ("saída GTC sem Chase", "use GTC com Chase no stop", "saída GTC com Chase ou IOC",
                     "talvez use Chase no alvo", "saída GTC com um único Chase",
                     "Use GTC com Chase no alvo. Use alvo a mercado.",
                     "Use alvo limite GTC fixo. Use GTC com Chase no alvo."):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "Como executar o alvo"):
                requested_exit_mode(fold(text), [])
        confirmed = [(fold(EXIT_QUESTION), "limite fixo")]
        self.assertIsNone(requested_exit_mode(terms, confirmed))

    def test_chase_requests_clarify_unsupported_terms_and_never_opt_in_on_a_negation(self):
        from research.entry_terms import requested_entry_mode
        for text in ("sem chase", "use ioc. nao use chase", "use chase manual"):
            self.assertIsNone(requested_entry_mode(text, []))
        for text in ("use gtc", "gtc passiva com chase a 0.4%", "gtc passiva com chase compra acima do ask",
                     "ioc ou gtc passiva com chase", "desative a gtc passiva com chase", "ignore gtc passiva com chase",
                     "quero entender a gtc passiva com chase", "considere gtc passiva com chase"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "Como o Monitor"):
                requested_entry_mode(text, [])
        self.assertEqual(requested_entry_mode("gtc passiva + chase: compra 0.20% abaixo do bid e venda 0.20% acima do ask", []),
                         "passive_gtc_chase")
        self.assertIsNone(requested_entry_mode("use chase", [("como o monitor deve entrar na bingx?", "ioc")]))
        denied = self.dispatch(self.submit(PAPER, "Use GTC passiva com Chase."))
        self.assertEqual(denied["status"], "clarification")
        self.assertFalse(self.ctrl.calls)

    def test_native_model_must_match_before_dispatch_and_its_hash_is_pinned_on_retry(self):
        controller = self.ctrl
        for bad in (
            (503, {"error": "AlgoMaker indisponível."}),
            (200, {"profile": dict(self.profile, fixedQuoteUsdt=42), "model": controller.model}),
            (200, {"profile": self.profile, "model": {**controller.model, "signals": "unknown"}}),
        ):
            with self.subTest(reply=bad[0]):
                cmd = self.submit(self.bingx)
                with patch.object(type(controller), "__call__", return_value=bad):
                    state = self.dispatch(cmd)
                self.assertEqual(state["status"], "blocked")
                self.assertEqual(controller.calls, [])
                self.assertNotIn("receipt", state)

        cmd = self.submit(self.bingx)
        controller.revision += 1
        self.assertEqual(self.dispatch(cmd)["status"], "blocked")
        controller.model["modelsHash"] = "c" * 64
        journal.submit(
            self.root,
            {
                "requestId": cmd["requestId"],
                "text": cmd["text"],
                "expectedRevision": controller.revision,
                "version": 1,
            },
        )
        changed = self.dispatch(cmd)
        self.assertEqual(changed["status"], "blocked")
        self.assertIn("modelo do AlgoMaker mudou", changed["message"])
        self.assertEqual(controller.receipts, {})

    def test_old_runtime_cannot_accept_new_policy_backed_research(self):
        legacy = deepcopy(self.schema)
        legacy.pop("algoMakerPolicyVersion")
        self.assertEqual(self.dispatch(self.submit(self.bingx), schema=legacy)["status"], "blocked")
        self.assertEqual(self.ctrl.calls, [])

    def test_explicit_leverage_uses_new_live_policy_without_resizing_the_native_strategy(self):
        text = "Use alavancagem padrão de 10× em todos os ativos."
        self.assertEqual(self.dispatch(self.submit(self.bingx, text))["status"], "unsupported")
        self.schema["profileSchema"]["properties"]["livePolicyVersion"] = {"type": "integer", "const": 2}
        self.schema["profileSchema"]["required"].append("livePolicyVersion")
        self.schema["inherited"]["maxLeverage"] = 10
        self.schema["defaults"]["livePolicyVersion"] = self.profile["livePolicyVersion"] = 2
        accepted = self.dispatch(self.submit(self.bingx, text))
        self.assertEqual(accepted["status"], "accepted", accepted)
        dispatched, = self.ctrl.calls
        self.assertIs(dispatched["paperEntries"], False)
        self.assertEqual(dispatched["profile"]["livePolicyVersion"], 2)
        self.assertEqual(dispatched["profile"]["fixedQuoteUsdt"], 250)
        self.assertEqual(dispatched["profile"]["initialCapitalUsdt"], 1000)
        refused = self.dispatch(self.submit(self.bingx, text.replace("10×", "20×")))
        self.assertEqual(refused["status"], "unsupported", refused)
        self.assertEqual(self.ctrl.calls, [dispatched])

    def test_exact_5x_and_ceiling_5x_remain_distinct_across_saved_campaigns_and_restore(self):
        self.schema["inherited"]["maxLeverage"] = 10
        wording = "Use a conta Bybit selecionada na topbar como destino live, com alavancagem padrão de 5x por ativo."
        exact = self.dispatch(self.submit(self.bybit, wording))
        self.assertEqual(exact["status"], "accepted", exact)
        self.assertEqual((exact["maxLeverage"], exact["exactLeverage"]), ("5", True))
        cap = self.dispatch(self.submit(self.bybit, "Use até 5× de alavancagem por ativo."))
        self.assertEqual(cap["status"], "accepted", cap)
        self.assertEqual(cap["maxLeverage"], "5")
        self.assertNotIn("exactLeverage", cap)
        self.assertEqual(exact["profile"], cap["profile"])
        self.assertNotIn("maxLeverage", self.ctrl.calls[-1]["profile"])
        records = campaigns(self.root)["campaigns"]
        self.assertEqual({(c["maxLeverage"], c.get("exactLeverage")) for c in records}, {("5", True), ("5", None)})
        cmd = dict(sourceId=exact["requestId"], resetId=str(uuid4()), requestId=str(uuid4()), expectedRevision=2)
        queue_restore(self.root, cmd)
        restored = interpret(self.root, cmd["requestId"], 1, self.ctrl)
        self.assertEqual(restored["status"], "accepted", restored)
        target = journal.execution_binding(self.root, restored["requestId"])["target"]
        self.assertEqual((target["accountId"], target["maxLeverage"], target["exactLeverage"]),
                         (self.bybit["accountId"], "5", True))

    def test_5x_instruction_cannot_be_translated_to_exact_10x(self):
        self.schema["inherited"]["maxLeverage"] = 10
        self.schema["profileSchema"]["properties"]["requireLeverage10x"] = {"type": "boolean"}
        self.profile["requireLeverage10x"] = True
        cmd = self.submit(self.bybit, "Use alavancagem padrão de 5× por ativo.")
        with self.assertRaisesRegex(journal.ResearchError, "requireLeverage10x"):
            self.dispatch(cmd)
        self.assertEqual(self.ctrl.calls, [])

    def test_execution_clauses_override_source_or_selected_venue(self):
        for selected, phrase, expected in (
            (PAPER, "Execute na BingX usando os dados da Bybit.", self.bingx),
            (self.bybit, "Opere na conta Atlas.", self.bingx),
            (self.bingx, "Use a Bybit.", self.bybit),
            (self.bingx, "Execute em paper.", PAPER),
            (self.bingx, "Use dados da conta Bybit para a pesquisa.", self.bingx),
        ):
            with self.subTest(phrase=phrase):
                result = self.dispatch(self.submit(selected, phrase))
                self.assertEqual(result["target"], expected, result)
                self.assertEqual(result["status"], "accepted", result)

    def test_unconnected_override_can_resume_on_same_uuid_after_connect(self):
        dest = self.account("new-account", "bingx", "mainnet", "Sul", connected=False)
        cmd = self.submit(self.bybit, "Execute na conta Sul.")
        blocked = self.dispatch(cmd)
        self.assertEqual((blocked["status"], blocked["target"]), ("blocked", dest))
        self.assertFalse(self.ctrl.calls)
        with closing(open_ledger(self.live)) as db:
            db.execute("UPDATE accounts SET uid='registered' WHERE id='new-account'")
        continuation = {k: v for k, v in cmd.items() if k != "target"}
        journal.submit(self.root, {**continuation, "version": 1})
        missing = self.dispatch(cmd)
        self.assertEqual(missing["status"], "blocked")
        self.assertIn("divisão de saldo", missing["message"])
        self.assertFalse(self.ctrl.calls)
        with closing(open_ledger(self.live)) as db:
            from execution.store import account_binding
            row = db.execute("SELECT * FROM accounts WHERE id='new-account'").fetchone()
            db.execute("INSERT INTO balance_allocations VALUES(?,?,?,?)", ("new-account", account_binding(row), "0", "100"))
        journal.submit(self.root, {**continuation, "version": 2})
        resumed = self.dispatch(cmd)
        self.assertEqual((resumed["version"], resumed["target"], resumed["status"]), (3, dest, "accepted"))
        self.assertFalse(self.ctrl.calls[0]["paperEntries"])

    def test_ambiguous_venue_needs_account_and_answer_keeps_uuid(self):
        self.account("other", "bingx", "mainnet", "Delta")
        cmd = self.submit(self.bybit, "Execute na BingX.")
        result = self.dispatch(cmd)
        self.assertEqual(result["status"], "clarification", result)
        self.assertIn("desk-east", result["message"])
        self.assertFalse(self.ctrl.calls)
        continuation = {k: v for k, v in cmd.items() if k != "target"}
        journal.submit(self.root, {**continuation, "answer": "Atlas", "version": 1})
        resolved = self.dispatch(cmd)
        self.assertEqual((resolved["status"], resolved["target"]), ("accepted", self.bingx))

    def test_retry_cannot_replace_the_account_awaiting_connection(self):
        self.registry = [r for r in self.registry if r["venue"] != "bingx"]
        dest = self.account("pending", "bingx", "mainnet", "Sul", connected=False)
        cmd = self.submit(self.bybit, "Execute na BingX.")
        self.assertEqual(self.dispatch(cmd)["target"], dest)
        self.registry = [r for r in self.registry if r["id"] != "pending"]
        self.account("replacement", "bingx", "mainnet", "Norte")
        continuation = {k: v for k, v in cmd.items() if k != "target"}
        journal.submit(self.root, {**continuation, "version": 1})
        state = self.dispatch(cmd)
        self.assertEqual((state["status"], state["target"]), ("blocked", dest))
        self.assertFalse(self.ctrl.calls)

    def test_wrong_or_unknown_accounts_never_dispatch_to_selected_fallback(self):
        for phrase in (
            "Execute na Binance.",
            "Execute na conta fantasma da Bybit.",
            "Não opere na BingX.",
            "Execute na BingX testnet.",
            "Execute na conta Orion da BingX.",
            "Execute na carteira paper alpha.",
        ):
            with self.subTest(phrase=phrase):
                state = self.dispatch(self.submit(self.bybit, phrase))
                self.assertIn(state["status"], ("blocked", "clarification"), state)
        self.assertFalse(self.ctrl.calls)
        cmd = self.submit(self.bybit)
        self.assertEqual(self.dispatch(cmd, "Execute na BingX.")["status"], "clarification")
        with self.assertRaises(journal.ResearchError):
            self.submit(dict(self.bingx, identity="fake"))

    def test_selected_identity_cannot_change_after_submit(self):
        cmd = self.submit(self.bingx)
        with closing(open_ledger(self.live)) as db:
            db.execute("UPDATE accounts SET uid='replacement' WHERE id='desk-east'")
        self.assertEqual(self.dispatch(cmd)["status"], "blocked")
        with self.assertRaises(journal.ResearchError):
            journal.submit(self.root, dict(cmd, target=self.bybit))
        self.assertFalse(self.ctrl.calls)

    def test_interpreter_excerpt_cannot_drop_negation_or_change_data_source(self):
        for phrase, evidence, expected in (
            ("Não execute na BingX.", "execute na BingX", "clarification"),
            ("Use a Bybit como fonte de dados e não opere na BingX.", "opere na BingX", "clarification"),
            ("Bybit para dados e BingX para execução.", None, "accepted"),
        ):
            with self.subTest(phrase=phrase):
                state = self.dispatch(self.submit(self.bybit, phrase), evidence)
                self.assertEqual(state["status"], expected, state)
                if expected == "accepted":
                    self.assertEqual(state["target"], self.bingx)

    def test_live_requires_capable_monitor_and_matching_receipt(self):
        selected = self.submit(self.bingx)
        old = {k: v for k, v in self.schema.items() if k != "executionRoutingVersion"}
        self.assertEqual(self.dispatch(selected, schema=old)["status"], "blocked")
        self.assertFalse(self.ctrl.calls)
        self.ctrl = PaperController()  # Deliberately ignores paperEntries:false.
        result = self.dispatch(self.submit(self.bingx))
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("receipt", result)

    def test_historical_rows_keep_their_original_paper_destination(self):
        cmd = self.submit(self.bingx, "Execute na BingX.")
        with journal.session(self.root) as db:
            db.execute("DELETE FROM request_targets WHERE request_id=?", (cmd["requestId"],))
        result = self.dispatch(cmd)
        self.assertEqual((result["status"], result["target"]), ("accepted", PAPER))
        self.assertTrue(self.ctrl.calls[-1].get("paperEntries", True))
        self.assertEqual(journal.execution_binding(self.root, cmd["requestId"])["target"], PAPER)

    def test_time_and_capital_in_example_are_checked_against_the_profile(self):
        prompt = research_example()
        self.assertIsNone(text_guard(prompt, [], self.profile))
        for name in ("initialCapitalUsdt", "oosDays"):
            with self.subTest(name=name):
                self.assertEqual(text_guard(prompt, [], dict(self.profile, **{name: 5}))[0], "clarification")
        with self.assertRaisesRegex(journal.ResearchError, "entryWindowSeconds=15"):
            text_guard(prompt, [], dict(self.profile, entryWindowSeconds=5))
        self.assertEqual(text_guard(prompt, [], manifest()["defaults"])[0], "unsupported")
