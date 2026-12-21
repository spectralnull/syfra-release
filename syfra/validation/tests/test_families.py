from copy import deepcopy
from decimal import Decimal as D
import unittest

from validation.discovery import ensure
from validation.family_checks import permitted, protocol, verify_fills
from validation.family_ledger import attribute, schedule, totals
from validation.family_sources import external, perturb
from validation.generalization import conditional_tail, diagnose, metric_study, search_summary
from validation.runner import HISTORY
from validation.sweep_archive import Inconsistent
from validation.tests.test_core import example


class FamilyStudy(unittest.TestCase):
    def setUp(self):
        self.doc = example("discovery")
        self.p = self.doc["protocol"]

    def test_frozen_search_cannot_claim_confirmation_or_hide_attempts(self):
        protocol(self.doc)
        for k, v in (("attempts", 3), ("draws", 7), ("comparisons", 1),
                     ("phase", "confirmation"), ("exits", [8]), ("confirmation", "consumed")):
            with self.assertRaises(Inconsistent):
                ensure(dict(self.p, **{k:v}))
        self.assertFalse(permitted(HISTORY/"families"/"accounts.json"))
        self.assertTrue(permitted(HISTORY/"families"/("0"*64+".json")))

    def test_waterfall_and_cost_ceiling(self):
        fill = attribute(*map(D, ["2","100","110","100.2","109.8","0.1","0.0002","0.23","-0.05"]))
        self.assertEqual([fill[k] for k in ("reference","spread","slippage","rounding","net")],
                         list(map(D, ["20","0.4","0.084","0.316","18.92"])))
        result = totals([fill])
        self.assertEqual(result["allInCost"], D("1.08"))
        self.assertEqual(result["breakEvenBps"], D("200000")/420)
        self.assertEqual(result["maxFeeBps"], D("191500")/420)
        self.assertIsNone(totals([])["netPerTrade"])
        loss = attribute(*map(D, ["1","110","100","110.2","99.8","0.1","0.0002","0.23","0.05"]))
        self.assertIsNone(totals([loss])["breakEvenBps"])

    def test_fill_integrity_and_cut(self):
        base = dict(asset="A",window=1,exit=8,identity="x")
        item = attribute(*map(D, ["2","100","110","100.2","109.8","0.1","0.0002","0.23","-0.05"]))
        unit = dict(base,start=0,available=86400000,end=2*86400000,training=totals([item]),result=totals([]))
        fill = dict(base,**item,stage="formation",entry=900000,end=8100000)
        verify_fills([unit],[fill],self.p)
        for edits in (dict(fees="1"),dict(end=86400000),dict(stage="test")):
            with self.assertRaises(Inconsistent):
                verify_fills([unit],[dict(fill,**edits)],self.p)

    def test_schedule_causal_nonoverlapping_flat_and_late_external_rejected(self):
        step = 900000
        rows = [dict(open=i*step,known=(i+1)*step,side=1) for i in (0,1,8,9,94,96,192)]
        signals = external(rows,0,192*step,step)
        base = schedule(signals,0,192*step,step,8)
        self.assertEqual(base,[step,10*step,97*step])
        self.assertEqual(schedule(signals,0,96*step,step,8),base[:2])
        self.assertEqual(schedule(signals,0,96*step,step,8,1),[2*step,11*step])
        for offset in (-1,1):
            with self.assertRaises(Inconsistent):
                external([dict(rows[0],known=step+offset)],0,96*step,step)

    def test_domain_specific_perturbations_keep_baseline_intact(self):
        for key, rule in self.p["families"].items():
            lo = rule["period"][0] if rule["period"] else None
            spec = dict(code=rule["code"],period=lo,level=rule["level"][0],hold=8,quote=20)
            saved = deepcopy(spec)
            trials = list(perturb(spec,rule,self.p["sensitivity"]))
            self.assertEqual(spec,saved)
            self.assertEqual(sum(k=="period" for k,_,_ in trials),int(lo is not None))
            self.assertEqual({s["quote"] for k,_,s in trials if k=="riskPercent"},{18,22})
            self.assertEqual({s["hold"] for k,_,s in trials if k=="exit"},{7,9})
            if key=="structure":
                self.assertTrue(all(s["level"]>=0 and s["period"] is None for _,_,s in trials))

    def test_random_control_respects_ties_and_multiple_testing(self):
        observations = [dict(result=dict(net="1"))]
        samples = [dict(samples=[[0,0]]*998+[[0,1]])]
        result = conditional_tail(observations,samples,"net",self.p)
        self.assertEqual(result["upper"],.002)
        self.assertEqual(result["adjusted"],.06)
        with self.assertRaises(Inconsistent):
            conditional_tail(observations,[], "net", self.p)

    def test_six_diagnostic_classes(self):
        cases = [(-1,-1,-2,True,False),(-1,2,-1,True,False),(1,1,-1,True,False),
                 (2,2,1,True,False),(2,2,1,True,True),(2,2,1,False,True)]
        self.assertEqual([diagnose(*c) for c in cases],["no-gross","costs","not-persistent",
                                                        "positive-unselected","preliminary","insufficient"])

    def test_future_changes_cannot_move_selected_ids(self):
        cards = []
        for w in [1,2,3]:
            for i in range(4):
                cards.append(dict(identity=str(i),window=w,asset="A",exit=8,family="external",
                                  start=10*w-10,available=10*w,end=10*w+10,approved=i>1,
                                  metrics=dict(stability=i,sensitivity=4-i),
                                  result=dict(net=str(i-1),fees="1",funding="0",trades=1)))
        first = metric_study(cards,self.p,lambda r:None)
        cards[-1]["result"]["net"] = "-500"
        second = metric_study(cards,self.p,lambda r:None)
        for key in ("factory","stability","sensitivity"):
            self.assertEqual(first[1][key]["selectionHash"],second[1][key]["selectionHash"])
            self.assertNotEqual(first[1][key]["net"],second[1][key]["net"])
        self.assertEqual(first[0]["stability"]["net"],[1,1,1])
        for card in cards:
            card["approved"] = False
        self.assertIsNone(metric_study(cards,self.p,lambda r:None)[1]["factory"]["lift"])

    def test_attempts_including_failures_count_before_selection(self):
        p = dict(self.p, methods=["grid"], prefixes=[1,3], assets=["A"], windows=[1], exits=[8])
        locks = [dict(method="grid",attempts=n,distinct=0) for n in [1,3]]
        result = search_summary(locks,{},p,lambda r:None)
        self.assertEqual([r["distinct"] for r in result],[0,0])
        self.assertIsNone(result[1]["test"])
        self.assertEqual(result[1]["covered"],0)
        with self.assertRaises(Inconsistent):
            search_summary(locks[:1],{},p,lambda r:None)
