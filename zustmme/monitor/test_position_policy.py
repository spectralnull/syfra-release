"""Two producers, real Paper ledger, isolated database, no market transport."""
from contextlib import closing
from decimal import Decimal as D
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import paper
import signal_outbox
import stop_and_reverse as sar
import position_policy as policy
import position_producers as producers
import research_profile as profiles

CUT = 1767225600000
STEP = 7200000
SYNTH = "two_hour_pulses@1.0.0"
SYMBOL = "BTCUSDT"
DEFAULTS = dict(profiles.OCC_DEFAULTS, preset=SYNTH, timeframe="2h", strategyParameters={"level": 7}, slippageBps=0)
SPEC = dict(symbol=SYMBOL, campaign_id="c", strategy_id="local", preset=SYNTH, sweep_minutes=120,
            hold_bars=None, exit_mode=policy.REVERSAL, entry_window_seconds=30, fee_bps=5.5,
            slippage_bps=0, quantity_step=".001", minimum_quantity=".001", minimum_notional_usdt="0",
            tick_size=".01", max_positions=1, paper_execution=DEFAULTS["paperExecution"])


class Stream:
    def __init__(self):
        self.events = []

    def observe(self, root, spec, wallet, cursor, end, clock, catalog):
        return [dict(e, received_ms=clock()) for e in self.events if cursor < e["bar_end"] <= end]


class PolicyTest(TestCase):
    def setUp(self):
        registration = producers.Producer("factory.stop_and_reverse", __name__, "local",
                                            (policy.VERSION,), DEFAULTS, "two_hour_pulses")
        self.enterContext(patch.dict(producers.PRODUCERS, {SYNTH: registration}))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.spec = dict(SPEC)
        self.stream = Stream()
        self.price, self.spread = 100, 0
        self.specs = [self.spec]
        self.init()

    def init(self, name="alpha", cursor=CUT):
        self.name = name
        self.file = self.root / (name + ".sqlite")
        with closing(sqlite3.connect(self.file)) as db, db:
            st = paper.ledger(db)
            st.update(cash="100", initial_balance="100", seen={sar.stream_key(s):cursor for s in self.specs})
            paper.save(db, st)

    def update(self, fn):
        with closing(sqlite3.connect(self.file)) as db, db:
            st = paper.ledger(db)
            fn(st)
            paper.save(db, st)

    def cycle(self, i, side=None, *, delay=500, blocked=False, fault=False, step=STEP, event=None):
        if side:
            self.stream.events.append(dict(side=side, event=event or str(i), bar_end=CUT+i*step))
        now = CUT+i*step+delay
        q = dict(at=now, event=now, last=str(self.price), mark=str(self.price),
                 bid=str(self.price), ask=str(self.price+self.spread), next_funding=now+86400000)
        feed = SimpleNamespace(local=self.stream, occ_history=self.stream)
        with closing(sqlite3.connect(self.file)) as db, patch.object(paper, "milliseconds", return_value=now), \
                patch.object(paper, "quote", return_value=q):
            signal_outbox.attach(db, self.root)
            errors = []
            self.state = sar.process(db, paper.ledger(db), paper, self.root, self.name, None, self.specs,
                 lambda s: producers.history(feed, s), lambda:None, lambda *_:not blocked, errors)
            self.assertEqual(bool(errors), fault, errors)
            self.fills = [json.loads(v) for v, in db.execute("SELECT value FROM fills ORDER BY id")]
            self.rows = [json.loads(v) for v, in db.execute("SELECT value FROM reversal_events ORDER BY rowid")]
            self.assertFalse(db.execute("SELECT 1 FROM live_signals.live_signal_events").fetchone())
            self.assertEqual(paper.ledger(db), self.state)
        return self.rows[-1]["reversal_reason"] if self.rows else None

    def test_second_producer_factory_and_paper(self):
        self.assertIs(sar.decide, policy.decide)
        self.assertIn(SYNTH, profiles.capabilities()["positionPolicies"][policy.REVERSAL]["strategies"])
        values = {**profiles.DEFAULT_PROFILE, **DEFAULTS}
        del values["fixedQuoteUsdt"]
        profile = profiles.normalize_profile(values)
        with self.assertRaises(ValueError):
            profiles.normalize_profile(dict(values, exitMode="opposite_signal"))
        with patch.object(sys, "path", sys.path+[str(Path(__file__).resolve().parents[1]/"factory")]):
            simulator = producers.factory(SYNTH)
        self.assertIs(simulator.decide, sar.decide)
        prices = {CUT+i*STEP:(D(100), D(100)) for i in range(5)}
        events = {CUT+i*STEP:(sign,str(i+1)) for i,sign in enumerate([1,1,-1,1])}
        contract = SimpleNamespace(symbol=SYMBOL, tick_size=D(".01"), quantity_step=D(".001"),
                                   minimum_quantity=D(".001"), minimum_notional=D(0))
        args = ((prices, prices, {CUT+4*STEP:D(0)}, 4*STEP), events, contract, CUT, CUT+5*STEP, STEP)
        ref = simulator.simulate(*args, profile)
        with self.assertRaisesRegex(ValueError, "liquidation"):
            simulator.simulate(*args, dict(profile, backtestLeverage=10))
        for i, side in enumerate(("long","long","short","long"), 1):
            self.cycle(i,side)
            self.cycle(i)
        self.assertEqual([f["action"] for f in self.fills], ["open","close","open","close","open"])
        self.assertEqual([r["reversal_reason"] for r in self.rows], ["opened","same_side","opened","opened"])
        self.assertEqual(self.state["positions"][SYMBOL]["side"], "long")
        self.assertEqual(D(self.state["cash"]), D(ref["final_equity"]))
        self.assertEqual(len(ref["fills"]), 5)
        for a,b in zip(ref["fills"], self.fills):
            self.assertEqual((a["leg"],abs(D(a["signed_quantity"])),D(a["price"]),D(a["fee_usdt"])),
                             (b["action"],D(b["quantity"]),D(b["price"]),D(b["fee_usdt"])))
        self.cycle(5, "short", event="1")
        self.assertEqual(len(self.fills), 5)

    def test_margin_is_independent(self):
        for leverage, first in ((1,D(".999")), (10,D("9.945"))):
            self.init(str(leverage))
            self.price = 100
            self.spec["paper_execution"] = dict(SPEC["paper_execution"], leverage=leverage)
            self.cycle(1,"long")
            self.price = 99
            self.cycle(2,"short")
            after = 100-first-first*199*D(".00055")
            second = (after / (99*(1/D(leverage)+D(".00055")))).quantize(D(".001"), rounding="ROUND_DOWN")
            self.assertEqual([D(f["quantity"]) for f in self.fills], [first,first,second])
            self.assertNotEqual(first, second)
            self.assertEqual(D(self.rows[-1]["legs"]["close"]["cash_usdt"]), after)
            self.assertEqual(D(self.state["cash"]), after-second*99*D(".00055"))

    def test_entry_refusal_preserves_exit(self):
        for reason in ("entry_window_expired", "spread_exceeds_limit", "insufficient_funds",
                       "quantity_below_minimum", "admission_blocked", "funding_pending"):
            with self.subTest(reason=reason):
                self.init(reason)
                self.spec.update(SPEC)
                self.spread = 0
                self.cycle(1,"long")
                if reason == "spread_exceeds_limit":
                    self.spread = 1
                if reason == "quantity_below_minimum":
                    self.spec["minimum_quantity"] = "2"
                if reason == "insufficient_funds":
                    self.spec["max_positions"] = 2
                    self.update(lambda s:s.update(pending_entries={"OTHER":{"reserved":"100"}}))
                if reason == "funding_pending":
                    self.update(lambda s:s.update(funding=[{}]))
                actual = self.cycle(2, "short", delay=30000 if reason=="entry_window_expired" else 29999,
                                    blocked=reason=="admission_blocked")
                self.assertEqual(actual, reason)
                self.assertFalse(self.state["positions"])
                self.assertEqual(list(self.rows[-1]["legs"]), ["close"])
                self.cycle(2,delay=30001)
                self.assertEqual(len(self.fills), 2)

    def test_partial_rejected_new_position_and_recovery(self):
        self.cycle(1,"long")
        self.update(lambda s:s["positions"][SYMBOL].update(working_exit="manual"))
        self.assertEqual(self.cycle(2,"short",fault=True), "partial_or_uncertain_close")
        self.assertEqual(len(self.fills), 1)
        self.update(lambda s:s["positions"][SYMBOL].pop("working_exit"))
        with patch.object(paper, "update_position", side_effect=ValueError("rejected")):
            self.assertEqual(self.cycle(2,fault=True), "reconcile_close")
        self.update(lambda s:s["positions"][SYMBOL].update(entry_order_id="another"))
        self.assertEqual(self.cycle(2), "position_changed")
        self.assertEqual(len(self.fills),1)
        self.spec.update(strategy_id="other")
        self.update(lambda s:s["seen"].update({sar.stream_key(self.spec):CUT+2*STEP}))
        self.cycle(3,"short")
        self.assertIn("other_position", [r["reversal_reason"] for r in self.rows])

    def test_restart_interrupted_open_and_missing_receipt(self):
        for missing in (True, False):
            self.init(str(missing))
            self.cycle(1,"long")
            with patch.object(paper,"enter",side_effect=RuntimeError("interrupt")):
                self.assertEqual(self.cycle(2,"short",fault=True), "reconcile_open")
            self.assertFalse(self.state["positions"])
            if missing:
                self.update(lambda s:s["last_exit"].clear())
            self.assertEqual(self.cycle(2), "missing_close_confirmation" if missing else "opened")
            self.cycle(2)
            self.assertEqual(len(self.fills), 2 if missing else 3)

    def test_newer_and_simultaneous_pulses(self):
        self.cycle(1,"long")
        with patch.object(paper, "update_position", side_effect=RuntimeError("pending")):
            self.cycle(2,"short",fault=True)
        self.assertEqual(self.cycle(3,"long"), "same_side")
        self.assertEqual(self.rows[-2]["reversal_reason"], "superseded")
        self.stream.events.append(dict(side="short",event="second",bar_end=CUT+4*STEP))
        self.cycle(4,"long")
        self.assertEqual([r["reversal_reason"] for r in self.rows[-2:]], ["conflicting_signals"]*2)
        self.assertEqual(len(self.fills), 1)

    def test_slot_wallet_and_symbol_scope(self):
        self.specs.append(dict(self.spec, symbol="ETHUSDT"))
        ids = set()
        for name in ("left","right"):
            self.specs.reverse()
            self.init(name)
            self.cycle(1,"long")
            self.assertEqual([f["symbol"] for f in self.fills], [SYMBOL])
            self.assertEqual(self.rows[-1]["reversal_reason"], "position_limit_reached")
            ids.update(r["entry_key"] for r in self.rows)
        self.assertEqual(len(ids), 4)

    def test_transaction_rollback_at_each_save(self):
        save = paper.save
        for n in (1,2,3):
            for after in (False,True):
                with self.subTest(n=n, after=after):
                    self.init(f"rollback{n}{after}")
                    self.cycle(1,"long")
                    calls = 0

                    def crash(db,state):
                        nonlocal calls
                        calls += 1
                        if calls != n or after:
                            save(db,state)
                        if calls == n:
                            raise RuntimeError("before commit")

                    with patch.object(paper, "save", side_effect=crash):
                        self.cycle(2,"short",fault=True)
                    self.assertEqual(len(self.fills), 2 if n==3 else 1)
                    self.assertEqual(self.state["seen"][sar.stream_key(self.spec)], CUT+(1 if n==1 else 2)*STEP)
                    self.cycle(2)
                    self.assertEqual(len(self.fills), 3)
                    self.assertEqual(self.state["positions"][SYMBOL]["side"],"short")

    def test_gap_real_quantinsight(self):
        import occ_market as market
        import occ_signal as occ
        step = 900000
        seed = [[CUT+i*step,100,100,100,100,1] for i in range(-15,0)]
        bars = [[CUT+i*step,100,max(100,c),min(100,c),c,1] for i,c in enumerate((101,97,105))]
        self.spec.update(preset=profiles.OCC_PRESET, sweep_minutes=15, history_start_ms=CUT-step*15,
                         history_end_ms=CUT, history_sha256="x", strategy_parameters={"ema_period":3},
                         rule_hash=occ.rule_hash())
        self.enterContext(patch.object(market,"verify_listing"))
        self.enterContext(patch.object(market,"factory_seed",return_value=(seed,CUT)))

        def replay():
            h = market.OccHistory(self.enterContext(closing(sqlite3.connect(":memory:"))))
            self.addCleanup(h.close)
            h.ensure = lambda *_:True
            h.rows = lambda sym,a,b,now:[(r,now) for r in bars if a<=r[0]<b]
            return h

        self.stream = replay()
        for i in (1,2,3):
            self.cycle(i, step=step)
        self.assertEqual(len(self.fills), 5)
        self.assertEqual([r["side"] for r in self.rows], ["long","short","long"])
        ids = [r["event"] for r in self.rows]
        for name, reason, count in (("flat","opened",1), ("held","same_side",1), ("late","entry_window_expired",0)):
            held = name == "held"
            self.init(name,CUT-step if held else CUT)
            if held:
                self.stream = Stream()
                self.cycle(0,"long",step=step)
            self.stream = replay()
            self.cycle(3,delay=31000 if name=="late" else 500,step=step)
            self.assertEqual(len(self.fills),count)
            self.assertEqual([r["event"] for r in self.rows[-3:]],ids)
            self.assertEqual([r["reversal_reason"] for r in self.rows[-3:]],["superseded","superseded",reason])
            self.assertEqual([r["bar_end"] for r in self.rows[-3:]],[CUT+i*step for i in (1,2,3)])
            self.assertTrue(all(r["recovered"] and r["received_ms"]>CUT+3*step for r in self.rows[-3:]))
            if name=="flat":
                self.assertEqual(self.fills[0]["at_ms"],CUT+3*step+500)

    def test_late_confirmation_observable_quote_and_expired_open(self):
        self.cycle(1,"long")
        self.update(lambda s:s["positions"][SYMBOL].update(closed_quantity="0.1"))
        self.assertEqual(self.cycle(2,"short",fault=True),"partial_or_uncertain_close")
        self.update(lambda s:s["positions"][SYMBOL].pop("closed_quantity"))
        self.assertEqual(self.cycle(2,delay=30000),"entry_window_expired")
        self.assertEqual(len(self.fills),2)
        self.assertEqual(self.rows[-1]["residual_qty"],"0")

    def test_pending_order_and_position_are_reread_under_lock(self):
        self.cycle(1,"long")
        original = sar.choose
        checks = []

        def detect_pause(db, state, intent, allowed, now):
            if not state["positions"]:
                checks.append(db.in_transaction)
                if db.in_transaction:
                    allowed = lambda *_: False
            return original(db, state, intent, allowed, now)

        with patch.object(sar,"choose",side_effect=detect_pause):
            self.assertEqual(self.cycle(2,"short"), "admission_blocked")
        self.assertEqual(checks, [False,True])
        self.assertFalse(self.state["positions"])
        self.assertEqual(len(self.fills),2)

    def test_recovery_pre_decision_bbo_and_old_pending_receipt(self):
        self.cycle(1,"long")
        book = sar.paper_orders.book

        def stale(q):
            q["event"] -= 1
            return book(q)

        with patch.object(sar.paper_orders,"book",side_effect=stale):
            self.assertEqual(self.cycle(2, "short", fault=True), "waiting_for_fresh_post_decision_quote")
        self.assertEqual(len(self.fills),1)
        with patch.object(paper,"enter",side_effect=RuntimeError("interrupt")):
            self.assertEqual(self.cycle(2, delay=800, fault=True), "reconcile_open")
        receipt = self.rows[-1]["legs"]["close"]["id"]

        def historical(s):
            intent = s["reversal_pending"][sar.stream_key(self.spec)]
            for k in ("position_policy","version","origin_side","origin","origin_qty","available_ms"):
                intent.pop(k)
            intent["legs"]["close"] = dict(id=receipt, executed_ms=s["last_exit"][SYMBOL])

        self.update(historical)
        self.assertEqual(self.cycle(2, delay=1500), "opened")
        self.assertEqual(len(self.fills),3)
        self.assertEqual(self.rows[-1]["legs"]["close"]["id"],receipt)
        self.assertEqual(self.rows[-1]["legs"]["close"]["quantity"],self.fills[1]["quantity"])

    def test_no_event_data_and_unsupported_producer(self):
        for status in ("no_signal","warming_up","data_unavailable"):
            self.assertEqual(policy.decide(None,"flat",status=status), policy.Decision("hold",status))
        self.assertEqual(policy.decide(None,"flat",pending=True).action,"wait")
        with self.assertRaisesRegex(ValueError,"invalid_confirmed_event"):
            policy.Event("local","v",SYMBOL,STEP,"long",CUT,CUT-1,CUT)
        self.spec["preset"] = profiles.MSS_PRESET
        self.cycle(1, "long",fault=True)
        self.assertFalse(self.fills)
        self.assertFalse(self.rows)
