import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from execution.store import open_ledger
from execution.wallet_view import DAY_MS, wallet_ledger
from execution.worker import public_projection


class WalletViewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = open_ledger(self.root)
        self.addCleanup(self.db.close)
        self.now = 3 * DAY_MS
        self.db.execute("INSERT INTO accounts(id,venue,env,alias) VALUES('desk','bingx','vst','desk')")
        self.db.execute("INSERT INTO history_cursor VALUES('desk','BTC-USDT',?)", (self.now,))

    def order(self, name, receipt, parent=None):
        self.db.execute("""INSERT INTO orders(client_id,account,signal_symbol,symbol,campaign,receipt,strategy,
            bar,due,purpose,parent,side,qty,reserved,mapping,created,status,venue_id,filled)
            VALUES(?,'desk','BTCUSDT','BTC-USDT','campaign',?,'sweep',
            (SELECT count(*) FROM orders),0,?,?,?,'1','1','v',0,'filled',?,'1')""",
                        (name, receipt, 'exit' if parent else 'entry', parent, 'sell' if parent else 'buy', name))

    def fill(self, order, tag, pnl, *, stamp=None, fee="0.01", asset="USDT", side="buy"):
        self.db.execute("INSERT INTO fills VALUES('desk','BTC-USDT',?,?,?,?)",
                        (tag, order, self.now if stamp is None else stamp,
                         json.dumps(dict(pnl=pnl, fee=fee, feeAsset=asset, side=side))))

    def test_full_ledger_even_when_multiple_origins_share_symbol_or_external_reduces_a_manual_position(self):
        self.order('signal', 'receipt')
        self.order('trade', 'manual:trade')
        self.order('reduce', 'manual:reduce-signal', parent='signal')
        for n in range(105):
            self.fill('signal', str(n), "0")
        self.fill('trade', 'manual-open', '0')
        self.fill('reduce', 'partial', '1', side='sell')
        self.fill('exchange', 'trade-close', '5', side='sell')
        self.db.execute("INSERT INTO external_close_fills VALUES('desk','BTC-USDT','trade-close','trade')")
        self.fill('exchange', 'external', '-2', side='sell')
        self.fill('trade', 'expired', '1000', stamp=self.now-DAY_MS)
        self.fill('signal', 'future', '1000', stamp=self.now+1)
        self.db.execute("INSERT INTO funding VALUES('desk','BTC-USDT','s',?,?)",
                        (self.now, json.dumps(dict(asset='USDT', amount='0.50'))))
        self.db.execute("INSERT INTO fills SELECT 'other',symbol,id,order_id,time,payload FROM fills")
        result = wallet_ledger(self.db, 'desk', self.now)
        # 105 entry fees + partial exit, manual open and verified exchange close;
        # the additional external fill and contract funding belong to the total only.
        self.assertEqual(result, {"monitor": "-0.06", "manual": "4.98", "all": "3.41"})

    def test_unknown_coverage_and_fee_currency_never_become_fabricated_zeros(self):
        self.assertIsNone(wallet_ledger(self.db, 'unseen', self.now))
        self.assertIsNone(wallet_ledger(self.db, 'desk', self.now + DAY_MS))
        self.assertEqual(wallet_ledger(self.db, 'desk', self.now),
                         {"all": "0", "monitor": "0", "manual": "0"})
        self.order('trade', 'manual:t')
        self.fill('trade', 'unpriced-fee', '1', asset='BGB')
        self.assertEqual(wallet_ledger(self.db, 'desk', self.now),
                         {"all": None, "monitor": "0", "manual": None})

    def test_ambiguous_order_ids_never_inflate_or_misattribute_cash_flow(self):
        self.order('trade', 'manual:t')
        self.order('signal', 'receipt')
        self.db.execute("UPDATE orders SET venue_id='duplicate'")
        self.fill('duplicate', 'one', '1')
        self.db.execute("DROP TABLE external_close_fills")
        self.assertEqual(wallet_ledger(self.db, 'desk', self.now),
                         {"all": "0.99", "monitor": "0", "manual": "0"})

    def test_status_reads_wallet_metrics_without_a_running_worker_or_a_schema_migration(self):
        registry = {"desk": {"alias": "Desk", "venue": "bingx", "environment": "vst"}}
        snapshot = json.dumps({"accountId": "fixture", "positionSnapshotMs": self.now})
        self.db.execute("UPDATE accounts SET uid='fixture',snapshot=? WHERE id='desk'", (snapshot,))
        self.db.execute("PRAGMA query_only=ON")
        result = public_projection(self.db, registry, self.root, None)
        self.assertEqual(result["accounts"][0]["walletDay"], {"all": "0", "monitor": "0", "manual": "0"})
        with patch("execution.wallet_view.wallet_ledger", side_effect=sqlite3.OperationalError("history unavailable")):
            degraded = public_projection(self.db, registry, self.root, None)
        self.assertEqual(degraded["accounts"][0], {**result["accounts"][0], "walletDay": None})
