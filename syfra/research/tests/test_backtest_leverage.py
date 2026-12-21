"""Offline tests with the installed motor. No systemd, network or operational balances."""
from decimal import Decimal as D
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from research import backtest_leverage as policy, journal
from research.alg_runtime import link
from research.validation import plain, leverage_terms


class Intent(unittest.TestCase):
    def test_live_and_factory_are_disjoint(self):
        for msg in ("No histórico utilize simulated_margin a 10×.", "Alavancagem de 10x no backtest.",
                    "backtestLeverage=fixed_leverage, multiplier=10"):
            text = msg + " No Live, alavancagem de 5x."
            self.assertEqual(policy.requested([plain(text)]), dict(mode="fixed_leverage", multiplier=10))
            self.assertEqual(leverage_terms(text, [], 10)[0]["maxLeverage"], "5")
        self.assertIsNone(policy.requested(["alavancagem vigente na bingx. destination_distance."]))
        self.assertIsNone(policy.requested(["backtestsizing=available_equity. sem alavancagem no backtest."]))
        self.assertEqual(policy.requested(["backtestleverage=venue_snapshot"]), dict(mode="venue_snapshot"))
        self.assertEqual(policy.requested(["backtestleverage=unleveraged"]), dict(mode="unleveraged"))
        for msg in ("backtestleverage=fixed_leverage", "backtestleverage=foo",
                    "alavancagem de 0x no backtest", "simulated_margin a 10x. sem alavancagem no backtest."):
            with self.assertRaises(journal.ResearchError, msg=msg):
                policy.requested([msg])

    def test_rejects_substitution_and_incompatible_exits(self):
        for config in (dict(mode="fixed_leverage", multiplier=True), dict(mode="venue_snapshot"),
                       dict(mode="fixed_leverage", multiplier=0), dict(mode="bogus")):
            with self.assertRaises(journal.ResearchError):
                policy.ground(dict(backtestSizing="available_equity"), config)
        with self.assertRaises(journal.ResearchError):
            policy.ground(dict(backtestLeverage=dict(mode="fixed_leverage", multiplier=10)), None)
        for fields in (dict(fixedQuoteUsdt=20), dict(exitMode="stop_and_reverse"), dict(sweepExits="all"),
                       dict(paperExecution={"entryMode":"limit_gtc"})):
            with self.assertRaises(journal.ResearchError):
                policy.ground(dict(backtestSizing="available_equity", **fields), dict(mode="fixed_leverage",multiplier=5))

    def test_stale_workers_only_block_new_leverage_requests(self):
        from research.leverage_worker import install_control, install_monitor
        old = dict(backtestSizing="available_equity")
        profile = dict(old)
        policy.ground(profile, dict(mode="fixed_leverage", multiplier=5))
        control = SimpleNamespace(active_lock=lambda path: True, read_json=lambda path: {},
            dispatch=lambda *a: (202, {}), atomic_json=lambda *a: None)
        install_control(control)
        self.assertEqual(control.dispatch(Path("."), "research", dict(profile=profile))[0],409)
        self.assertEqual(control.dispatch(Path("."), "research", dict(profile=old))[0],202)
        monitor = SimpleNamespace(monitor_protocols=lambda: {}, approval=lambda *a: True, DEFAULT_PROFILE=old)
        install_monitor(monitor)
        control.read_json = lambda path: monitor.monitor_protocols()
        self.assertEqual(control.dispatch(Path("."), "research", dict(profile=profile))[0],202)
        row = dict(backtest_leverage=profile[policy.FIELD], liquidation_model=policy.CAPABILITY["liquidation"],
                   leverage_by_side=dict(long=5,short=5))
        self.assertTrue(monitor.approval(row,"id",profile))
        self.assertFalse(monitor.approval(dict(row,leverage_by_side=dict(long=5,short=1)),"id",profile))
        self.assertFalse(monitor.approval(row,"id",old))
        self.assertTrue(monitor.approval({},"id",old))


@unittest.skipUnless(find_spec("mm_engine"), "requires the installed offline AlgoMaker environment")
class Factory(unittest.TestCase):
    def setUp(self):
        link()
        from research.tests.test_roi_policy import fixture, SPEC, STEP
        self.spec = SimpleNamespace(**vars(SPEC), symbol="BTCUSDT")
        self.step = STEP
        self.profile = fixture()
        self.profile.pop("paperExecution")
        self.signals = {0:1, 4*STEP:-1, 8*STEP:1, 12*STEP:-1}
        self.bars = {i*STEP:(D(100),)*4 for i in range(18)}
        for index, value in [(3,101), (7,101), (11,99), (15,98)]:
            self.bars[index*STEP] = (D(value),)*4

    def replay(self, lev=10, refs=None, *, rates=None, interval=None, terms=None, step=None):
        from research.leveraged_ledger import replay
        step = step or self.step
        profile = dict(self.profile)
        if refs is None:
            policy.ground(profile, dict(mode="fixed_leverage", multiplier=lev))
        else:
            policy.ground(profile, dict(mode="venue_snapshot"), dict(id="a"*32, sha256="b"*64))
        marks = {t: (b[0],b[-1]) for t,b in self.bars.items() if t%self.step == 0}
        return replay((marks,marks,rates or {},interval or 100*self.step),self.signals,self.spec,
                      self.spec.symbol, ({"last":self.bars},step,{}), 0, max(self.bars)+step, profile,
                      hold=2,terms=terms,references=refs)

    def test_engine_compounding_and_exact_reinvestment_after_losses(self):
        import whatif
        from ledger import FEE
        result = self.replay(rates={2*self.step:D(".001")})
        self.assertEqual(result["data_issues"], [])
        a,b,c,d = result["trade_ledger"]
        self.assertGreater(D(b["equity_before_usdt"]),200)
        self.assertLess(D(c["equity_before_usdt"]), D(b["equity_before_usdt"]))
        self.assertLess(D(d["equity_before_usdt"]), D(c["equity_before_usdt"]))
        self.assertLess(D(a["funding"]), 0)
        cash = D(200)
        for t in result["trade_ledger"]:
            self.assertEqual(D(t["equity_before_usdt"]), cash)
            self.assertLessEqual(D(t["initial_margin_usdt"])+D(t["entry_fee"]), cash)
            self.assertGreater((abs(D(t["signed_quantity"]))+self.spec.quantity_step)*D(t["entry"])*(D(".1")+FEE),cash)
            cash += D(t["net_usdt"])
        self.assertEqual(D(result["final_equity"]),cash)
        self.assertEqual(result["whatIf"], whatif.evaluate([t["net_usdt"] for t in (a,b,c,d)],self.profile["whatIf"]))
        original = self.replay(1, rates={2*self.step:D(".001")})
        for name in ("profit_factor", "max_drawdown_pct", "whatIf"):
            self.assertNotEqual(result[name], original[name])

    def test_same_curve_alternating_long_short_and_no_implicit_fallback(self):
        refs = {"BTCUSDT:long":{"leverage":5}, "BTCUSDT:short":{"leverage":10}}
        result = self.replay(refs=refs)
        self.assertEqual(result["data_issues"], [])
        self.assertEqual([t["native_fixed_pct"] for t in result["trade_ledger"]], [500,1000,500,1000])
        del refs["BTCUSDT:short"]
        missing = self.replay(refs=refs)
        self.assertEqual(missing["outcome"], "UNAVAILABLE")
        self.assertIn("missing_leverage:BTCUSDT:short", missing["data_issues"])

    def test_liquidation_has_priority_over_intrabar_tp_and_does_not_reopen(self):
        from research.tests.test_roi_policy import terms
        self.bars[self.step] = tuple(map(D, (100,110,75,100)))
        result = self.replay(terms=terms())
        first = result["trade_ledger"][0]
        self.assertEqual(first["exit_reason"], "liquidation")
        self.assertEqual(first["ambiguous_bars"], 1)
        self.assertEqual(result["liquidations"], 1)
        self.assertEqual(result["roi_statistics"]["takeProfits"], 0)
        self.assertEqual(self.replay(1)["liquidations"],0)
        self.bars[self.step] = tuple(map(D, (100,102,100,100)))
        self.bars[self.step*2] = tuple(map(D, (100,110,75,100)))
        profit = self.replay(terms=terms())["trade_ledger"][0]
        self.assertEqual(profit["exit_reason"], "take_profit")
        self.assertEqual(profit["roi"]["simulatedLeverage"],"10")
        self.assertEqual(D(profit["roi"]["initialMargin"]),D(profit["initial_margin_usdt"]))
        self.assertIsNone(profit["liquidation_price"])

    def test_missing_settlement_lots_and_future_suffix(self):
        self.assertIn("missing_expected_settlement",self.replay(interval=2*self.step)["data_issues"])
        before = self.replay()["trade_ledger"][0]
        self.bars[5*self.step] = tuple(map(D, (100,130,99,105)))
        result = self.replay()
        self.assertEqual(result["trade_ledger"][0],before)
        self.assertEqual(result["trade_ledger"][1]["exit_reason"],"liquidation")
        self.spec.minimum_notional = D(2001)
        self.assertEqual(self.replay()["trades"],0)

    def test_real_compiler_and_legacy_hash(self):
        from research.leverage_worker import prepare
        import prepare_research
        original = prepare_research.prepare(self.profile)
        profile = dict(self.profile)
        policy.ground(profile,dict(mode="fixed_leverage",multiplier=10))
        compiled = prepare(profile)
        self.assertEqual(compiled["model"]["ruleHash"],original["model"]["ruleHash"])
        self.assertNotEqual(compiled["model"]["modelsHash"],original["model"]["modelsHash"])
        self.assertEqual(compiled[policy.FIELD],policy.CAPABILITY)
        self.assertEqual(prepare(self.profile),original)

    def test_same_policy_compiles_on_independent_mss_and_sweep(self):
        from research.leverage_worker import prepare
        from research_profile import DEFAULT_PROFILE, MSS_DEFAULTS
        base = dict(DEFAULT_PROFILE,backtestSizing="available_equity")
        base.pop("fixedQuoteUsdt")
        for params in (base,dict(base,**MSS_DEFAULTS)):
            policy.ground(params,dict(mode="fixed_leverage",multiplier=5))
            result = prepare(params)
            self.assertEqual(result["profile"][policy.FIELD]["multiplier"],5)
            self.assertEqual(result["model"]["version"],"0.0.219")

    def test_minute_execution_clock(self):
        from research.tests.test_roi_policy import terms
        self.bars = {i*60000:(D(100),)*4 for i in range(150)}
        self.bars[self.step+60000] = tuple(map(D,(100,102,100,100)))
        self.signals = {0:1}
        result = self.replay(terms=terms(), step=60000)
        self.assertEqual(result["data_issues"],[])
        self.assertEqual(result["trade_ledger"][0]["exit_ms"],self.step+119999)
        self.assertEqual(result["execution_interval_ms"],60000)

    def test_factory_default_is_independent_of_paper_and_survives_resume(self):
        import campaign, paper_replay, roi_replay
        from research.worker import install_paper_default
        from research.tests.test_roi_policy import terms

        profile = dict(self.profile, fixedQuoteUsdt=900, paperExecution=dict(
            entryMode="market", exitMode="market", leverage=10, positionSizing="margin_per_slot"))
        profile.pop("backtestSizing")
        step = self.step
        end = 11 * step
        prices = {t: (D(100), D(100)) for t in range(0, end, step)}
        tape = {t: (D(100), D(102), D(99), D(100)) for t in prices}
        markets = prices, prices, {}, 1000 * step

        def simulate(*args, **kwargs):
            timer = paper_replay.simulate_paper(markets, {t:b[1:3] for t,b in tape.items()},
                {0:1}, self.spec, 0, end, profile=profile, hold=8)
            roi = roi_replay.replay(markets, {0:1}, self.spec, self.spec.symbol, terms(),
                ({"last":tape}, step, {}), 0, end, profile)
            return timer["trade_ledger"][0], roi["trade_ledger"][0]

        worker = SimpleNamespace(schedule=simulate, save=campaign.save, load=campaign.load)
        install_paper_default(worker)
        root = Path(self.enterContext(TemporaryDirectory()))
        def run(folder, rows):
            return worker.schedule(root, 1, None, {"research_profile":profile}, root,
                                   root/folder/"results", [], rows, None)

        previous = simulate()
        self.assertEqual(previous[1]["exit_reason"], "take_profit")
        self.assertEqual(run("legacy", [{}]), previous)
        for mode, limit in [("margin_per_slot", 40), ("fixed_notional", 200)]:
            profile["paperExecution"]["positionSizing"] = mode
            timer, roi = run(mode, [])
            self.assertEqual((timer, roi), run(mode, [{}]))
            for trade in (timer, roi):
                used = D(trade["entry"]) * D(trade["signed_quantity"]) + D(trade["entry_fee"])
                self.assertLessEqual(used, limit)
                self.assertGreater(used, D(limit) - D(".11"))
                self.assertEqual(trade["exit_reason"], "time")
            self.assertEqual(roi["target"], "115.05")
            self.assertEqual(profile["paperExecution"]["leverage"], 10)
        self.assertEqual(simulate()[1]["exit_reason"], "take_profit")

    def test_paper_and_timer_worker_dispatch(self):
        from research.leverage_worker import install_factory
        import ledger, paper_replay, roi_replay
        for module,name in ((ledger,"simulate"), (paper_replay,"simulate_paper"), (roi_replay,"replay")):
            self.enterContext(patch.object(module,name,getattr(module,name)))
        install_factory(Path(self.enterContext(TemporaryDirectory())))
        last = [dict(received_at_ms=100*self.step,response=dict(retCode=0,result=dict(symbol=self.spec.symbol,
                    category="linear",list=[[t,*map(str,b)] for t,b in self.bars.items()])))]
        marks = {t: (b[0],b[-1]) for t,b in self.bars.items()}
        markets = marks,marks,{},100*self.step
        def timer(profile):
            return ledger.simulate({"last":last},markets,self.signals,self.spec,2,0,18*self.step,
                                   profile=profile,use_available_equity=True)
        self.assertNotIn("backtest_leverage",timer(self.profile))
        policy.ground(self.profile,dict(mode="fixed_leverage", multiplier=10))
        self.assertEqual(timer(self.profile)["leverage_by_side"], {"long":10,"short":10})
        self.profile["paperExecution"] = dict(entryMode="market",exitMode="market",leverage=3)
        result = paper_replay.simulate_paper(markets,{t:b[1:3] for t,b in self.bars.items()},self.signals,self.spec,
                                             0,18*self.step,profile=self.profile,hold=2)
        self.assertEqual(result["trade_ledger"][0]["leverage"],10)
        self.assertEqual(self.profile["paperExecution"]["leverage"],3)
