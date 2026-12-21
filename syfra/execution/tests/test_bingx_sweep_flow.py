import json
import unittest
from decimal import Decimal as D

from execution import engine
from execution.store import open_ledger
from execution.tests import test_engine


class SweepExchange(test_engine.SimulatedVenue):
    def __init__(self, clock):
        super().__init__(clock)
        self.average = '100'
        self.last = D('100')
        self.stop = None
        self.snapshot_stop = True

    def place(self, *args, sweep_stop=None, **kwargs):
        sym, side, _, price, client, reduce = args
        if not reduce:
            assert sweep_stop is not None and kwargs.get("entry_expires_at") is not None
        timeout = self.fail_after_send
        self.fail_after_send = False
        native = super().place(*args, **kwargs)
        order = self.orders[client]
        order.update(orderType="LIMIT" if price is not None else "MARKET", price=price, reduceOnly=reduce,
                     positionId="45", createdMs=self.clock(), positionSide="BOTH")
        if not reduce:
            order["stopLoss"] = {"stopPrice": sweep_stop}
            self.stop = dict(symbol=sym, side="sell" if side == "buy" else "buy", orderId="stop-1",
                             clientId=client, stopPrice=D(sweep_stop), filledQty=D(0), quantity=args[2], createdMs=self.clock(),
                             orderType="STOP_MARKET", positionId="45", positionSide="BOTH", closePosition=False,
                             workingType="CONTRACT_PRICE", reduceOnly=True, status="open")
        if timeout:
            raise TimeoutError("post accepted; response unavailable")
        return native

    def account(self, symbols):
        snap = super().account(symbols)
        snap["positions"] = [dict(p, avgEntryPrice=self.average, positionId="45") for p in snap["positions"]]
        if self.snapshot_stop and self.stop and self.executions and self.stop["status"] in ("partial", "open"):
            snap["openOrders"].append(self.stop)
        return snap

    def sweep_last_price(self, sym):
        return self.last

    def sweep_exit_order(self, sym, native):
        assert sym == self.stop["symbol"] and str(native) == self.stop["orderId"]
        return self.stop

    def cancel_by_id(self, symbol, native):
        self.cancellations.append((symbol, native))
        if self.stop and native == self.stop["orderId"]:
            self.stop["status"] = "cancelled"
        else:
            order = next(o for o in self.orders.values() if o["orderId"] == native and o["symbol"] == symbol)
            order["status"] = "cancelled"

    def stop_fill(self, qty, status):
        sym = self.stop["symbol"]
        net = self.positions[0]["quantity"] - qty
        self.positions = [dict(self.positions[0], quantity=net)] if net else []
        self.executions.append(dict(self.executions[0], id="s" + str(len(self.executions)), orderId=self.stop["orderId"],
                                    qty=qty, side=self.stop["side"], price=self.stop["stopPrice"], time=self.clock()))
        self.stop["status"] = status
        self.stop["filledQty"] += qty


class BingXSweep(unittest.TestCase):
    def setUp(self):
        self.s = s = test_engine.EngineTest()
        s.setUp()
        self.addCleanup(s.doCleanups)
        self.v = s.v = SweepExchange(lambda: s.t)
        s.connect_arm()
        s.db.execute("UPDATE accounts SET policy=json_set(policy,'$.exitMode','sweep_wick_3r')")

    def signal(self, stop="99", side="long", mode="market"):
        s = self.s
        if mode:
            s.db.execute("UPDATE accounts SET policy=json_set(policy,'$.bingxEntryMode',?)", (mode,))
        s.add_signal(side=side)
        raw = json.loads(s.src.execute("SELECT payload FROM live_signal_events").fetchone()[0])
        raw.update(exit_mode="sweep_wick_3r", sweep_stop_price=stop)
        raw["eligible_strategies"] = [dict(raw["eligible_strategies"][0], exit_mode="sweep_wick_3r", hold_bars=None)]
        with s.src:
            s.src.execute("UPDATE live_signal_events SET payload=?", (json.dumps(raw),))
        return s.cycle()

    def open(self, **kwargs):
        state = self.signal(**kwargs)
        self.assertEqual(len(self.v.calls), 1, (state["error"], state["activity"]))
        self.entry = self.v.calls[0][4]
        self.qty = self.v.calls[0][2]
        return self.entry

    def test_fok_entry_with_wick_creates_one_stop_and_one_reduce_only_target(self):
        self.open(mode="fok")
        self.assertEqual(self.v.orders[self.entry]["timeInForce"], "FOK")
        self.v.fill(self.entry, self.qty, "filled")
        self.assertIn("Awaiting BingX confirmation", self.s.cycle()["error"])
        self.assertIsNone(self.s.cycle()["error"])
        self.assertEqual(self.v.stop["stopPrice"], D(99))
        self.assertEqual(len(self.v.calls), 2)
        self.assertEqual(self.v.calls[-1][3], D(103))
        self.assertTrue(self.v.calls[-1][-1])

    def test_gtc_entry_with_wick_and_partial_fill_preserves_stop_at_expiry(self):
        self.open(mode="limit_gtc")
        s, v = self.s, self.v
        self.assertEqual(v.orders[self.entry]["timeInForce"], "GTC")
        v.fill(self.entry, self.qty / 2, "partial")
        v.stop["quantity"] = self.qty / 2
        s.cycle()
        self.assertEqual(len(v.calls), 1)
        s.t = s.db.execute("SELECT expires FROM monitor_chase_plans").fetchone()[0]
        s.beat()
        s.cycle()
        state = s.cycle()
        self.assertIsNone(state["error"])
        self.assertEqual((v.stop["status"], v.stop["stopPrice"]), ("open", D(99)))
        self.assertEqual(v.orders[self.entry]["status"], "cancelled")
        self.assertEqual(len(v.calls), 2)
        self.assertEqual(v.calls[-1][2:4], (self.qty / 2, D(103)))
        self.assertTrue(v.calls[-1][-1])

    def test_ioc_partial_then_terminal_fill_restart_target_vwap_and_cancel_stop_on_flat(self):
        self.open(mode=None)
        s, v = self.s, self.v
        self.assertIsNotNone(v.calls[0][3])
        v.fill(self.entry, self.qty / 4, "partial")
        self.assertIn("final entry fills", s.cycle()["error"])
        self.assertEqual(len(v.calls), 1)
        v.fill(self.entry, self.qty / 4, "cancelled")
        v.executions[-1]["price"] = "100.02"
        v.average = "100.01"
        s.cycle()
        self.assertEqual(len(v.calls), 2)
        price, target, reduce = v.calls[1][3:]
        self.assertEqual((price, reduce, v.orders[target]["timeInForce"]), (D("103.04"), True, "GTC"))
        s.db.close()
        s.db = open_ledger(s.root / "live")
        s.t += 17 * test_engine.BAR
        s.beat()
        self.assertIsNone(s.cycle()["error"])
        self.assertEqual(len(v.calls), 2)
        v.fill(target, self.qty / 4, "partial")
        self.assertIsNone(s.cycle()["error"])
        self.assertEqual(v.cancellations, [])
        v.fill(target, self.qty / 4, "filled")
        s.cycle()
        self.assertEqual(v.cancellations, [("BTC-USDT", "stop-1")])
        self.assertIsNone(s.cycle()["error"])
        self.assertEqual(len(v.calls), 2)
        self.assertFalse(engine.attributed(s.db, "desk"))

    def test_configured_ioc_at_target_expires_once_and_preserves_bingx_stop(self):
        self.open()
        s, v = self.s, self.v
        s.db.execute("INSERT INTO monitor_order_methods(entry,methods,signal_deadline) VALUES(?,?,?)", (self.entry, json.dumps({
            "entry": {"mode": "market"}, "exit": {"mode": "ioc"}}), s.t + 30_000))
        v.fill(self.entry, self.qty, "filled")
        self.assertIsNone(s.cycle()["error"])
        self.assertEqual(len(v.calls), 1)
        v.last = D("104")
        s.cycle()
        self.assertEqual(len(v.calls), 1)
        self.assertIsNone(s.db.execute("SELECT 1 FROM monitor_exit_plans").fetchone())
        v.book = lambda _symbol: {"time": s.t, "receivedAt": s.t,
                                  "bids": [(D("103"), D(10))], "asks": [(D("103.05"), D(10))]}
        s.cycle()
        self.assertEqual(len(v.calls), 2)
        sym, side, qty, price, client, reduce = v.calls[-1]
        self.assertEqual((sym, side, qty, price, reduce), ("BTC-USDT", "sell", self.qty, D("103"), True))
        self.assertEqual(v.orders[client]["timeInForce"], "IOC")
        v.orders[client]["status"] = "cancelled"
        self.assertIsNone(s.cycle()["error"])
        self.assertIsNone(s.cycle()["error"])
        self.assertEqual(len(v.calls), 2)
        self.assertEqual(v.stop["status"], "open")
        self.assertEqual(engine.attributed(s.db, "desk")[self.entry]["net"], self.qty)

    def test_market_short_stop_fills_and_cancels_only_confirmed_target(self):
        self.open(side="short", stop="102")
        s, v = self.s, self.v
        self.assertIsNone(v.calls[0][3])
        v.fill(self.entry, self.qty, "filled")
        v.executions[-1]["price"] = v.average = "100.25"
        s.cycle()
        self.assertEqual(v.calls[-1][3], D("95"))
        target = v.orders[v.calls[-1][4]]
        self.assertIsNone(s.cycle()["error"])
        v.stop_fill(self.qty, "filled")
        s.cycle()
        self.assertEqual(v.cancellations, [("BTC-USDT", target["orderId"])])
        self.assertIsNone(s.cycle()["error"])
        self.assertFalse(engine.attributed(s.db, "desk"))

    def test_same_millisecond_stop_before_first_target_confirmation(self):
        self.open()
        self.v.fill(self.entry, self.qty, "filled")
        self.v.stop_fill(self.qty, "filled")
        self.assertIsNone(self.s.cycle()["error"])
        self.assertEqual(len(self.v.calls), 1)
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM external_close_fills").fetchone()[0], 1)

    def test_archived_stop_with_two_distinct_triggered_order_ids(self):
        self.open()
        s, v = self.s, self.v
        v.fill(self.entry, self.qty, "filled")
        s.cycle()
        v.stop_fill(self.qty / 2, "partial")
        v.executions[-1]["orderId"] = "market-fill-a"
        v.stop_fill(self.qty / 2, "filled")
        v.executions[-1]["orderId"] = "market-fill-b"
        original = v.sweep_exit_order
        v.sweep_exit_order = lambda sym, native: original(sym, "stop-1") if native.startswith("market-fill") else original(sym, native)
        s.cycle()
        self.assertEqual(s.db.execute("SELECT count(*) FROM external_close_fills").fetchone()[0], 2)
        self.assertFalse(engine.attributed(s.db, "desk"))
        self.assertEqual(len(v.calls), 2)

    def test_external_order_at_same_stop_and_different_position_does_not_authorize_new_order(self):
        self.open()
        self.v.fill(self.entry, self.qty, "filled")
        self.v.stop["positionId"] = "another-position"
        self.assertIn("unrecognized order", self.s.cycle()["error"])
        self.assertEqual(len(self.v.calls), 1)
        self.assertFalse(self.v.cancellations)

    def test_tagged_external_stop_on_same_position_is_not_adopted(self):
        self.open()
        self.v.fill(self.entry, self.qty, "filled")
        self.v.stop["clientId"] = "other-strategy"
        self.assertIn("unrecognized order", self.s.cycle()["error"])
        self.assertFalse(self.v.cancellations)
        self.assertIsNone(self.s.db.execute("SELECT stop_id FROM bingx_sweep_protection").fetchone()[0])

    def test_linked_native_stop_with_parent_tag_does_not_suspend_the_account(self):
        self.open()
        self.v.fill(self.entry, self.qty, "filled")
        self.v.stop["clientId"] = self.entry
        self.s.cycle()
        self.assertIsNone(self.s.cycle()["error"])

    def test_untagged_coverage_without_position_ids_can_protect_but_never_cancel(self):
        self.open()
        s, v = self.s, self.v
        v.fill(self.entry, self.qty, "filled")
        v.stop["positionId"] = None
        v.stop["clientId"] = ""
        v.orders[self.entry]["positionId"] = None
        s.cycle()
        self.assertEqual(v.calls[-1][3], D("103"))
        self.assertIsNone(s.cycle()["error"])
        self.assertIsNone(s.db.execute("SELECT stop_id FROM bingx_sweep_protection").fetchone()[0])
        v.fill(v.calls[1][4], self.qty, "filled")
        self.assertIsNone(s.cycle()["error"])
        self.assertFalse(v.cancellations)
        self.assertIsNone(s.db.execute("SELECT retired FROM bingx_sweep_protection").fetchone()[0])
        v.stop["status"] = "cancelled"
        self.assertIsNone(s.cycle()["error"])
        self.assertIsNotNone(s.db.execute("SELECT retired FROM bingx_sweep_protection").fetchone()[0])

    def test_anonymous_same_position_stop_fill_reduces_lot_without_granting_cancellation(self):
        self.open()
        s, v = self.s, self.v
        v.fill(self.entry, self.qty, "filled")
        v.stop["clientId"] = ""
        s.cycle()
        v.stop_fill(self.qty / 2, "partial")
        s.cycle()
        self.assertEqual(engine.attributed(s.db, "desk")[self.entry]["net"], self.qty / 2)
        self.assertIsNone(s.db.execute("SELECT stop_id FROM bingx_sweep_protection").fetchone()[0])
        self.assertEqual(v.stop["status"], "partial")
        self.assertNotIn(("BTC-USDT", v.stop["orderId"]), v.cancellations)

    def test_stop_id_carried_only_by_entry_ack_is_recovered_on_restart(self):
        from execution.bingx import BingXSweepReceipt
        place = self.v.place
        def ack(*args, **kwargs):
            raw = place(*args, **kwargs)
            return raw if args[5] else BingXSweepReceipt(raw, "stop-1", None)
        self.v.place = ack
        self.open()
        self.s.db.close()
        self.s.db = open_ledger(self.s.root / "live")
        self.v.orders[self.entry]["stopLoss"] = None
        self.v.stop["positionId"] = None
        self.v.fill(self.entry, self.qty, "filled")
        self.s.cycle()
        self.assertEqual(self.v.calls[-1][3], D("103"))
        self.v.fill(self.v.calls[1][4], self.qty, "filled")
        self.s.cycle()
        self.assertEqual(self.v.cancellations, [("BTC-USDT", "stop-1")])

    def test_signal_stop_must_be_representable_on_the_bingx_tick(self):
        state = self.signal(stop="99.001")
        self.assertIn("off the bingx price grid", state["activity"][0]["reason"])
        self.assertFalse(self.v.calls)

    def test_market_preflight_caps_quantity_at_reported_market_maximum(self):
        instrument = self.v.instrument
        self.v.instrument = lambda symbol: dict(instrument(symbol), maxMarketQty=D(".111"))
        self.open()
        self.assertEqual(self.qty, D(".111"))

    def test_partial_native_stop_shrinks_target_and_preserves_native_protection(self):
        self.open()
        s, v = self.s, self.v
        v.fill(self.entry, self.qty, "filled")
        s.cycle()
        self.assertIsNone(s.cycle()["error"])
        v.stop_fill(self.qty / 2, "partial")
        s.cycle()
        self.assertEqual(v.cancellations, [("BTC-USDT", v.orders[v.calls[1][4]]["orderId"])])
        s.cycle()
        self.assertEqual((v.calls[-1][2], v.calls[-1][3]), (self.qty / 2, D("103")))
        self.assertIsNone(s.cycle()["error"])
        self.assertEqual(v.stop["status"], "partial")

    def test_explicit_gtc_chase_only_after_take_profit_and_survives_cancel_restart(self):
        s, v = self.s, self.v
        s.db.execute("UPDATE accounts SET policy=json_set(policy,'$.bingxExitMode','gtc_chase')")
        self.open()
        v.fill(self.entry, self.qty, "filled")
        s.cycle()
        self.assertIsNone(s.cycle()["error"])
        self.assertFalse(v.cancellations)
        book = v.book
        v.book = lambda sym: dict(book(sym), bids=[(D("102.98"), D(10))], asks=[(D("103.05"), D(10))])
        v.last = D("103.01")
        s.cycle()
        self.assertEqual(v.cancellations, [("BTC-USDT", v.orders[v.calls[1][4]]["orderId"])])
        self.assertEqual(len(v.calls), 2)
        s.db.close()
        s.db = open_ledger(s.root / "live")
        s.t += 5100
        s.beat()
        self.assertIsNone(s.cycle()["error"])
        self.assertEqual((v.calls[-1][3], v.calls[-1][5]), (D("103.05"), True))
        self.assertEqual(v.stop["status"], "open")

    def test_unknown_target_post_is_found_by_id_without_second_post(self):
        self.open()
        self.v.fill(self.entry, self.qty, "filled")
        self.v.fail_after_send = True
        self.s.cycle()
        self.assertTrue(self.s.db.execute("SELECT 1 FROM orders WHERE status='unknown'").fetchone())
        self.assertIsNone(self.s.cycle()["error"])
        self.assertEqual(len(self.v.calls), 2)

    def test_missing_stop_after_grace_triggers_reduce_only_owned_exit(self):
        self.open()
        self.v.fill(self.entry, self.qty, "filled")
        self.v.snapshot_stop = False
        self.assertIn("attached sweep stop", self.s.cycle()["error"])
        self.s.t += 6000
        self.s.beat()
        self.s.cycle()
        self.assertEqual([x[5] for x in self.v.calls], [False, True])
        self.assertIsNone(self.v.calls[-1][3])
