import unittest
from decimal import Decimal as D
from unittest.mock import patch

from execution.manual_chase import chase_quote
from execution.store import ExecutionError, open_ledger
from execution.tests import test_engine
from execution.worker import publish_heartbeat


class ChaseTests(unittest.TestCase):
    def setUp(self):
        self.sim = sim = test_engine.EngineTest()
        sim.setUp()
        self.addCleanup(sim.doCleanups)
        sim.v.manual_instrument = sim.v.instrument
        sim.cmd("connect")
        sim.cmd("save-allocation", manualUsdt="50", monitorUsdt="70")
        self.pulse()
        self.old = sim.cmd(
            "manual-open",
            symbol="BTCUSDT",
            side="short",
            marginUsdt="10",
            limitPrice="110",
            expectedLeverage="2",
            timeInForce="GTC",
        )["requestId"]
        ticket = sim.cycle()["manualTickets"][0]
        self.first = ticket["clientId"]
        self.qty = D(ticket["quantity"])

    def pulse(self):
        publish_heartbeat(self.sim.db, self.sim.t)

    def quote(self, ident=None):
        sim = self.sim
        return chase_quote(
            sim.db,
            {"desk": test_engine.CFG},
            {"accountId": "desk", "ticketId": ident or self.old},
            sim.adapter,
            lambda: sim.t,
        )

    def chase(self, mode="once", bound=None):
        q = self.quote()
        return self.sim.cmd(
            "manual-chase",
            ticketId=q["ticketId"],
            expectedClientId=q["clientId"],
            limitPrice=q["limitPrice"],
            remainingQty=q["remainingQty"],
            quotedAtMs=q["asOfMs"],
            mode=mode,
            boundPrice=bound or q["limitPrice"],
        )

    def test_gtc_keeps_its_original_price_until_chase_is_confirmed(self):
        sim = self.sim
        original_native_id = sim.v.orders[self.first]["orderId"]
        for bid in (98, 105, 107):
            sim.t += 70_000
            self.pulse()
            book = {**sim.v.book("BTC-USDT"), "bids": [(D(bid), 10)], "asks": [(D(bid) + D(".05"), 10)]}
            with patch.object(sim.v, "book", return_value=book):
                account = sim.cycle()
                self.assertIsNone(account["error"])
                # Opening (or refreshing) the Chase preview must also be read-only.
                preview = self.quote()
                self.assertEqual(D(preview["limitPrice"]), D(bid) + D(".05"))
                self.assertEqual(D(preview["previousPrice"]), 110)
                state = sim.cycle()["manualTickets"]
                self.assertEqual(len(state), 1)
                self.assertEqual(state[0]["id"], self.old)
                self.assertNotIn("chase", state[0])
                self.assertEqual(state[0]["orderStatus"], "open")
            sim.db.close()
            sim.db = open_ledger(sim.root / "live")
        self.assertEqual(sim.db.execute("SELECT count(*) FROM manual_chase_plans").fetchone()[0], 0)
        self.assertEqual(sim.v.cancellations, [])
        self.assertEqual(sim.v.calls, [("BTC-USDT", "sell", self.qty, D(110), self.first, False)])
        self.assertEqual(sim.v.orders[self.first]["orderId"], original_native_id)
        self.assertEqual(sim.v.orders[self.first]["timeInForce"], "GTC")

    def test_change_after_chase_review_keeps_the_original_order_and_account_available(self):
        sim = self.sim
        self.chase("continuous")
        sim.v.orders[self.first]["price"] = D(111)
        for _ in range(2):
            sim.t += 3000
            view = sim.cycle()
            self.assertIsNone(view["error"])
        self.assertEqual(sim.v.cancellations, [])
        self.assertEqual(len(sim.v.calls), 1)
        original = next(t for t in view["manualTickets"] if t["id"] == self.old)
        self.assertEqual(original["orderStatus"], "open")
        self.assertFalse(original["chase"]["active"])
        self.assertIn("diverge", next(t for t in view["manualTickets"] if t["status"] == "failed")["reason"])

    def test_chase_rejects_a_native_price_validity_or_reduce_only_change(self):
        native = self.sim.v.orders[self.first]
        for delta in ({"price": D(111)}, {"timeInForce": "FOK"}, {"reduceOnly": True}, {"orderType": "MARKET"}):
            with self.subTest(delta=delta), patch.dict(native, delta), self.assertRaisesRegex(ExecutionError, "diverge"):
                self.quote()
        self.assertFalse(self.sim.v.cancellations)

    def test_new_limit_on_same_contract_does_not_inherit_a_previous_chase(self):
        sim = self.sim
        self.chase("continuous", bound="99")
        chased = sim.cycle()["manualTickets"][0]
        self.assertTrue(chased["chase"]["active"])
        sim.cmd("manual-cancel", ticketId=chased["id"])
        sim.cycle()
        ordinary_id = sim.cmd(
            "manual-open", symbol="BTCUSDT", side="short", marginUsdt="10", limitPrice="111",
            expectedLeverage="2", timeInForce="GTC",
        )["requestId"]
        sim.cycle()
        sim.t += 7_000
        self.pulse()
        ordinary = next(t for t in sim.cycle()["manualTickets"] if t["id"] == ordinary_id)
        self.assertNotIn("chase", ordinary)
        self.assertEqual(D(ordinary["limitPrice"]), 111)
        self.assertEqual(ordinary["orderStatus"], "open")
        self.assertEqual(len(sim.v.calls), 3)
        self.assertEqual(len(sim.v.cancellations), 2)

    def test_chase_can_review_and_replace_by_native_id_when_client_lookup_misses(self):
        sim = self.sim

        def by_id(symbol, order_id):
            return next((o for o in sim.v.orders.values() if o["symbol"] == symbol and o["orderId"] == order_id), None)

        with patch.object(sim.v, "order_by_id", side_effect=by_id, create=True), patch.object(
            sim.v, "order", return_value=None,
        ) as client_lookup:
            self.assertEqual(self.quote()["orderId"], sim.v.orders[self.first]["orderId"])
            self.assertEqual(sim.v.cancellations, [])
            step = self.chase()
            result = sim.cycle()
            ticket = next(t for t in result["manualTickets"] if t["id"] == step["requestId"])
            self.assertIsNone(result["error"])
            self.assertEqual(ticket["orderStatus"], "open", ticket["reason"])
            self.assertEqual(len(sim.v.calls), 2)
            client_lookup.assert_not_called()

    def test_one_shot_keeps_ids_and_sizes_only_reconciled_remainder(self):
        sim = self.sim
        self.assertEqual(self.quote()["limitPrice"], "100.05")
        command = self.chase()
        sim.apply(command)
        cancel = sim.v.cancel

        def race(symbol, client):
            sim.v.fill(client, D(".03"), "partial")
            cancel(symbol, client)

        with patch.object(sim.v, "cancel", side_effect=race):
            account = sim.cycle()
        self.assertIsNone(account["error"])
        ticket = account["manualTickets"][0]
        self.assertEqual(ticket["orderStatus"], "open", ticket["reason"])
        self.assertNotEqual(ticket["clientId"], self.first)
        self.assertEqual(D(ticket["quantity"]), self.qty - D(".03"))
        self.assertEqual(
            ticket["chase"],
            {
                "rootId": self.old,
                "previousTicketId": self.old,
                "mode": "once",
                "active": False,
                "boundPrice": "100.05",
                "current": True,
            },
        )
        self.assertEqual(sim.v.cancellations, [("BTC-USDT", self.first)])
        self.assertEqual(len(account["fills"]), 1)
        sim.v.fill(ticket["clientId"], D(ticket["quantity"]), "filled")
        done = sim.cycle()
        self.assertEqual(D(done["positions"][0]["quantity"]), self.qty)
        self.assertEqual(len(done["fills"]), 2)
        self.assertLessEqual(D(done["allocation"]["manualUsedUsdt"]), 10)

    def test_continuous_bounds_and_resume_after_worker_restart(self):
        sim = self.sim
        self.chase("continuous", bound="99")
        row = sim.cycle()["manualTickets"][0]
        self.assertEqual(row["orderStatus"], "open", row["reason"])
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        sim.t += 6000
        self.pulse()
        before = sim.v.book("BTC-USDT")
        with patch.object(
            sim.v, "book", return_value={**before, "bids": [(D("95"), 10)], "asks": [(D("96"), 10)]}
        ):
            sim.cycle()
            row = sim.cycle()["manualTickets"][0]
            self.assertEqual(D(row["limitPrice"]), D(99))
            self.assertEqual(row["orderStatus"], "open", row["reason"])
            self.assertEqual(row["chase"]["rootId"], self.old)
            self.assertTrue(row["chase"]["active"])
            sim.cmd("manual-stop-chase", ticketId=row["id"])
            sim.t += 7000
            sim.cycle()
        self.assertEqual(len(sim.v.cancellations), 2)
        self.assertEqual(len(sim.v.calls), 3)
        self.assertFalse(sim.cycle()["manualTickets"][0]["chase"]["active"])
        self.assertEqual(sim.v.orders[row["clientId"]]["status"], "open")

    def test_cancel_between_legs_stops_replacement_and_full_fill_never_reopens(self):
        sim = self.sim
        child = self.chase("continuous")["requestId"]
        sim.cmd("manual-cancel", ticketId=child)
        state = sim.cycle()
        self.assertEqual(len(sim.v.calls), 1)
        self.assertFalse(state["manualTickets"][0]["chase"]["active"])
        self.assertEqual(sim.v.orders[self.first]["status"], "cancelled")

    def test_stopping_before_first_cancel_leaves_original_gtc_in_book(self):
        sim = self.sim
        child = self.chase("continuous")["requestId"]
        sim.cmd("manual-stop-chase", ticketId=child)
        sim.cycle()
        self.assertEqual(sim.v.cancellations, [])
        self.assertEqual(sim.v.orders[self.first]["status"], "open")

    def test_full_fill_or_ambiguous_cancel_never_duplicates_exposure(self):
        sim = self.sim
        self.chase()
        with patch.object(sim.v, "cancel", side_effect=TimeoutError()):
            pending = sim.cycle()["manualTickets"][0]
        self.assertEqual(pending["status"], "queued", pending["reason"])
        self.assertEqual(len(sim.v.calls), 1)
        sim.v.fill(self.first, self.qty, "filled")
        done = sim.cycle()
        self.assertEqual(done["manualTickets"][0]["status"], "failed")
        self.assertEqual(len(sim.v.calls), 1)
        self.assertEqual(D(done["positions"][0]["quantity"]), self.qty)

    def test_offline_expiration_preserves_original_and_old_worker_cannot_arm(self):
        sim = self.sim
        q = self.quote()
        for changes in (
            {"boundPrice": "110"},
            {"boundPrice": "99.001"},
            {"quotedAtMs": sim.t - 60000},
            {"expectedClientId": "wrong"},
        ):
            with self.assertRaises(ExecutionError):
                sim.cmd(
                    "manual-chase",
                    **(
                        {
                            "ticketId": self.old,
                            "limitPrice": q["limitPrice"],
                            "mode": "continuous",
                            "boundPrice": "99",
                            "remainingQty": q["remainingQty"],
                            "expectedClientId": self.first,
                            "quotedAtMs": sim.t,
                        }
                        | changes
                    ),
                )
        self.chase()
        sim.t += 61000
        self.pulse()
        account = sim.cycle()
        self.assertEqual(account["manualTickets"][0]["status"], "failed")
        self.assertEqual(sim.v.cancellations, [])
        self.assertEqual(len(sim.v.calls), 1)
        restored = next(t for t in account["manualTickets"] if t["id"] == self.old)
        self.assertTrue(restored["chase"]["current"])
        self.assertFalse(restored["chase"]["active"])
        sim.db.execute("DELETE FROM chase_worker")
        with self.assertRaisesRegex(ExecutionError, "suporte"):
            self.quote()

    def test_late_exact_id_fill_disagreeing_with_terminal_status_blocks_replacement(self):
        sim = self.sim
        self.chase()
        with patch("execution.manual_chase._replacement"):
            sim.cycle()
        venue_id = sim.v.orders[self.first]["orderId"]
        sim.db.execute(
            """INSERT INTO fills VALUES('desk','BTC-USDT','late',?,?,
            '{"side":"sell","qty":"0.03","price":"110","fee":"0","pnl":"0"}')""",
            (venue_id, sim.t),
        )
        account = sim.cycle()
        self.assertIn("fills conciliados", account["manualTickets"][0]["reason"])
        self.assertEqual(len(sim.v.calls), 1)
