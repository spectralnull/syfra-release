import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from diagnostics.retention import DELETE_BATCH, MAX_BYTES, prepare_journal, rotate_if_needed


class JournalRotationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "journal.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)

    def populate(self, count, legacy=False):
        if not legacy:
            prepare_journal(self.db)
        self.db.executescript("""
            CREATE TABLE events(id TEXT PRIMARY KEY, stamp TEXT, payload TEXT);
            CREATE INDEX event_time ON events(stamp, id);
            CREATE TABLE progress(source TEXT PRIMARY KEY, value TEXT);
            INSERT INTO progress VALUES('live', 'last-receipt');
        """)
        # Interleave dates, insert backwards and include equal timestamps.
        self.db.executemany("INSERT INTO events VALUES(?,?,?)", (
            (f"{i:05}", f"2026-10-{i % 28 + 1:02}T00:00:00Z", "x" * 1200)
            for i in reversed(range(count))
        ))
        self.db.commit()

    def ids(self):
        return [row[0] for row in self.db.execute("SELECT id FROM events ORDER BY stamp,id")]

    def test_threshold_is_strict_and_row_count_alone_never_triggers_rotation(self):
        self.populate(5010)
        self.assertEqual(MAX_BYTES, 1_000_000_000)
        self.assertEqual(rotate_if_needed(self.db), 0)
        self.assertEqual(rotate_if_needed(self.db, self.path.stat().st_size), 0)
        self.assertEqual(len(self.ids()), 5010)

    def test_only_oldest_batch_removed_and_disk_space_reclaimed(self):
        self.populate(2000)
        before = self.ids()
        initial_size = self.path.stat().st_size
        limit = initial_size - 1
        self.assertEqual(rotate_if_needed(self.db, limit), 500)
        self.assertEqual(self.ids(), before[500:])
        self.assertLess(self.path.stat().st_size, initial_size)
        self.assertEqual(rotate_if_needed(self.db, limit), 0)
        with closing(sqlite3.connect(self.path)) as reopened:
            self.assertEqual(reopened.execute("SELECT value FROM progress").fetchone()[0], "last-receipt")
            self.assertEqual(reopened.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_multiple_cycles_and_partial_last_batch(self):
        self.populate(1021)
        before = self.ids()
        for n, expected in enumerate((500, 500, 21, 0), start=1):
            self.assertEqual(rotate_if_needed(self.db, 1), expected)
            self.assertEqual(self.ids(), before[n * DELETE_BATCH:])

    def test_existing_journal_migrates_and_remains_readable(self):
        self.populate(780, legacy=True)
        before = self.ids()
        prepare_journal(self.db)
        self.assertEqual(self.ids(), before)
        self.assertEqual(self.db.execute("PRAGMA auto_vacuum").fetchone()[0], 1)
        prepare_journal(self.db)
        old_size = self.path.stat().st_size
        self.assertEqual(rotate_if_needed(self.db, old_size - 1), 500)
        self.assertLess(self.path.stat().st_size, old_size)

    def test_wal_copies_are_reclaimed_without_expiring_events(self):
        self.populate(620)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA wal_autocheckpoint=0")
        for i in range(25):
            with self.db:
                self.db.execute("UPDATE progress SET value=?", (str(i),))
        wal = Path(str(self.path) + "-wal")
        self.assertGreater(wal.stat().st_size, 0)
        self.assertEqual(rotate_if_needed(self.db, self.path.stat().st_size), 0)
        self.assertEqual(len(self.ids()), 620)
        self.assertEqual(wal.stat().st_size, 0)
