import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from execution.store import open_ledger
from execution.system_market import market, valid
from execution.system_view import read


class SystemView(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = open_ledger(self.root)
        self.addCleanup(self.db.close)
        self.query = {"scope": "bingx/vst/alpha", "at": 200000000, "today": 150000000, "since": 0}
        snap = {"accountId": "UID", "positions": [{"symbol": "X-USDT", "side": "long", "quantity": "2"}]}
        self.db.execute(
            "INSERT INTO accounts(id,alias,venue,env,uid,snapshot) VALUES('alpha','A','bingx','vst','UID',?)",
            (json.dumps(snap),),
        )
        self.db.execute(
            "INSERT INTO history_cursor(account,symbol,until_ms) VALUES('alpha','X-USDT',200000000)"
        )
        self.bar = 0

    def order(self, key, time, qty, parent=None, symbol="X-USDT", pnl="0"):
        self.bar += 1
        side = "sell" if parent else "buy"
        self.db.execute(
            """
          INSERT INTO orders(client_id,account,signal_symbol,symbol,campaign,receipt,strategy,bar,due,
            purpose,parent,side,qty,reserved,mapping,created,status,venue_id,filled)
          VALUES(?,'alpha','XUSDT',?,'campaign','signal',?,?,99,?,?,?,?,'100','v',?,'filled',?,?)
        """,
            (
                key,
                symbol,
                parent or key,
                self.bar,
                "exit" if parent else "entry",
                parent,
                side,
                str(qty),
                time,
                key,
                str(qty),
            ),
        )
        fill = {
            "id": key,
            "symbol": symbol,
            "orderId": key,
            "time": time,
            "side": side,
            "qty": str(qty),
            "price": "20",
            "fee": "0.1",
            "feeAsset": "USDT",
            "pnl": pnl,
        }
        for _ in range(2):
            self.db.execute(
                "INSERT OR IGNORE INTO fills VALUES('alpha',?,?,?,?,?)",
                (symbol, key, key, time, json.dumps(fill)),
            )

    def view(self):
        return read(self.root, self.root, self.query)

    def test_shared_contract_reductions_final_close_and_reconnect(self):
        self.order("s1", 130000000, 2)
        self.order("s2", 130000000, 2)
        self.order("leg", 160000000, 1, "s1", pnl="1")
        self.order("final", 170000000, 1, "s1", pnl="2")
        first = self.view()
        self.assertEqual(first, self.view())
        closed, active = first["trades"]
        self.assertEqual(closed["net"], 2.7)
        self.assertIsNone(active["net"])
        self.assertIsNone(active["closed"])
        self.assertEqual(first["today"], 2.8)
        self.assertEqual(first["rolling"], 2.6)
        self.assertEqual(
            [f["kind"] for f in first["events"] if f["trade"] == "s1"], ["open", "reduce", "close"]
        )
        self.assertEqual(first["costs"][0]["volume"], 120)
        self.query["since"] = 165000000
        page = self.view()
        self.assertEqual([e["kind"] for e in page["events"]], ["close"])
        self.assertEqual(page["trades"], first["trades"])
        self.assertEqual(page["costs"][0]["volume"], 20)

    def test_history_is_not_truncated_at_one_hundred(self):
        for i in range(123):
            self.order("a" + str(i), 120000000 + i, 1)
            self.order("b" + str(i), 130000000 + i, 1, "a" + str(i))
        result = self.view()
        self.assertEqual(len(result["trades"]), 123)
        self.assertEqual(len(result["events"]), 246)

    def test_wrong_scope_is_rejected(self):
        for scope in ["bingx/mainnet/alpha", "bybit/testnet/alpha", "bingx/vst/beta"]:
            self.query["scope"] = scope
            with self.assertRaises(ValueError):
                self.view()

    def test_unattributed_settlement_never_assigned_to_a_trade(self):
        self.order("a", 160000000, 1)
        self.order("b", 170000000, 1, "a")
        self.db.execute(
            "INSERT INTO funding VALUES('alpha','X-USDT','f',165000000,?)",
            (json.dumps({"asset": "USDT", "amount": "-1"}),),
        )
        result = self.view()
        self.assertIsNone(result["trades"][0]["net"])
        self.assertEqual(result["today"], -1.2)

    def test_paper_uses_primary_key_and_never_pairs_by_proximity(self):
        folder = self.root / "monitor"
        folder.mkdir()
        with sqlite3.connect(folder / "paper.sqlite3") as db:
            db.executescript("""
              CREATE TABLE wallet(id INTEGER,value TEXT);
              CREATE TABLE trades(value TEXT);
              CREATE TABLE fills(id INTEGER PRIMARY KEY,value TEXT);
              CREATE TABLE equity(slot INTEGER,value TEXT);
            """)
            db.execute("INSERT INTO wallet VALUES(1,?)", (json.dumps({"positions": {}, "funding": []}),))
            lot = {
                "symbol": "XUSDT",
                "campaign_id": "test",
                "strategy_id": "a",
                "side": "long",
                "quantity": "1",
            }
            db.execute(
                "INSERT INTO trades VALUES(?)",
                (
                    json.dumps(
                        {
                            **lot,
                            "opened_ms": 160000000,
                            "closed_at": 170000000,
                            "entry_price": "1",
                            "exit_price": "2",
                            "net_before_funding": "0.8",
                            "funding_usdt": "-0.1",
                            "fees_usdt": "0.2",
                        }
                    ),
                ),
            )
            for action, at, price, pnl in [("open", 160000000, 1, -0.1), ("close", 170000000, 2, 0.9)]:
                db.execute(
                    "INSERT INTO fills(value) VALUES(?)",
                    (
                        json.dumps(
                            {
                                **lot,
                                "action": action,
                                "at_ms": at,
                                "price": str(price),
                                "pnl_usdt": str(pnl),
                                "fee_usdt": "0.1",
                            }
                        ),
                    ),
                )
        db.close()
        self.query.update(scope="paper", wallet="default")
        result = self.view()
        self.assertEqual(result["trades"][0]["net"], 0.7)
        self.assertEqual(result["missing"], 1)
        self.assertEqual([f["kind"] for f in result["events"]], ["open"])
        self.query["wallet"] = "another"
        with self.assertRaises(ValueError):
            self.view()

    @patch("execution.system_market.public")
    def test_closed_bars_only_and_no_venue_fallback(self, public):
        query = {**self.query, "symbol": "X-USDT", "view": "bars", "minutes": 15, "end": 1800000}
        public.return_value = [{"time": 900000, "open": 2, "high": 3, "low": 1, "close": 2}]
        self.assertEqual(len(market(self.root, query)["bars"]), 1)
        self.assertEqual(public.call_args.args[:2], ("bingx", "vst"))
        public.side_effect = ValueError()
        self.assertTrue(market(self.root, query)["issue"])
        self.assertEqual(valid([[0, 2, 1, 0, 2], [900000, 2, 3, 1, 2]], 0, 1700000, 900000), {})
        folder = self.root / "monitor"
        folder.mkdir()
        (folder / "status.json").write_text(json.dumps({"mode": "paper", "venue": "Bybit Linear"}))
        self.assertEqual(
            market(self.root, {**query, "scope": "paper", "wallet": "default", "replay": True})["bars"], []
        )
        self.assertEqual(public.call_count, 2)
