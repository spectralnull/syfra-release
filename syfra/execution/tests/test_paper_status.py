import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from execution.paper_status import paper_status


class PaperStatusTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.monitor = self.root / "monitor"
        self.monitor.mkdir()
        (self.monitor / "wallets.py").write_text("""
import json
import sqlite3
from contextlib import closing

class WalletError(ValueError):
    code = 409

def status(folder):
    path = folder / "paper.sqlite3"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
        row = db.execute("SELECT value FROM wallet").fetchone()
    if row is None:
        raise WalletError("Paper ledger has no balance record.")
    return json.loads(row[0])
""")
        self.snapshot = {"revision": 1, "activeWalletId": "desk", "wallets": []}
        self.path = self.monitor / "paper.sqlite3"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE wallet(value)")
            db.execute("INSERT INTO wallet VALUES(?)", (json.dumps(self.snapshot),))

    def test_committed_wallet_is_visible_after_a_contended_read(self):
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            updated = {**self.snapshot, "revision": 2}
            writer.execute("UPDATE wallet SET value=?", (json.dumps(updated),))
            with patch("execution.paper_status.sleep", side_effect=lambda _: writer.commit()) as wait:
                self.assertEqual(paper_status(self.root, self.root), updated)
                wait.assert_called_once()

    def test_contention_is_bounded_and_other_failures_are_not_retried(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN EXCLUSIVE")
            with patch("execution.paper_status.sleep") as wait:
                result = paper_status(self.root, self.root)
                self.assertEqual(result, {
                    "error": "Paper wallet database remained busy after retry.",
                    "code": 503,
                })
                wait.assert_called_once()
            db.rollback()
            with patch("execution.paper_status.sleep") as wait:
                with db:
                    db.execute("UPDATE wallet SET value='invalid private payload'")
                invalid = paper_status(self.root, self.root)
                self.assertEqual(invalid["error"], "Paper wallet ledger contains invalid data.")
                with db:
                    db.execute("DELETE FROM wallet")
                self.assertEqual(paper_status(self.root, self.root), {
                    "error": "Paper ledger has no balance record.",
                    "code": 409,
                })
                with db:
                    db.execute("DROP TABLE wallet")
                missing = paper_status(self.root, self.root)
                self.assertEqual(missing["error"], "Paper wallet database could not be read.")
                wait.assert_not_called()
