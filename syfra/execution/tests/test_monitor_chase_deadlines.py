import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from execution.bingx import BingX, SERVER_TIME
from execution.monitor_chase_deadlines import start_deadline_watchers, watch_account
from execution.store import open_ledger


class DeadlineWatcherTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = dict(id="desk", alias="Desk", venue="bingx", environment="vst",
                           api_key_ref="TEST_KEY", secret_key_ref="TEST_SECRET")
        (self.root / "accounts.json").write_text(json.dumps([self.config]))
        self.db = self.enterContext(closing(open_ledger(self.root)))
        self.db.execute("INSERT INTO accounts(id,venue,env,alias,uid) VALUES('desk','bingx','vst','Desk','bound-id')")
        self.venue = Mock(spec=BingX)
        self.venue.call.return_value = {"uid": "native"}
        self.venue.identity.return_value = "bound-id"
        self.factory = Mock(return_value=self.venue)
        self.stop = Event()

    def resting_order(self):
        self.db.execute("""INSERT INTO orders(client_id,account,signal_symbol,symbol,campaign,receipt,
            strategy,bar,due,purpose,side,qty,price,reserved,mapping,created,status,venue_id)
            VALUES('order','desk','LABUSDT','LAB-USDT','campaign','signal','strategy',100,900,
            'entry','sell','10','0.05','1','contract',102,'open','123')""")
        self.db.execute("""INSERT INTO monitor_chase_plans(root,leaf,uid,boundary,policy,available,expires,bound,checked,state)
            VALUES('order','order','bound-id',100,'{}',100,150,'0.049',110,'following')""")
        self.db.execute("INSERT INTO monitor_chase_legs VALUES('order','order')")

    def test_no_plan_starts_no_thread_or_adapter(self):
        threads = {}
        start_deadline_watchers(self.db, self.root, self.factory, self.stop, threads)
        self.assertEqual(threads, {})
        self.factory.assert_not_called()

    def test_expired_order_is_cancelled_independently_even_in_observe(self):
        self.resting_order()
        self.venue.order_by_id.return_value = dict(clientId="order", symbol="LAB-USDT", orderId="123", side="sell",
                                                  quantity="10", filledQty="0", status="open")
        self.venue.cancel_by_id.side_effect = lambda *_: self.stop.set()
        with patch.object(self.stop, "wait", side_effect=lambda *_: self.stop.set()):
            watch_account(self.root, "desk", self.factory, self.stop)
        self.factory.assert_called_once_with(self.config, allow_writes=True)
        self.assertEqual([c.args[0] for c in self.venue.call.call_args_list], [SERVER_TIME, "account/v1/uid"])
        self.venue.identity.assert_called_once_with("native")
        self.venue.order_by_id.assert_called_once_with("LAB-USDT", "123")
        self.venue.order.assert_not_called()
        self.venue.cancel_by_id.assert_called_once_with("LAB-USDT", "123")
        self.venue.cancel.assert_not_called()
        self.venue.place.assert_not_called()
        plan = self.db.execute("SELECT state,cancel_ack FROM monitor_chase_plans").fetchone()
        self.assertEqual(tuple(plan), ("stopping", 1))

    def test_watcher_recovers_lost_ack_only_for_the_exact_open_order(self):
        self.resting_order()
        self.db.execute("UPDATE orders SET venue_id=NULL,status='unknown'")
        native = dict(clientId="order", symbol="LAB-USDT", orderId="123", side="sell",
                      quantity="10", filledQty="0", status="open")
        self.venue.order.return_value = None
        self.venue.open_orders.return_value = [{**native, "clientId": "other", "orderId": "999"}, native]
        self.venue.order_by_id.return_value = native
        with patch.object(self.stop, "wait", side_effect=lambda *_: self.stop.set()):
            watch_account(self.root, "desk", self.factory, self.stop)
        self.venue.open_orders.assert_called_once_with("LAB-USDT")
        self.venue.order_by_id.assert_called_once_with("LAB-USDT", "123")
        self.venue.cancel_by_id.assert_called_once_with("LAB-USDT", "123")
        self.venue.place.assert_not_called()
        self.assertEqual(tuple(self.db.execute("SELECT venue_id,status FROM orders").fetchone()), ("123", "unknown"))

    def test_watcher_never_cancels_an_ambiguous_or_mismatched_claim(self):
        self.resting_order()
        native = dict(clientId="order", symbol="LAB-USDT", orderId="123", side="sell",
                      quantity="10", filledQty="0", status="open")
        self.venue.order.return_value = None
        for matches in ([native, {**native, "orderId": "456"}], [{**native, "quantity": "15"}], []):
            with self.subTest(matches=matches):
                self.db.execute("UPDATE orders SET venue_id=NULL,status='unknown'")
                self.db.execute("UPDATE monitor_chase_plans SET checked=0")
                self.venue.open_orders.return_value = matches
                self.stop.clear()
                with patch.object(self.stop, "wait", side_effect=lambda *_: self.stop.set()):
                    watch_account(self.root, "desk", self.factory, self.stop)
                self.venue.order_by_id.assert_not_called()
                self.venue.cancel_by_id.assert_not_called()
                self.venue.cancel.assert_not_called()
                self.venue.place.assert_not_called()
                self.assertIsNone(self.db.execute("SELECT venue_id FROM orders").fetchone()[0])

    def test_acknowledged_order_stays_unresolved_if_neither_key_finds_it(self):
        from execution.engine import reconcile_orders

        self.resting_order()
        self.venue.order.return_value = self.venue.order_by_id.return_value = None
        reconcile_orders(self.db, "desk", self.venue, open_orders=[])
        with patch.object(self.stop, "wait", side_effect=lambda *_: self.stop.set()):
            watch_account(self.root, "desk", self.factory, self.stop)
        self.venue.open_orders.assert_not_called()
        self.venue.cancel_by_id.assert_not_called()
        self.venue.cancel.assert_not_called()
        self.venue.place.assert_not_called()
        self.assertEqual(tuple(self.db.execute("SELECT venue_id,status,reserved FROM orders").fetchone()),
                         ("123", "unknown", "1"))
        self.assertEqual(tuple(self.db.execute("SELECT state,cancel_ack FROM monitor_chase_plans").fetchone()),
                         ("stopping", 0))

    def test_credential_change_never_cancels_on_a_different_account(self):
        self.resting_order()
        self.venue.identity.return_value = "another-account"
        with patch.object(self.stop, "wait", side_effect=lambda *_: self.stop.set()), patch("sys.stderr"):
            watch_account(self.root, "desk", self.factory, self.stop)
        self.venue.order.assert_not_called()
        self.venue.cancel.assert_not_called()
        self.venue.order_by_id.assert_not_called()
        self.venue.cancel_by_id.assert_not_called()
        row = self.db.execute("SELECT error FROM accounts WHERE id='desk'").fetchone()
        self.assertIn("different account", row[0])
