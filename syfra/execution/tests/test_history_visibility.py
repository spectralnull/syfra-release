import tempfile
import unittest
from contextlib import closing

from execution.engine import projection
from execution.history_visibility import archive_manual_tickets, hidden_manual_history
from execution.store import ExecutionError, open_ledger


class ManualHistoryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        self.db = open_ledger(self.root)
        self.addCleanup(self.db.close)
        self.config = {key: {"id": key, "alias": key, "venue": "bingx", "environment": "vst"}
                       for key in ("desk", "other")}
        self.db.executemany("INSERT INTO accounts(id,venue,env,alias) VALUES(?,'bingx','vst',?)",
                            ((key, key) for key in self.config))
        self.ticket("failed")
        self.ticket("expired", "cancelled")
        self.ticket("resting", "open")
        self.ticket("unrelated", "cancelled", account="other")

    def ticket(self, ticket, native_status=None, *, account="desk"):
        client = f"client-{ticket}" if native_status else None
        if client:
            self.db.execute("""INSERT INTO orders(client_id,account,signal_symbol,symbol,campaign,receipt,
                strategy,bar,due,purpose,side,qty,reserved,mapping,created,status,venue_id,filled)
                VALUES(?,?,'BTCUSDT','BTC-USDT','manual',?,'manual',
                       (SELECT count(*) FROM orders),0,'entry','sell','1','1','v1',0,?,?,'0.0000')""",
                (client, account, "manual:" + ticket, native_status, "venue-" + ticket))
        status = "submitted" if native_status == "open" else native_status or "failed"
        self.db.execute("""INSERT INTO manual_tickets(id,account,uid,action,symbol,side,created,
            expires,status,client_id) VALUES(?,?,'fixture','open','BTCUSDT','short',0,0,?,?)""",
            (ticket, account, status, client))

    def test_projection_archives_selected_attempts_and_preserves_the_ledger(self):
        self.assertEqual(hidden_manual_history(self.db, "desk"), ((), ()))
        archive_manual_tickets(self.db, "desk", ["expired", "failed"])
        archive_manual_tickets(self.db, "desk", ["expired"])
        self.ticket("subsequent-failure")
        with closing(open_ledger(self.root, read_only=True)) as reader:
            desks = {a["id"]: a for a in projection(reader, self.config)["accounts"]}
        self.assertEqual({t["id"] for t in desks["desk"]["manualTickets"]}, {"resting", "subsequent-failure"})
        self.assertEqual([o["clientId"] for o in desks["desk"]["orders"]], ["client-resting"])
        self.assertEqual([o["clientId"] for o in desks["other"]["orders"]], ["client-unrelated"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM orders").fetchone()[0], 3)
        self.assertEqual(self.db.execute("SELECT count(*) FROM manual_tickets").fetchone()[0], 5)

    def test_invalid_selection_is_atomic_and_a_late_fill_restores_visibility(self):
        for ineligible in ("resting", "unrelated", "missing"):
            with self.assertRaises(ExecutionError):
                archive_manual_tickets(self.db, "desk", ["expired", ineligible])
            self.assertEqual(hidden_manual_history(self.db, "desk"), ((), ()))
        archive_manual_tickets(self.db, "desk", ["expired"])
        self.db.execute("""INSERT INTO fills(account,symbol,id,order_id,time,payload)
            VALUES('desk','BTC-USDT','trade','venue-expired',1,'{}')""")
        self.assertEqual(hidden_manual_history(self.db, "desk"), ((), ()))
        with self.assertRaises(ExecutionError):
            archive_manual_tickets(self.db, "desk", ["expired"])
        self.db.execute("UPDATE orders SET filled='0.0001' WHERE client_id='client-unrelated'")
        with self.assertRaises(ExecutionError):
            archive_manual_tickets(self.db, "other", ["unrelated"])
