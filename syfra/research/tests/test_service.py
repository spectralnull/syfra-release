"""Operator journal → isolated MCP client → controller receipt, without a running trading service."""

import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from research import journal
from research.mcp import NAME
from research.service import interpret, read_request

DEFAULT = {
    "intent": "start_research_and_paper",
    "preset": "zustmme.bybit.pivot_sweep.v5",
    "venue": "bybit_linear",
    "symbolUniverse": "listed_crypto_usdt_perpetuals",
    "initialCapitalUsdt": 1000,
    "fixedQuoteUsdt": 250,
    "minProfitFactorExclusive": 1.2,
    "maxDrawdownPctInclusive": 20,
    "factoryCpuCores": 3,
}
EXPLICIT = [
    "initialCapitalUsdt",
    "venue",
    "symbolUniverse",
    "minProfitFactorExclusive",
    "maxDrawdownPctInclusive",
    "preset",
    "factoryCpuCores",
]
EXAMPLE = """- Capital inicial: 1.000 USDT
- Bybit Linear
- Todos os ativos cripto da Bybit como universo de pesquisa
- PF > 1,2
- Drawdown máx. =< 20%
Utilize Liquidity Sweep da QuantInsight. Se o preço cair, atravessar com o pavio
um cluster inferior e fechar acima, procure compra. Na alta, aplique o inverso.
Priorize os clusters maiores e mais próximos. Use 3 núcleos de CPU."""


def manifest():
    props = {
        name: {"type": "string", "const": value} for name, value in DEFAULT.items() if isinstance(value, str)
    }
    for name, maximum in (
        ("initialCapitalUsdt", 1_000_000_000),
        ("fixedQuoteUsdt", 1_000_000_000),
        ("minProfitFactorExclusive", 1000),
        ("maxDrawdownPctInclusive", 100),
    ):
        props[name] = {
            "type": "number",
            "minimum": 0 if name == "maxDrawdownPctInclusive" else 0.000001,
            "maximum": maximum,
            "multipleOf": 0.000001,
        }
    props["factoryCpuCores"] = {"type": "integer", "minimum": 1, "maximum": 8}
    return {
        "version": 1,
        "algoMakerPolicyVersion": 1,
        "defaults": DEFAULT,
        "profileSchema": {
            "type": "object",
            "properties": props,
            "required": list(DEFAULT),
            "additionalProperties": False,
        },
        "zoneSource": "pivôs de preço",
        "inherited": {"timeframe": "15m", "priceBasis": "LAST"},
    }


class PaperController:
    def __init__(self):
        self.receipts = {}
        self.calls = []
        self.revision = 0
        self.guard = threading.Lock()
        self.model = {
            "engine": "AlgoMaker",
            "version": "0.0.219",
            "signals": "QuantInsight",
            "ruleHash": "a" * 64,
            "modelsHash": "b" * 64,
        }

    def __call__(self, verb, payload=None):
        with self.guard:
            if verb == "capabilities":
                return 200, manifest()
            if verb == "prepare":
                return 200, {"profile": deepcopy(payload["profile"]), "model": deepcopy(self.model)}
            if verb == "receipt":
                old = self.receipts.get(payload["requestId"])
                return (200, deepcopy(old)) if old else (404, {"error": "No receipt"})
            if verb != "research":
                raise AssertionError(f"Unexpected controller verb: {verb}")
            self.calls.append(deepcopy(payload))
            if payload["requestId"] in self.receipts:
                if self.receipts[payload["requestId"]]["researchProfile"] != payload["profile"]:
                    return 409, {"error": "Conflicting existing profile"}
                return 202, deepcopy(self.receipts[payload["requestId"]])
            if self.revision != payload["expectedRevision"]:
                return 409, {"error": "Controller revision changed.", "revision": self.revision}
            self.revision += 1
            state = {"state": "starting", "appliedRevision": None, "reason": None}
            receipt = {
                "available": True,
                "intent": "start",
                "revision": self.revision,
                "campaignId": None,
                "researchProfile": payload["profile"],
                "periodEnd": payload["periodEnd"],
                "factory": state,
                "executor": state,
                "admission": state,
                "lastCommand": {
                    "requestId": payload["requestId"],
                    "revision": self.revision,
                    "requestedAt": datetime.now(UTC).isoformat(),
                    "action": "research",
                    "periodEnd": payload["periodEnd"],
                },
            }
            self.receipts[payload["requestId"]] = deepcopy(receipt)
            return 202, receipt


def rpc(url, bearer, method, params=None):
    endpoint = urlsplit(url)
    connection = HTTPConnection(endpoint.hostname, endpoint.port, timeout=5)
    try:
        packet = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
        connection.request(
            "POST",
            endpoint.path,
            json.dumps(packet),
            {"Content-Type": "application/json", "Authorization": "Bearer " + bearer},
        )
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"MCP returned HTTP {response.status}")
        return json.loads(response.read())
    finally:
        connection.close()


def call_tool(url, bearer, profile):
    return rpc(
        url,
        bearer,
        "tools/call",
        {"name": NAME, "arguments": {"profile": profile, "explicitFields": EXPLICIT}},
    )["result"]


class ResearchServiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ctrl = PaperController()

    def command(self, text=EXAMPLE):
        return {"requestId": str(uuid4()), "text": text, "expectedRevision": self.ctrl.revision}

    def run_job(self, cmd, model):
        submitted = journal.submit(self.root, cmd)
        errors = []

        def checked(*args):
            try:
                return model(*args)
            except AssertionError as exc:
                errors.append(exc)
                raise

        interpret(self.root, cmd["requestId"], submitted["version"], self.ctrl, checked)
        if errors:
            raise errors[0]
        return read_request(self.root, cmd["requestId"], self.ctrl)

    def model(self, profile):
        def call(capabilities, row, url, bearer):
            tools = rpc(url, bearer, "tools/list")["result"]["tools"]
            self.assertEqual([tool["name"] for tool in tools], [NAME])
            self.assertEqual(tools[0]["inputSchema"]["properties"]["profile"], capabilities["profileSchema"])
            result = call_tool(url, bearer, profile)
            self.assertFalse(result["isError"], result["content"])
            return {"outcome": "tool_called", "message": "Solicitação enviada."}

        return call

    def test_multiline_and_variable_capital_use_observed_controller_receipt(self):
        for amount, expected in (("1.000", 1000), ("2.500", 2500)):
            with self.subTest(amount=amount):
                cmd = self.command(EXAMPLE.replace("1.000", amount))
                profile = {**DEFAULT, "initialCapitalUsdt": expected}
                state = self.run_job(cmd, self.model(profile))
                self.assertEqual(state["status"], "accepted", state)
                self.assertEqual(state["receipt"]["requestId"], cmd["requestId"])
                self.assertEqual(state["receipt"]["model"], self.ctrl.model)
                self.assertEqual(state["profile"], profile)
                self.assertEqual(set(state["explicitFields"]), set(EXPLICIT))
                self.assertEqual(
                    self.ctrl.calls[-1],
                    {
                        "requestId": cmd["requestId"],
                        "expectedRevision": cmd["expectedRevision"],
                        "periodEnd": state["periodEnd"],
                        "profile": profile,
                    },
                )
        self.assertEqual(len(self.ctrl.calls), 2)
        self.assertFalse((self.root / "monitor/paper.sqlite3").exists())

    def test_discover_compile_and_start_one_composed_plan(self):
        m = manifest()
        fields = m["profileSchema"]["properties"]
        fields.update(
            technicalSearch={"type": "object"},
            drawdownComparison={"type": "string", "enum": ["lt", "lte"]},
            requireLeverage10x={"type": "boolean"},
            entryWindowSeconds={"type": "integer", "minimum": 1},
            oosDays={"type": "integer", "minimum": 1, "maximum": 365},
        )
        m["defaults"] = {**m["defaults"], "entryWindowSeconds": 30, "oosDays": 30}
        m["inherited"]["maxLeverage"] = 10
        technical = {"trainingDays": 30, "emaPeriods": [9, 21], "rsiPeriods": [14], "compareSweep": True}
        plan = dict(technicalSearch=technical, maxDrawdownPctInclusive=15, drawdownComparison="lt",
                    requireLeverage10x=True, oosDays=60, entryWindowSeconds=3600)
        original = self.ctrl

        def controller(verb, payload=None):
            if verb == "capabilities":
                return 200, m
            if verb == "grammar":
                self.assertEqual(payload, {"codes": ["ADX"]})
                return 200, {"codes": ["ADX"], "nodes": ["cmp"], "indicators": ["ADX"]}
            if verb == "prepare" and not payload["profile"]["technicalSearch"]["rsiPeriods"]:
                return 422, {"error": "Exemplo de recusa do compilador."}
            return original(verb, payload)

        self.ctrl = controller

        def call(full, row, url, bearer):
            def tool(name, args):
                return rpc(url, bearer, "tools/call", {"name": name, "arguments": args})["result"]

            tools = rpc(url, bearer, "tools/list")["result"]["tools"]
            self.assertEqual({t["name"] for t in tools}, {NAME, "explorar_mineracao"})
            self.assertEqual(json.loads(tool("explorar_mineracao", {})["content"][0]["text"]), m)
            self.assertFalse(tool("explorar_mineracao", {"grammar": True, "codes": ["ADX"]})["isError"])
            preview = tool("explorar_mineracao", {"profile": plan})
            self.assertEqual(json.loads(preview["content"][0]["text"])["model"], original.model)
            self.assertEqual(original.calls, [])
            bad = {**plan, "technicalSearch": {**technical, "rsiPeriods": []}}
            self.assertTrue(tool(NAME, {"profile": bad, "explicitFields": list(plan)})["isError"])
            self.assertTrue(tool(NAME, {"profile": {**plan, "drawdownComparison": "lte"},
                                        "explicitFields": list(plan)})["isError"])
            shortened = tool(NAME, {"profile": {**plan, "entryWindowSeconds": 40}, "explicitFields": list(plan)})
            self.assertTrue(shortened["isError"])
            self.assertIn("entryWindowSeconds=3600", shortened["content"][0]["text"])
            self.assertEqual(original.calls, [])
            self.assertFalse(tool(NAME, {"profile": plan, "explicitFields": list(plan)})["isError"])
            return {"outcome": "tool_called", "message": ""}

        command = {"requestId": str(uuid4()), "expectedRevision": 0, "text":
                   "Mine regras nativas com sweep e compare ao sweep isolado. PF > 1,2, DD < 15%. "
                   "Use 60 dias fora da amostra e 3 núcleos. Avalie e admita a entrada até 1 hora após o fechamento."}
        state = self.run_job(command, call)
        self.assertEqual(state["status"], "accepted", state)
        self.assertEqual(len(original.calls), 1)
        self.assertEqual(original.calls[0]["profile"], {**m["defaults"], **plan})
        self.assertEqual(state["receipt"]["requestId"], command["requestId"])

    def test_position_limit_cannot_silently_default_after_a_partial_tool_call(self):
        m = manifest()
        m["profileSchema"]["properties"].update(
            technicalSearch={"type": "object"},
            maxPositions={"type": "integer", "minimum": 1, "maximum": 256},
        )
        original = self.ctrl
        self.ctrl = lambda verb, payload=None: (200, m) if verb == "capabilities" else original(verb, payload)

        def call(full, row, url, bearer):
            def invoke(profile):
                return rpc(url, bearer, "tools/call", {"name": NAME, "arguments": {
                    "profile": profile, "explicitFields": list(profile)}})["result"]
            for incomplete in ({}, {"maxPositions": 1}):
                result = invoke(incomplete)
                self.assertTrue(result["isError"])
                self.assertIn("maxPositions=3", result["content"][0]["text"])
            self.assertEqual(original.calls, [])
            self.assertFalse(invoke({"maxPositions": 3})["isError"])
            return {"outcome": "tool_called", "message": ""}

        command = {"requestId": str(uuid4()), "expectedRevision": 0,
                   "text": "Use Liquidity Sweep. Abra até 3 posições simultâneas."}
        state = self.run_job(command, call)
        self.assertEqual(state["status"], "accepted", state)
        self.assertEqual(len(original.calls), 1)
        self.assertEqual(original.calls[0]["profile"]["maxPositions"], 3)
        self.assertEqual(state["profile"]["maxPositions"], 3)
        self.assertEqual(state["explicitFields"], ["maxPositions"])

    def test_identical_posts_and_two_interpreters_share_one_dispatch(self):
        cmd = self.command()
        with ThreadPoolExecutor(2) as pool:
            received = list(pool.map(lambda _: journal.submit(self.root, cmd), range(2)))
        self.assertEqual(received[0], received[1])
        with ThreadPoolExecutor(2) as pool:
            list(
                pool.map(
                    lambda _: interpret(self.root, cmd["requestId"], 1, self.ctrl, self.model(DEFAULT)),
                    range(2),
                )
            )
        state = read_request(self.root, cmd["requestId"], self.ctrl)
        self.assertEqual((state["status"], len(self.ctrl.calls)), ("accepted", 1))
        self.assertEqual(journal.submit(self.root, cmd), state)
        with self.assertRaises(journal.ResearchError):
            journal.submit(self.root, {**cmd, "text": "outra pesquisa"})

    def test_tool_success_without_receipt_or_timeout_before_dispatch_cannot_start(self):
        def timeout(*_):
            raise TimeoutError("model timed out before dispatch")

        for reply in (lambda *_: {"outcome": "tool_called", "message": "Já iniciei!"}, timeout):
            state = self.run_job(self.command(), reply)
            self.assertEqual(state["status"], "failed", state)
            self.assertNotIn("receipt", state)
        self.assertEqual(self.ctrl.calls, [])

    def test_timeout_after_dispatch_and_recovery_keep_the_single_receipt(self):
        cmd = self.command()

        def timeout(manifest, row, url, bearer):
            self.model(DEFAULT)(manifest, row, url, bearer)
            raise TimeoutError("model timed out after dispatch")

        state = self.run_job(cmd, timeout)
        self.assertEqual(state["status"], "accepted", state)
        # Simulate the process disappearing between the controller commit and its local acknowledgement.
        with journal.session(self.root) as db:
            db.execute(
                "UPDATE requests SET status='interpreted',receipt=NULL WHERE id=?", (cmd["requestId"],)
            )
        restored = read_request(self.root, cmd["requestId"], self.ctrl)
        self.assertEqual(restored["status"], "accepted", restored)
        self.assertEqual(restored["receipt"], state["receipt"])
        self.assertEqual(len(self.ctrl.calls), 1)

    def test_changed_revision_preserves_profile_for_operator_and_permits_explicit_retry(self):
        cmd = self.command()
        self.ctrl.revision = 1

        def attempt(_, row, url, bearer):
            self.assertTrue(call_tool(url, bearer, DEFAULT)["isError"])
            return {"outcome": "tool_called", "message": "Use o recibo."}

        blocked = self.run_job(cmd, attempt)
        self.assertEqual(blocked["status"], "blocked", blocked)
        self.assertEqual(self.ctrl.receipts, {})
        self.assertEqual(len(self.ctrl.calls), 1)
        retry = {**cmd, "version": blocked["version"], "expectedRevision": 1}
        accepted = self.run_job(retry, self.model(DEFAULT))
        self.assertEqual(accepted["status"], "accepted", accepted)
        self.assertEqual(len(self.ctrl.receipts), 1)

    def test_tool_cannot_change_an_accepted_profile_under_the_same_request(self):
        def conflict(_, row, url, bearer):
            self.assertFalse(call_tool(url, bearer, DEFAULT)["isError"])
            again = call_tool(url, bearer, {**DEFAULT, "factoryCpuCores": 1})
            self.assertTrue(again["isError"], again)
            return {"outcome": "tool_called", "message": "Enviado."}

        state = self.run_job(self.command(), conflict)
        self.assertEqual(state["profile"], DEFAULT)
        self.assertEqual(len(self.ctrl.calls), 1)

    def test_operator_can_retry_unsupported_request_once_after_capabilities_change(self):
        cmd = self.command()
        refused = self.run_job(cmd, lambda *_: {"outcome": "unsupported", "message": "Perfil indisponível."})
        self.assertEqual(refused["status"], "unsupported")
        self.assertFalse(self.ctrl.calls)
        retry = {**cmd, "version": refused["version"]}
        accepted = self.run_job(retry, self.model(DEFAULT))
        self.assertEqual((accepted["status"], accepted["requestId"], accepted["text"]),
                         ("accepted", refused["requestId"], cmd["text"]))
        self.assertEqual(journal.submit(self.root, retry), accepted)
        self.assertEqual(len(self.ctrl.calls), 1)

    def test_unknown_rule_and_incompatible_operators_remain_unsubmitted(self):
        def unjustified_call(_, row, url, bearer):
            self.assertTrue(call_tool(url, bearer, DEFAULT)["isError"])
            return {"outcome": "tool_called", "message": "Consulte o recibo."}

        for text in ("Exijo heatmap de volume monetário de liquidações.", "PF ≥ 1,2", "DD < 20%"):
            with self.subTest(text=text):
                state = self.run_job(self.command(text), unjustified_call)
                self.assertEqual(state["status"], "unsupported", state)
                self.assertNotIn("receipt", state)
        self.assertEqual(self.ctrl.calls, [])

    def test_clarification_versions_an_answer_and_swallowing_conflicts_is_rejected(self):
        cmd = self.command("Liquidity Sweep com PF > 1,2. PF > 1,5.")

        def shortcut(_, row, url, bearer):
            self.assertTrue(call_tool(url, bearer, DEFAULT)["isError"])
            return {"outcome": "tool_called", "message": "Consulte o recibo."}

        waiting = self.run_job(cmd, shortcut)
        self.assertEqual(waiting["status"], "clarification", waiting)
        self.assertIn("PF", waiting["message"])
        self.assertEqual(self.ctrl.receipts, {})
        answer = {**cmd, "version": waiting["version"], "answer": "PF > 1,5"}
        accepted = self.run_job(answer, self.model({**DEFAULT, "minProfitFactorExclusive": 1.5}))
        self.assertEqual(
            (accepted["requestId"], accepted["version"], accepted["status"]),
            (waiting["requestId"], waiting["version"] + 1, "accepted"),
        )
        self.assertEqual(journal.submit(self.root, answer), accepted)
        with self.assertRaises(journal.ResearchError):
            journal.submit(self.root, {**answer, "answer": "PF > 1,8"})
        self.assertEqual(len(self.ctrl.calls), 1)

    def test_recovery_never_claims_a_controller_receipt_for_a_different_profile(self):
        cmd = self.command()
        item = journal.submit(self.root, cmd)
        saved = {**DEFAULT, "factoryCpuCores": 1}
        self.ctrl(
            "research",
            {
                "requestId": item["requestId"],
                "expectedRevision": 0,
                "periodEnd": item["periodEnd"],
                "profile": saved,
            },
        )

        def attempt(_, row, url, bearer):
            self.assertTrue(call_tool(url, bearer, DEFAULT)["isError"])
            return {"outcome": "tool_called", "message": "Consulte o recibo."}

        blocked = self.run_job(cmd, attempt)
        self.assertEqual(blocked["status"], "blocked", blocked)
        self.assertNotIn("receipt", blocked)

    def test_accepted_request_can_observe_its_campaign_id_after_the_factory_starts(self):
        cmd = self.command()
        initial = self.run_job(cmd, self.model(DEFAULT))
        self.assertIsNone(initial["receipt"]["campaignId"])
        self.assertEqual(initial["status"], "accepted")
        self.ctrl.receipts[cmd["requestId"]]["campaignId"] = "bybit-capture-for-this-profile"
        observed = read_request(self.root, cmd["requestId"], self.ctrl)
        self.assertEqual(observed["receipt"]["campaignId"], "bybit-capture-for-this-profile")
        self.assertEqual(observed["receipt"]["revision"], initial["receipt"]["revision"])
        self.assertEqual(len(self.ctrl.calls), 1)

    def test_mcp_http_binds_credentials_and_exposes_only_the_paper_action(self):
        def probe(_, row, url, bearer):
            with self.assertRaisesRegex(ValueError, "HTTP 401"):
                rpc(url, "unrelated", "tools/list")
            forbidden = rpc(url, bearer, "tools/call", {"name": "arm", "arguments": {}})
            self.assertEqual(forbidden["error"]["code"], -32601)
            unbound = rpc(
                url,
                bearer,
                "tools/call",
                {
                    "name": NAME,
                    "arguments": {"profile": DEFAULT, "explicitFields": EXPLICIT, "requestId": str(uuid4())},
                },
            )
            self.assertEqual(unbound["error"]["code"], -32602)
            return {"outcome": "unsupported", "message": "Apenas pesquisa paper."}

        self.assertEqual(self.run_job(self.command(), probe)["status"], "unsupported")
        self.assertEqual(self.ctrl.calls, [])
