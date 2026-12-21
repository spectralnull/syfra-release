import unittest
from decimal import Decimal as D
from unittest.mock import patch

from execution import engine
from execution.account_worker import publish_account_heartbeat
from execution.manual_chase import chase_quote
from execution.store import ExecutionError, open_ledger
from execution.tests import test_engine
from execution.venue_http import VenueAPIError
from execution.worker import publish_heartbeat


class BybitBook(test_engine.SimulatedVenue):
    """Acknowledge native amendments independently of the next exchange snapshot."""

    def __init__(self, clock):
        super().__init__(clock)
        self.listed = {"BTCUSDT": "BTCUSDT"}
        self.bid = D(100)
        self.amendments = []
        self.lose_ack = False

    manual_instrument = test_engine.SimulatedVenue.instrument

    def exit_instrument(self, native, version):
        return self.manual_instrument(native)

    def book(self, symbol):
        return {**super().book(symbol), "bids": [(self.bid, D(10))], "asks": [(self.bid + D(".05"), D(10))]}

    def place(self, sym, side, qty, price, client_id, reduce_only, *, time_in_force="IOC"):
        venue_id = super().place(sym, side, qty, price, client_id, reduce_only, time_in_force=time_in_force)
        self.orders[client_id].update(price=price, orderType="Limit" if price else "Market", reduceOnly=reduce_only)
        return venue_id

    def amend_price(self, symbol, client_id, venue_id, price):
        order = self.orders[client_id]
        assert self.allowed[-1] and (order["symbol"], order["orderId"]) == (symbol, venue_id)
        self.amendments.append((client_id, venue_id, price))
        if self.lose_ack:
            raise TimeoutError()
        return venue_id

    def publish_amendment(self):
        client, _, price = self.amendments[-1]
        self.orders[client]["price"] = price

    def fill(self, client_id, qty, terminal):
        super().fill(client_id, qty, terminal)
        for position in self.positions:
            position["positionVersion"] = "open-100"


class BybitManualChaseTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(test_engine.CFG, venue="bybit", environment="testnet"))
        self.sim = sim = test_engine.EngineTest()
        sim.setUp()
        self.addCleanup(sim.doCleanups)
        self.venue = sim.v = BybitBook(lambda: sim.t)
        sim.cmd("connect")
        sim.cmd("save-allocation", manualUsdt="20", monitorUsdt="100")
        self.advance(0)

    def advance(self, ms=6_000):
        self.sim.t += ms
        publish_heartbeat(self.sim.db, self.sim.t)
        self.sim.cycle()

    def open_order(self, side, price, tif="GTC"):
        cmd = self.sim.cmd("manual-open", symbol="BTCUSDT", side=side, marginUsdt="10",
                           limitPrice=price, expectedLeverage="2", timeInForce=tif)
        self.advance(0)
        return cmd["requestId"], self.venue.calls[-1][4]

    def view(self):
        return engine.projection(self.sim.db, {"desk": test_engine.CFG}, lambda: self.sim.t)["accounts"][0]

    def quote(self, ticket):
        sim = self.sim
        return chase_quote(sim.db, {"desk": test_engine.CFG}, {"ticketId": ticket, "accountId": "desk"},
                           sim.adapter, lambda: sim.t)

    def confirm(self, ticket, mode="once", bound=None):
        q = self.quote(ticket)
        self.assertEqual((q["venue"], q["environment"]), ("bybit", "testnet"))
        return self.sim.cmd("manual-chase", ticketId=ticket, mode=mode, boundPrice=bound or q["limitPrice"],
                            limitPrice=q["limitPrice"], expectedClientId=q["clientId"], quotedAtMs=q["asOfMs"],
                            remainingQty=q["remainingQty"])

    def ticket(self, ticket):
        return next(row for row in self.view()["manualTickets"] if row["id"] == ticket)

    def test_terminal_receipt_survives_restart_until_its_late_fill_is_confirmed(self):
        sim = self.sim
        _, client = self.open_order("long", "99.99")
        self.venue.fill(client, D(".01"), "cancelled")
        self.venue.orders[client]["venueStatus"] = "Cancelled"
        engine.reconcile_orders(sim.db, "desk", self.venue)
        order, = self.view()["orders"]
        self.assertEqual((order["status"], order["venueStatus"]), ("awaiting-fills", "Cancelled"))

        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        sim.t += 86_400_001
        self.venue.orders.clear()
        # A pre-upgrade worker could mark an already reconciled order open on a late POST ACK.
        sim.db.execute("UPDATE orders SET status='open' WHERE client_id=?", (client,))
        with patch.object(self.venue, "order", side_effect=AssertionError("terminal history expired")):
            engine.reconcile_orders(sim.db, "desk", self.venue)
            self.assertEqual(self.view()["orders"][0]["status"], "awaiting-fills")
            engine.capture_history(sim.db, "desk", self.venue, order["symbol"], sim.t, order["time"])
            engine.reconcile_orders(sim.db, "desk", self.venue)
        order, = self.view()["orders"]
        self.assertEqual((order["status"], order["venueStatus"], D(order["confirmedFillQty"])),
                         ("cancelled", "Cancelled", D(".01")))

    def test_late_post_ack_does_not_reopen_a_confirmed_terminal_order(self):
        place = self.venue.place

        def delayed_ack(symbol, side, qty, price, client, reduce_only, **kwargs):
            native_id = place(symbol, side, qty, price, client, reduce_only, **kwargs)
            self.venue.orders[client].update(status="cancelled", venueStatus="Deactivated")
            engine.reconcile_orders(self.sim.db, "desk", self.venue)
            return native_id

        with patch.object(self.venue, "place", side_effect=delayed_ack):
            self.open_order("long", "99.99")
        order, = self.view()["orders"]
        self.assertEqual((order["status"], order["venueStatus"]), ("cancelled", "Deactivated"))

    def test_order_missing_after_retention_stays_unconfirmed_and_reserved(self):
        self.open_order("long", "99.99")
        reserved = D(self.view()["allocation"]["manualUsedUsdt"])
        self.assertGreater(reserved, 0)
        self.sim.t += 86_400_001
        self.venue.orders.clear()
        engine.reconcile_orders(self.sim.db, "desk", self.venue)
        view = self.view()
        order, = view["orders"]
        self.assertEqual((order["status"], order["venueStatus"]), ("unknown", None))
        self.assertEqual(D(view["allocation"]["manualUsedUsdt"]), reserved)

    def test_dedicated_worker_owns_manual_confirmation_chase_and_selected_close(self):
        sim, config = self.sim, test_engine.CFG
        self.enterContext(patch.dict(config, _dedicatedBybit=True))
        draft = dict(symbol="BTCUSDT", side="long", marginUsdt="10", limitPrice="99.99",
                     expectedLeverage="2", timeInForce="GTC")
        with self.assertRaisesRegex(ExecutionError, "conciliação"):
            sim.cmd("manual-open", **draft)
        publish_account_heartbeat(sim.db, config, sim.t)
        sim.db.execute("UPDATE meta SET heartbeat=NULL")
        ticket = sim.cmd("manual-open", **draft)["requestId"]
        sim.cycle()
        client = self.venue.calls[-1][4]
        self.assertEqual(self.quote(ticket)["clientId"], client)
        publish_heartbeat(sim.db, sim.t)
        publish_account_heartbeat(sim.db, config, sim.t - 45_001)
        with self.assertRaisesRegex(ExecutionError, "suporte a Chase"):
            self.quote(ticket)
        sim.db.execute("UPDATE meta SET heartbeat=NULL")
        publish_account_heartbeat(sim.db, config, sim.t)
        self.venue.fill(client, self.venue.orders[client]["quantity"], "filled")
        sim.cycle()
        position = self.view()["positionField"]["records"][0]
        close = dict(positionRef=position["closeRef"], quantity=position["quantity"], orderType="market")
        publish_account_heartbeat(sim.db, config, None)
        publish_heartbeat(sim.db, sim.t)
        with self.assertRaisesRegex(ExecutionError, "executor"):
            sim.cmd("manual-close", **close)
        sim.db.execute("UPDATE meta SET heartbeat=NULL")
        publish_account_heartbeat(sim.db, config, sim.t)
        sim.cmd("manual-close", **close)
        sim.cycle()
        self.assertTrue(self.venue.calls[-1][-1])

    def test_long_reprices_once_after_confirmation_and_reconciles_partial_with_lost_ack(self):
        ticket, client = self.open_order("long", "99.99")
        order = self.venue.orders[client]
        original_qty = order["quantity"]
        self.assertTrue(self.view()["manualChaseSupported"])
        self.assertEqual(D(self.quote(ticket)["limitPrice"]), D(100))
        self.advance(70_000)
        self.assertFalse(self.venue.amendments)
        self.assertNotIn("chase", self.ticket(ticket))
        command = self.confirm(ticket)
        self.sim.apply(command)
        self.venue.fill(client, D(".03"), "partial")
        self.venue.lose_ack = True
        self.advance(0)
        self.assertEqual(self.venue.amendments, [(client, order["orderId"], D(100))])
        self.assertEqual(D(self.ticket(ticket)["limitPrice"]), D("99.99"))
        self.sim.db.close()
        self.sim.db = open_ledger(self.sim.root / "live")
        self.advance()
        self.assertEqual(len(self.venue.amendments), 1)
        self.venue.publish_amendment()
        self.advance()
        self.assertEqual(D(self.ticket(ticket)["limitPrice"]), D(100))
        self.assertEqual((order["quantity"], order["filledQty"], order["side"], order["reduceOnly"]),
                         (original_qty, D(".03"), "buy", False))
        self.venue.bid = D("99.9")
        self.advance()
        self.venue.fill(client, original_qty - D(".03"), "filled")
        self.advance()
        self.assertEqual(self.ticket(ticket)["orderStatus"], "filled")
        self.assertEqual(len(self.venue.amendments), 1)
        self.assertEqual(len(self.venue.calls), 1)
        self.assertEqual(self.venue.cancellations, [])

    def test_short_continuous_uses_best_ask_respects_floor_and_can_stop_without_cancelling(self):
        ticket, client = self.open_order("short", "110")
        self.confirm(ticket, mode="continuous", bound="99")
        self.advance(0)
        self.venue.publish_amendment()
        self.advance()
        self.assertEqual(self.venue.orders[client]["price"], D("100.05"))
        self.venue.bid = D(95)
        self.advance()
        self.venue.publish_amendment()
        self.advance()
        self.assertEqual([price for _, _, price in self.venue.amendments], [D("100.05"), D(99)])
        self.assertEqual(D(self.ticket(ticket)["limitPrice"]), D(99))
        self.sim.cmd("manual-stop-chase", ticketId=ticket)
        self.venue.bid = D(105)
        self.advance()
        self.assertEqual(len(self.venue.amendments), 2)
        self.assertEqual(self.venue.orders[client]["status"], "open")
        self.assertFalse(self.ticket(ticket)["chase"]["active"])
        self.assertEqual(self.venue.cancellations, [])
        self.sim.cmd("manual-cancel", ticketId=ticket)
        self.advance()
        self.assertEqual(self.venue.cancellations, [("BTCUSDT", client)])
        self.assertEqual(len(self.venue.calls), 1)

    def close_chase(self, position_side, *, continuous=False):
        _, entry = self.open_order(position_side, "100")
        qty = self.venue.orders[entry]["quantity"]
        self.venue.fill(entry, qty, "filled")
        self.advance()
        ref = self.view()["positionField"]["records"][0]["closeRef"]
        ticket = self.sim.cmd("manual-close", positionRef=ref, quantity=str(qty), orderType="limit",
                              limitPrice="110" if position_side == "long" else "90")["requestId"]
        self.advance(0)
        client = self.venue.calls[-1][4]
        self.venue.fill(client, D(".03"), "partial")
        self.advance()
        q = self.quote(ticket)
        self.assertEqual(D(q["remainingQty"]), qty - D(".03"))
        if continuous:
            self.confirm(ticket, mode="continuous", bound="101")
        else:
            self.confirm(ticket)
        self.advance(0)
        order = self.venue.orders[client]
        expected = D("100.05") if position_side == "long" else D(100)
        self.assertEqual(self.venue.amendments, [(client, order["orderId"], expected)])
        self.venue.publish_amendment()
        self.advance()
        self.assertEqual((order["reduceOnly"], order["quantity"], order["timeInForce"]), (True, qty, "GTC"))
        if continuous:
            self.venue.bid = D(106)
            self.advance()
            self.assertEqual(self.venue.amendments[-1], (client, order["orderId"], D(101)))
            self.venue.publish_amendment()
            self.advance()
        self.venue.fill(client, qty - D(".03"), "filled")
        self.advance()
        self.assertEqual(self.view()["positions"], [])
        self.assertEqual(len(self.venue.calls), 2)
        self.assertEqual(self.venue.cancellations, [])

    def test_sell_exit_chases_best_ask_while_reducing_the_original_long(self):
        self.close_chase("long")

    def test_buy_exit_chases_best_bid_while_reducing_the_original_short(self):
        self.close_chase("short", continuous=True)

    def test_ineligible_orders_full_fill_and_old_workers_never_amend(self):
        ticket, client = self.open_order("short", "110", tif="IOC")
        with self.assertRaises(ExecutionError):
            self.quote(ticket)
        self.sim.cmd("manual-cancel", ticketId=ticket)
        self.advance()
        ticket, client = self.open_order("short", "110")
        self.confirm(ticket)
        self.venue.fill(client, self.venue.orders[client]["quantity"], "filled")
        self.advance()
        self.assertFalse(self.venue.amendments)
        self.sim.db.execute("DELETE FROM bybit_chase_worker")
        self.assertFalse(self.view()["manualChaseSupported"])
        with self.assertRaises(ExecutionError):
            self.quote(ticket)

    def test_price_increase_must_fit_original_entry_margin(self):
        ticket, _ = self.open_order("long", "90")
        self.confirm(ticket)
        self.advance(0)
        self.assertFalse(self.venue.amendments)
        self.assertEqual(D(self.ticket(ticket)["limitPrice"]), D(90))
        self.assertEqual(len(self.venue.calls), 1)
        self.assertEqual(self.venue.cancellations, [])

    def test_stop_before_first_reprice_leaves_the_original_gtc_in_the_book(self):
        ticket, client = self.open_order("short", "110")
        self.confirm(ticket, mode="continuous", bound="99")
        self.sim.cmd("manual-stop-chase", ticketId=ticket)
        self.advance()
        self.assertEqual(self.venue.amendments, [])
        self.assertEqual(self.venue.cancellations, [])
        self.assertEqual(self.venue.orders[client]["price"], D(110))

    def test_do_not_amend_if_exchange_order_is_no_longer_a_matching_manual_entry(self):
        ticket, client = self.open_order("short", "110")
        self.confirm(ticket)
        self.venue.orders[client]["reduceOnly"] = True
        self.advance()
        self.assertEqual(self.venue.amendments, [])
        self.assertEqual(self.venue.cancellations, [])

    def test_settled_fill_with_missing_exchange_price_fields_clears_pending_amendment(self):
        ticket, client = self.open_order("short", "110")
        self.confirm(ticket, mode="continuous", bound="99")
        self.advance(0)
        self.assertEqual(len(self.venue.amendments), 1)
        self.venue.fill(client, self.venue.orders[client]["quantity"], "filled")
        for field in ("price", "orderType", "reduceOnly", "timeInForce"):
            self.venue.orders[client].pop(field)
        self.advance()
        self.advance()
        result = self.ticket(ticket)
        self.assertEqual(result["orderStatus"], "filled")
        self.assertFalse(result["chase"]["active"])
        self.assertFalse(result["chase"].get("amendPending"))
        self.assertEqual((len(self.venue.calls), len(self.venue.amendments)), (1, 1))

    def test_stop_after_ack_preserves_old_reserve_until_exchange_confirms_price(self):
        ticket, client = self.open_order("short", "110")
        old_reserve = D(self.view()["allocation"]["manualUsedUsdt"])
        self.confirm(ticket, mode="continuous", bound="99")
        self.advance(0)
        self.sim.cmd("manual-stop-chase", ticketId=ticket)
        self.advance()
        self.assertTrue(self.ticket(ticket)["chase"]["amendPending"])
        self.assertEqual(D(self.view()["allocation"]["manualUsedUsdt"]), old_reserve)
        self.venue.publish_amendment()
        self.advance()
        self.assertEqual(D(self.ticket(ticket)["limitPrice"]), D("100.05"))
        self.assertLess(D(self.view()["allocation"]["manualUsedUsdt"]), old_reserve)
        self.assertFalse(self.ticket(ticket)["chase"]["active"])
        self.assertFalse(self.ticket(ticket)["chase"].get("amendPending"))
        self.assertEqual(len(self.venue.amendments), 1)
        self.assertEqual(self.venue.orders[client]["status"], "open")

    def test_rejected_amend_rolls_back_reserve_and_keeps_open_order(self):
        ticket, client = self.open_order("long", "99.99")
        prior = self.view()["allocation"]["manualUsedUsdt"]
        self.confirm(ticket, mode="continuous", bound="100")
        with patch.object(self.venue, "amend_price",
                          side_effect=VenueAPIError("bybit", "110003", "Bybit API code 110003")) as amend:
            self.advance(0)
            self.advance()
        amend.assert_called_once()
        self.assertEqual(self.view()["allocation"]["manualUsedUsdt"], prior)
        self.assertFalse(self.ticket(ticket)["chase"]["active"])
        self.assertFalse(self.ticket(ticket)["chase"].get("amendPending"))
        self.assertEqual(self.venue.orders[client]["price"], D("99.99"))
        self.assertEqual(self.venue.orders[client]["status"], "open")

    def test_ack_with_old_price_readback_suspends_following_but_accepts_late_confirmation(self):
        ticket, client = self.open_order("short", "110")
        self.confirm(ticket, mode="continuous", bound="99")
        self.advance(0)
        self.advance(61_000)
        t = self.ticket(ticket)
        self.assertTrue(t["chase"]["amendPending"])
        self.assertFalse(t["chase"]["active"])
        self.assertIn("não confirmou", t["reason"])
        self.assertEqual(D(t["limitPrice"]), D(110))
        with self.assertRaises(ExecutionError):
            self.quote(ticket)
        self.venue.publish_amendment()
        self.advance()
        t = self.ticket(ticket)
        self.assertEqual(D(t["limitPrice"]), D("100.05"))
        self.assertFalse(t["chase"]["amendPending"])
        self.assertFalse(t["chase"]["active"])
        self.venue.bid = D(95)
        self.advance()
        self.assertEqual(len(self.venue.amendments), 1)
        self.assertEqual(self.venue.orders[client]["status"], "open")

    def test_unknown_api_result_keeps_high_reserve_until_terminal_order_and_still_allows_cancel(self):
        ticket, client = self.open_order("long", "99.99")
        prior = D(self.view()["allocation"]["manualUsedUsdt"])
        self.confirm(ticket, mode="continuous", bound="100")
        with patch.object(self.venue, "amend_price",
                          side_effect=VenueAPIError("bybit", "110079", "Order is processing")) as amend:
            self.advance(0)
            self.advance(70_000)
            self.assertTrue(self.ticket(ticket)["chase"]["amendPending"])
            self.assertFalse(self.ticket(ticket)["chase"]["active"])
            self.assertGreater(D(self.view()["allocation"]["manualUsedUsdt"]), prior)
            self.sim.cmd("manual-cancel", ticketId=ticket)
            self.advance()
            self.advance()
        amend.assert_called_once()
        self.assertEqual(self.venue.cancellations, [("BTCUSDT", client)])
        self.assertEqual(self.ticket(ticket)["orderStatus"], "cancelled")
        self.assertFalse(self.ticket(ticket)["chase"]["amendPending"])
        self.assertEqual(D(self.view()["allocation"]["manualUsedUsdt"]), D(0))
