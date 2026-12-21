import unittest
from types import SimpleNamespace
from validation.event_checks import protocol
from validation.event_market import minute_allowed
from validation.event_behavior import economic_rows, fixed_profiles, jaccard
from validation.event_stats import peers
from validation.experiment import Unsupported
from validation.opportunity import Bar, HOUR, combine, context, excursion, first_executable, normalize, observe, refine, units
from validation.opportunity_report import ledger
from validation.sweep_archive import ARCHIVE, Inconsistent
from validation.tests.test_core import example


class Opportunities(unittest.TestCase):
    def setUp(self):
        self.p = example("opportunities")
        self.bars = [Bar(0,10,100,102,99.4,101),Bar(10,20,101,101,99.5,99.8)]

    def test_no_executable_quote_before_availability(self):
        self.assertEqual(first_executable([10,20,30],11),20)
        self.assertEqual(first_executable([10,20,30],20),20)
        self.assertEqual(first_executable([10,20,30],20,1),30)
        self.assertIsNone(first_executable([10,20,30],31))
        with self.assertRaises(Inconsistent):
            first_executable([10],9,-1)

    def test_mfe_is_not_a_fill_and_ambiguity_survives(self):
        record = observe(self.bars,99,100,99.8,1,.01,2,dict(entryFill=100.1,net=-.4,exposure=100))
        self.assertAlmostEqual(record["mfe"]["pct"],2)
        self.assertAlmostEqual(record["mae"]["pct"],-.6)
        self.assertAlmostEqual(record["reference"]["bps"],-20)
        self.assertAlmostEqual(record["executable"]["bps"],-40)
        self.assertAlmostEqual(record["mfe"]["sigma"],2)
        self.assertAlmostEqual(record["mfe"]["risk"],1)
        self.assertAlmostEqual(record["giveback"]["pct"],2.2)
        self.assertAlmostEqual(record["recovery"]["pct"],.4)
        self.assertAlmostEqual(record["efficiency"],-.1)
        self.assertEqual(record["order"],"ambiguous")
        self.assertEqual(record["timeMae"],(0,10))
        self.assertGreater(record["theoretical"]["bps"],0)

    def test_finer_data_must_close_the_parent_and_keep_time_order(self):
        high_first = [Bar(0,5,100,102,100,101),Bar(5,10,101,101,99.4,101)]
        bars = refine(self.bars[0],high_first)
        self.assertEqual(excursion(bars,100,101,1)["order"],"favorable-first")
        self.assertEqual(excursion(bars,100,101,-1)["order"],"adverse-first")
        self.assertEqual(combine(bars),self.bars[0])
        with self.assertRaises(Inconsistent):
            refine(self.bars[0],high_first[:1])
        with self.assertRaises(Inconsistent):
            combine([high_first[0],self.bars[1]])

    def test_gap_at_exit_includes_only_the_opening_print(self):
        gap = excursion(self.bars,100,97,-1)
        self.assertEqual(gap["timeMfe"],(20,20))
        self.assertEqual(gap["order"],"adverse-first")
        self.assertIsNone(excursion([Bar(0,1,100,100,98,99)],100,99,1)["efficiency"])
        self.assertIsNone(units(.02,100)["risk"])
        with self.assertRaises(Inconsistent):
            units(.02,100,risk=0)

    def test_regime_prefix_frozen_liquidity_and_extension(self):
        conf = dict(self.p["protocol"]["regime"],trendBars=4,volBars=2,liquidityBars=4)
        data = [Bar(i,i+1,100+i,102+i,99+i,101+i,10 if i<5 else 25) for i in range(6)]
        regimes,sigma = context(data,6,conf,{"count":len})
        self.assertEqual((regimes["trend"],regimes["liquidity"],regimes["count"]),("up","high",6))
        self.assertEqual(context(data+[Bar(6,7,25,30,5,7,1)],6,conf,{"count":len}),(regimes,sigma))
        self.assertIsNone(context(self.bars,20,conf)[0]["liquidity"])
        self.assertEqual(context([Bar(i,i+1,10,10,10,10,1 if i==5 else 10)
                                  for i in range(6)],6,conf)[0]["liquidity"],"low")

    def test_normalization_uses_sums_and_zero_exposure_is_not_zero_return(self):
        events=[dict(entry=0,end=HOUR,quantity=2,buy=10,reference=2,net=1,turnover=42),
                dict(entry=2*HOUR,end=5*HOUR,quantity=3,buy=10,reference=1,net=0,turnover=61)]
        record=economic_rows(events)
        self.assertAlmostEqual(record["net"]["turnoverBps"],10000/103)
        self.assertAlmostEqual(record["net"]["exposureBps"],200)
        self.assertAlmostEqual(record["net"]["exposureHourBps"],10000/110)
        self.assertEqual(record["net"]["perHour"],.25)
        self.assertEqual(record["net"]["perTrade"],.5)
        self.assertAlmostEqual(record["breakEvenBps"],30000/103)
        self.assertIsNone(normalize(0,0,0,0,0,0,0)["net"]["perHour"])
        self.assertIsNone(normalize(1,-1,-2,12,6,1,6)["breakEvenBps"])

    def test_overlap_and_conflicts_preserve_signals(self):
        fill=dict(exposure=20,net=.1)
        triggers={"a":{(0,1):fill,(1,1):fill,(2,-1):fill,(3,-1):fill,(3,1):fill,(4,-1):fill,(6,-1):None}}
        signals,orders=fixed_profiles(triggers,["a"],2,1,"both")["a"]
        self.assertEqual(len(signals),7)
        self.assertEqual([x[0] for x in orders],[0,4])
        self.assertAlmostEqual(jaccard(8,9,8),8/9)
        self.assertIsNone(jaccard(0,0,0))

    def test_control_keeps_clock_side_and_horizon_and_excludes_self_from_strata(self):
        p = dict(days=6,blockDays=2)
        times = [i*48*HOUR+HOUR for i in range(3)]
        prices, contexts = {}, {}
        for i,t in enumerate(times):
            prices[t],prices[t+2*HOUR] = 100,101+i
            contexts[t] = (dict(trend="flat" if i<2 else "up",liquidity=None),None)
        tape = SimpleNamespace(start=0,step=HOUR,prices=prices)
        block,values,strata = peers(tape,times[1],-1,2,contexts,p)
        self.assertEqual(block,1)
        self.assertEqual([round(v) for v in values],[-100,-200,-300])
        self.assertAlmostEqual(strata["trend","flat"],-100)
        self.assertNotIn(("liquidity",None),strata)
        self.assertIsNone(peers(tape,times[2],1,2,contexts,p)[2]["trend","up"])

    def test_reader_rejects_changed_cashflow_or_reordered_extremes(self):
        x = dict(quantity=1,entryFill=100,exitFill=99.8,reference=-.2,exposure=100,
                 turnover=199.8,fees=.2,spread=0,rounding=0,slippage=0,funding=0,net=-.4)
        path = observe(self.bars,100,99.8,99.8,1,.01,None,x)
        ledger(path,100,1,20)
        for change in (dict(order="favorable-first"),dict(timeMae=[0,21]),dict(execution=dict(x,fees=0))):
            with self.assertRaises(Inconsistent):
                ledger(dict(path,**change),100,1,20)

    def test_budget_period_and_holdout_are_pinned(self):
        self.assertEqual(protocol(self.p)["comparisons"],234)
        for k,v in (("phase","confirmation"),("comparisons",1),("horizons",[8]),("endExclusive",1797206400000)):
            with self.assertRaises(Unsupported):
                protocol(dict(self.p,protocol=dict(self.p["protocol"],**{k:v})))
        self.assertFalse(minute_allowed(ARCHIVE/"minutes/../accounts.json"))
        self.assertTrue(minute_allowed(ARCHIVE/"minutes/WETUSDT-1796141700000.json.gz"))
