"""Offline MCP translation fixture and real pinned OCC producer. Run in the motor interpreter."""
import json
import importlib.util
from unittest import skipUnless
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from research.tests.test_occ_pipeline import SYMBOL, STEP, WALLET, CUT, candle, page

EXAMPLE = """/pesquisa Execute Full Mining com OCC EMA V1 da QuantInsight via QI_OCC_EMA do AlgoMaker. Use somente cruzamentos das EMAs de abertura e fechamento nos candles LAST fechados de 15m dos perpétuos cripto USDT Bybit Linear. Pesquise de 100 a 1200 inclusive, passo 25, incluindo também 726. Use Stop and Reverse LONG e SHORT sem piramidagem ou saída por tempo. Use 100 USDT por backtest independente, 1x e reinvestimento do patrimônio disponível após custos. Use 180 dias anteriores ao OOS para pesquisa, com treino inicial de 90 dias e três validações cronológicas de 30 dias em janela expansiva. Acrescente o aquecimento necessário. Verifique estabilidade paramétrica, custos, atraso e Monte Carlo. Selecione no máximo uma EMA por contrato e congele antes dos últimos 90 dias UTC completos. Aprove somente se PF líquido > 1,20 e drawdown máximo < 10% após taxas, slippage e funding da Bybit. Use quatro workers e exclusivamente Paper. Mostre o plano efetivo, os limites de robustez e o orçamento antes de iniciar."""
RANGE = {"min":100,"max":1200,"step":25,"extra":[726,100]}
DAY = 86400000


def sample(route, **params):
    data = page(route,**params)
    if route!="funding/history":
        for row in data["response"]["result"]["list"]:
            t = int(row[0])
            if t<CUT-DAY:
                k = (t//STEP)%16
                direction = 1 if k<8 else -1
                opened = 100+min(k,16-k)
                row[:] = candle(t,opened,opened+direction*(-0.2 if k%8==4 else 1))
    return data


def profile(values=(3,1), **cfg):
    from research_profile import OCC_DEFAULTS, DEFAULT_PROFILE, normalize_profile, SELECTED_UNIVERSE
    p = {**DEFAULT_PROFILE,**OCC_DEFAULTS}
    p.pop("fixedQuoteUsdt")
    return normalize_profile(dict(p,oosDays=1, strategyParameters=dict(ema_period=list(values)),
        symbols=[SYMBOL], symbolUniverse=SELECTED_UNIVERSE,
        mining={"mode":"full_mining","trainDays":1,"validationDays":1,"folds":2,"blockDays":1,"simulations":20,**cfg}))


def pipeline(state, *, preview_only=False, composition=None, pages=sample, retry_unsupported=False):
    import campaign
    from market import save,load
    from monitor.wallets import command
    from ops.control import dispatch
    from research import journal,mcp,service
    from research.controller import Controller
    from research_profile import OCC_PRESET, SELECTED_UNIVERSE
    from test_sma_research import catalog

    save(state/"catalogs/2026-01-01.json.gz",catalog(SYMBOL,CUT).to_dict())
    command(state/"monitor",dict(action="paper-create",walletId=WALLET,requestId=str(uuid4()),
                                 expectedRevision=0,initialCapitalUsdt="100"))
    text = (EXAMPLE if preview_only else "Full Mining com OCC EMA V1. Teste BTCUSDT com EMA 3 e 1. "
            "Treino de 1 dias e duas validações cronológicas de 1 dias. Stop and Reverse. Paper.")
    if composition:
        text, composed = composition
    task = dict(requestId=str(uuid4()),expectedRevision=0,target=dict(venue="paper",accountId=WALLET),text=text)
    with patch("research.journal.datetime",wraps=datetime) as clock:
        clock.now.return_value=datetime.fromtimestamp(CUT/1000,UTC)
        submitted=journal.submit(state,task)
    calls=[]
    def controller(verb,args=None):
        if verb in ("prepare","grammar"):
            return Controller(state,Path(campaign.__file__).parents[1])(verb,args)
        return dispatch(state,verb,args,manager=lambda:None,ensure=lambda _,role:calls.append(role))
    @contextmanager
    def endpoint(schema,send,explore,require_motor):
        yield lambda packet:mcp.invoke(packet,schema,send,explore),None
    def agent(manifest,request,transport,token):
        assert manifest["miningModes"]["full_mining"]
        p = dict(preset=OCC_PRESET,strategyParameters={"ema_period":RANGE},mining=dict(mode="full_mining"))
        if not preview_only:
            p.update(strategyParameters={"ema_period":[3,1]},oosDays=1,symbols=[SYMBOL],
                     symbolUniverse=SELECTED_UNIVERSE,mining=profile()["mining"])
        if composition:
            p = composed
            assert p["preset"]==manifest["nativeComposition"]["preset"]
            for args in [dict(grammar=True,codes=[i["code"] for i in p["nativeStrategy"]["indicators"]]),dict(profile=p)]:
                reply=transport(dict(jsonrpc="2.0",id=2,method="tools/call",
                                     params=dict(name=mcp.EXPLORE,arguments=args)))["result"]
                assert not reply["isError"],reply
                info=json.loads(reply["content"][0]["text"])
                if "profile" in args:
                    assert info["model"]["signals"]=="AlgoMaker" and "provenance" not in info["model"]
                else:
                    assert sorted(args["codes"])==sorted(i["code"] for i in info["indicators"])
        result=transport(dict(jsonrpc="2.0",id=1,method="tools/call",
                         params=dict(name=mcp.NAME,arguments=dict(profile=p,explicitFields=list(p)))))["result"]
        assert not result["isError"], result
        return {"outcome":"tool_called"}
    with patch.object(service,"endpoint",endpoint), patch("ops.control_state.time.time_ns",return_value=(CUT+1000)*1000000):
        if retry_unsupported:
            def refusal(*args):
                return {"outcome": "unsupported", "message": "Regra sem suporte"}
            previous = service.interpret(state,task["requestId"],submitted["version"],controller,refusal)
            assert previous["status"] == "unsupported" and not calls
            retry = dict(task,version=previous["version"])
            del retry["target"]
            submitted = journal.submit(state,retry)
            assert submitted["version"] == previous["version"] + 1
        preview=service.interpret(state,task["requestId"],submitted["version"],controller,agent)
        assert preview["status"]=="clarification" and not calls, preview
        if composition:
            assert all(i["code"] in preview["message"] for i in composed["nativeStrategy"]["indicators"]), preview["message"]
            assert "configurações" in preview["message"] and "confirmo" in preview["message"]
            if preview_only:
                return preview["message"]
        if preview_only:
            assert all(str(n) in preview["message"] for n in (6000,23460,211140,4692000))
            return preview["message"]
        follow=dict(task,version=preview["version"],answer="confirmo")
        del follow["target"]
        submitted=journal.submit(state,follow)
        service.interpret(state,task["requestId"],submitted["version"],controller,agent)
    record=service.read_request(state,task["requestId"],controller)
    assert calls==["control"] and record["status"]=="accepted",record
    with patch("market.page",side_effect=pages):
        campaign.start_campaign(state,record["profile"]["factoryCpuCores"])
    report=load(state/"factory.json")
    assert report["profile"]["model"]==record["receipt"]["model"]
    if composition:
        return report
    assert report["approved_count"]==1,report["recent"]
    winner=report["approved"][0]
    assert winner["strategy_parameters"]=={"ema_period":3},report["mining"]
    assert report["mining"]["totals"]["executed"]==2
    assert not report["profile"].get("execution_policy")
    return report


def parallel_trial(folder):
    from factory.occ_research import describe,evaluate_symbol
    from market import load,save
    from test_sma_research import catalog
    snap=catalog(SYMBOL,CUT)
    desc=describe(snap,profile())
    target=folder/"campaigns"/desc["campaign_id"]
    save(target/"catalog.json.gz",snap.to_dict())
    with patch("market.page",side_effect=sample):
        result=evaluate_symbol(folder,SYMBOL,desc,target)
    assert result["status"]=="evaluated" and result["mining"]["eligible"]==1
    return load(target/"mining"/(SYMBOL+".json.gz"))


def parallel_check():
    from concurrent.futures import ProcessPoolExecutor
    with TemporaryDirectory() as tmp:
        for workers in (1,4):
            with ProcessPoolExecutor(max_workers=workers) as pool:
                results=list(pool.map(parallel_trial,[Path(tmp)/str(workers)/str(i) for i in range(workers)]))
            if workers==1:
                reference=results[0]
            assert all(result==reference for result in results)
    print("Parity 1/4",reference["freeze"]["hash"])


@skipUnless(importlib.util.find_spec("mm_engine") and importlib.util.find_spec("parametric"),
            "Use the worker interpreter with the installed AlgoMaker")
class Protocol(TestCase):
    def test_grid_domains_and_second_producer(self):
        from parametric import grid,CONTRACTS,protocol
        from research_profile import OCC_PRESET, normalize_profile
        from research import mining
        from research.journal import ResearchError
        from research.validation import text_guard
        from research_profile import capabilities, DEFAULT_PROFILE, OCC_DEFAULTS
        p={**DEFAULT_PROFILE,**OCC_DEFAULTS,"mining":{"mode":"full_mining"},"strategyParameters":dict(ema_period=RANGE)}
        p.pop("fixedQuoteUsdt")
        mining.configure(p,capabilities())
        plan=protocol(p,CONTRACTS[OCC_PRESET])
        self.assertEqual((len(plan["grid"]),plan["budget"]["candidates"]),(46,23460))
        self.assertEqual(plan["trainingDays"],180)
        self.assertIsNone(text_guard(EXAMPLE,[],p,supports_strict_dd=True))
        with self.assertRaises(ResearchError):
            text_guard(EXAMPLE.replace("passo 25","passo 50"),[],p,supports_strict_dd=True)
        for invalid in ({"mode":"full_mining","seed":True},{"mode":"native"},{"mode":"robustness"}):
            with self.assertRaises(ValueError):
                normalize_profile(dict(p,mining=invalid))
        self.assertEqual(text_guard(EXAMPLE+" Use exclusivamente AlgoMaker.",[],p)[0],"unsupported")
        self.assertEqual(text_guard("Robustez OCC EMA 3 com sensibilidade paramétrica",[],
                                    profile([3],mode="robustness"))[0],"unsupported")
        self.assertIsNone(text_guard("Modo Backtest OCC EMA 3",[],profile([3],mode="backtest"),supports_strict_dd=True))
        with self.assertRaises(ResearchError):
            text_guard("Modo Backtest OCC EMA 3",[],p)
        self.assertEqual(profile(),profile([1,3,3]))
        # A second strategy has two ordered axes. No branch in search or selection changes.
        fixture = dict(parameters={k:dict(type="integer",minimum=1,maximum=15) for k in ("fast","slow")},
                       constraints=[["fast","slow"]])
        points=grid(fixture,dict(fast=[2,1,2],slow=4))
        self.assertEqual(len(points),2)
        with self.assertRaises(ValueError):
            grid(fixture,dict(fast=5,slow=4))
        from factory.mining import freeze
        frozen=freeze(dict(grid=points,stages=dict(sensitivity=None)),"SIM",
                      [dict(parameters=x,medianPct=str(x["fast"]),worstDrawdownPct="1",reasons=[]) for x in points],"x")
        self.assertEqual(frozen["parameters"],dict(fast=2,slow=4))

    def test_funding_gap_and_schedule(self):
        from factory.occ_mining import funding_clock,HOUR
        rates = [i*HOUR for i in [0,4,8,12,13,14,15]]
        self.assertEqual([r["hours"] for r in funding_clock(rates,0,16*HOUR)],[4,1])
        for incomplete in ([],rates[1:],rates[:-1],rates[:4]+rates[5:]):
            with self.assertRaises(ValueError):
                funding_clock(incomplete,0,16*HOUR)

    def test_resume_and_frozen_file(self):
        from factory import mining
        from factory.occ_research import describe, evaluate_symbol
        from market import save
        from ops.control_state import ControlGate
        from parametric import verified_selections
        from test_sma_research import catalog
        snap = catalog(SYMBOL, CUT)
        desc = describe(snap, profile())
        with TemporaryDirectory() as tmp, patch("market.page", side_effect=sample):
            root = Path(tmp)
            folder = root/"campaigns"/desc["campaign_id"]
            save(folder/"catalog.json.gz", snap.to_dict())
            with patch.object(ControlGate, "policy", side_effect=[dict(intent="start"),dict(intent="pause")]):
                self.assertEqual(evaluate_symbol(root,SYMBOL,desc,folder)["status"], "paused")
            selected = folder/"selection"/(SYMBOL+".json")
            self.assertFalse(selected.exists())
            self.assertEqual(len(list((folder/"cache"/SYMBOL).glob("*.json.gz"))), 1)
            with patch.object(mining, "assess", wraps=mining.assess) as assess:
                result = evaluate_symbol(root,SYMBOL,desc,folder)
                self.assertEqual(assess.call_count, 1)
            rows = result["strategies"]
            self.assertTrue(rows[0]["paper_eligible"])
            self.assertEqual(verified_selections(root,desc,rows), rows)
            self.assertFalse(verified_selections(root,desc,rows+rows))
            selected.write_text("{}")
            self.assertFalse(verified_selections(root,desc,rows))
            self.assertEqual(evaluate_symbol(root,SYMBOL,desc,folder)["reason"], "different_frozen_evidence")

    def test_insufficient_history_and_missing_funding(self):
        from factory.occ_research import describe, evaluate_symbol
        from market import save
        from test_sma_research import catalog
        snap = catalog(SYMBOL, CUT)
        desc = describe(snap, profile())
        for source in ("kline", "funding/history"):
            def incomplete(route, **kwargs):
                raw = sample(route, **kwargs)
                if route == source:
                    raw["response"]["result"]["list"].pop(1)
                return raw
            with TemporaryDirectory() as tmp, patch("market.page",side_effect=incomplete):
                root = Path(tmp)
                folder = root/"campaigns"/desc["campaign_id"]
                save(folder/"catalog.json.gz",snap.to_dict())
                result = evaluate_symbol(root,SYMBOL,desc,folder)
                self.assertEqual(result["status"], "unavailable", source)
                self.assertTrue(result["reason"])
                self.assertEqual(result["strategies"], [])
                self.assertEqual(result["mining"]["eligible"], 0)

    def test_final_cannot_change_choice_or_promote_runner_up(self):
        from factory.occ_research import describe,evaluate_symbol
        from market import load,save
        from test_sma_research import catalog
        from parametric import frozen_matches
        snap=catalog(SYMBOL,CUT)
        def run(root, p, bad=False):
            desc=describe(snap,p)
            folder=root/"campaigns"/desc["campaign_id"]
            save(folder/"catalog.json.gz",snap.to_dict())
            def data(route,**kwargs):
                raw=sample(route,**kwargs)
                if bad and route!="funding/history":
                    for r in raw["response"]["result"]["list"]:
                        if int(r[0])>=CUT-DAY:
                            r[:]=candle(int(r[0]),100,100)
                return raw
            with patch("market.page",side_effect=data):
                row=evaluate_symbol(root,SYMBOL,desc,folder)
            return row,load(folder/"mining"/(SYMBOL+".json.gz"))
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            normal,a=run(root/"a",profile())
            changed,b=run(root/"b",profile([1,3]),True)
            self.assertEqual(a["freeze"],b["freeze"])
            self.assertEqual(a["freeze"]["parameters"],{"ema_period":3})
            self.assertEqual(len(b["final"]),1)
            self.assertFalse(any(r["paper_eligible"] for r in changed["strategies"]))
            self.assertTrue(normal["strategies"][0]["paper_eligible"])
            self.assertFalse(frozen_matches(dict(normal["strategies"][0],strategy_parameters={"ema_period":1}),profile()))
            abstain,proof=run(root/"c",profile(minTrades=999))
            self.assertIsNone(proof["freeze"]["parameters"])
            self.assertEqual(abstain["strategies"],[])
            for mode,values,count in [("optimization",[3,1],1),("robustness",[3],0),("backtest",[1,3],2)]:
                result,detail=run(root/mode,profile(values,mode=mode))
                self.assertEqual(len(detail["final"]),count,detail)
                self.assertFalse(any(r["paper_eligible"] for r in result["strategies"]))


if __name__=="__main__":
    import sys
    if sys.argv[1]=="parallel":
        parallel_check()
    elif sys.argv[1]=="monitor":
        from research.tests.test_occ_pipeline import monitor
        monitor(Path(sys.argv[2]))
    else:
        print(pipeline(Path(sys.argv[2])/"preview",preview_only=True))
        pipeline(Path(sys.argv[2]))
