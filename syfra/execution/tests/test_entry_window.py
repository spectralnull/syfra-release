import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from execution import signal_outbox
from execution.engine import BAR, QuoteTimingError, eligible, quote, read_signal_batch
from execution.replay import RecordedMarket
from execution.store import ExecutionError, external_db, producer
from execution.tests.test_replay import T, book, receipt


class EntryWindowTests(unittest.TestCase):
    def test_exchange_age_and_local_receipt_age_are_independently_enforced(self):
        at = T + 9157
        current = book("bybit", at, "99", "100")
        for field, age in (("time", 1001), ("receivedAt", 1001), ("time", -1001)):
            with self.subTest(field=field, age=age):
                sample = {**current, field: at - age}
                with self.assertRaises(QuoteTimingError) as failure:
                    quote(sample, at, 1000, source="Bybit reference")
                self.assertEqual(str(failure.exception),
                                 f"Bybit reference quote outside age limits. Exchange age {at - sample['time']} ms, "
                                 f"receipt age {at - sample['receivedAt']} ms, allowed -1000 to 1000 ms.")
        self.assertTrue(quote({**current, "time": at - 1000}, at, 1000))
        self.assertTrue(quote({**current, "time": at + 1000}, at, 1000))
        with self.assertRaisesRegex(ExecutionError, "Invalid market quote timestamp"):
            quote({**current, "time": None}, at, 1000)

    def test_monitor_commit_during_read_does_not_make_a_new_heartbeat_look_future_dated(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "signals.db"
            with closing(sqlite3.connect(path)) as writer:
                writer.executescript("""
                    CREATE TABLE live_signal_producer(id,heartbeat_ms,schema_version);
                    CREATE TABLE live_signal_events(seq,payload);
                    INSERT INTO live_signal_producer VALUES(1,1000,1);
                """)
                at = [1000]

                def published(database):
                    at[0] += 5
                    with writer:
                        writer.execute("UPDATE live_signal_producer SET heartbeat_ms=?", at)
                        writer.execute("INSERT INTO live_signal_events VALUES (1,'test')")
                    return external_db(database)

                with patch("execution.store.external_db", side_effect=published):
                    self.assertEqual(producer(path, lambda: at[0]), 1)
                for invalid in [at[0] - 1, at[0] + 120001]:
                    with self.assertRaisesRegex(ExecutionError, "unavailable or stale"):
                        producer(path, lambda: invalid)

    def test_contended_signal_read_retries_only_after_a_commit_and_keeps_the_cursor(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "signals.db"
            with closing(sqlite3.connect(path, timeout=0)) as reader, closing(sqlite3.connect(path)) as writer:
                writer.execute("CREATE TABLE live_signal_events(seq INTEGER PRIMARY KEY,payload)")
                writer.execute("BEGIN EXCLUSIVE")
                writer.executemany("INSERT INTO live_signal_events VALUES(?,?)", [(1,"old"), (2,"new")])
                # A persistent lock is reported even when the executor is outside its bar wait.
                with patch("execution.store.time.sleep") as wait:
                    with self.assertRaisesRegex(ExecutionError, "outbox remained locked"):
                        read_signal_batch(reader, 1, BAR + 180000, None)
                    wait.assert_called_once()
                with patch("execution.store.time.sleep", side_effect=lambda _delay: writer.commit()) as wait:
                    self.assertEqual(read_signal_batch(reader, 1, BAR + 180000, None), [(2,"new")])
                    wait.assert_called_once()
                writer.execute("DROP TABLE live_signal_events")
                with self.assertRaises(sqlite3.OperationalError):
                    read_signal_batch(reader, 1, BAR + 100, lambda: True)

    def test_producer_reads_the_committed_heartbeat_and_head_after_a_transient_lock(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "signals.db"
            with closing(sqlite3.connect(path)) as writer:
                writer.executescript("""
                    CREATE TABLE live_signal_producer(id,heartbeat_ms,schema_version);
                    CREATE TABLE live_signal_events(seq INTEGER PRIMARY KEY,payload);
                    INSERT INTO live_signal_producer VALUES(1,1,1);
                    BEGIN EXCLUSIVE;
                    UPDATE live_signal_producer SET heartbeat_ms=200000;
                    INSERT INTO live_signal_events VALUES(7, '{}');
                """)
                with patch("execution.store.time.sleep", side_effect=lambda _: writer.commit()) as retry:
                    self.assertEqual(producer(path, lambda: 200001), 7)
                    retry.assert_called_once()

    def test_expiry_reaches_worker_and_recorded_depth(self):
        event = receipt(T, "long", 8)
        account = {"campaign": "sample", "boundary": T - 1}
        # An immutable event written before the window fields retains its recorded expiry.
        eligible(event, account, T + 20_000)
        event["entry_window_seconds"] = 15
        for delta in (14999, 15000, 15001):
            with self.subTest(delta=delta):
                when = T + delta
                market = RecordedMarket(
                    [book("bybit", when, "99", "100"), book("bingx", when, "99", "100")]
                )
                if delta > 15000:
                    with self.assertRaises(ExecutionError):
                        eligible(event, account, when)
                    with self.assertRaises(ExecutionError):
                        market.first_execution_book(event, "BTC-USDT", 0)
                else:
                    eligible(event, account, when)
                    self.assertEqual(market.first_execution_book(event, "BTC-USDT", 0)[0], when)
        for malformed in (True, 0, -1, 1.5, "15", None):
            with self.assertRaises(ExecutionError):
                eligible({**event, "entry_window_seconds": malformed}, account, T + 100)

    def test_configured_forty_seconds_and_legacy_publication_limit(self):
        event = dict(receipt(T, "short", 8), available_at_ms=T+35000, valid_until_ms=T+50000)
        account = {"campaign": "sample", "boundary": T-1}
        with self.assertRaisesRegex(ExecutionError, "timing"):
            eligible(event, account, T+35000)
        event["entry_window_seconds"] = 40
        eligible(event, account, T+40000)
        with self.assertRaisesRegex(ExecutionError, "expired"):
            eligible(event, account, T+40001)

    def test_long_windows_survive_publication_admission_and_replay(self):
        account = {"campaign": "sample", "boundary": T - 1}
        with TemporaryDirectory() as temp, closing(sqlite3.connect(":memory:")) as db:
            signal_outbox.attach(db, Path(temp))
            for seconds, receipt_expiry in ((120, T + 120_001), (3600, T + 3_600_001), (3600, T + 115_000)):
                with self.subTest(seconds=seconds, receipt_expiry=receipt_expiry):
                    spec = {"campaign_id": "sample", "symbol": "BTCUSDT", "zone_source": "pivot_proxy",
                            "entry_window_seconds": seconds}
                    key = str(receipt_expiry)
                    at = receipt_expiry - 5
                    original = {"bar_end": T, "entry_key": key, "entry_receipt_id": key, "side": "long",
                                "bybit_reference_price": "100", "receipts": {"long": {
                                    "id": key, "outcome": "PASS", "available_at": at, "valid_until": receipt_expiry}}}
                    with db:
                        signal_outbox.record(db, spec, original, receipt(T, "long", 8)["eligible_strategies"])
                    event = json.loads(db.execute(
                        "SELECT payload FROM live_signals.live_signal_events WHERE json_extract(payload,'$.entry_key')=?",
                        (key,)).fetchone()[0])
                    self.assertEqual((event["entry_window_seconds"], event["valid_until_ms"]), (seconds, receipt_expiry))
                    eligible(event, account, receipt_expiry - 1)
                    market = RecordedMarket([book("bingx", receipt_expiry-1, "99", "100")])
                    self.assertEqual(market.first_execution_book(event, "BTC-USDT", 0)[0], receipt_expiry - 1)
                    with self.assertRaisesRegex(ExecutionError, "expired before dispatch"):
                        eligible(event, account, receipt_expiry)
                    with self.assertRaisesRegex(ExecutionError, "timing"):
                        eligible(event, account, at - 1)

    def test_long_receipt_cannot_open_after_its_own_scheduled_exit(self):
        due = T + 8 * BAR
        event = dict(receipt(T, "long", 8), entry_window_seconds=86_400, valid_until_ms=T + 86_400_001)
        account = {"campaign": "sample", "boundary": T - 1}
        eligible(event, account, due - 1)
        with self.assertRaisesRegex(ExecutionError, "scheduled exit"):
            eligible(event, account, due)

    def test_reader_sees_new_commit_during_close_without_reconciling_again(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "signals.db"
            with closing(sqlite3.connect(path)) as reader, closing(sqlite3.connect(path)) as writer:
                writer.execute("CREATE TABLE live_signal_events(seq INTEGER PRIMARY KEY, payload TEXT)")

                def publish(delay):
                    self.assertLessEqual(delay, 0.1)
                    with writer:
                        writer.execute("INSERT INTO live_signal_events VALUES(2, 'short')")

                with patch("execution.engine.time.sleep", side_effect=publish) as tick:
                    self.assertEqual(read_signal_batch(reader, 1, BAR + 13777, lambda: True), [(2, "short")])
                    tick.assert_called_once()
                with patch("execution.engine.time.sleep") as tick:
                    for at, ready in ((BAR + 13777, lambda: False), (BAR + 41000, lambda: True), (BAR, None)):
                        self.assertEqual(read_signal_batch(reader, 2, at, ready), [])
                    tick.assert_not_called()

    def test_cvc_expiry_is_distinct_from_subscription_boundary(self):
        event = dict(receipt(T, "short", 8), available_at_ms=T+13777,
                     valid_until_ms=T+15001, entry_window_seconds=15)
        account = {"campaign": "sample", "boundary": T-1}
        eligible(event, account, T+15000)
        with self.assertRaisesRegex(ExecutionError, "expired before dispatch"):
            eligible(event, account, T+16244)
        with self.assertRaisesRegex(ExecutionError, "predates the active subscription"):
            eligible(event, dict(account, boundary=T), T+13777)

    def test_outbox_caps_receipt_and_discards_late_bar(self):
        with TemporaryDirectory() as temp, closing(sqlite3.connect(":memory:")) as db:
            signal_outbox.attach(db, Path(temp))
            spec = {
                "campaign_id": "sample",
                "symbol": "BTCUSDT",
                "zone_source": "pivot_proxy",
                "entry_window_seconds": 15,
            }
            for delay in (15000, 15001):
                key = str(delay)
                original = {
                    "bar_end": T,
                    "entry_key": key,
                    "entry_receipt_id": key,
                    "side": "long",
                    "bybit_reference_price": "100",
                    "receipts": {
                        "long": {
                            "id": key,
                            "outcome": "PASS",
                            "available_at": T + delay,
                            "valid_until": T + 60_000,
                        }
                    },
                }
                with db:
                    signal_outbox.record(db, spec, original, [{"strategy_id": key}])
                self.assertEqual(
                    signal_outbox.original(db, ("sample", "BTCUSDT", T, key)), original
                )
            rows = db.execute(
                "SELECT payload FROM live_signals.live_signal_events"
            ).fetchall()
            self.assertEqual(len(rows), 1)
            event = json.loads(rows[0][0])
            self.assertEqual(
                (
                    event["entry_window_seconds"],
                    event["available_at_ms"],
                    event["valid_until_ms"],
                ),
                (15, T + 15000, T + 15001),
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM live_signals.processed").fetchone()[0],
                2,
            )
