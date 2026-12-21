import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from diagnostics.collect import Journal, collect, read_events, readonly, signal, utc
from diagnostics.messages import public_reason, signal_message, signal_reasons
from diagnostics.system_journal import system_journal, unit_sources
from execution.bingx_diagnostics import STREAM_CHANGED, STREAM_CONNECTING, STREAM_FAILURES
from execution import quote_retries
from execution.store import open_ledger, record_account_error

AT = 1787000000000
CAMPAIGN = "fixture-campaign"
SYMBOL = "ETHUSDT"
RATE_RESPONSE = "Bybit kline: Too many visits. Exceeded the API Rate Limit."


def unavailable(*reasons, collection_error=None):
    receipt = {"outcome": "UNAVAILABLE", "reasons": reasons, "available_at": AT + 7000}
    if collection_error is not None:
        receipt["features"] = {"collection_error": collection_error}
    return {"side": None, "receipts": {"long": receipt, "short": receipt}}


class DiagnosticTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.live = self.root / "execution"
        self.monitor = self.root / "monitor"
        self.live.mkdir()
        self.monitor.mkdir()

    def run_collector(self):
        return collect(self.root, self.live)["entries"]

    def test_same_monitor_error_on_two_campaigns_has_separate_episodes(self):
        from research.account_runtime import runtime_root

        accounts = [{"venue": venue, "environment": "mainnet", "accountId": venue + "-desk"}
                    for venue in ("bybit", "bingx")]
        roots = [runtime_root(self.root, account) for account in accounts]
        issue = {"heartbeat_at": "2026-12-01T00:00:00Z", "errors": ["API unavailable"]}
        for root in roots:
            (root / "monitor").mkdir(parents=True)
            (root / "monitor/status.json").write_text(json.dumps(issue))
        for _ in range(2):
            errors = [e for e in self.run_collector() if e["code"] == "monitor_error"]
            self.assertCountEqual([e["account"] for e in errors], ["bybit-desk", "bingx-desk"])
        (roots[0] / "monitor/status.json").write_text(json.dumps({**issue, "errors": []}))
        self.run_collector()
        (roots[0] / "monitor/status.json").write_text(json.dumps({**issue, "heartbeat_at":"2026-12-01T00:01:00Z"}))
        errors = [e for e in self.run_collector() if e["code"] == "monitor_error"]
        self.assertCountEqual([e["account"] for e in errors], ["bybit-desk", "bybit-desk", "bingx-desk"])

    def test_bingx_pending_depth_only_warns_on_expiry(self):
        from execution.engine import InsufficientDepth

        with closing(open_ledger(self.live)) as db:
            db.execute("""INSERT INTO accounts(id,venue,env,alias,uid,mode,campaign)
                          VALUES('desk','bingx','vst','desk','demo','live',?)""", (CAMPAIGN,))
            account = db.execute("SELECT * FROM accounts WHERE id='desk'").fetchone()
            signal = {"entry_receipt_id": "receipt", "signal_symbol": SYMBOL}
            self.assertTrue(quote_retries.defer(db, account, 1, signal, json.dumps(signal), AT, AT + 120_000,
                                                depth=InsufficientDepth(10, 3, 100)))
            self.assertFalse([e for e in self.run_collector() if e["code"] == "entry_declined"])
            quote_retries.retire(db, account, AT + 120_000)
            for _ in range(2):
                warnings = [e for e in self.run_collector() if e["code"] == "entry_declined"]
                self.assertEqual([e["message"] for e in warnings], [quote_retries.DEPTH_EXPIRED])

    def test_quote_wait_is_visible_as_a_warning_only_after_expiry(self):
        with closing(open_ledger(self.live)) as db:
            db.execute("""INSERT INTO accounts(id,venue,env,alias,uid,mode,campaign)
                          VALUES('desk','bybit','testnet','desk','demo','live',?)""", (CAMPAIGN,))
            account = db.execute("SELECT * FROM accounts WHERE id='desk'").fetchone()
            signal = {"entry_receipt_id": "receipt", "signal_symbol": SYMBOL}
            self.assertTrue(quote_retries.defer(db, account, 1, signal, json.dumps(signal), AT, AT + 120_000))
            self.assertFalse([e for e in self.run_collector() if e["code"] == "entry_declined"])
            quote_retries.retire(db, account, AT + 120_000)
            for _ in range(2):
                warnings = [e for e in self.run_collector() if e["code"] == "entry_declined"]
                self.assertEqual([e["message"] for e in warnings], [quote_retries.EXPIRED])

    def test_monitor_chase_incidents_survive_recovery_between_collections(self):
        with closing(open_ledger(self.live)) as db:
            db.execute("INSERT INTO accounts(id,venue,env,alias) VALUES('desk','bingx','vst','desk')")
            db.execute("""INSERT INTO orders(client_id,account,signal_symbol,symbol,campaign,receipt,
                strategy,bar,due,purpose,side,qty,reserved,mapping,created,status,venue_id)
                VALUES('root','desk','ETHUSDT','ETH-USDT',?,'signal','sweep',1,90,
                'entry','buy','1','5','instrument',?,'open','native')""", (CAMPAIGN, AT))
            db.execute("""INSERT INTO monitor_chase_plans(root,leaf,uid,boundary,policy,available,expires,bound,checked,state)
                VALUES('root','root','demo',1,'{}',?,?,'5',?,'stopping')""", (AT, AT + 30_000, AT + 28_000))
            db.execute("INSERT INTO monitor_chase_legs VALUES('root','root')")
            for _ in range(2):
                db.execute("UPDATE monitor_chase_plans SET cancel_error='arbitrary private message'")
            db.execute("UPDATE monitor_chase_plans SET cancel_error=NULL,state='done'")
            db.execute("INSERT INTO fills VALUES('desk','ETH-USDT','fill','native',?,'{}')", (AT + 30_005,))
        for _ in range(2):
            events = [e for e in self.run_collector() if e["code"].startswith("monitor_chase_")]
            self.assertCountEqual([(e["code"], e["level"]) for e in events],
                                  [("monitor_chase_cancel_pending", "error"), ("monitor_chase_late_fill", "warning")])
            self.assertTrue(all(e["account"] == "desk" and e["campaign"] == CAMPAIGN for e in events))
            self.assertNotIn("arbitrary private message", str(events))

    def test_pending_manual_ticket_records_its_later_admission_failure_once(self):
        with closing(sqlite3.connect(self.live / "execution.sqlite3", isolation_level=None)) as db:
            db.execute("CREATE TABLE manual_tickets(id,account,created,symbol,status,reason,client_id)")
            db.execute("INSERT INTO manual_tickets VALUES('test','desk',?,?,'queued',NULL,NULL)", (AT, SYMBOL))
            self.assertFalse(any(e["code"] == "manual_ticket_declined" for e in self.run_collector()))
            db.execute("UPDATE manual_tickets SET status='failed',reason='Unknown secret venue error'")
            for _ in range(2):
                event, = [e for e in self.run_collector() if e["code"] == "manual_ticket_declined"]
                self.assertEqual((event["account"], event["symbol"]), ("desk", SYMBOL))
                self.assertEqual(event["message"], "Manual order blocked before dispatch.")

    def write_signal_decisions(self, decisions):
        path = self.monitor / "signals.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE decisions(campaign,symbol,bar_end,entry_key,original)")
            db.executemany(
                "INSERT INTO decisions VALUES(?,?,?,?,?)",
                ((CAMPAIGN, symbol, AT, entry_key, json.dumps(raw)) for symbol, entry_key, raw in decisions),
            )
        return path

    def test_signal_journal_releases_source_before_recording_and_keeps_cursor_consistent(self):
        receipt = unavailable("opening_pivot_zones_unavailable")
        path = self.write_signal_decisions([("AAAUSDT", "one", receipt)])

        def publish_during_ingestion(*args):
            # A second Monitor connection must be able to commit in DELETE journal mode.
            with closing(sqlite3.connect(path, timeout=0)) as writer, writer:
                writer.execute("BEGIN EXCLUSIVE")
                writer.execute("INSERT INTO decisions VALUES(?,?,?,?,?)",
                               (CAMPAIGN, "BBBUSDT", AT, "two", json.dumps(receipt)))
            signal(*args)

        with patch("diagnostics.collect.signal", side_effect=publish_during_ingestion):
            first = self.run_collector()
        self.assertEqual([e["symbol"] for e in first], ["AAAUSDT"])
        second = self.run_collector()
        self.assertCountEqual([e["symbol"] for e in second], ["AAAUSDT", "BBBUSDT"])
        self.assertEqual(second, self.run_collector())

    def test_signal_journal_waits_for_transient_lock_and_reports_persistent_lock(self):
        path = self.write_signal_decisions([("AAAUSDT", "one", unavailable("opening_pivot_zones_unavailable"))])
        started = threading.Event()

        @contextmanager
        def observe_read(location, **kwargs):
            with readonly(location, **kwargs) as db:
                if location == path:
                    started.set()
                yield db

        with closing(sqlite3.connect(path)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            blocked = collect(self.root, self.live)
            self.assertEqual(blocked["unavailableSources"], ["Signals"])
            self.assertEqual([e["code"] for e in blocked["entries"]], ["source_unavailable"])
            with ThreadPoolExecutor(max_workers=1) as pool, patch("diagnostics.collect.readonly", observe_read):
                future = pool.submit(collect, self.root, self.live)
                self.assertTrue(started.wait(5))
                with self.assertRaises(TimeoutError):
                    future.result(timeout=0.45)
                writer.commit()
                recovered = future.result(timeout=5)
        self.assertEqual(recovered["unavailableSources"], [])
        self.assertCountEqual([e["code"] for e in recovered["entries"]], ["source_unavailable", "signal_unavailable"])
        self.assertEqual(recovered["entries"], self.run_collector())

    def test_unavailable_signal_labels_require_evidence_in_the_receipt(self):
        sensitive = RATE_RESPONSE + " private-debug-token"
        approved = {
            "side": "long",
            "receipts": {
                "long": {"outcome": "PASS", "reasons": []},
                "short": {"outcome": "FAIL", "reasons": ["no_ranked_wick_rejection"]},
            },
        }
        limit = unavailable(
            "last_candle_unavailable_by_deadline",
            "bybit_kline_request_failed",
            collection_error=RATE_RESPONSE,
        )
        self.write_signal_decisions(
            [
                ("JTOUSDT", "zone", unavailable("intrabar_zone_change")),
                ("IOUSDT", "both", unavailable("opening_pivot_zones_unavailable", "intrabar_zone_change")),
                ("GENIUSUSDT", "limit", limit),
                ("BTCUSDT", "unknown", unavailable("bybit_kline_request_failed", collection_error=sensitive)),
                ("SOLUSDT", "approved", approved),
            ]
        )
        entries = self.run_collector()
        self.assertCountEqual([e["symbol"] for e in entries], ["JTOUSDT", "IOUSDT", "GENIUSUSDT", "BTCUSDT"])
        messages = {e["symbol"]: e["message"] for e in entries}
        self.assertEqual(messages["JTOUSDT"], "Long and short: liquidity zones changed during the candle.")
        self.assertIn(
            "no eligible pivot-zone snapshot at the candle open, liquidity zones changed during the candle", messages["IOUSDT"]
        )
        self.assertIn(
            "last candle unavailable by deadline, Bybit rate limit on the candle request",
            messages["GENIUSUSDT"],
        )
        self.assertEqual(messages["BTCUSDT"], "Long and short: bybit kline request failed.")
        self.assertNotIn("private-debug-token", json.dumps(entries))

    def test_context_only_is_information_but_missing_data_and_unknown_reasons_stay_visible(self):
        self.write_signal_decisions([
            ("AAAUSDT", "ambiguous", unavailable("opening_reference_inside_zone", "intrabar_zone_change")),
            ("BBBUSDT", "mixed", unavailable("atr_warmup_or_late", "intrabar_zone_change")),
            ("CCCUSDT", "queue", unavailable("last_candle_unavailable_by_deadline", "bybit_kline_deferred_by_rate_limit")),
            ("DDDUSDT", "unknown", unavailable("intrabar_zone_change", "sensitive-raw-error")),
        ])
        entries = {e["symbol"]: e for e in self.run_collector()}
        self.assertEqual(entries["AAAUSDT"]["level"], "info")
        self.assertIn("opening price was inside a zone", entries["AAAUSDT"]["message"])
        for symbol in ("BBBUSDT", "CCCUSDT", "DDDUSDT"):
            self.assertEqual(entries[symbol]["level"], "warning")
        self.assertIn("ATR was still warming up or unavailable in time", entries["BBBUSDT"]["message"])
        self.assertIn("candle request deferred by the Bybit rate limit", entries["CCCUSDT"]["message"])
        self.assertIn("unrecognized signal reason", entries["DDDUSDT"]["message"])
        self.assertNotIn("sensitive-raw-error", str(entries))

    def test_only_legacy_normal_negatives_with_matching_evidence_change_level(self):
        decisions = []
        for symbol, reason in (("AAAUSDT", "no_ranked_wick_rejection"), ("BBBUSDT", "unknown")):
            rec = {"outcome": "FAIL", "reasons": [reason]}
            decisions.append((symbol, "one", {"side": None, "receipts": {"long": rec, "short": rec}}))
        path = self.write_signal_decisions(decisions)
        journal_path = self.root / "syfra-diagnostics/journal.sqlite3"
        journal_path.parent.mkdir()
        with closing(sqlite3.connect(journal_path)) as db, db:
            journal = Journal(db)
            journal.set(f"{path}:{path.stat().st_ino}/decisions", 2)
            for symbol, entry_key, _ in decisions:
                journal.event([CAMPAIGN, symbol, AT, entry_key], AT, "Signals", "warning",
                              "signal_not_qualified", "Historical explanation.", symbol=symbol)
            before = read_events(db)["entries"]
        fresh = self.run_collector()
        self.assertEqual(fresh, [{**entry, "level": "info" if entry["symbol"] == "AAAUSDT" else "warning"}
                                 for entry in before])
        with readonly(journal_path) as db:
            self.assertEqual(read_events(db, query={"level": "info"})["entries"][0]["symbol"], "AAAUSDT")

    def test_archived_signal_repair_preserves_ids_timestamps_and_retention(self):
        # Same symbol, campaign and bar for three variants. Only the first two IDs
        # still exist in the journal; all three decisions have already been ingested.
        path = self.write_signal_decisions(
            [
                (SYMBOL, "zone", unavailable("intrabar_zone_change")),
                (SYMBOL, "limit", unavailable("bybit_kline_request_failed", collection_error=RATE_RESPONSE)),
                (SYMBOL, "purged", unavailable("intrabar_zone_change")),
            ]
        )
        journal_path = self.root / "syfra-diagnostics/journal.sqlite3"
        journal_path.parent.mkdir()
        cursor_key = f"{path}:{path.stat().st_ino}/decisions"
        with closing(sqlite3.connect(journal_path)) as db, db:
            journal = Journal(db)
            journal.set(cursor_key, 3)
            for entry_key, old_text, recorded_at in (
                ("zone", "required signal data unavailable", AT + 4000),
                ("limit", "bybit kline request failed", AT + 6000),
            ):
                journal.event(
                    [CAMPAIGN, SYMBOL, AT, entry_key],
                    recorded_at,
                    "Signals",
                    "warning",
                    "signal_unavailable",
                    "Long and short: " + old_text + ".",
                    campaign=CAMPAIGN,
                    symbol=SYMBOL,
                )
            old_zone = read_events(db, query={"q": "required signal data unavailable"})["entries"][0]
            old_limit = read_events(db, query={"q": "bybit kline request failed"})["entries"][0]

        expected = [
            {**old_limit, "message": "Long and short: Bybit rate limit on the candle request."},
            {**old_zone, "message": "Long and short: liquidity zones changed during the candle.", "level": "info"},
        ]
        self.assertEqual(self.run_collector(), expected)
        self.assertEqual(self.run_collector(), expected)
        with readonly(journal_path) as db:
            for event in expected:
                self.assertEqual(read_events(db, query={"q": event["message"]})["entries"], [event])
                stamp = db.execute("SELECT stamp FROM events WHERE id=?", (event["id"],)).fetchone()[0]
                self.assertEqual(stamp, event["timestamp"])
            self.assertEqual(read_events(db, query={"q": "required signal data unavailable"})["entries"], [])

    def test_signal_blocked_for_every_account_and_live_refusals_have_stable_ids(self):
        reference = "Bybit reference quote outside age limits. Exchange age 1540 ms, receipt age 48 ms, allowed -1000 to 1000 ms."
        spread = "BingX execution bid/ask spread exceeds limit. Observed 5.9872 bps, maximum 4.0000 bps."
        with closing(sqlite3.connect(self.live / "execution.sqlite3")) as db, db:
            db.execute("CREATE TABLE decisions(account,seq,time,symbol,strategy,reason)")
            for acct, reason in (
                ("a", "Execution spread exceeds limit."),
                ("b", "Stale market quote."),
                ("c", "Hypothetical IOC entry"),
                ("market-observe", "Hypothetical market entry"),
                ("d", reference),
                ("e", reference + " PRIVATE"),
                ("f", spread),
                ("g", spread + " PRIVATE"),
            ):
                db.execute("INSERT INTO decisions VALUES(?,1,?,?,?,?)", (acct, AT, SYMBOL, "wick_t8", reason))
        records = self.run_collector()
        self.assertEqual({e["account"] for e in records}, {"a", "b", "d", "e", "f", "g"})
        self.assertEqual(records, self.run_collector())
        self.assertIn("Execution spread exceeds limit.", [e["message"] for e in records])
        messages = {entry["account"]: entry["message"] for entry in records}
        self.assertEqual(messages["b"], "Stale market quote.")
        self.assertEqual(messages["d"], reference)
        self.assertNotIn("PRIVATE", messages["e"])
        self.assertEqual(messages["f"], spread)
        self.assertNotIn("PRIVATE", messages["g"])

    def test_bingx_spread_advisories_are_independent_of_order_admission(self):
        with closing(sqlite3.connect(self.live / "execution.sqlite3")) as db, db:
            db.execute("""CREATE TABLE bingx_entry_spreads(id INTEGER PRIMARY KEY,account,campaign,symbol,
                        receipt,attempt,at,spread_bps,warning)""")
            db.executemany(
                """INSERT INTO bingx_entry_spreads(account,campaign,symbol,receipt,attempt,at,spread_bps,warning)
                   VALUES ('desk',?,?,'receipt',?,?,?,?)""",
                [(CAMPAIGN, SYMBOL, attempt, AT + offset, spread, flag)
                 for offset, (attempt, spread, flag) in enumerate((
                     ("signal:1", "4.6609", 0), ("signal:2", "5", 0), ("signal:3", "5.43216789", 1),
                     ("test:manual", "5.0000000001", 1), ("signal:4", "5.44 PRIVATE", 1),
                 ))],
            )
            db.execute("CREATE TABLE decisions(account,seq,time,symbol,strategy,reason)")
            db.execute("""INSERT INTO decisions VALUES('desk',3,?,?,'wick','Insufficient depth within the price bound.')""",
                       (AT + 2, SYMBOL))
        records = self.run_collector()
        self.assertEqual(records, self.run_collector())
        self.assertNotIn("PRIVATE", str(records))
        self.assertCountEqual([r["code"] for r in records],
                              ["bingx_spread_advisory", "bingx_spread_advisory", "entry_declined", "invalid_record"])
        advisory = sorted((r for r in records if r["code"] == "bingx_spread_advisory"), key=lambda r: r["timestamp"])
        self.assertIn("signal entry bid/ask spread observed 5.4322 bps", advisory[0]["message"])
        self.assertIn("manual entry bid/ask spread observed 5.0000000001 bps", advisory[1]["message"])
        for row in advisory:
            self.assertEqual((row["source"], row["level"], row["symbol"], row["campaign"], row["account"]),
                             ("Execution", "warning", SYMBOL, CAMPAIGN, "desk"))
        decline, = [r for r in records if r["code"] == "entry_declined"]
        self.assertEqual(decline["message"], "Insufficient depth within the price bound.")

    def test_upstream_receipts_and_wallet_admission(self):
        def observation(side, receipt):
            receipts = {
                s: {
                    "id": receipt + s,
                    "outcome": "PASS" if s == side else "UNAVAILABLE",
                    "reasons": ["last_candle_unavailable_by_deadline", "sensitive_raw_value"],
                    "available_at": AT,
                }
                for s in ("long", "short")
            }
            return {
                "campaign_id": CAMPAIGN,
                "symbol": SYMBOL,
                "strategy_id": "wick_t8",
                "side": side,
                "bar_end": AT,
                "time": AT,
                "entry_key": receipt,
                "receipts": receipts,
            }

        raw = observation(None, "u")
        with closing(sqlite3.connect(self.monitor / "signals.sqlite3")) as db, db:
            db.execute("CREATE TABLE decisions(campaign,symbol,bar_end,entry_key,original)")
            db.execute(
                "INSERT INTO decisions VALUES(?,?,?,?,?)", (CAMPAIGN, SYMBOL, AT, "u", json.dumps(raw))
            )
        wallets = self.monitor / "wallets"
        wallets.mkdir()
        with closing(sqlite3.connect(wallets / "test-wallet.sqlite3")) as db, db:
            db.execute("CREATE TABLE observations(id INTEGER PRIMARY KEY,value TEXT)")
            db.execute("CREATE TABLE fills(id INTEGER PRIMARY KEY,value TEXT)")
            fail = observation("long", "blocked")
            fail["paper_entry_reason"] = "position_already_open"
            resting = dict(observation("long", "resting"), paper_order_id="simulated-limit")
            for datum in (raw, fail, resting, observation("long", "missing"), observation("short", "filled")):
                db.execute("INSERT INTO observations(value) VALUES(?)", (json.dumps(datum),))
            db.execute(
                "INSERT INTO fills(value) VALUES(?)",
                (json.dumps({"action": "open", "receipt_id": "filledshort", "strategy_id": "wick_t8"}),),
            )
        entries = self.run_collector()
        self.assertCountEqual(
            [r["code"] for r in entries],
            ["signal_unavailable", "position_already_open", "paper_entry_not_opened"],
        )
        self.assertNotIn("sensitive_raw_value", json.dumps(entries))
        self.assertIn(
            "last candle unavailable by deadline",
            next(r["message"] for r in entries if r["source"] == "Signals"),
        )

    def test_episodes_do_not_repeat_across_restarts_and_recover_independently(self):
        path = self.monitor / "status.json"

        def sample(stamp, errors):
            path.write_text(json.dumps({"campaign_id": CAMPAIGN, "heartbeat_at": stamp, "errors": errors}))

        secret = "URL?api_key=SECRET-FIXTURE"
        sample(AT, [SYMBOL + ": timeout for " + secret])
        first = self.run_collector()
        sample(AT + 5000, [SYMBOL + ": timeout for " + secret])
        self.assertEqual(first, self.run_collector())
        sample(AT + 6000, [])
        self.run_collector()
        sample(AT + 9000, [SYMBOL + ": timeout for " + secret])
        self.assertEqual(len(self.run_collector()), 2)
        self.assertNotIn(
            "SECRET-FIXTURE", (self.root / "syfra-diagnostics/journal.sqlite3").read_bytes().decode("latin1")
        )
        path.write_text("{broken")
        result = collect(self.root, self.live)
        self.assertIn("Monitor", result["unavailableSources"])
        self.assertCountEqual(
            [e["code"] for e in result["entries"]], ["source_unavailable", "monitor_error", "monitor_error"]
        )

    def test_existing_admission_recovers_catalog_reason_from_same_record(self):
        path = self.live / "execution.sqlite3"
        reason = "No exact BingX USDT-M listing."
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE decisions(account,seq,time,symbol,strategy,reason)")
            db.execute("INSERT INTO decisions VALUES('desk',4,?,'TUSDT','sweep',?)", (AT, reason))
        journal_path = self.root / "syfra-diagnostics/journal.sqlite3"
        journal_path.parent.mkdir()
        with closing(sqlite3.connect(journal_path)) as db, db:
            journal = Journal(db)
            journal.set(f"{path}:{path.stat().st_ino}/decisions", 1)
            journal.event(["desk", 4], AT, "Execution", "warning", "entry_declined",
                          "The executor recorded an unclassified admission failure.", symbol="TUSDT")
            old = read_events(db)["entries"][0]
        self.assertEqual(self.run_collector(), [{**old, "message": reason}])
        with readonly(journal_path) as db:
            self.assertEqual(read_events(db, query={"q": reason})["entries"][0]["id"], old["id"])

    def test_active_live_order_is_rechecked_until_rejection(self):
        path = self.live / "execution.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE orders(client_id TEXT PRIMARY KEY,status,account,symbol,strategy,campaign)"
            )
            db.execute("INSERT INTO orders VALUES('ticket1','open','b',?,?,?)", (SYMBOL, "wick", CAMPAIGN))
        self.assertEqual(self.run_collector(), [])
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE orders SET status='rejected'")
        entries = self.run_collector()
        self.assertEqual(entries[0]["code"], "order_rejected")
        self.assertIn("without a confirmed venue order ID", entries[0]["message"])
        self.assertEqual(entries, self.run_collector())

        with closing(sqlite3.connect(path)) as db, db:
            db.execute("ALTER TABLE orders ADD COLUMN venue_id")
            db.execute(
                "INSERT INTO orders VALUES('ticket2','rejected','b',?,?,?,'venue-id')",
                (SYMBOL, "wick", CAMPAIGN),
            )
        self.assertIn("The venue rejected the order.", [row["message"] for row in self.run_collector()])

    def test_leverage_receipt_exposes_only_the_contract_side_and_numeric_limits(self):
        exceeded = "Leverage exceeds the authorized maximum for ATOM-USDT SHORT. Observed 20x, maximum 1x."
        missing = "Leverage unverified for SOL-USDT LONG. Authorized maximum 1.5x."
        exact = "Leverage mismatch for BTCUSDT SHORT. Observed 10x, required 5x."
        unverified = "Leverage unverified for BTCUSDT LONG. Required 5x."
        for reason in (exceeded, missing, exact, unverified):
            self.assertEqual(public_reason(reason, None), reason)
        for reason in (exceeded + " private", missing.replace("SOL-USDT", "url?signature=PRIVATE"),
                       exceeded.replace("20x", "NaNx"), missing.replace("1.5x", "1.5x\nPRIVATE"),
                       exact + " private", unverified.replace("5x", "unknown")):
            self.assertIsNone(public_reason(reason, None))

    def test_bingx_account_errors_keep_only_verified_request_context(self):
        invalid = "BingX GET /openApi/swap/v3/user/balance: API code 109400 (invalid request parameters)"
        timeout = "BingX GET /openApi/swap/v2/trade/openOrders: transport timeout"
        old = "bingx API code 109400"
        legacy_transport = "Exchange transport unavailable"
        secret = "PRIVATE-FIXTURE"
        contaminated = {
            "query": invalid.replace("/balance:", f"/balance?signature={secret}:"),
            "unknown_route": timeout.replace("trade/openOrders", f"private/{secret}"),
            "response_body": invalid + f" uid={secret}",
            "unknown_cause": timeout.replace("timeout", secret),
        }
        with closing(sqlite3.connect(self.live / "execution.sqlite3")) as db, db:
            db.execute("CREATE TABLE accounts(id,error)")
            db.executemany("INSERT INTO accounts VALUES(?,?)", [
                ("invalid", invalid), ("timeout", timeout), ("old", old), ("old_transport", legacy_transport),
                *contaminated.items(),
            ])
        entries = self.run_collector()
        self.assertEqual(self.run_collector(), entries)
        self.assertEqual({(e["source"], e["code"], e["level"]) for e in entries},
                         {("Execution", "account_error", "error")})
        messages = {e["account"]: e["message"] for e in entries}
        for account, allowed in (("invalid", invalid), ("timeout", timeout), ("old", old),
                                 ("old_transport", legacy_transport)):
            self.assertEqual(messages[account], allowed)
        for account in contaminated:
            self.assertNotIn("/openApi", messages[account])
        with readonly(self.root / "syfra-diagnostics/journal.sqlite3") as journal:
            self.assertEqual([e["account"] for e in read_events(journal, query={"q": "v3/user/balance"})["entries"]],
                             ["invalid"])
            self.assertEqual(read_events(journal, query={"q": secret})["entries"], [])
        self.assertNotIn(secret, json.dumps(entries))

    def test_bybit_connection_errors_allow_only_canonical_reasons(self):
        from execution.bybit import BYBIT_API_MESSAGES, USDT_WALLET_UNVERIFIED
        for message in (*BYBIT_API_MESSAGES.values(), USDT_WALLET_UNVERIFIED):
            self.assertEqual(public_reason(message, None), message)
            self.assertNotIn("PRIVATE", str(public_reason(message + " UID=PRIVATE", None)))
        self.assertEqual(public_reason("bybit API code -2015", None), "bybit API code -2015")

    def test_durable_account_incidents_survive_recovery_and_keep_worker_time(self):
        path = self.live / "execution.sqlite3"
        paused = "Resume the research campaign before opening new live positions."
        producer = "Bybit signal publisher is unavailable or stale."
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE accounts(id,error)")
            db.execute("CREATE TABLE account_errors(id INTEGER PRIMARY KEY,account,time,reason)")
            db.execute("INSERT INTO accounts VALUES('desk',?)", (producer,))
            db.executemany("INSERT INTO account_errors(account,time,reason) VALUES('desk',?,?)",
                           [(AT, paused), (AT + 500, producer)])
        entries = self.run_collector()
        self.assertEqual([(e["code"], e["level"], e["message"]) for e in entries], [
            ("signal_publisher_unavailable", "error", producer), ("research_paused", "info", paused),
        ])
        self.assertEqual(entries[0]["timestamp"], utc(AT + 500))
        self.assertEqual(entries[1]["timestamp"], utc(AT))
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE accounts SET error=NULL")
        self.assertEqual(self.run_collector(), entries)
        # A legacy writer still updating only accounts.error remains observable after migration.
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE accounts SET error=?", ("Exchange clock out of tolerance",))
        self.assertEqual(self.run_collector()[0]["message"], "Exchange clock out of tolerance")

    def test_unverified_account_reasons_cannot_impersonate_a_paused_campaign(self):
        raw = "Resume the research campaign before opening new live positions. PRIVATE-DETAIL"
        with closing(sqlite3.connect(self.live / "execution.sqlite3")) as db, db:
            db.execute("CREATE TABLE accounts(id,error)")
            db.execute("INSERT INTO accounts VALUES('desk',?)", (raw,))
        entry, = self.run_collector()
        self.assertEqual((entry["code"], entry["level"]), ("account_error", "error"))
        self.assertNotIn("PRIVATE-DETAIL", entry["message"])

    def test_stream_transitions_and_failures_remain_distinct(self):
        expected = {
            STREAM_CONNECTING: ("warning", "private_stream_connecting"),
            STREAM_CHANGED: ("warning", "private_stream_resync"),
            **dict.fromkeys(STREAM_FAILURES, ("error", "private_stream_unavailable")),
            "Private account stream pending reconciliation.": ("error", "account_error"),
        }
        with closing(sqlite3.connect(self.live / "execution.sqlite3")) as db, db:
            db.execute("CREATE TABLE account_errors(id INTEGER PRIMARY KEY,account,time,reason)")
            db.executemany("INSERT INTO account_errors(account,time,reason) VALUES('desk',?,?)",
                           [(AT + i, reason) for i, reason in enumerate(expected)])
        self.assertEqual({e["message"]: (e["level"], e["code"]) for e in self.run_collector()}, expected)

    def test_worker_runtime_failure_contains_the_stage_without_a_traceback_or_exception_payload(self):
        expected = "Execution signal outbox failed: OperationalError (SQLITE_BUSY) at engine.py:987."
        unsafe = expected + " /home/private/secret.db?signature=PRIVATE-DETAIL"
        with closing(sqlite3.connect(self.live / "execution.sqlite3")) as db, db:
            db.execute("CREATE TABLE account_errors(id INTEGER PRIMARY KEY,account,time,reason)")
            db.executemany("INSERT INTO account_errors(account,time,reason) VALUES('desk',?,?)",
                           [(AT, expected), (AT + 500, unsafe)])
        entries = self.run_collector()
        self.assertEqual([(e["level"], e["message"]) for e in entries],
                         [("error", "The executor reported an account error."), ("error", expected)])

    def test_sanitized_incident_and_its_legacy_snapshot_share_one_public_log_entry(self):
        raw = "history source failed at PRIVATE-DETAIL"
        public = "Historical data could not be verified."
        with closing(open_ledger(self.live)) as db:
            db.execute("INSERT INTO accounts(id,venue,env,alias) VALUES('desk','bingx','vst','desk')")
            record_account_error(db, "desk", raw, AT)
        entry, = self.run_collector()
        self.assertEqual((entry["timestamp"], entry["message"]), (utc(AT), public))

    def test_bootstrap_is_bounded_and_catches_up_without_losing_new_decisions(self):
        path = self.live / "execution.sqlite3"

        def insert(db, start, end):
            db.executemany(
                "INSERT INTO decisions VALUES('acct',?,?,?,'st','Stale market quote.')",
                ((i, AT + i, SYMBOL) for i in range(start, end)),
            )

        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE decisions(account,seq,time,symbol,strategy,reason)")
            insert(db, 0, 900)
        self.assertEqual(len(self.run_collector()), 500)
        with closing(sqlite3.connect(path)) as db, db:
            insert(db, 900, 1450)
        self.run_collector()
        self.run_collector()
        with closing(sqlite3.connect(self.root / "syfra-diagnostics/journal.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0], 1050)
        with readonly(self.root / "syfra-diagnostics/journal.sqlite3") as db:
            first = read_events(db)
            self.assertTrue(first["hasOlder"])
            criteria = {"level": "warning", "source": "execution", "q": "STALE MARKET"}
            second = read_events(db, query={**criteria, "before": first["nextCursor"]})
            third = read_events(db, query={**criteria, "before": second["nextCursor"]})
            self.assertFalse(third["hasOlder"])
            self.assertEqual([len(p["entries"]) for p in (first, second, third)], [500, 500, 50])
            self.assertEqual(len({e["id"] for p in (first, second, third) for e in p["entries"]}), 1050)
            self.assertEqual(read_events(db, query={"level": "error"})["entries"], [])
            self.assertEqual(read_events(db, query={"q": "%' OR 1=1 --"})["entries"], [])
            self.assertEqual(len(read_events(db, query={"q": "ethusdt"})["entries"]), 500)

    def test_unit_journal_uses_scoped_units_and_recovers_from_a_vacuumed_cursor(self):
        runtime = self.root / "fake-runtime"
        units = unit_sources(self.root, self.live, runtime)
        self.assertNotIn("syfra-execution.service", units)
        self.assertNotIn("zustmme-factory.service", units)
        self.assertEqual(unit_sources(runtime / ".state", runtime / ".state/live", runtime), {})
        unit = next(unit for unit, source in units.items() if source == "Factory")
        record = json.dumps(
            {
                "__REALTIME_TIMESTAMP": str(AT * 1000),
                "__CURSOR": "cursor1",
                "_SYSTEMD_USER_UNIT": unit,
                "PRIORITY": "3",
                "MESSAGE": "private raw traceback",
            }
        )
        calls = []

        def fake(args, **kwargs):
            calls.append(args)
            if "--after-cursor=cursor1" in args:
                return SimpleNamespace(stdout=b"", returncode=1)
            return SimpleNamespace(stdout=record.encode(), returncode=0)

        with closing(sqlite3.connect(":memory:")) as db:
            journal = Journal(db)
            system_journal(journal, self.root, self.live, runtime, fake)
            system_journal(journal, self.root, self.live, runtime, fake)
            self.assertEqual(len(calls), 3)
            entries = journal.result()["entries"]
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["source"], "Factory")
            self.assertNotIn("private raw", str(entries))

    def test_normal_negative_signals_and_successful_observations_are_not_incidents(self):
        with closing(sqlite3.connect(self.monitor / "signals.sqlite3")) as db, db:
            db.execute("CREATE TABLE decisions(campaign,symbol,bar_end,entry_key,original)")
            no_setup = {
                "side": None,
                "receipts": {
                    side: {"outcome": "FAIL", "reasons": ["no_ranked_wick_rejection"]}
                    for side in ("long", "short")
                },
            }
            db.execute(
                "INSERT INTO decisions VALUES(?,?,?,?,?)",
                (CAMPAIGN, SYMBOL, AT, "test", json.dumps(no_setup)),
            )
        with closing(sqlite3.connect(self.live / "execution.sqlite3")) as db, db:
            db.execute("CREATE TABLE decisions(account,seq,time,symbol,strategy,reason)")
            db.execute("CREATE TABLE observation_details(account,seq)")
            db.execute(
                "INSERT INTO decisions VALUES('observed',1,?,?,NULL,'Hypothetical IOC entry')", (AT, SYMBOL)
            )
            db.execute(
                "INSERT INTO decisions VALUES('observed',2,?,?,NULL,'Receipt expired or predates the subscription.')",
                (AT, SYMBOL),
            )
            db.execute("INSERT INTO observation_details VALUES('observed',2)")
        entries = self.run_collector()
        self.assertEqual([row["code"] for row in entries], ["observation_declined"])

    def test_mss_receipt_reasons_preserve_known_codes_and_hide_exception_text(self):
        no_pulse = {"outcome": "FAIL", "reasons": ["no_mss_pulse"]}
        self.assertEqual(signal_reasons(no_pulse), ["no mss pulse"])
        self.assertIsNone(signal_message({"long": no_pulse, "short": no_pulse}))
        self.assertEqual(signal_reasons({"outcome": "PASS", "reasons": ["bullish_mss", "bearish_mss"]}),
                         ["bullish mss", "bearish mss"])
        missing = {"outcome": "UNAVAILABLE", "reasons": [
            "mss_indicator_invalid", "mss_history_unavailable_by_deadline",
            "factory_mss_history_digest_mismatch", "factory_mss_history_digest_mismatch /PRIVATE/file", "PRIVATE",
        ]}
        self.assertEqual(signal_reasons(missing), [
            "mss indicator invalid", "mss history unavailable by deadline",
            "factory mss history digest mismatch", "unrecognized signal reason",
        ])
