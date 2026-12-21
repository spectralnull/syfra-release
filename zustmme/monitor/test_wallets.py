from contextlib import closing
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import json
import sqlite3
import unittest
from unittest.mock import patch
import wallets


def request(action, name, rev, **options):
    return {"action": action, "walletId": name, "requestId": str(uuid4()), "expectedRevision": rev, **options}


class WalletTests(unittest.TestCase):
    def test_create_resume_and_preserve_legacy_cash_positions_and_funding(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            legacy = wallets.db_path(folder, "default")
            with closing(sqlite3.connect(legacy)) as db, db:
                db.execute("CREATE TABLE wallet(id INTEGER PRIMARY KEY,value TEXT)")
                old = {"cash":"985.00", "positions":{"BTCUSDT":{}}, "funding":[{"id":"pending"}]}
                db.execute("INSERT INTO wallet VALUES (1,?)", (json.dumps(old),))
            self.assertEqual(wallets.status(folder)["wallets"][0]["initialCapitalUsdt"], "1000")
            req = request("paper-create", "swing", 0, initialCapitalUsdt="2450.25")
            created = wallets.command(folder, req)
            self.assertEqual(created["activeWalletId"], "swing")
            self.assertEqual(wallets.command(folder, req), created)
            self.assertEqual(created["wallets"][1]["cashUsdt"], "2450.25")
            with self.assertRaisesRegex(wallets.WalletError, "selection changed"):
                wallets.command(folder, request("paper-resume","default",0))
            resumed = wallets.command(folder, request("paper-resume","default",1))
            self.assertEqual(resumed["wallets"][0]["cashUsdt"], "985.00")
            with closing(wallets.readonly(legacy)) as db:
                saved = json.loads(db.execute("SELECT value FROM wallet WHERE id=1").fetchone()[0])
            self.assertGreater(saved.pop("selected_after_ms"), 0)
            self.assertEqual(saved, old)
            with self.assertRaisesRegex(wallets.WalletError, "Unknown or incomplete"):
                wallets.command(folder, request("paper-resume","swing",2,initialCapitalUsdt="200"))
            with self.assertRaisesRegex(wallets.WalletError, "already uses"):
                wallets.command(folder, request("paper-create","swing",2,initialCapitalUsdt="9999"))

    def test_first_creation_and_input_validation(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertEqual(wallets.status(folder)["wallets"], [])
            for amount in ["0","1e3","-2","NaN","0.000000001"]:
                with self.assertRaises(wallets.WalletError):
                    wallets.command(folder,request("paper-create","one",0,initialCapitalUsdt=amount))
            # SQLite may have created the attached DB file before a rolled-back create.
            (folder/"wallets").mkdir(exist_ok=True)
            (folder/"wallets/alpha.sqlite3").touch()
            self.assertEqual(wallets.command(folder,request("paper-create","alpha",0,initialCapitalUsdt="2000"))["wallets"][0]["initialCapitalUsdt"], "2000")
            with self.assertRaises(wallets.WalletError):
                wallets.command(folder,request("paper-create","../escape",1,initialCapitalUsdt="2000"))

    def test_inactive_wallet_manages_position_then_unsettled_funding_with_one_feed(self):
        import market
        import paper

        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / "monitor"
            wallets.command(folder, request("paper-create", "alpha", 0, initialCapitalUsdt="2500"))
            alpha = wallets.db_path(folder, "alpha")
            spec = dict(strategy_id="test-t8", symbol="BTCUSDT", slippage_bps=0, fee_bps=0, tick_size=".01",
                        hold_bars=8, quantity_step="1", fixed_quote_usdt=200, minimum_quantity=1, minimum_notional_usdt=1)
            signal = {"side":"long", "bar_end":0, "receipts":{"long":{"id":"test", "available_at":1, "valid_until":500}}}
            settlement = 4 * market.STEP
            tick = dict(at=100, event=100, mark="100", last="100", next_funding=settlement)
            with closing(sqlite3.connect(alpha)) as db, db:
                state = paper.ledger(db)
                self.assertTrue(paper.enter(db, state, spec, signal, tick))
                paper.save(db, state)
            wallets.command(folder, request("paper-create", "beta", 1, initialCapitalUsdt="3700"))
            now, snapshots = 200, []

            def price(symbol):
                self.assertEqual(symbol, "BTCUSDT")
                return dict(tick, at=now, event=now, mark="105", last="105",
                            next_funding=settlement if now < settlement else settlement * 4)

            def between_cycles(_):
                nonlocal now
                view = json.loads((folder / "status.json").read_text())
                snapshots.append(view)
                if len(snapshots) == 1:
                    self.assertEqual(view["positions"], [])
                    resumed = wallets.command(folder, request("paper-resume", "alpha", 2))
                    self.assertEqual(resumed["wallets"][0]["positions"], 1)
                    now += 100
                elif len(snapshots) == 2:
                    self.assertEqual(view["positions"][0]["quantity"], "2")
                    self.assertEqual(view["equity_usdt"], 2510)
                    wallets.command(folder, request("paper-resume", "beta", 3))
                    now = market.STEP * 8 + 10
                elif len(snapshots) == 3:
                    with closing(sqlite3.connect(alpha)) as db:
                        state = paper.ledger(db)
                        self.assertEqual(state["positions"], {})
                        self.assertEqual(len(state["funding"]), 1)
                    self.assertIn("Paper wallet alpha", view["errors"][0])
                    wallets.command(folder, request("paper-resume", "alpha", 4))
                    wallets.command(folder, request("paper-resume", "beta", 5))
                    now += 100
                elif len(snapshots) == 4:
                    self.assertEqual(view["errors"], [])
                    self.assertEqual(view["cash_usdt"], 3700)
                    self.assertEqual(view["fills"], [])
                    wallets.command(folder, request("paper-resume", "alpha", 6))
                    now += 100
                else:
                    raise StopIteration

            settlements = [({"list": []}, None, None, None),
                           ({"list": [{"symbol": "BTCUSDT", "fundingRateTimestamp": str(settlement)}]}, None, None, None)]
            with patch("sys.argv", ["paper.py", "--state-dir", tmp]), patch.object(paper, "milliseconds", side_effect=lambda: now), \
                    patch.object(paper.time, "sleep", side_effect=between_cycles), patch.object(paper, "Feed", wraps=paper.Feed) as feed, \
                    patch.object(paper, "quote", side_effect=price) as quotes, patch.object(market, "public", side_effect=settlements) as history, \
                    patch.object(paper, "funding_record", return_value=(Decimal(".01"), Decimal("100"))) as rate:
                with self.assertRaises(StopIteration):
                    paper.main()
            self.assertEqual([view["wallet_id"] for view in snapshots], ["beta","alpha","beta","beta","alpha"])
            self.assertEqual(feed.call_count, 1)
            self.assertEqual(quotes.call_count, 3)
            self.assertEqual(history.call_count, 2)
            rate.assert_called_once_with("BTCUSDT", settlement)
            final = snapshots[-1]
            self.assertEqual(final["cash_usdt"], 2508)
            self.assertEqual(final["pnl_usdt"], 8)
            self.assertEqual(final["pending_funding_count"], 0)
            self.assertEqual([fill["action"] for fill in final["fills"]], ["funding", "close", "open"])
            self.assertEqual(final["trades"][0]["pnl"], 8)

    def test_resumed_wallet_admits_only_closes_after_selection(self):
        from test_shared_entries import CATALOG, CAMPAIGN, END, Feed, spec
        import paper

        with TemporaryDirectory() as tmp:
            root, folder = Path(tmp), Path(tmp) / "monitor"
            profile = {"rule_version": paper.RULE_ID, "catalog_id": CATALOG}
            (root / "factory.json").write_text(json.dumps({"campaign_id": CAMPAIGN, "profile": profile, "approved": [spec()]}))
            wallets.command(folder, request("paper-create", "alpha", 0, initialCapitalUsdt="1500"))
            source = Feed()

            def selected_cycle(at):
                _, active, _ = wallets.selection(folder)
                source.now = at
                quote = {"at":at, "event":at, "mark":"100", "last":"100", "next_funding":at + paper.STEP * 16}
                with closing(sqlite3.connect(wallets.db_path(folder, active))) as db, \
                        patch.object(paper, "milliseconds", return_value=at), patch.object(paper,"quote",return_value=quote):
                    return paper.cycle(db, source, root)

            self.assertEqual(selected_cycle(END + 100)["fills"], [])
            wallets.command(folder, request("paper-create", "beta", 1, initialCapitalUsdt="2500"))
            self.assertEqual(selected_cycle(END + 200)["fills"], [])
            current = END + paper.STEP
            self.assertEqual(len(selected_cycle(current + 500)["fills"]), 1)
            with patch.object(wallets.time, "time_ns", return_value=(current + 750) * 1_000_000):
                wallets.command(folder, request("paper-resume", "alpha", 2))
            self.assertEqual(selected_cycle(current + 900)["fills"], [])
            self.assertEqual(len(selected_cycle(current + paper.STEP + 500)["fills"]), 1)
