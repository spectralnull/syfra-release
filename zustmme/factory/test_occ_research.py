"""Offline oracle, public execution clock, multiprocessing and failure tests."""
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal as D
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import pandas as pd
import occ_signal as occ
from factory import stop_and_reverse as sar
from research_profile import DEFAULT_PROFILE, OCC_DEFAULTS, normalize_profile
from prepare_research import prepare

SPEC = SimpleNamespace(tick_size=D(".01"), quantity_step=D("1e-12"),
                       minimum_quantity=D("1e-12"), minimum_notional=D(0))
STEP = occ.STEP_MS


def profile(**opts):
    values = {**DEFAULT_PROFILE, **OCC_DEFAULTS, **opts}
    del values["fixedQuoteUsdt"]
    return normalize_profile(values)


def long_history(n):
    start = 1767225600000
    p = profile(strategyParameters={"ema_period": n})
    model = prepare(p)["model"]
    prefix = model["provenance"]["warmupBars"]
    rows = [[start+i*STEP, 100, 102, 98, 100 if i < 0 else 101 if i%4 < 2 else 99, 1]
            for i in range(-prefix, 96*90)]
    end = start + 96*90*STEP
    frame = occ.candle_frame(rows, start-prefix*STEP, end, end)
    _, events = occ.evaluate("BTCUSDT", n, frame, start)
    return os.getpid(), prefix, len(frame), len(events), next(iter(events.items()))


class OccResearch(TestCase):
    def setUp(self):
        self.start = 1767225600000
        self.data = {self.start+t*STEP: (D(100),D(100)) for t in range(5)}
        self.events = {self.start+i*STEP:(side, str(i)) for i,side in enumerate([1,1,-1,1,-1])}

    def simulate(self, *, spec=SPEC, rates=None):
        return sar.simulate((self.data,self.data,rates or {},32*STEP), self.events, spec,
                            self.start, self.start+5*STEP, STEP, profile())

    def test_reference_per_leg_and_native_divergence(self):
        root = Path(os.environ.get("QUANTINSIGHT_ROOT", Path.home()/"Projects/quantum/quantinsight"))
        import sys
        sys.path.insert(0,str(root))
        try:
            from scripts.occ_ema_example import fixture
        finally:
            sys.path.pop(0)
        oracle = json.loads(subprocess.check_output([sys.executable,"-B",str(root/"scripts/occ_ema_example.py"),
                                                   "--algomaker"],text=True))
        self.assertEqual(oracle["entry_diagnostic"]["first_different_entry"],2)
        _, frame = fixture()
        start = frame.index[15].value // 1_000_000
        from mm_engine.strategy.evaluator import compute_indicators
        with patch("mm_engine.strategy.evaluator.compute_indicators",wraps=compute_indicators) as real:
            _, events = occ.evaluate("BTCUSDT",3,frame,start)
            real.assert_called_once()
        data = {s.value//1_000_000:(D(str(r.open)),D(str(r.close))) for s,r in frame.iterrows()}
        result = sar.simulate((data,data,{},32*STEP),events,SPEC,start,max(data)+STEP,STEP,
                              profile(initialCapitalUsdt=1000,feeBps=10,slippageBps=0))
        self.assertEqual(result["trades"],2)
        self.assertGreater(D(result["open_position"]["qty"]),0)
        self.assertEqual([pd.Timestamp(f["at_ms"],unit="ms",tz="UTC").strftime("%H:%M") for f in result["fills"]],
                         ["04:00","04:45","04:45","05:00","05:00"])
        self.assertEqual([d["reason"] for d in result["decisions"]],
                         ["opened","same_side","opened","opened","no_next_open"])
        for ours, expected in zip(result["fills"],oracle["fills"],strict=True):
            meta = expected["metadata"]
            self.assertEqual(ours["trigger_event_id"],meta["trigger_event_id"])
            self.assertEqual(ours["at_ms"],int(pd.Timestamp(expected["time"]).timestamp()*1000))
            self.assertEqual(ours["leg"],"open" if expected["kind"]=="entry_fill" else "close")
            sign = 1 if (expected["side"]=="long") == (ours["leg"]=="open") else -1
            self.assertAlmostEqual(float(ours["signed_quantity"]),sign*meta["quantity"],places=10)
            self.assertAlmostEqual(float(ours["fee_usdt"]),meta["fee"],places=10)
            self.assertEqual(float(ours["price"]),float(expected["price"]))

    def test_worker_processes_and_immutable_oos(self):
        with ProcessPoolExecutor(2) as pool:
            a,b = pool.map(long_history,[726,1200])
        self.assertNotEqual(a[0],b[0])
        self.assertEqual(a[1:3],(3630,12270))
        self.assertEqual(b[1:3],(6000,14640))
        for run in (a,b):
            self.assertGreater(run[3],0)
            self.assertEqual(run[4][0],self.start)

    def test_costs_old_exposure_and_minimum(self):
        r = self.simulate(rates={self.start+3*STEP:D(".001")})
        self.assertEqual(len(r["funding_ledger"]),1)
        self.assertEqual(D(r["net_funding_usdt"]),-D(r["fills"][0]["signed_quantity"])*D(".1"))
        self.assertTrue(all(D(r[k])>0 for k in ("fees_usdt","slippage_usdt")))
        self.assertEqual(D(r["final_equity"]),100+D(r["realized_net_usdt"])+D(r["unrealized_usdt"]))
        self.data[self.start+3*STEP]=(D(30),D(30))
        spec=SimpleNamespace(**{**vars(SPEC),"minimum_notional":D(90)})
        r=self.simulate(spec=spec)
        self.assertEqual([f["leg"] for f in r["fills"]],["open","close"])
        self.assertEqual(r["decisions"][2]["reason"],"below_minimum_notional")
        self.assertIsNone(r["open_position"])
        self.data.pop(self.start+STEP)
        self.assertEqual(self.simulate()["outcome"],"UNAVAILABLE")

    def test_explicit_list_parameters_and_invalid_combinations(self):
        p=profile(strategyParameters={"ema_period":[1200,726,1200,1,2000]})
        self.assertEqual(prepare(p)["model"]["provenance"]["periods"],[1200,726,1,2000])
        for n in (None, [], 0, True, 1.5, 2001):
            with self.assertRaises(ValueError):
                profile(strategyParameters={"ema_period": n})
        for key,value in (("timeframe","2h"),("exitMode","T8"),("technicalSearch",{}),("feeBps",-1)):
            with self.assertRaises(ValueError):
                profile(**{key:value})

    def test_missing_adapter_corrupt_pulse_and_gap(self):
        rows = [[self.start+i*STEP,100,101,99,100 if i<15 else 101,1] for i in range(16)]
        end=self.start+len(rows)*STEP
        with self.assertRaisesRegex(ValueError,"contiguous"):
            occ.candle_frame(rows[1:],self.start,end,end)
        frame=occ.candle_frame(rows,self.start,end,end)
        with patch("quantinsight.strategies.open_close_cross_ema.algomaker.register_indicator",return_value=None):
            with self.assertRaisesRegex(ValueError,"unavailable"):
                prepare(profile())
            with self.assertRaisesRegex(ValueError,"unavailable"):
                occ.evaluate("BTCUSDT",3,frame,self.start)
        from mm_engine.strategy.evaluator import compute_indicators
        values=compute_indicators(frame,occ.native_strategy("BTCUSDT",3).indicators)["occ"]
        values.loc[frame.index[-1],"value"]=0
        with patch("mm_engine.strategy.evaluator.compute_indicators",return_value={"occ":values}):
            with self.assertRaisesRegex(ValueError,"first pulse mismatch"):
                occ.evaluate("BTCUSDT",3,frame,self.start)
