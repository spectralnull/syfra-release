"""Offline contract for original closed trades, independent proofs and admission."""
from copy import deepcopy
from decimal import Decimal as D
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from research.journal import ResearchError
from research.validation import text_guard
from research.whatif_terms import preflight

RULES = dict(tests=[dict(removePct=5, mode="eliminatory", minProfitFactor=1.5),
                    dict(removeCount=2, mode="informative", minProfitFactor=1.1, comparison="gt")])
TEXT = ("WhatIf remover os 5% melhores trades, PF líquido mínimo 1,5, eliminatória. "
        "Remover exatamente os 2 melhores trades, PF > 1,1, informativa.")
COUNT_TEXT = """Provas de resistência WhatIf
Remova exatamente a operação mais lucrativa.
Utilize removeCount=1, mode=eliminatory, minProfitFactor=1.20, comparison=gt.
Remova exatamente as duas operações mais lucrativas.
Utilize removeCount=2 e mode=informative.
Remova exatamente as três operações mais lucrativas.
Utilize removeCount=3 e mode=informative."""
COUNT_RULES = dict(tests=[dict(removeCount=1, mode="eliminatory", minProfitFactor=1.2, comparison="gt"),
                          dict(removeCount=2, mode="informative"), dict(removeCount=3, mode="informative")])


class Translation(unittest.TestCase):
    def test_explicit_parameters_preserved_with_spelled_out_counts(self):
        self.assertIsNone(text_guard(COUNT_TEXT, [], dict(whatIf=COUNT_RULES)))
        for change in (dict(removeCount=3), dict(mode="informative"), dict(comparison="gte"),
                       dict(minProfitFactor=1.1)):
            other = deepcopy(COUNT_RULES)
            other["tests"][0].update(change)
            with self.assertRaises(ResearchError):
                text_guard(COUNT_TEXT, [], dict(whatIf=other))

    def test_separate_base_and_proofs(self):
        p = dict(minProfitFactorExclusive=1.2,whatIf=RULES)
        text = "PF líquido > 1,2. "+TEXT
        self.assertIsNone(text_guard(text,[],p))
        self.assertIsNone(text_guard("WhatIf eliminatório, remova 5% dos melhores trades com PF ≥ 1,5. "
                                     "Prova informativa, exclua 2 melhores operações, PF > 1,1.",[],p))
        self.assertEqual(text_guard(text,[],dict(p,minProfitFactorExclusive=1.5))[0],"clarification")
        for change in (dict(mode="informative"),dict(removePct=6),dict(minProfitFactor=1.2),dict(comparison="gt")):
            other = deepcopy(p)
            other["whatIf"]["tests"][0].update(change)
            with self.assertRaises(ResearchError):
                text_guard(text,[],other)
        with self.assertRaises(ResearchError):
            text_guard(text,[],{})
        with self.assertRaises(ResearchError):
            text_guard("PF > 1.2",[],p)
        self.assertEqual(preflight(p,{})[0],"blocked")
        self.assertIsNone(preflight({},{}))


@unittest.skipUnless(find_spec("whatif") and find_spec("mm_engine"),"requires Factory runtime")
class ClosedBooks(unittest.TestCase):
    def test_stale_bingx_workers_block_then_retry_to_live_preview(self):
        from contextlib import contextmanager
        import json
        from unittest.mock import patch
        from uuid import uuid4
        from research import journal, mcp, service
        from research.tests.test_targets import ResearchRoutingTests
        from research_profile import capabilities, V6_PRESET
        from prepare_research import prepare

        account = ResearchRoutingTests()
        self.addCleanup(account.doCleanups)
        account.setUp()
        target = account.bingx  # Disposable VST account, no exchange transport.
        text = ("Sweep V6-A T8 e T16. 180 dias fora da amostra. PF líquido > 1,20. "
                "Drawdown máximo < 10%. Pelo menos 20 operações encerradas. "
                "Divida a margem dedicada ao Monitor em 20 parcelas\niguais (maxPositions=20).\n"
                "Utilize no máximo uma parcela de margem por posição,\nequivalente a 5% da margem total dedicada ao Monitor.\n"
                "Permita até 20 posições simultâneas e somente uma posição por contrato.\n"
                "Não redistribua a margem das vagas desocupadas\nentre as posições existentes.\n"
                "Use a alavancagem vigente por contrato e lado na BingX.\n" + COUNT_TEXT)
        proposal = dict(preset=V6_PRESET, livePolicyVersion=2, sweepExits="timed", maxPositions=20,
                        backtestSizing="available_equity", initialCapitalUsdt=100, entryWindowSeconds=120,
                        factoryCpuCores=4, oosDays=180, drawdownComparison="lt", maxDrawdownPctInclusive=10,
                        minClosedTrades=20, whatIf=COUNT_RULES)
        request = dict(requestId=str(uuid4()), expectedRevision=0, text=text)
        journal.submit(account.root, dict(request, target=target))
        manifest = capabilities()
        manifest["whatIfIssues"] = ["Controlador desatualizado.", "Monitor desatualizado."]
        calls = []

        def controller(verb, payload=None):
            calls.append(verb)
            if verb == "capabilities":
                return 200, manifest
            self.assertEqual(verb, "prepare")
            return 200, prepare(payload["profile"])

        @contextmanager
        def endpoint(schema, send, explore, require_motor):
            yield lambda packet: mcp.invoke(packet, schema, send, explore), None

        def agent(manifest, row, call, token):
            reply = call(dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(
                name=mcp.NAME, arguments=dict(profile=proposal, explicitFields=list(proposal)))))["result"]
            result = json.loads(reply["content"][0]["text"])
            self.assertTrue(result.get("awaitingResearchConfirmation"), reply)
            self.assertNotIn("awaitingPaperConfirmation", result)
            return {"outcome":"tool_called"}

        with patch.object(service, "endpoint", endpoint):
            for version in (1,2):
                blocked = service.interpret(account.root, request["requestId"], version, controller, agent)
                self.assertEqual(blocked["status"], "blocked")
                self.assertIn("Monitor desatualizado", blocked["message"])
                self.assertNotIn("receipt", blocked)
                self.assertEqual(calls, ["capabilities"] * version)
                manifest["whatIfIssues"].pop(0)
                journal.submit(account.root, dict(request, version=version))
            preview = service.interpret(account.root, request["requestId"], 3, controller, agent)
        self.assertEqual(preview["status"], "clarification", preview.get("message"))
        self.assertEqual(preview["target"], target)
        self.assertEqual(preview["profile"]["whatIf"], COUNT_RULES)
        self.assertEqual(preview["positionSizing"], "margin_per_slot")
        self.assertTrue(preview["useVenueLeverage"])
        self.assertEqual(preview["profile"]["maxPositions"], 20)
        self.assertNotIn("marginPerSlotUsdt", preview)
        self.assertIn("Live · bingx · vst", preview["message"])
        self.assertIn("PF > 1.2", preview["message"])
        self.assertIn("confirmo", preview["message"])
        self.assertNotIn("research", calls)

    def test_independent_thresholds_and_monitor(self):
        import whatif
        from research_profile import DEFAULT_PROFILE
        from ledger import campaign_screen
        p = dict(DEFAULT_PROFILE,whatIf=deepcopy(RULES))
        def trial():
            row = campaign_screen([10,4,2,-4], [1000,1010,1014,1016,1012],complete=True,profile=p)
            return dict(row,trades=4)
        row = trial()
        self.assertEqual(row["outcome"],"PASS")
        one,two = row["whatIf"]["tests"]
        self.assertEqual((one["removed"],one["profitFactor"],one["status"]),(1,"1.5","PASS"))
        self.assertEqual((two["removed"],two["profitFactor"],two["status"]),(2,"0.5","FAIL"))
        self.assertTrue(whatif.admitted(row,p))
        self.assertFalse(whatif.admitted(dict(row,whatIf={}),p))
        one["net"] = "2.01"
        self.assertFalse(whatif.admitted(row,p))
        p["whatIf"]["tests"][0]["comparison"]="gt"
        self.assertEqual(trial()["outcome"],"FAIL")
        p["whatIf"]["tests"][0] = dict(mode="eliminatory",removeCount=5,minProfitFactor=0)
        self.assertEqual(trial()["outcome"],"UNAVAILABLE")
        p["whatIf"]["tests"][0]["mode"]="informative"
        self.assertTrue(whatif.admitted(trial(),p))

    def test_zero_unavailable_ties_and_invalid_inputs(self):
        import whatif
        def proof(values,n,complete=True):
            return whatif.evaluate(values,dict(tests=[dict(removeCount=n,mode="informative")]),complete=complete)["tests"][0]
        self.assertEqual(proof([1,-1],1)["profitFactor"],"0")
        self.assertEqual(proof([2,2,-1],1)["removedHash"],whatif.digest([0]))
        for values,n,reason in (([],1,"no_closed_trades"),([2],2,"insufficient_trades"),
                                ([-1],1,"empty_remainder"),([2,1],1,"no_losses")):
            result = proof(values,n)
            self.assertEqual((result["reason"],result["profitFactor"]),(reason,None))
        self.assertEqual(proof([2,-1],1,False)["reason"],"incomplete_ledger")
        for entry in (dict(removeCount=True),dict(removeCount=1.5),dict(removeCount=0),
                      dict(removePct=0),dict(removePct=101),dict(removePct=float("nan")),
                      dict(removeCount=2,removePct=1),dict(removePct=1,mode="eliminatory"),
                      dict(removeCount=1,minProfitFactor=-1),dict(removeCount=1,unknown=True)):
            with self.assertRaises(ValueError):
                whatif.validate(dict(tests=[{"mode":"informative",**entry}]))

    def test_sweep_v6a_actual_fills_funding_and_sizing(self):
        from test_v6_research import BASE,SPEC,STEP
        from ledger import simulate
        from prepare_research import prepare
        from research_profile import normalize_profile, campaign_id
        from factory.v6_report import metrics
        from whatif import evaluate
        p = normalize_profile(dict({k:v for k,v in BASE.items() if k!="fixedQuoteUsdt"},backtestSizing="available_equity",whatIf=RULES))
        original = {k:v for k,v in p.items() if k!="whatIf"}
        self.assertNotEqual(prepare(p)["model"]["modelsHash"],prepare(original)["model"]["modelsHash"])
        self.assertNotEqual(campaign_id("a"*64,p),campaign_id("a"*64,original))
        prices = {i*STEP:(D(100+i),D(100+i)) for i in range(32)}
        market = prices,prices,{t:D("0.001") for t in prices},STEP
        def run(profile):
            return simulate(None,market,{0:1,10*STEP:-1,20*STEP:1},SPEC,8,0,32*STEP,
                            profile=profile,use_available_equity=True)
        baseline, tested = run(original),run(p)
        self.assertNotEqual(D(tested["net_funding_usdt"]),0)
        self.assertEqual(len(set(t["signed_quantity"] for t in tested["trade_ledger"])),3)
        for key in ("trade_ledger","funding_ledger","final_equity","profit_factor","equity"):
            self.assertEqual(baseline[key],tested[key])
        self.assertNotIn("whatIf",baseline)
        expected = evaluate([t["net_usdt"] for t in baseline["trade_ledger"]],RULES)
        self.assertEqual(metrics(tested,p,0,32*STEP)["whatIf"],expected)

    def test_validation_windows_only(self):
        from factory.mining import assess
        plan = dict(mode="robustness",whatIf=RULES,windows=[[0,1,2],[0,2,3]],stages={"robustness":False},
                    criteria=dict(minTrainTrades=0,minTrades=0,minPositive=0))
        def replay(a,b,scenario):
            return dict(ledger_complete=True,equity=["100","105"],fees_usdt="0",slippage_usdt="0",
                        net_funding_usdt="0",open_position=None,
                        trade_ledger=[dict(net_usdt=x) for x in (["1000"] if a==0 else ["9","-4"])])
        result = assess({},plan,replay,1)
        proof = result["whatIf"]
        self.assertEqual((proof["trades"],proof["scope"]),(4,"pooled_validation"))
        self.assertIn("whatif_1_fail",result["reasons"])
        self.assertNotIn("whatIf",assess({},dict(plan,mode="full_mining"),replay,1))

    def test_native_mcp_receipt_factory_and_elimination(self):
        from research.tests.test_composition import pipeline,proposal,TEXT as original,bars
        from research.campaign_results import export_results
        from unittest.mock import patch
        from concurrent.futures import ThreadPoolExecutor
        from functools import partial
        from prepare_research import prepare
        from native_entries import grammar
        import campaign
        def local(controller,verb,args):
            assert verb in ("prepare","grammar")
            return 200, prepare(args["profile"]) if verb=="prepare" else grammar(args["codes"])
        self.enterContext(patch("research.controller.Controller.__call__",local))
        self.enterContext(patch.object(campaign,"schedule",partial(campaign.schedule,pool_type=ThreadPoolExecutor)))
        from whatif import admitted
        for mode in ("informative","eliminatory"):
            cfg = dict(tests=[dict(mode=mode,removeCount=1,minProfitFactor=100000)])
            command = original + " WhatIf remover 1 melhor trade, PF mínimo 100000, " + (
                "informativa" if mode=="informative" else "eliminatória")
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                report = pipeline(root,composition=(command,dict(proposal(),whatIf=cfg)),pages=bars)
                row = report["recent"][0]["strategies"][0]
                summary = report["whatIf"]
                self.assertEqual(summary["tests"][0]["FAIL"],1)
                self.assertEqual(row["whatIf"]["tests"][0]["executor"],"Factory.closed_net")
                self.assertEqual(admitted(row,report["profile"]["research_profile"]),mode=="informative")
                self.assertEqual(report["approved_count"],int(mode=="informative"))
                self.assertEqual(export_results(root,report["campaign_id"])["whatIf"],summary)
                if mode == "informative":
                    # The real workers run in separate Python processes with distinct market modules.
                    import sys
                    from research.tests.test_composition import monitor
                    path = str(Path(campaign.__file__).parents[1]/"monitor")
                    with patch.dict(sys.modules), patch.object(sys,"path",[path,*sys.path]):
                        sys.modules.pop("market",None)
                        sys.modules.pop("stop_and_reverse",None)
                        import paper
                        self.assertFalse(paper.approval(dict(row,whatIf={}),report["campaign_id"],
                                                        report["profile"]["research_profile"]))
                        self.assertGreaterEqual(monitor(root),2)
