import unittest
from decimal import Decimal as D
from unittest.mock import patch
from uuid import uuid4

from execution import engine
from execution.store import ExecutionError, open_ledger
from execution.tests import test_engine
from execution.venue_http import VenueError
from execution.worker import publish_heartbeat


class TicketTest(unittest.TestCase):
    def setUp(self):
        self.sim = sim = test_engine.EngineTest()
        sim.setUp()
        self.addCleanup(sim.doCleanups)
        sim.v.manual_instrument = sim.v.instrument
        sim.cmd("connect")
        sim.cmd("save-allocation", manualUsdt="50", monitorUsdt="70")
        publish_heartbeat(sim.db, sim.t)

    def open(self, **changes):
        return self.sim.cmd("manual-open", **({"symbol": "BTCUSDT", "side": "long",
                            "notionalUsdt": "45", "limitPrice": "101"} | changes))

    def open_margin(self, **changes):
        return self.sim.cmd("manual-open", **({
            "symbol": "BTCUSDT", "side": "long", "marginUsdt": "10", "limitPrice": "90",
            "expectedLeverage": "2", "timeInForce": "GTC",
        } | changes))

    def market(self, **changes):
        return self.sim.cmd("manual-open", **({"symbol": "BTCUSDT", "side": "long", "marginUsdt": "10",
                                              "orderType": "market", "expectedLeverage": "2"} | changes))

    def test_market_rechecks_depth_and_leverage_and_never_replays_lost_ack(self):
        sim = self.sim
        for term in ({"timeInForce": "IOC"}, {"limitPrice": "100"}, {"orderType": "limit"}):
            with self.assertRaises(ExecutionError):
                self.market(**term)
        sim.v.positions.append(dict(symbol="ETH-USDT", side="long", quantity=D(1), leverage=2,
                                    markPrice="10", unrealizedPnl="0", positionId="other"))
        self.market()
        book = sim.v.book("BTC-USDT")
        book["asks"] = [(D("100.05"), D(".05")), (D(102), D("1"))]
        sim.v.fail_after_send = True
        with patch.object(sim.v, "book", return_value=book):
            sim.cycle()
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        view = sim.cycle()
        ticket, = view["manualTickets"]
        self.assertEqual(len(sim.v.calls), 1, (ticket, view["error"]))
        _, side, qty, price, client, reduce = sim.v.calls[0]
        self.assertEqual((side, qty, price, reduce), ("buy", D(".195"), None, False))
        self.assertEqual(ticket["orderStatus"], "open")
        self.assertIsNone(ticket["timeInForce"])
        self.assertIsNone(view["orders"][0]["timeInForce"])
        self.assertLessEqual(D(view["allocation"]["manualUsedUsdt"]), 10)
        self.assertEqual(view["positions"][0]["origin"], "external")

    def test_market_does_not_send_if_depth_missing_or_worker_outdated(self):
        sim = self.sim
        sim.db.execute("DELETE FROM bingx_order_types_worker")
        with self.assertRaisesRegex(ExecutionError, "atualizado"):
            self.market()
        with self.assertRaisesRegex(ExecutionError, "atualizado"):
            self.open_margin(timeInForce="FOK")
        publish_heartbeat(sim.db, sim.t)
        self.market()
        book = dict(sim.v.book("BTC-USDT"), asks=[(D(101), D(".001"))])
        with patch.object(sim.v, "book", return_value=book):
            self.assertIn("Profundidade", sim.cycle()["manualTickets"][0]["reason"])
        self.assertFalse(sim.v.calls)

    def test_fok_round_trip_and_migration_keep_legacy_rowid(self):
        sim = self.sim
        cmd = self.open_margin()
        sim.db.execute("UPDATE manual_tickets SET rowid=77")
        sim.cmd("manual-cancel", ticketId=cmd["requestId"])
        sim.db.execute("ALTER TABLE manual_tickets DROP COLUMN time_in_force")
        sim.db.execute("""ALTER TABLE manual_tickets ADD COLUMN time_in_force TEXT NOT NULL
                       DEFAULT 'IOC' CHECK(time_in_force IN ('IOC','GTC'))""")
        sim.db.execute("UPDATE manual_tickets SET time_in_force='GTC'")
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        self.assertEqual(tuple(sim.db.execute("SELECT rowid,id,time_in_force FROM manual_tickets").fetchone()),
                         (77, cmd["requestId"], "GTC"))
        self.assertEqual(sim.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertFalse(sim.db.execute("PRAGMA foreign_key_check").fetchall())
        self.open_margin(timeInForce="FOK")
        ticket = sim.cycle()["manualTickets"][0]
        client = ticket["clientId"]
        self.assertEqual(ticket["timeInForce"], "FOK")
        self.assertEqual(sim.v.orders[client]["timeInForce"], "FOK")
        sim.v.orders[client]["status"] = "cancelled"
        self.assertEqual(sim.cycle()["manualTickets"][0]["status"], "cancelled")
        self.assertEqual(len(sim.v.calls), 1)

    def test_resting_lot_is_sized_from_leveraged_margin_and_limit(self):
        sim = self.sim
        sim.v.leverage = D(10)
        instrument = {**sim.v.instrument("BTCUSDT"), "step": D(".0001"), "minQty": D(".0001")}
        self.open_margin(side="short", limitPrice="58350", expectedLeverage="10")
        with patch.object(sim.v, "manual_instrument", return_value=instrument):
            opened = sim.cycle()
        row = opened["manualTickets"][0]
        self.assertEqual(row["orderStatus"], "open", row["reason"])
        self.assertEqual((row["marginUsdt"], row["leverage"], row["timeInForce"]), ("10", "10", "GTC"))
        self.assertEqual(D(row["quantity"]), D(".0016"))
        self.assertEqual(D(row["notionalUsdt"]), D("93.36"))
        self.assertEqual(D(opened["allocation"]["manualUsedUsdt"]), D("9.52272"))
        self.assertEqual(sim.v.orders[row["clientId"]]["timeInForce"], "GTC")
        self.assertEqual(opened["orders"][0]["timeInForce"], "GTC")
        sim.t += 2*60_000
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        self.assertEqual(sim.cycle()["manualTickets"][0]["orderStatus"], "open")
        self.assertFalse(sim.v.cancellations)
        sim.cmd("manual-cancel", ticketId=row["id"])
        finished = sim.cycle()
        self.assertEqual(finished["manualTickets"][0]["status"], "cancelled")
        self.assertEqual(D(finished["allocation"]["manualUsedUsdt"]), 0)
        self.assertEqual(D(finished["allocation"]["monitorAvailableUsdt"]), D(70))
        self.assertEqual(len(sim.v.calls), 1)

    def test_gtc_partial_survives_confirmation_ttl_and_residual_cancel(self):
        sim = self.sim
        self.open_margin(limitPrice="110")
        opened = sim.cycle()
        row = opened["manualTickets"][0]
        self.assertEqual(row["orderStatus"], "open", row["reason"])
        sim.v.fill(row["clientId"], D(".05"), "partial")
        sim.t += 125_000
        partial = sim.cycle()
        self.assertEqual(partial["manualTickets"][0]["orderStatus"], "partial")
        self.assertFalse(sim.v.cancellations)
        committed = D(partial["allocation"]["manualUsedUsdt"])
        sim.cmd("manual-cancel", ticketId=row["id"])
        done = sim.cycle()
        self.assertEqual(done["manualTickets"][0]["status"], "cancelled")
        self.assertEqual(D(done["manualTickets"][0]["filled"]), D(".05"))
        self.assertEqual(D(done["positions"][0]["quantity"]), D(".05"))
        self.assertLess(D(done["allocation"]["manualUsedUsdt"]), committed)
        self.assertGreater(D(done["allocation"]["manualUsedUsdt"]), 0)
        self.assertEqual(len(sim.v.calls), 1)

    def test_gtc_buy_below_ask_sized_at_limit_and_legacy_cash_ioc_unchanged(self):
        sim = self.sim
        cmd = self.open_margin()
        row = sim.cycle()["manualTickets"][0]
        self.assertEqual(D(row["quantity"]), D(".221"))
        sim.cmd("manual-cancel", ticketId=cmd["requestId"])
        sim.cycle()
        self.open(limitPrice="90", notionalUsdt="10")
        legacy = sim.cycle()["manualTickets"][0]
        self.assertEqual((legacy["timeInForce"], legacy["marginUsdt"]), ("IOC", None))
        self.assertEqual(D(legacy["quantity"]), D(".099"))
        self.assertEqual(sim.v.orders[legacy["clientId"]]["timeInForce"], "IOC")
        sim.t += 61_000
        self.assertEqual(sim.cycle()["manualTickets"][0]["status"], "cancelled")

    def test_leverage_change_or_incompatible_client_cannot_change_confirmed_terms(self):
        sim = self.sim
        for changes in ({"timeInForce": "DAY"}, {"notionalUsdt": "45"}, {"expectedLeverage": "0"}):
            with self.assertRaises(ExecutionError):
                self.open_margin(**changes)
        sim.db.execute("DELETE FROM manual_gtc_worker")
        with self.assertRaisesRegex(ExecutionError, "executor manual"):
            self.open_margin()
        publish_heartbeat(sim.db, sim.t)
        self.open_margin()
        sim.v.leverage = D(10)
        failed = sim.cycle()["manualTickets"][0]
        self.assertEqual(failed["status"], "failed")
        self.assertIn("alavancagem", failed["reason"])
        self.assertEqual(sim.v.calls, [])

    def test_active_gtc_remains_cancellable_outside_recent_history(self):
        sim = self.sim
        cmd = self.open_margin()
        sim.cycle()
        sim.db.executemany("""INSERT INTO manual_tickets(id,account,uid,action,symbol,side,
            created,expires,status) VALUES(?, 'desk','abcd1234','open','BTCUSDT','long',?,?,'failed')""",
            ((str(uuid4()),sim.t+n,sim.t+n+60_000) for n in range(1,103)))
        tickets = sim.cycle()["manualTickets"]
        self.assertEqual(len(tickets), 101)
        self.assertEqual((tickets[-1]["id"], tickets[-1]["orderStatus"]), (cmd["requestId"], "open"))
        sim.cmd("manual-cancel", ticketId=cmd["requestId"])
        self.assertEqual(len(sim.cycle()["manualTickets"]), 100)
        self.assertEqual(len(sim.v.cancellations), 1)

    def test_legacy_database_migration_preserves_confirmed_ioc(self):
        sim = self.sim
        self.open()
        sim.db.execute("DROP TABLE manual_gtc_worker")
        for column in ("time_in_force", "margin_usdt", "leverage", "fee_rate"):
            sim.db.execute("ALTER TABLE manual_tickets DROP COLUMN "+column)
        read_only = open_ledger(sim.root / "live", read_only=True)
        try:
            before = engine.projection(read_only, {"desk": test_engine.CFG}, lambda: sim.t)["accounts"][0]
            self.assertFalse(before["manualGtcSupported"])
            self.assertEqual(before["manualTickets"][0]["timeInForce"], "IOC")
        finally:
            read_only.close()
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        after = sim.cycle()["manualTickets"][0]
        self.assertEqual((after["timeInForce"], after["marginUsdt"], after["notionalUsdt"]), ("IOC", None, "45"))
        self.assertEqual(sim.v.orders[after["clientId"]]["timeInForce"], "IOC")

    def fill_entry(self):
        ticket = self.open()
        record = self.sim.cycle()["manualTickets"][0]
        self.assertEqual(record["status"], "submitted", record["reason"])
        self.sim.v.fill(record["clientId"], D(record["quantity"]), "filled")
        self.sim.cycle()
        return ticket, record

    def test_open_reduce_and_close_with_monitor_off(self):
        sim = self.sim
        cmd, record = self.fill_entry()
        sim.apply(cmd)
        client = record["clientId"]
        self.assertEqual(sim.v.calls, [("BTC-USDT", "buy", D(".444"), D(101), client, False)])
        sim.t += 16*engine.BAR
        publish_heartbeat(sim.db, sim.t)
        before = sim.cycle()
        self.assertEqual(before["mode"], "observe")
        self.assertEqual(len(sim.v.calls), 1)
        self.assertEqual(before["positionField"]["records"][0]["entryId"], client)
        self.assertIsNone(before["positionField"]["records"][0]["exitDueMs"])
        self.assertEqual(before["positionField"]["records"][0]["origin"], "manual")
        sim.cmd("manual-close", entryId=client, quantity="0.1")
        part = sim.cycle()["manualTickets"][0]
        self.assertEqual(sim.v.calls[-1], ("BTC-USDT", "sell", D(".1"), None, part["clientId"], True))
        sim.v.fill(part["clientId"], D(".1"), "filled")
        sim.cycle()
        sim.cmd("manual-close", entryId=client, quantity="0.344")
        last = sim.cycle()["manualTickets"][0]
        sim.v.fill(last["clientId"], D(".344"), "filled")
        view = sim.cycle()
        self.assertEqual(view["positions"], [])
        self.assertEqual(view["positionField"]["records"][0]["quantity"], "0.444")
        self.assertEqual(view["positionField"]["records"][0]["origin"], "manual")

    def test_bybit_short_uses_executable_bid_and_limit(self):
        sim = self.sim
        with patch.dict(test_engine.CFG, venue="bybit", environment="testnet"):
            sim.v.listed["BTCUSDT"] = "BTCUSDT"
            sim.db.execute("UPDATE accounts SET venue='bybit',env='testnet'")
            sim.cmd("save-allocation", manualUsdt="50", monitorUsdt="0")
            self.open(side="short", limitPrice="50")
            row = sim.cycle()["manualTickets"][0]
            self.assertEqual(row["orderStatus"], "open", row["reason"])
            self.assertEqual(sim.v.calls, [("BTCUSDT", "sell", D(".449"), D(50), row["clientId"], False)])
            sim.v.fill(row["clientId"], D(".449"), "filled")
            sim.cycle()
            sim.cmd("manual-close", entryId=row["clientId"], quantity="0.449")
            close = sim.cycle()["manualTickets"][0]
            self.assertEqual(sim.v.calls[-1], ("BTCUSDT", "buy", D(".449"), None, close["clientId"], True))

    def test_ambiguous_ack_recovers_without_redelivery_cancel_only_own(self):
        sim = self.sim
        cmd = self.open()
        sim.v.fail_after_send = True
        row = sim.cycle()["manualTickets"][0]
        self.assertEqual(row["orderStatus"], "unknown", row)
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        sim.apply(cmd)
        self.assertEqual(sim.cycle()["manualTickets"][0]["orderStatus"], "open")
        with self.assertRaises(ExecutionError):
            sim.cmd("manual-cancel", ticketId=str(uuid4()))
        sim.cmd("manual-cancel", ticketId=cmd["requestId"])
        sim.v.orders["outsider"] = {**sim.v.orders[row["clientId"]], "clientId": "outsider", "orderId": "outside"}
        self.assertEqual(sim.cycle()["manualTickets"][0]["status"], "cancelled")
        self.assertEqual(sim.v.cancellations, [("BTC-USDT", row["clientId"])])
        self.assertEqual(sim.v.orders["outsider"]["status"], "open")
        self.assertEqual(len(sim.v.calls), 1)

    def test_budget_checked_before_queue_and_before_dispatch(self):
        sim = self.sim
        with self.assertRaisesRegex(ExecutionError, "saldo manual"):
            self.open(notionalUsdt="51")
        self.open()
        sim.cmd("save-allocation", manualUsdt="15", monitorUsdt="100")
        failed = sim.cycle()["manualTickets"][0]
        self.assertEqual(failed["status"], "failed")
        self.assertIn("saldo manual", failed["reason"])
        self.assertEqual(sim.v.calls, [])
        sim.db.execute("DELETE FROM balance_allocations")
        with self.assertRaises(ExecutionError):
            self.open()

    def test_ioc_zero_fill_releases_manual_cash_even_if_history_temporarily_unreadable(self):
        sim = self.sim
        self.open()
        opened = sim.cycle()
        entry = opened["manualTickets"][0]
        self.assertGreater(D(opened["allocation"]["manualUsedUsdt"]), 0)
        sim.v.cancel("BTC-USDT", entry["clientId"])
        sim.t += 1_000
        with patch.object(sim.v, "fills", side_effect=VenueError("Invalid exchange list")), \
                patch.object(sim.v, "order", wraps=sim.v.order) as lookup:
            stopped = sim.cycle()
        lookup.assert_called_once_with("BTC-USDT", entry["clientId"])
        self.assertEqual(stopped["error"], "Invalid exchange list")
        self.assertEqual(stopped["lastReconciledMs"], opened["lastReconciledMs"])
        self.assertEqual(stopped["manualTickets"][0]["orderStatus"], "cancelled")
        self.assertEqual(stopped["manualTickets"][0]["status"], "cancelled")
        self.assertEqual(stopped["fills"], [])
        self.assertEqual(D(stopped["allocation"]["manualAvailableUsdt"]), D(50))
        self.assertEqual(D(stopped["allocation"]["monitorAvailableUsdt"]), D(70))
        self.assertFalse(sim.db.execute("SELECT 1 FROM history_cursor").fetchone())
        self.assertIsNone(sim.cycle()["error"])
        self.assertEqual(len(sim.v.calls), 1)

    def test_partial_or_missing_ioc_receipt_keeps_reservation_during_history_failure(self):
        sim = self.sim
        self.open()
        opened = sim.cycle()
        entry = opened["manualTickets"][0]
        used = D(opened["allocation"]["manualUsedUsdt"])
        sim.v.fill(entry["clientId"], D(".1"), "cancelled")
        with patch.object(sim.v, "fills", side_effect=VenueError("Invalid exchange list")), \
                patch.object(sim.v, "positions", []):
            # Neither a missing receipt nor a terminal order with delayed fills
            # proves the exchange released the entire reservation.
            for hidden in (True, False):
                sim.v.hidden = hidden
                stopped = sim.cycle()
                self.assertEqual(stopped["error"], "Invalid exchange list")
                self.assertEqual(D(stopped["allocation"]["manualUsedUsdt"]), used)
        fixed = sim.cycle()
        self.assertEqual(fixed["manualTickets"][0]["status"], "cancelled")
        self.assertEqual(D(fixed["positions"][0]["quantity"]), D(".1"))
        self.assertGreater(D(fixed["allocation"]["manualUsedUsdt"]), 0)
        self.assertLess(D(fixed["allocation"]["manualUsedUsdt"]), used)
        self.assertEqual(D(fixed["allocation"]["monitorAvailableUsdt"]), D(70))
        self.assertEqual(len(sim.v.calls), 1)

    def test_queued_cancel_and_expired_stream_cannot_dispatch(self):
        sim = self.sim
        first = self.open()
        sim.cmd("manual-cancel", ticketId=first["requestId"])
        sim.cycle()
        second = self.open()
        sim.v.stream_ready = False
        sim.cycle()
        sim.t += 61_000
        sim.v.stream_ready = True
        data = sim.cycle()
        result = {row["id"]: row for row in data["manualTickets"]}
        self.assertEqual(result[first["requestId"]]["status"], "cancelled")
        self.assertEqual(result[second["requestId"]]["status"], "failed")
        self.assertFalse(sim.v.calls)

    def test_ticket_cannot_close_or_add_to_a_monitor_position(self):
        sim = self.sim
        sim.cmd("arm")
        sim.add_signal()
        monitor = sim.cycle()["orders"][0]
        sim.v.fill(monitor["clientId"], D(monitor["quantity"]), "filled")
        sim.cycle()
        publish_heartbeat(sim.db, sim.t)
        with self.assertRaisesRegex(ExecutionError, "posição manual"):
            sim.cmd("manual-close", entryId=monitor["clientId"], quantity="0.01")
        self.open()
        blocked = sim.cycle()["manualTickets"][0]
        self.assertIn("posição neste contrato", blocked["reason"])
        self.assertEqual(len(sim.v.calls), 1)
