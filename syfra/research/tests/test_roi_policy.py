"""Offline acceptance. Never import authenticated transports or use an operator ledger."""
from decimal import Decimal as D
from types import SimpleNamespace
from importlib.util import find_spec
import unittest

from research import roi_terms
from research.journal import ResearchError

api = roi_terms.runtime()
STEP = 900_000
TP = dict(takeProfit=dict(enabled=True, roiPct=15))
MIX = dict(variants=dict(t8=TP, t16=dict(takeProfit=dict(enabled=False))))
SPEC = SimpleNamespace(tick_size=D(".01"), quantity_step=D(".001"), minimum_quantity=D(".001"), minimum_notional=D(5))


def terms(roi=15, *, timer=True, basis="last"):
    return api.select(api.validate(dict(takeProfit=dict(enabled=True, roiPct=roi, triggerPrice=basis),
                                        timeExit=dict(enabled=timer))), 8)


class Target(unittest.TestCase):
    def test_table(self):
        for lev, long, short in [(1,115,85),(2,107.5,92.5),(5,103,97),(10,101.5,98.5),
                                 (20,100.75,99.25),(50,100.30,99.70)]:
            for side, value in (("long",long),("short",short)):
                goal = api.target(terms(), side, 100, D(".4")*lev, lev, ".01", margin=40)
                self.assertEqual(D(goal["theoreticalPrice"]), D(str(value)))
                self.assertEqual(D(goal["grossTargetUsdt"]), 6)
                self.assertEqual(D(api.telemetry(goal, goal["targetPrice"])["currentRoiPct"]), 15)

    def test_nongrid_and_multiplier(self):
        for side, expected in (("short","98.25"),("long","101.75")):
            goal = api.target(terms(15.01), side, 100, 4000, 10, ".25", multiplier=".001")
            self.assertEqual(goal["targetPrice"], expected)
            self.assertEqual(goal["initialMargin"], "40")
        for x in [0,-2,False,"NaN","Infinity"]:
            with self.assertRaises(ValueError):
                api.target(terms(), "long", 100, 10, x, 1)
        with self.assertRaises(ValueError):
            api.target(terms(100), "short", 100, 4, 1, 1)

    def test_reference(self):
        ref = dict(leverage=10, source="fixture", observedMs=12345, version="v1")
        hist = dict(mode="destination_distance", references={"BTCUSDT:long":ref,"BTCUSDT:short":dict(ref, leverage=5)})
        api.validate(dict(TP, history=hist))
        for side, value in [("long","101.5"),("short","97")]:
            goal = api.historical(terms(), hist, "BTCUSDT", side, 100, 2, 1, ".01")
            self.assertTrue(goal["counterfactual"])
            self.assertEqual(goal["targetPrice"], value)
            self.assertEqual(goal["simulatedLeverage"], "1")
        with self.assertRaises(ValueError):
            api.historical(terms(), hist, "ETHUSDT", "long", 100, 2, 1, 1)

    def test_declarative_strategy_and_negative(self):
        text = 'exitPolicy={"variants":{"BTCUSDT:setup":{"takeProfit":{"enabled":true,"roiPct":12.25}}}}'
        profile = {}
        roi_terms.ground([text.lower()],profile,originals=[text])
        self.assertIsNone(api.select(profile["exitPolicy"], 8, "ETHUSDT:setup"))
        self.assertEqual(api.select(profile["exitPolicy"], 8, "BTCUSDT:setup"), terms(12.25))
        from research.validation import text_guard
        self.assertIsNone(text_guard(text, [], profile))
        self.assertEqual(api.select(profile["exitPolicy"], 8, "BTCUSDT:setup"), terms(12.25))
        for value in ("-10% de roi","15% de roi mark ou last"):
            with self.assertRaises(ResearchError):
                roi_terms.ground(["take profit de " + value], {})

    def test_text(self):
        message = ["para t8 utilize take profit de 15% de roi ou encerramento apos oito candles, o que ocorrer primeiro. "
                   "para t16 preserve exclusivamente a saida temporal."]
        p = {}
        roi_terms.ground(message, p)
        self.assertEqual(api.select(p["exitPolicy"],8), terms())
        self.assertIsNone(api.select(p["exitPolicy"],16))
        roi_terms.ground(message, dict(exitPolicy=MIX))
        with self.assertRaises(ResearchError):
            roi_terms.ground(["take profit de 16% de roi"], p)
        for basis in ["preco do ativo", "patrimonio total", "capital dedicado", "3r", "200 usdt"]:
            self.assertFalse(roi_terms.parse(["take profit de 15% do "+basis]))


class Comparison(unittest.TestCase):
    def test_shadow_isolated(self):
        from execution.tests.test_shadow_portfolio import entry,close,TERMS
        from execution.shadow_portfolio import compare
        from execution.strategy_health import reference
        e = entry(1, "s", tick=".01", holdBars=8)
        tape = [e,dict(kind="mark",at=2,receipt="s",symbol="s",mark=12,last=12,
                       fundingComplete=True,exitPrice="11.9",exitCapacity=50,exitFee=0),close(3,"s",9)]
        alt = compare(TERMS,tape,3,exit_policy=TP)
        self.assertEqual(alt["original"],compare(TERMS,tape,3)["original"])
        self.assertEqual(alt["takeProfits"],1)
        self.assertGreater(alt["delta"]["cash"],0)
        s = dict(symbol="X",hold_bars=8)
        self.assertNotEqual(reference(s,{})["model"],reference(dict(s,roi_exit=terms()),{})["model"])

    def test_shadow_margin_cap(self):
        from execution.tests.test_shadow_portfolio import entry,close
        from execution.shadow_portfolio import compare
        events = [entry(i+1,c,tick=".01",holdBars=8) for i,c in enumerate("ABCDEF")]
        events += [close(7,"A",30),entry(8,"G",tick=".01",holdBars=8)]
        events += [close(i+9,c,10) for i,c in enumerate("BCDEG")]
        result = compare(dict(initial=200,slots=5,cap=40,maxAgeMs=30),events,14,exit_policy=TP)
        for book in ("shadow", "original"):
            self.assertEqual(result[book]["peakMargin"], 200)
            self.assertEqual(result[book]["entries"], 6)
            self.assertEqual(result[book]["rejected"], {"slots":1})

    def test_imported_isolated(self):
        from research.alg_roi import overlay, Quotes, shadow_terms
        from research.tests.test_alg_portfolio import wallet, leg, SYMBOL, TERMS
        from research.alg_contract import options
        from monitor.alg_portfolio import Wallet
        members=list(wallet().members.values())
        policy=options(dict(shadowExitPolicy=MIXED_MEMBER, exitSlippageBps=2),1000)
        rev=dict(revision="sim",members=members,policy=policy)
        contracts={SYMBOL:dict(TERMS,tick="0.01")}
        original=overlay(Wallet(rev,contracts,"account"))
        shadow=overlay(Wallet(rev,contracts,"shadow",shadow_terms(policy)))
        prices=Quotes({STEP:100,STEP*2:102},{STEP:(100,120,99,100),STEP*2:(100,116,98,102)})
        for book in (original,shadow):
            book.replay([leg(0),leg(1)],{SYMBOL:(prices,{})},2*STEP)
        self.assertEqual(len(original.positions),2)
        self.assertEqual(list(shadow.positions),["1"])
        self.assertEqual(shadow.closed["0"][0]["reason"],"take_profit")

    def test_destination_text(self):
        p = {}
        roi_terms.ground(['take profit de 15% de roi. exitreferences={"btcusdt:long":{"leverage":2,'
                          '"source":"fixture","observedms":12,"version":"v"}}'],p)
        self.assertEqual(p["exitPolicy"]["history"]["references"]["BTCUSDT:long"]["leverage"],2)
        raw = 'TP de 15% de ROI. exitReferences={"BTCUSDT:long":{"leverage":2,"source":"ByBit","observedMs":12,"version":"Vá"}}'
        roi_terms.ground([raw.lower()],p,originals=[raw])
        from research.validation import text_guard
        self.assertIsNone(text_guard(raw, [], p))
        self.assertEqual(p["exitPolicy"]["history"]["references"]["BTCUSDT:long"]["version"],"Vá")


MIXED_MEMBER = dict(variants={"0":dict(TP,timeExit=dict(enabled=False))})


def fixture():
    from research_profile import DEFAULT_PROFILE,V6_PRESET
    profile = dict(DEFAULT_PROFILE,preset=V6_PRESET, sweepExits="timed", backtestSizing="available_equity",
                   initialCapitalUsdt=200,oosDays=180, maxPositions=5, drawdownComparison="lt",
                   minClosedTrades=20, maxDrawdownPctInclusive=10, minProfitFactorExclusive=1.2,
                   paperExecution=dict(entryMode="market",exitMode="market",leverage=1,positionSizing="margin_per_slot"),
                   whatIf=dict(tests=[dict(removeCount=1, mode="eliminatory", comparison="gt", minProfitFactor=1.15),
                                      dict(removeCount=2, mode="informative"),dict(removeCount=3, mode="informative")]),
                   exitPolicy=api.validate(MIX))
    del profile["fixedQuoteUsdt"]
    return profile


def replay(high=117, *, timer=True, gap=False, missing=False, basis="last", count=11):
    from roi_replay import replay
    prices = {t:(D(100),D(100)) for t in range(0,count*STEP,STEP)}
    tape = {t: (D(100), D(high if t==STEP else 100), D(99), D(100)) for t in range(0,count*STEP,60_000)}
    if gap:
        tape[9*STEP] = tuple(map(D,[120,120,119,120]))
    if missing:
        del tape[STEP]
    return replay((prices,prices,{},1000*STEP), {0:1}, SPEC, "BTCUSDT",terms(timer=timer,basis=basis),
                  ({"last":tape,"mark":tape},60_000,{}),0,count*STEP,fixture())


@unittest.skipUnless(find_spec("mm_engine"),"Factory environment required")
class Factory(unittest.TestCase):
    def test_roi_preview_keeps_each_destination_and_refuses_extra_protection(self):
        from research.tests.test_targets import ResearchRoutingTests, PAPER
        from prepare_research import prepare
        account = ResearchRoutingTests()
        self.addCleanup(account.doCleanups)
        account.setUp()
        account.schema["exitPolicy"] = api.CAPABILITY
        account.schema["profileSchema"]["properties"]["exitPolicy"] = api.SCHEMA
        account.profile["exitPolicy"] = api.validate(dict(
            takeProfit=dict(enabled=True, roiPct=7.25, triggerPrice="mark"), timeExit=dict(enabled=False)))
        calls = []
        revision = account.ctrl.revision

        def controller(verb, payload):
            calls.append(verb)
            self.assertEqual(verb, "prepare")
            return 200, prepare(payload["profile"])

        controller.revision = revision
        account.ctrl = controller
        rule = "Utilize somente Take Profit de 7,25% de ROI sobre a margem inicial pelo preço MARK, sem saída temporal."
        for target in (PAPER, account.bybit, account.bingx):
            with self.subTest(target=target):
                result = account.dispatch(account.submit(target, rule))
                self.assertEqual(result["status"], "clarification", result.get("message"))
                self.assertEqual(result["target"], target)
                self.assertIn("7.25% ROI bruto", result["message"])
                self.assertIn("MARK · sem prazo", result["message"])
                for extra in ("Use stop por ROI.", "Use Take Profit por ATR14."):
                    denied = account.dispatch(account.submit(target, rule+" "+extra))
                    self.assertEqual(denied["status"], "unsupported", denied.get("message"))
        self.assertEqual(calls, ["prepare"] * 3)

    def test_roi_editor_reaches_bingx_preview_after_retry(self):
        for what_if in (False, True):
            with self.subTest(what_if=what_if):
                self.bingx_preview(what_if)

    def bingx_preview(self, what_if):
        from contextlib import contextmanager
        import json
        from unittest.mock import patch
        from uuid import uuid4
        from research import journal, mcp, service
        from research.tests.test_targets import ResearchRoutingTests
        from research.tests.test_whatif import COUNT_TEXT
        from research_profile import capabilities
        from prepare_research import prepare

        account = ResearchRoutingTests()
        self.addCleanup(account.doCleanups)
        account.setUp()
        message = (
            "Sweep V6-A T8 e T16. 200 USDT por backtest. backtestSizing=available_equity. "
            "Divida a margem dedicada ao Monitor em 5 parcelas iguais. Até 5 posições simultâneas. "
            "Use a alavancagem vigente por contrato e lado na BingX.\n"
            + (COUNT_TEXT.replace("1.20", "1.15") if what_if else "") + "\n"
            "Saída por ROI do Syfra.\n"
            "Para T8 utilize Take Profit de 15% de ROI bruto sobre a margem inicial da posição pelo preço "
            "LAST ou encerramento após oito candles, o que ocorrer primeiro. "
            "Para T16 preserve exclusivamente a saída temporal.\nFim da saída por ROI."
        )
        proposal = fixture()
        del proposal["paperExecution"], proposal["exitPolicy"]
        if not what_if:
            del proposal["whatIf"]
        proposal.update(livePolicyVersion=2, entryWindowSeconds=120)
        request = dict(requestId=str(uuid4()), expectedRevision=0, text=message)
        journal.submit(account.root, dict(request, target=account.bingx))
        manifest = capabilities()
        calls = []

        def controller(verb, payload=None):
            calls.append(verb)
            if verb == "capabilities":
                return 200, manifest
            self.assertEqual(verb, "prepare")
            return 200, prepare(payload["profile"])

        @contextmanager
        def local_endpoint(schema, send, explore, require_motor):
            yield lambda packet: mcp.invoke(packet, schema, send, explore), None

        replies = []

        def agent(manifest, row, call, token):
            reply = call(dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(
                name=mcp.NAME, arguments=dict(profile=proposal, explicitFields=list(proposal)))))["result"]
            replies.append(json.loads(reply["content"][0]["text"]))
            return {"outcome":"tool_called"}

        with patch.object(service, "endpoint", local_endpoint):
            manifest["exitPolicyIssues"] = ["stale"]
            blocked = service.interpret(account.root, request["requestId"], 1, controller, agent)
            self.assertEqual(blocked["status"], "blocked")
            self.assertEqual(calls, ["capabilities"])
            manifest.pop("exitPolicyIssues")
            journal.submit(account.root, dict(request, version=1))
            response = service.interpret(account.root, request["requestId"], 2, controller, agent)
        self.assertEqual(response["status"], "clarification", (response.get("message"), replies))
        self.assertTrue(replies[0].get("awaitingResearchConfirmation"), (response.get("message"), replies))
        self.assertEqual(response["target"], account.bingx)
        self.assertTrue(response["useVenueLeverage"])
        self.assertEqual(response["profile"]["maxPositions"], 5)
        self.assertEqual(api.select(response["profile"]["exitPolicy"],8), terms())
        self.assertIsNone(api.select(response["profile"]["exitPolicy"],16))
        self.assertEqual("PF > 1.15" in response["message"], what_if)
        for part in ("TP 15", "LAST", "t16 · somente temporal", "Live · bingx · vst", "confirmo"):
            self.assertIn(part, response["message"])
        self.assertNotIn("receipt", response)
        self.assertNotIn("research", calls)

    def test_campaign(self):
        from research.validation import text_guard
        from research.tests.test_whatif import COUNT_TEXT
        from prepare_research import prepare
        from research_profile import campaign_id,normalize_profile
        p = fixture()
        text = ("V6-A Bybit Linear USDT 15m. Capital inicial de 200 USDT por teste. backtestSizing=available_equity. "
                "180 dias UTC completos fora da amostra. PF líquido > 1,20 e drawdown máximo < 10%. "
                "Mínimo de 20 operações. Para T8 utilize Take Profit de 15% de ROI ou encerramento após oito "
                "candles, o que ocorrer primeiro. Para T16 preserve exclusivamente a saída temporal. ")
        self.assertIsNone(text_guard(text+COUNT_TEXT.replace("1.20","1.15"), [], p,
                                     supports_max_positions=True, supports_strict_dd=True))
        old = p.copy()
        del old["exitPolicy"]
        v, prev = prepare(p),prepare(old)
        self.assertEqual(v["model"]["ruleHash"],prev["model"]["ruleHash"])
        self.assertNotEqual(v["model"]["modelsHash"],prev["model"]["modelsHash"])
        self.assertNotEqual(campaign_id("f"*64,p),campaign_id("f"*64,old))
        self.assertNotIn("exitPolicy",normalize_profile(old))

    def test_intrabar_and_costs(self):
        result = replay()
        trade, = result["trade_ledger"]
        self.assertEqual(trade["exit_ms"],STEP+59_999)
        self.assertEqual(trade["exit_reason"],"take_profit")
        self.assertLess(D(trade["exit"]),D(trade["target"]))
        self.assertEqual(D(result["final_equity"]),200+D(trade["net_usdt"]))
        self.assertEqual(result["roi_statistics"]["takeProfits"],1)
        self.assertIn("whatIf",result)
        self.assertEqual(replay(101,gap=True)["trade_ledger"][0]["exit_reason"], "time")
        self.assertTrue(replay(101,timer=False)["open_position_at_oos_end"])
        self.assertFalse(replay(missing=True)["ledger_complete"])
        self.assertEqual(replay(basis="mark")["roi_statistics"]["ambiguousBars"],1)

    def test_native_composition(self):
        from factory import stop_and_reverse as sar
        from position_producers import NATIVE_DEFAULTS
        from research_profile import DEFAULT_PROFILE
        series = {t:(D(100),D(100)) for t in range(0,STEP*3,STEP)}
        bars = {t:tuple(map(D,(100,118,99,100))) for t in series}
        p = dict(DEFAULT_PROFILE, **{k:v for k,v in NATIVE_DEFAULTS.items()})
        p.update(exitPolicy=api.validate(dict(TP,timeExit=dict(enabled=False))),
                 _exit_tape=({"last":bars},STEP,{}))
        result = sar.simulate((series,series,{},STEP*100),{0:(1,"signal")},SPEC,0,STEP*3,STEP,p)
        self.assertEqual(result["trade_ledger"][0]["exit_reason"],"take_profit")

    def test_paper(self):
        import sqlite3
        import paper_orders as orders
        from contextlib import closing
        with closing(sqlite3.connect(":memory:")) as db:
            orders.ledger(db)
            spec = dict(roi_exit=terms(timer=False), paper_execution=dict(exitMode="market", leverage=1),
                        symbol="BTCUSDT", strategy_id="s", campaign_id="c", hold_bars=8, tick_size=".01")
            self.assertIsNone(orders.scheduled_exit_ms(spec,0))
            p = dict(spec=spec, exit_ms=None, receipt_id="a", opened_ms=10, quantity="1", side="long",
                     roi=api.target(spec["roi_exit"], "long", 100, 1, 1, ".01"))
            q = dict(at=12, event=12,last="115",mark="110", bid=None, ask=None)
            self.assertIsNone(orders.exit_fill(db,p,q,lambda price,*_:price))
            q.update(last="111", bid="110",ask="111", at=13, event=13)
            self.assertEqual(orders.exit_fill(db,p,q,lambda price,*_:price)[1],"take_profit")
            self.assertIsNone(orders.exit_fill(db,p,q,lambda price,*_:price))
