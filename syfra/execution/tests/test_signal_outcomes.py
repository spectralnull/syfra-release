import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from execution.signal_outcomes import execution_outcomes
from execution.signal_tape import read_page
from execution.store import external_db, open_ledger


class SignalOutcomeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.monitor = self.root / "monitor"
        self.monitor.mkdir()
        self.live = self.root / "custom-executor"
        self.src = sqlite3.connect(":memory:")
        self.addCleanup(self.src.close)
        self.src.execute("CREATE TABLE live_signal_events(seq INTEGER PRIMARY KEY,payload TEXT)")
        self.signal = {
            "side": "long", "entry_key": "rule", "bar_end": 100, "entry_receipt_id": "ENTRY",
            "receipts": {"long": {"id": "LONG", "outcome": "PASS"}, "short": {"id": "SHORT", "outcome": "FAIL"}},
        }

    def read(self, venue="paper", account="default"):
        return execution_outcomes(self.root, self.live, self.src, "camp", "SOLUSDT", 100, "rule",
                                  self.signal, ["A", "B"], venue, account)

    def test_detail_releases_the_monitor_snapshot_before_reading_the_wallet(self):
        self.wallet()
        (self.monitor / "status.json").write_text('{"campaign_id":"camp"}')
        with closing(sqlite3.connect(self.monitor / "signals.sqlite3", timeout=0)) as writer:
            writer.execute("CREATE TABLE decisions(campaign,symbol,bar_end,entry_key,original,variants)")
            with writer:
                writer.execute("INSERT INTO decisions VALUES ('camp','SOLUSDT',100,'rule',?,'[]')",
                               (json.dumps(self.signal),))
            event = read_page(self.root)["events"][0]
            query = dict(view="detail", campaign="camp", symbol="SOLUSDT", barEnd=100, entryKey="rule",
                         id=event["id"], receipt="ENTRY", venue="paper", account="default")

            def read_wallet(path):
                # A publisher must still be able to commit while the UI reads a different ledger.
                with writer:
                    writer.execute("INSERT INTO decisions VALUES ('camp','SOLUSDT',200,'next','{}','[]')")
                return external_db(path)

            with patch("execution.signal_outcomes.external_db", side_effect=read_wallet) as lookup:
                result = read_page(self.root, query=query)
                lookup.assert_called_once()
            self.assertEqual(result["entryReceiptId"], "ENTRY")
            self.assertEqual(writer.execute("SELECT count(*) FROM decisions").fetchone()[0], 2)

    def test_existing_mss_evaluation_is_reprojected_with_its_reason(self):
        (self.monitor / "status.json").write_text('{"campaign_id":"camp"}')
        receipt = dict(outcome="FAIL", reasons=["no_mss_pulse"], features={"valid": True})
        decision = dict(side=None, receipts=dict(long=receipt, short=receipt))
        with closing(sqlite3.connect(self.monitor / "signals.sqlite3")) as db, db:
            db.execute("CREATE TABLE decisions(campaign,symbol,bar_end,entry_key,original,variants)")
            db.execute("INSERT INTO decisions VALUES ('camp','SOLUSDT',100,'rule',?,'[]')",
                       (json.dumps(decision),))

        query = {"view": "evaluations"}
        page = read_page(self.root, query=query)
        cached = {key: value for key, value in page["checkpoint"].items() if key != "projection"}
        refreshed = read_page(self.root, previous=cached, query=query)
        self.assertEqual(refreshed["generation"], page["generation"])
        self.assertEqual(refreshed["events"][0]["long"]["reasons"], ["no mss pulse"])
        self.assertEqual(refreshed["events"][0]["short"]["reasons"], ["no mss pulse"])
        self.assertTrue(read_page(self.root, previous=refreshed["checkpoint"], query=query)["unchanged"])

    def wallet(self, name="default"):
        folder = self.monitor / "wallets"
        folder.mkdir(exist_ok=True)
        path = self.monitor / "paper.sqlite3" if name == "default" else folder / (name + ".sqlite3")
        db = sqlite3.connect(path, isolation_level=None)
        self.addCleanup(db.close)
        for table in ("observations", "fills"):
            db.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY,value TEXT)")
        return db

    def observation(self, db, name, **extra):
        data = {**self.signal, "campaign_id": "camp", "symbol": "SOLUSDT", "strategy_id": name, **extra}
        db.execute("INSERT INTO observations(value) VALUES(?)", (json.dumps(data),))

    def paper_fill(self, db, name, **extra):
        data = {"action": "open", "side": "long", "symbol": "SOLUSDT", "campaign_id": "camp",
                "strategy_id": name, "receipt_id": "LONG", "quantity": "1.750", "at_ms": 109, **extra}
        db.execute("INSERT INTO fills(value) VALUES(?)", (json.dumps(data),))

    def test_paper_variants_separate_directional_receipts_and_wallets(self):
        db = self.wallet()
        self.observation(db, "A")
        self.observation(db, "B", paper_entry_reason="position_already_open")
        self.paper_fill(db, "A")
        for blocked in ({"receipt_id": "ENTRY"}, {"receipt_id": "SHORT"}, {"campaign_id": "other"},
                        {"action": "close"}, {"symbol": "BTCUSDT"}, {"side": "short"}):
            self.paper_fill(db, "B", **blocked)
        outcomes = self.read()
        self.assertEqual([r["status"] for r in outcomes], ["opened", "declined"])
        self.assertEqual((outcomes[0]["quantity"], outcomes[0]["at"]), ("1.750", 109))
        self.assertIn("already has a position", outcomes[1]["message"])
        second = self.wallet("second")
        self.observation(second, "A", entry_key="different")
        self.observation(second, "B", entry_key=None, entry_receipt_id=None)
        selected = self.read("paper", "second")
        self.assertEqual([r["status"] for r in selected], ["no_record", "no_fill"])
        self.assertEqual(selected[1]["message"], "Sem fill de abertura registrado · motivo não informado")

    def test_signals_only_requires_bar_evidence_and_unknown_reasons_stay_private(self):
        self.signal["paperEntries"] = False
        self.assertEqual([r["status"] for r in self.read()], ["signals_only", "signals_only"])
        self.assertFalse((self.monitor / "paper.sqlite3").exists())
        del self.signal["paperEntries"]
        db = self.wallet()
        (self.monitor / "status.json").write_text('{"admission_state":"signals_only","paperEntries":false}')
        self.observation(db, "A", paper_entry_reason="PRIVATE-ERROR")
        rows = self.read()
        self.assertEqual([r["status"] for r in rows], ["declined", "no_record"])
        self.assertNotIn("PRIVATE", str(rows))
        self.observation(db, "B", paperEntries=False)
        self.assertEqual(self.read()[1]["status"], "signals_only")
        self.signal["paperEntries"] = False
        self.assertEqual(self.read()[0]["status"], "declined")
        self.signal["side"] = None
        self.assertEqual(self.read(), [])

    def test_paper_gtc_follows_its_order_before_a_fill_or_after_expiry(self):
        db = self.wallet()
        self.observation(db, "A", paper_order_id="order-1")
        order = dict(mode="chase_once", status="open", strategy_id="A", campaign_id="camp",
                     symbol="SOLUSDT", side="long", purpose="entry", quantity="2", limit_price="12.5")
        with db:
            db.execute("CREATE TABLE paper_orders(order_id TEXT PRIMARY KEY, created_ms INTEGER, value TEXT)")
            db.execute("INSERT INTO paper_orders VALUES('order-1', 100, ?)", (json.dumps(order),))
        outcome = self.read()[0]
        self.assertEqual((outcome["status"], outcome["timeInForce"], outcome["limitPrice"]), ("pending", "GTC", "12.5"))
        for updates, expected in [({"status": "cancelled"}, "cancelled"), ({"side": "short"}, "unavailable")]:
            with db:
                db.execute("UPDATE paper_orders SET value=?", (json.dumps({**order, **updates}),))
            self.assertEqual(self.read()[0]["status"], expected)
        with db:
            db.execute("UPDATE paper_orders SET value=?", (json.dumps(dict(order, status="cancelled",
                       mode="ioc", reason="ioc_unfilled")),))
        outcome = self.read()[0]
        self.assertEqual((outcome["status"], outcome["timeInForce"]), ("cancelled", "IOC"))
        self.assertIn("no executable volume", outcome["message"])

    def publish(self):
        envelope = {
            "entry_receipt_id": "ENTRY", "side_receipt_id": "LONG", "entry_key": "rule",
            "campaign_id": "camp", "bar_end_ms": 100, "signal_symbol": "SOLUSDT", "side": "long",
        }
        self.src.execute("INSERT INTO live_signal_events VALUES (9,?)", (json.dumps(envelope),))

    def accounts(self):
        db = open_ledger(self.live)
        self.addCleanup(db.close)
        for name in ("one", "two"):
            db.execute("INSERT INTO accounts(id,venue,env,alias,error) VALUES(?,'bingx','vst',?,'PRIVATE')", (name, name))
        return db

    def decision(self, db, account="one", reason="entry dispatched"):
        db.execute("INSERT INTO decisions VALUES(?,9,101,'SOLUSDT','ENTRY','A',?)", (account, reason))

    def test_bingx_spread_follows_only_the_exact_automatic_attempt(self):
        from execution.engine import projection
        from execution.worker import publish_heartbeat

        db = self.accounts()
        self.publish()
        self.decision(db, reason="Insufficient depth within the price bound.")
        for account, attempt, spread in (("one", "signal:9", "5.2"), ("one", "test:x", "4.6"),
                                         ("two", "signal:9", "99")):
            db.execute("""INSERT INTO bingx_entry_spreads(account,campaign,symbol,receipt,attempt,at,spread_bps,warning)
                          VALUES(?,'camp','SOLUSDT','ENTRY',?,103,?,?)""",
                       (account, attempt, spread, int(float(spread) > 5)))
        selected = self.read("bingx", "one")[0]
        self.assertEqual((selected["status"], selected["spreadBps"]), ("not_sent", "5.2"))
        self.assertNotIn("spreadBps", self.read("bingx", "two")[0])
        config = {"one": {"venue": "bingx", "environment": "vst", "alias": "one"}}
        publish_heartbeat(db, 105)
        account = projection(db, config, lambda: 105)["accounts"][0]
        self.assertEqual(account["bingxSpreadWarningBps"], "5")
        self.assertEqual(account["activity"][0]["spreadBps"], "5.2")
        db.execute("DROP TABLE bingx_entry_spreads")
        db.execute("DROP TABLE bingx_spread_worker")
        self.assertNotIn("spreadBps", self.read("bingx", "one")[0])
        legacy = projection(db, config, lambda: 105)["accounts"][0]
        self.assertIsNone(legacy["bingxSpreadWarningBps"])

    def test_live_partial_later_fill_requires_exact_account_native_contract_and_entry_order(self):
        db = self.accounts()
        self.assertEqual(self.read("bingx", "one")[0]["status"], "unpublished")
        self.publish()
        self.assertEqual(self.read("bingx", "one")[0]["status"], "no_record")
        self.decision(db)
        db.execute("""INSERT INTO orders(client_id,account,signal_symbol,symbol,campaign,receipt,
            strategy,bar,due,purpose,side,qty,reserved,mapping,created,status,venue_id,filled)
            VALUES('client','one','SOLUSDT','SOL-USDT','camp','ENTRY','A',100,999,
            'entry','buy','2','50','map',101,'partial','ord','1')""")
        def fill(account, symbol, order_id, ident, qty, at):
            db.execute("INSERT INTO fills VALUES(?,?,?,?,?,?)",
                       (account, symbol, ident, order_id, at, json.dumps({"side": "buy", "qty": qty})))
        fill("two", "SOL-USDT", "ord", "other-account", "4", 125)
        fill("one", "BTC-USDT", "ord", "other-symbol", "1", 126)
        fill("one", "SOL-USDT", "ord-exit", "other-order", "1", 127)
        self.assertEqual(self.read("bingx", "one")[0]["status"], "pending")
        fill("one", "SOL-USDT", "ord", "first", "0.123456789012345678", 128)
        viewed = self.read("bingx", "one")[0]
        self.assertEqual((viewed["status"], viewed["quantity"], viewed["at"], viewed["orderQuantity"]),
                         ("partial", "0.123456789012345678", 128, "2"))
        fill("one", "SOL-USDT", "ord", "second", "1.876543210987654322", 129)
        self.assertEqual(self.read("bingx", "one")[0]["status"], "opened")
        self.assertEqual(self.read("bingx", "two")[0]["message"], "Sem registro de execução para esta conta")
        self.assertEqual(self.read("bybit", "one")[0]["status"], "no_record")

    def test_live_simulation_and_declines_use_specific_decision_only(self):
        db = self.accounts()
        self.publish()
        self.decision(db, reason="Hypothetical IOC entry")
        db.execute("INSERT INTO observation_details(account,seq,quantity) VALUES('one',9,'0.3')")
        self.decision(db, account="two", reason="Stale market quote.")
        simulated = self.read("bingx", "one")[0]
        self.assertEqual(simulated["status"], "observed")
        self.assertEqual(simulated["orderQuantity"], "0.3")
        self.assertNotIn("quantity", simulated)
        declined = self.read("bingx", "two")[0]
        self.assertEqual((declined["status"], declined["message"]), ("not_sent", "Stale market quote."))
        timed = "BingX execution quote outside age limits. Exchange age 1820 ms, receipt age 45 ms, allowed -1000 to 1000 ms."
        db.execute("UPDATE decisions SET reason=? WHERE account='two'", (timed,))
        declined = self.read("bingx", "two")[0]
        self.assertEqual((declined["status"], declined["message"]), ("not_sent", timed))
        spread = "BingX execution bid/ask spread exceeds limit. Observed 7.9912 bps, maximum 4.0000 bps."
        db.execute("UPDATE decisions SET reason=? WHERE account='two'", (spread,))
        declined = self.read("bingx", "two")[0]
        self.assertEqual((declined["status"], declined["message"]), ("not_sent", spread))
        db.execute("UPDATE decisions SET reason='No exact BingX USDT-M listing.' WHERE account='two'")
        excluded = self.read("bingx", "two")[0]
        self.assertEqual((excluded["status"], excluded["message"]), ("not_sent", "No exact BingX USDT-M listing."))
        self.assertNotIn("orderStatus", excluded)
        db.execute("UPDATE decisions SET receipt='some-other-receipt' WHERE account='two'")
        self.assertEqual(self.read("bingx", "two")[0]["status"], "no_record")

    def test_bybit_signal_distinguishes_market_observation_from_real_market_order(self):
        db = self.accounts()
        db.execute("UPDATE accounts SET venue='bybit',env='testnet' WHERE id='one'")
        self.publish()
        self.decision(db, reason="Hypothetical market entry")
        simulated = self.read("bybit", "one")[0]
        self.assertEqual((simulated["status"], simulated["orderType"]), ("observed", "Market"))
        db.execute("UPDATE decisions SET reason='entry dispatched' WHERE account='one'")
        db.execute("""INSERT INTO orders(client_id,account,signal_symbol,symbol,campaign,receipt,
            strategy,bar,due,purpose,side,qty,reserved,mapping,created,status,venue_id)
            VALUES('market','one','SOLUSDT','SOLUSDT','camp','ENTRY','A',100,999,
            'entry','buy','2','50','map',101,'cancelled','first')""")
        sent = self.read("bybit", "one")[0]
        self.assertEqual((sent["status"], sent["orderType"]), ("cancelled", "Market"))
        self.assertNotIn("timeInForce", sent)
        self.assertNotIn("limitPrice", sent)

    def test_signals_distinguish_ioc_cancel_from_a_chase_replacement_and_its_late_fill(self):
        db = self.accounts()
        self.publish()
        self.decision(db)
        db.execute("""INSERT INTO orders(client_id,account,signal_symbol,symbol,campaign,receipt,
            strategy,bar,due,purpose,side,qty,price,reserved,mapping,created,status,venue_id)
            VALUES('root','one','SOLUSDT','SOL-USDT','camp','ENTRY','A',100,999,
            'entry','buy','2','24.95','50','map',101,'cancelled','first')""")
        legacy = self.read("bingx", "one")[0]
        self.assertEqual((legacy["status"], legacy["quantity"], legacy["timeInForce"], legacy["limitPrice"]),
                         ("cancelled", "0", "IOC", "24.95"))
        self.assertEqual(legacy["orderType"], "Limit")
        db.execute("""INSERT INTO monitor_chase_plans(root,leaf,uid,boundary,policy,available,expires,bound,checked,state)
            VALUES('root','root','test',90,'{}',100,150,'25.01',120,'replacing')""")
        db.execute("INSERT INTO monitor_chase_legs VALUES('root','root')")
        replacing = self.read("bingx", "one")[0]
        self.assertEqual((replacing["status"], replacing["timeInForce"]), ("pending", "GTC"))

        db.execute("""INSERT INTO orders(client_id,account,signal_symbol,symbol,campaign,receipt,
            strategy,bar,due,purpose,parent,side,qty,price,reserved,mapping,created,status,venue_id,filled)
            VALUES('child','one','SOLUSDT','SOL-USDT','camp','ENTRY','A',100,999,
            'entry','root','buy','1.9','25','50','map',130,'filled','second','1.9')""")
        db.execute("INSERT INTO monitor_chase_legs VALUES('child','root')")
        db.execute("UPDATE monitor_chase_plans SET leaf='child',state='done'")
        db.execute("""INSERT INTO fills VALUES('one','SOL-USDT','last','second',155,'{"side":"buy","qty":"1.9"}')""")
        outcome = self.read("bingx", "one")[0]
        self.assertEqual((outcome["status"], outcome["quantity"], outcome["orderQuantity"]), ("partial", "1.9", "2"))
        self.assertEqual((outcome["chaseLegs"], outcome["limitPrice"], outcome["entryDeadlineMs"], outcome["lateFillMs"]),
                         (2, "25", 150, 155))

    def test_rejected_local_reservation_and_exchange_rejection_have_different_evidence(self):
        db = self.accounts()
        self.publish()
        self.decision(db, reason="Authorization or campaign changed.")
        db.execute("""INSERT INTO orders(client_id,account,signal_symbol,symbol,campaign,receipt,
            strategy,bar,due,purpose,side,qty,reserved,mapping,created,status)
            VALUES('client','one','SOLUSDT','SOL-USDT','camp','ENTRY','A',100,999,
            'entry','buy','2','50','map',101,'rejected')""")
        self.assertEqual(self.read("bingx", "one")[0]["status"], "not_sent")
        db.execute("UPDATE orders SET venue_id='venue-order'")
        db.execute("UPDATE decisions SET reason='entry dispatched'")
        confirmed = self.read("bingx", "one")[0]
        self.assertEqual((confirmed["status"], confirmed["orderStatus"]), ("declined", "rejected"))
        db.execute("UPDATE orders SET side='sell'")
        self.assertEqual(self.read("bingx", "one")[0]["status"], "unavailable")

    def test_missing_or_invalid_ledgers_do_not_create_data_or_masquerade_as_refusals(self):
        rows = self.read()
        self.assertEqual(rows[0]["status"], "unavailable")
        self.assertFalse((self.monitor / "paper.sqlite3").exists())
        with closing(sqlite3.connect(self.monitor / "paper.sqlite3")) as db:
            db.execute("CREATE TABLE unrelated(value)")
        self.assertEqual(self.read()[0]["status"], "unavailable")
        self.assertEqual(self.read("paper", "../other")[0]["status"], "unavailable")
