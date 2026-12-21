"""Offline Discord transport with disposable, production-shaped ledgers."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from execution import notifications as alerts
from execution.store import open_ledger

HOOK = "https://discord.com/api/webhooks/123/" + "A" * 64
SECOND = HOOK.replace("123", "456")
START = 1_700_000_000_000


def fields(message):
    return {f["name"]: f["value"] for f in message["embeds"][0]["fields"]}


class DiscordTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.live = self.root / "live"
        self.db = alerts.database(self.root)
        self.addCleanup(self.db.close)
        self.now = START
        mock = patch.object(alerts, "discord", return_value=(204, 0))
        self.wire = mock.start()
        self.addCleanup(mock.stop)

    def save(self, venue="paper", hook=HOOK, opened=True, closed=True, revision=0):
        return alerts.configure(self.db, self.root, dict(venue=venue, action="save", revision=revision,
                                webhook=hook, open=opened, close=closed), lambda: self.now)

    def tick(self, elapsed=1000):
        self.now += elapsed
        alerts.poll(self.db, self.root, self.live, lambda: self.now)

    def paper(self, folder=None, cash="100.4", filename="paper.sqlite3"):
        folder = folder or self.root / "monitor"
        folder.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(folder / filename, isolation_level=None)
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE wallet(id INTEGER PRIMARY KEY,value TEXT);
            CREATE TABLE fills(id INTEGER PRIMARY KEY,value TEXT);
            CREATE TABLE trades(symbol TEXT,opened INTEGER,value TEXT,PRIMARY KEY(symbol,opened));""")
        db.execute("INSERT INTO wallet VALUES(1,?)", (json.dumps(dict(cash=cash, funding=[])),))
        return db

    def fill(self, db, kind, delay, delta, **details):
        row = dict(action=kind, at_ms=START+delay, time="date"+str(delay), symbol="BTCUSDT",
                   side="short", quantity="2", price="12.500", pnl_usdt=delta, **details)
        db.execute("INSERT INTO fills(value) VALUES(?)", (json.dumps(row),))

    def test_preferences_are_private_versioned_and_strict(self):
        self.assertFalse(any(c["configured"] for c in alerts.public(self.db).values()))
        for bad in [HOOK.replace("https:", "http:"), HOOK.replace("discord.com", "discord.com.example"),
                    HOOK.replace("discord.com", "localhost"), HOOK + "?redirect=1", HOOK + "\n", {}, None, ""]:
            self.assertEqual(self.save(hook=bad)[0], 400)
        self.assertEqual(self.save(opened=1)[0], 400)
        self.assertEqual(self.save(venue="unknown")[0], 400)
        status, result = self.save(closed=False)
        self.assertEqual(status, 200)
        self.assertNotIn(HOOK, json.dumps(result))
        self.assertTrue(result["paper"]["open"])
        self.assertFalse(result["paper"]["close"])
        self.assertFalse(result["bybit"]["configured"])
        self.assertEqual(self.save()[0], 409)
        self.assertEqual(self.save(hook="", revision=1)[0], 200)
        self.wire.assert_not_called()
        test = dict(action="test", venue="paper", revision=2)
        self.assertEqual(alerts.configure(self.db, self.root, test)[0], 200)
        self.assertEqual(self.wire.call_args.args[0], HOOK)
        self.wire.side_effect = TimeoutError(HOOK)
        code, result = alerts.configure(self.db, self.root, test)
        self.assertEqual(code, 502)
        self.assertNotIn(HOOK, str(result))
        self.assertFalse(self.save(hook=None, opened=False, closed=False, revision=2)[1]["paper"]["configured"])

    def test_short_round_trip_partial_funding_margin_and_restart(self):
        paper = self.paper()
        self.fill(paper, "open", 0, "-0.1")  # Existing at activation.
        self.save()
        self.fill(paper, "open", 1, "-0.1", strategy_id="BTCUSDT:Reversão_SMA", leverage="10")
        self.fill(paper, "reduce", 2, "0.2")
        self.fill(paper, "funding", -100, "-0.1")
        self.fill(paper, "close", 3, "0.4", leverage="10")
        trade = dict(opened_ms=START+1, closed_at="date3", quantity="2", side="short", entry_price="12.5",
                     strategy_id="BTCUSDT:Reversão_SMA",
                     exit_price="12.1", net_before_funding="0.5", fees_usdt="0.3", funding_usdt="-0.1")
        paper.execute("INSERT INTO trades VALUES('BTCUSDT',?,?)", (START+1, json.dumps(trade)))
        self.tick()
        self.db.close()
        self.db = alerts.database(self.root)
        self.addCleanup(self.db.close)
        self.tick()
        first, last = [c.args[1] for c in self.wire.call_args_list]
        entry = {"Estratégia": "Reversão SMA", "Entrada": "12.5 USDT", "Quantidade": "2",
                 "Margem utilizada": "2.5 USDT", "Alavancagem": "10x"}
        self.assertEqual(fields(first), entry)
        self.assertEqual(last["embeds"][0]["title"], "Posição fechada · BTCUSDT · SHORT")
        self.assertEqual(fields(last), {**entry, "Saída": "12.1 USDT", "PnL líquido": "0.4 USDT"})
        self.assertEqual(last["allowed_mentions"], {"parse": []})
        self.assertEqual(paper.execute("SELECT count(*) FROM fills").fetchone()[0], 5)

    def test_only_paper_scope_and_registered_wallet_no_duplicates(self):
        runtimes = self.root / "account-runtimes"
        runtimes.mkdir()
        (runtimes / "legacy-owner.json").write_text(json.dumps(dict(venue="bingx", accountId="a", environment="vst")))
        self.save()
        self.fill(self.paper(), "open", 1, "-0.2")
        folder = runtimes / "paper/monitor"
        self.fill(self.paper(folder), "open", 1, "-0.2")
        registry = sqlite3.connect(folder / "wallet-registry.sqlite3")
        registry.executescript("CREATE TABLE accounts(name TEXT); INSERT INTO accounts VALUES('sim');")
        registry.close()
        wallets = folder / "wallets"
        # Reuse the same fill ID in another wallet.
        self.fill(self.paper(wallets, filename="sim.sqlite3"), "open", 1, "-0.2")
        self.tick()
        self.tick()
        self.assertEqual({c.args[1]["embeds"][0]["description"] for c in self.wire.call_args_list},
                         {"Paper · Simulação · sim", "Paper · Simulação · default"})
        self.assertEqual(self.wire.call_count, 2)

    def test_future_fill_and_resume_after_incomplete_trade(self):
        self.save()
        paper = self.paper(cash="0")
        self.fill(paper, "open", 1200, "-0.1")
        self.tick()
        self.wire.assert_not_called()
        self.tick()
        with patch("execution.notification_events.event", side_effect=AssertionError("unchanged ledger")):
            self.tick()
        self.fill(paper, "close", 3001, "0")
        self.tick()
        self.assertEqual(alerts.public(self.db)["paper"]["status"], "source")
        trade = dict(opened_ms=START+1200, closed_at="date3001", quantity="2", side="short", entry_price="12.5",
                     exit_price="12.5", net_before_funding="-0.2", fees_usdt="0.2", funding_usdt="0")
        paper.execute("INSERT INTO trades VALUES('BTCUSDT',?,?)", (START+1200, json.dumps(trade)))
        paper.execute("UPDATE wallet SET value=?", (json.dumps(dict(cash="0",
                      funding=[dict(symbol="BTCUSDT", opened_ms=START+1200)])),))
        self.tick()
        self.assertEqual(self.wire.call_count, 2)
        values = fields(self.wire.call_args.args[1])
        self.assertEqual(values["Estratégia"], "Indisponível")
        self.assertEqual(values["Margem utilizada"], "Indisponível")
        self.assertEqual(values["Alavancagem"], "Indisponível")
        self.assertEqual(values["PnL líquido"], "Indisponível")
        self.assertNotIn("Saldo da carteira", values)
        self.assertNotIn("PnL realizado bruto", values)

    def test_paper_legacy_partial_and_reopened_position(self):
        self.save()
        paper = self.paper()
        self.fill(paper, "open", 1, "0", strategy_id="old")
        self.fill(paper, "open", 2, "0", strategy_id="new")
        position = dict(opened_ms=START+2, side="short", leverage="5", closed_quantity="1", margin_usdt="2.5")
        paper.execute("UPDATE wallet SET value=?", (json.dumps(dict(positions={"BTCUSDT": position}, funding=[])),))
        self.tick()
        old, current = [fields(c.args[1]) for c in self.wire.call_args_list]
        self.assertEqual(old["Margem utilizada"], "Indisponível")
        self.assertEqual(current["Margem utilizada"], "5 USDT")
        self.assertEqual(current["Alavancagem"], "5x")

    def test_pending_old_embed_never_sends_wallet_or_gross_pnl(self):
        self.save()
        embed = dict(footer={"text": "Saldo observado em ..."}, fields=[
            dict(name="PnL realizado bruto", value="4 USDT"), dict(name="Saldo da carteira", value="999 USDT"),
            dict(name="PnL líquido", value="3 USDT")])
        self.db.execute("INSERT INTO deliveries VALUES('old','paper','close',?,?,?,1)",
                        (START+1, json.dumps(dict(embeds=[embed])), START+2))
        self.wire.side_effect = [(500, 0), (204, 0)]
        self.tick()
        self.tick(10000)
        self.assertEqual(self.wire.call_count, 2)
        for call in self.wire.call_args_list:
            self.assertEqual(fields(call.args[1]), {"PnL líquido": "3 USDT"})
            self.assertNotIn("footer", call.args[1]["embeds"][0])

    def test_pending_retry_is_cancelled_on_hook_change(self):
        self.save()
        paper = self.paper()
        self.fill(paper, "open", 1, "-0.1")
        self.wire.side_effect = TimeoutError(HOOK)
        self.tick()
        self.assertEqual(alerts.public(self.db)["paper"]["status"], "retry")
        self.save(hook=SECOND, revision=1)
        self.tick(30000)
        self.assertEqual(self.wire.call_count, 1)

    def test_power_disable_routing_change_and_no_backlog(self):
        self.save()
        db = self.paper()
        self.fill(db, "open", 1, "-0.01")
        power = self.root / "syfra-power.json"
        power.write_text('{"phase":"off"}')
        self.tick()
        self.assertEqual(alerts.configure(self.db, self.root, dict(venue="paper", action="test", revision=1))[0], 409)
        self.wire.assert_not_called()
        power.write_text('{"phase":"on"}')
        self.save(hook=SECOND, revision=1)
        self.tick()
        self.wire.assert_not_called()
        self.fill(db, "open", 2001, "-0.01")
        self.tick()
        self.assertEqual(self.wire.call_args.args[0], SECOND)
        self.save(hook="", opened=False, revision=2)
        self.fill(db, "open", 3001, "-0.01")
        self.tick()
        self.assertEqual(self.wire.call_count, 1)

    def test_retry_after_and_permanent_failure(self):
        self.save()
        paper = self.paper()
        self.fill(paper, "open", 1, "-0.1")
        self.wire.side_effect = [(429, 10), (204, 0), (404, 0)]
        self.tick()
        self.assertEqual(alerts.public(self.db)["paper"]["status"], "retry")
        self.tick(9999)
        self.assertEqual(self.wire.call_count, 1)
        self.tick(1)
        self.assertEqual(self.wire.call_args_list[0], self.wire.call_args_list[1])
        self.fill(paper, "open", 11001, "-0.1")
        self.tick()
        self.tick()
        self.assertEqual(self.wire.call_count, 3)
        self.assertEqual(alerts.public(self.db)["paper"]["status"], "failed")
        self.tick(alerts.DAY)
        self.assertEqual(self.db.execute("SELECT count(*) FROM deliveries").fetchone()[0], 0)

    def test_reconciled_lots_isolated_by_account_and_venue(self):
        db = open_ledger(self.live)
        self.addCleanup(db.close)
        configs = []
        for account, venue, env, hook in (("one", "bybit", "testnet", HOOK), ("two", "bingx", "vst", SECOND)):
            configs.append(dict(id=account, venue=venue, environment=env, alias="private", api_key_ref="API", secret_key_ref="SECRET"))
            self.save(venue, hook)
            db.execute("INSERT INTO accounts(id,venue,env,alias,uid,reconciled) VALUES(?,?,?,'private',?,?)",
                       (account, venue, env, account, START+100))

        def order(account, name, qty, stamp, exit=False, pnl="0"):
            parent = account + "a" if exit else None
            side = "sell" if exit else "buy"
            db.execute("""INSERT INTO orders(client_id,account,signal_symbol,symbol,campaign,receipt,strategy,
                bar,due,purpose,parent,side,qty,reserved,mapping,created,status,venue_id,filled)
                VALUES(?,?,'BTCUSDT','BTCUSDT','campaign','manual:1','s',1,0,?,?,?,?,'1','v',0,'filled',?,?)""",
                       (account+name, account, "exit" if exit else "entry", parent, side, qty, name, qty))
            db.execute("INSERT INTO fills VALUES(?,'BTCUSDT',?,?,?,?)", (account, name, name, START+stamp,
                       json.dumps(dict(price="99" if exit else "100", side=side, qty=qty, pnl=pnl, feeAsset="USDT", fee="0.1"))))

        def snapshot(account, qty, cash, margin=None, leverage=None, **extra):
            positions = [dict(symbol="BTCUSDT", side="long", quantity=qty,
                              initialMargin=margin, leverage=leverage)] if qty else []
            db.execute("UPDATE accounts SET snapshot=? WHERE id=?", (json.dumps(dict(accountId=account,
                       walletBalance=cash, equity="999", realizedPnl="888", positions=positions, **extra)), account))

        (self.live / "accounts.json").write_text(json.dumps(configs))
        order("one", "a", "2", 10)
        order("two", "a", "2", 10)
        db.execute("UPDATE orders SET receipt='monitor',strategy='BTCUSDT:Trend_15m' WHERE account='two'")
        db.execute("INSERT INTO monitor_margin_entries VALUES('twoa','800','5','0.001')")
        snapshot("one", "2", "103", margin="20.15", leverage="10")
        snapshot("two", "2", "205", positionFillHistoryPending=True)
        self.tick()
        self.assertEqual(self.wire.call_count, 1)
        self.assertEqual(self.wire.call_args.args[0], HOOK)
        opening = {"Estratégia": "Manual", "Margem utilizada": "20.15 USDT", "Alavancagem": "10x",
                   "Entrada": "100 USDT", "Quantidade": "2"}
        self.assertEqual(fields(self.wire.call_args.args[1]), opening)
        self.assertNotIn("footer", self.wire.call_args.args[1]["embeds"][0])
        self.db.close()
        self.db = alerts.database(self.root)
        self.addCleanup(self.db.close)
        # First confirmed snapshot follows a reduction. Do not use the remaining
        # quantity, residual margin or requested notional to describe this entry.
        order("two", "b", "1", 20, True, "-1")
        snapshot("two", "1", "205", margin="20")
        order("one", "b", "1", 20, True, "-1")
        snapshot("one", "1", "101.9", margin="10", leverage="10")
        self.tick()
        self.assertEqual(self.wire.call_count, 2)
        self.assertEqual(self.wire.call_args.args[0], SECOND)
        self.assertIn("BingX · VST", str(self.wire.call_args.args[1]))
        bingx = fields(self.wire.call_args.args[1])
        self.assertEqual(bingx["Estratégia"], "Trend 15m")
        self.assertEqual(bingx["Quantidade"], "2")
        self.assertEqual(bingx["Alavancagem"], "5x")
        self.assertEqual(bingx["Margem utilizada"], "≈ 40 USDT")
        order("one", "c", "1", 30, True, "-1")
        snapshot("one", None, "100.8")
        db.execute("INSERT INTO history_cursor VALUES('one','BTCUSDT',?)", (START+100,))
        self.tick()
        self.tick()
        self.assertEqual(self.wire.call_count, 3)
        hook, message = self.wire.call_args.args
        self.assertEqual(hook, HOOK)
        self.assertEqual(fields(message), {**opening, "Saída": "99 USDT", "PnL líquido": "-2.3 USDT"})
        self.assertNotIn("footer", message["embeds"][0])
        self.assertFalse(self.db.execute("SELECT 1 FROM entry_terms WHERE venue='bybit'").fetchone())
        self.assertNotIn("private", str(message))
        order("two", "c", "1", 30, True, "-1")
        snapshot("two", None, "202.7")
        db.execute("INSERT INTO history_cursor VALUES('two','BTCUSDT',?)", (START+100,))
        self.tick()
        self.assertEqual(self.wire.call_count, 4)
        self.assertEqual(fields(self.wire.call_args.args[1]), {**bingx, "Saída": "99 USDT", "PnL líquido": "-2.3 USDT"})
        self.assertEqual(db.execute("SELECT count(*) FROM orders").fetchone()[0], 6)

    def test_unusable_multiplier_and_untrusted_strategy_do_not_break_alert(self):
        self.save()
        paper = self.paper()
        self.fill(paper, "open", 1, "0", strategy_id=HOOK, leverage="0")
        self.tick()
        message = self.wire.call_args.args[1]
        self.assertNotIn(HOOK, str(message))
        for name in ("Margem utilizada", "Estratégia", "Alavancagem"):
            self.assertEqual(fields(message)[name], "Indisponível")


class TransportTests(unittest.TestCase):
    @patch("execution.notifications.HTTPSConnection")
    def test_https_only_no_redirects(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 302
        response.getheader.return_value = "12"
        self.assertEqual(alerts.discord("http://localhost:8000", {}), (400, 0))
        connect.assert_not_called()
        self.assertEqual(alerts.discord(HOOK, {}), (302, 12))
        connect.assert_called_once_with("discord.com", timeout=4)
        self.assertEqual(connect.return_value.request.call_args.args[:2], ("POST", HOOK.split(".com")[1] + "?wait=true"))
        connect.return_value.close.assert_called_once()
