import json
import unittest
from decimal import Decimal as D
from unittest.mock import patch

from execution import engine, sweep_bracket
from execution.store import ExecutionError, open_ledger, validate_policy
from execution.tests import test_engine, test_venues


class SweepVenue(test_engine.SimulatedVenue):
    def __init__(self, clock):
        super().__init__(clock)
        self.listed = {"BTCUSDT": "BTCUSDT"}
        self.stop = None
        self.target = "0"
        self.last = D("100")
        self.sets = []
        self.native = {}

    def place(self, *args, sweep_stop=None, **kwargs):
        if not args[5]:
            assert sweep_stop is not None, "opening order sent without a stop"
            self.stop = sweep_stop
        return super().place(*args, **kwargs)

    def set_sweep_bracket(self, symbol, stop, target):
        self.sets.append((symbol, stop, target))
        self.stop, self.target = str(stop), str(target)

    def sweep_last_price(self, symbol):
        return self.last

    def sweep_exit_order(self, symbol, native_id):
        return self.native.get(native_id)

    def account(self, symbols):
        snap = super().account(symbols)
        snap["positions"] = [{**p, "avgEntryPrice": getattr(self, "average", "100"),
                               "stopLoss": self.stop, "takeProfit": self.target} for p in self.positions]
        return snap


class SweepTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(test_engine.CFG, venue="bybit", environment="mainnet"))
        self.sim = s = test_engine.EngineTest()
        s.setUp()
        self.addCleanup(s.doCleanups)
        self.v = s.v = SweepVenue(lambda: s.t)
        s.connect_arm()
        s.db.execute("UPDATE accounts SET policy=json_set(policy,'$.exitMode',?)", (sweep_bracket.MODE,))

    def signal(self, side="long", stop="99"):
        s = self.sim
        s.add_signal(side=side)
        raw = json.loads(s.src.execute("SELECT payload FROM live_signal_events").fetchone()[0])
        raw.update(exit_mode=sweep_bracket.MODE, sweep_stop_price=stop)
        raw["eligible_strategies"] = [dict(raw["eligible_strategies"][0], exit_mode=sweep_bracket.MODE,
                                             hold_bars=None)]
        with s.src:
            s.src.execute("UPDATE live_signal_events SET payload=?", (json.dumps(raw),))
        return s.cycle()

    def open(self, **kw):
        view = self.signal(**kw)
        self.assertEqual(len(self.v.calls), 1, (view["error"], view["activity"]))
        self.client = self.v.calls[0][4]
        qty = self.v.calls[0][2]
        self.assertEqual(self.sim.db.execute("SELECT due FROM orders").fetchone()[0], 0)
        return qty

    def native_exit(self, qty, kind):
        v, s = self.v, self.sim
        buy = v.calls[0][1] == "buy"
        trigger = v.stop if kind == "StopLoss" else v.target
        close = dict(symbol="BTCUSDT", side="sell" if buy else "buy", reduceOnly=True, positionIdx=0,
                     triggerBy="LastPrice", stopOrderType=kind, triggerPrice=trigger)
        v.native["bybit-child"] = close
        remaining = v.positions[0]["quantity"] - qty
        v.positions = [{**v.positions[0], "quantity": remaining}] if remaining else []
        v.executions.append({**v.executions[0], "side": close["side"], "qty": qty, "price": trigger,
                             "time": s.t, "id": "exit-" + str(len(v.executions)), "orderId": "bybit-child"})

    def test_partial_ioc_final_vwap_fixed_beyond_sixteen_bars_then_two_native_fills(self):
        v, s = self.v, self.sim
        qty = self.open()
        self.assertEqual(v.stop, "99")
        v.fill(self.client, qty / 4, "partial")
        v.executions[-1]["price"] = v.average = "100.01"
        self.assertIn("final fills", s.cycle()["error"])
        self.assertFalse(v.sets)
        v.fill(self.client, qty / 4, "cancelled")
        v.executions[-1]["price"] = "100.02"
        v.average = "100.015"
        s.cycle()
        self.assertEqual(v.sets, [("BTCUSDT", D(99), D("103.06"))])
        s.db.close()
        s.db = open_ledger(s.root / "live")
        s.t += 17 * test_engine.BAR
        s.beat()
        self.assertIsNone(s.cycle()["error"])
        self.assertEqual((len(v.calls), len(v.sets)), (1, 1))
        self.native_exit(qty / 4, "TakeProfit")
        self.assertIsNone(s.cycle()["error"])
        self.assertEqual(engine.attributed(s.db, "desk")[self.client]["net"], qty / 4)
        self.native_exit(qty / 4, "TakeProfit")
        self.assertIsNone(s.cycle()["error"])
        self.assertFalse(engine.attributed(s.db, "desk"))
        self.assertEqual(s.db.execute("SELECT count(*) FROM external_close_fills").fetchone()[0], 2)

    def test_custom_gtc_target_keeps_native_stop_and_retires_after_stop_fill(self):
        qty = self.open()
        db, v = self.sim.db, self.v
        db.execute("INSERT INTO monitor_order_methods(entry,methods,signal_deadline) VALUES(?,?,?)", (self.client, json.dumps({
            "entry": {"mode": "ioc"}, "exit": {"mode": "limit_gtc"}}), self.sim.t + 30_000))
        v.fill(self.client, qty, "filled")
        self.sim.cycle()
        self.assertEqual(len(v.calls), 2)
        sym, side, size, price, client, reduce = v.calls[-1]
        self.assertEqual((sym, side, size, price, reduce), ("BTCUSDT", "sell", qty, D("103"), True))
        self.assertEqual(v.orders[client]["timeInForce"], "GTC")
        v.orders[client].update(reduceOnly=True, orderType="Limit")
        self.assertEqual((v.stop, v.target), ("99", "0"))
        self.assertIsNone(self.sim.cycle()["error"])
        self.native_exit(qty, "StopLoss")
        self.sim.cycle()
        self.assertEqual(v.cancellations, [(sym, client)])
        self.assertIsNone(self.sim.cycle()["error"])
        self.assertFalse(engine.attributed(db, "desk"))

    def test_native_stop_after_partial_gtc_retires_resting_entry_balance(self):
        qty = self.open()
        db, v = self.sim.db, self.v
        db.execute("INSERT INTO monitor_order_methods(entry,methods,signal_deadline) VALUES(?,?,?)", (
            self.client, json.dumps({"entry": {"mode": "limit_gtc"}, "exit": {"mode": "ioc"}}), self.sim.t + 30000))
        v.orders[self.client]["timeInForce"] = "GTC"
        v.fill(self.client, qty / 2, "partial")
        self.assertIsNone(self.sim.cycle()["error"])
        self.native_exit(qty / 2, "StopLoss")
        self.sim.cycle()
        self.assertEqual(v.cancellations, [("BTCUSDT", self.client)])
        self.assertFalse(engine.attributed(db, "desk"))
        self.assertEqual(len(v.calls), 1)

    def test_stop_triggered_same_millisecond_before_first_reconcile_releases_slot(self):
        qty = self.open(side="short", stop="102")
        self.v.fill(self.client, qty, "filled")
        self.native_exit(qty, "StopLoss")
        self.assertIsNone(self.sim.cycle()["error"])
        self.assertFalse(engine.attributed(self.sim.db, "desk"))
        self.assertEqual(self.v.sets, [])

    def test_ack_lost_after_pair_update_is_recovered_without_second_entry_or_tp(self):
        qty = self.open(side="short", stop="102")
        self.v.fill(self.client, qty, "filled")
        original = self.v.set_sweep_bracket
        def timeout(*args):
            original(*args)
            raise TimeoutError("unknown result")
        with patch.object(self.v, "set_sweep_bracket", side_effect=timeout):
            self.assertTrue(self.sim.cycle()["error"])
        self.assertIsNone(self.sim.cycle()["error"])
        self.assertEqual(self.v.sets, [("BTCUSDT", D(102), D(94))])
        self.assertEqual(len(self.v.calls), 1)

    def test_crossed_target_emits_one_reduce_only_exit_with_no_new_entry(self):
        qty = self.open()
        self.v.fill(self.client, qty, "filled")
        self.v.last = D("104")
        self.sim.cycle()
        self.sim.cycle()
        self.assertEqual([c[5] for c in self.v.calls], [False, True])
        self.assertFalse(self.v.sets)
        self.assertEqual(self.v.calls[-1][2], qty)

    def test_unauthorized_receipt_and_invalid_stops_fail_closed(self):
        self.sim.db.execute("UPDATE accounts SET policy=json_remove(policy,'$.exitMode')")
        self.assertIn("authorized execution policy", self.signal()["activity"][0]["reason"])
        self.assertEqual(self.v.calls, [])
        for price in (0, 100, 101):
            with self.assertRaises(ExecutionError):
                sweep_bracket.target_price(100, price, True, ".01")
        self.assertEqual(sweep_bracket.target_price("100.012", 99, True, ".01"), D("103.05"))
        self.assertEqual(sweep_bracket.target_price("100.012", 102, False, ".01"), D("94.04"))

    def test_native_wire_stop_attached_and_full_pair_bound_to_last(self):
        responses = {("POST","/v5/order/create"): {"orderId": "123", "orderLinkId": test_venues.CLIENT},
                     ("POST","/v5/position/trading-stop"): {}}
        venue, wire = test_venues.Adapters().venue("bybit", responses, write=True)
        venue.place("BTCUSDT", "buy", D(".001"), D("100"), test_venues.CLIENT, False, sweep_stop="99")
        venue.set_sweep_bracket("BTCUSDT", D("99"), D("103"))
        a, b = [json.loads(v[-1]) for v in wire.calls]
        self.assertEqual((a["stopLoss"], a["slTriggerBy"], a["orderType"], a["timeInForce"]),
                         ("99", "LastPrice", "Limit", "IOC"))
        self.assertNotIn("takeProfit", a)
        self.assertEqual((b["takeProfit"], b["stopLoss"], b["tpTriggerBy"], b["slTriggerBy"],
                          b["positionIdx"], b["tpslMode"]), ("103","99","LastPrice","LastPrice",0,"Full"))
        for venue, extra in (("bingx", {"bingxEntryMode": "passive_gtc_chase"}), ("bybit", {"bybitEntryMode": "market"})):
            with self.assertRaises(ExecutionError):
                validate_policy({**test_engine.POLICY, "exitMode": sweep_bracket.MODE, **extra}, venue=venue)
