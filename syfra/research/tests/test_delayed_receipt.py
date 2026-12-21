import json
import tempfile
import unittest
from pathlib import Path

from research import journal
from research.service import interpret
from research.tests.test_service import DEFAULT, EXAMPLE, PaperController


class DelayedReceipt(unittest.TestCase):
    def test_unavailable_journal_and_late_acceptance_on_original_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ident = "23043bf1-9064-422a-8610-aa4d846694be"
            initial = {"requestId": ident, "text": EXAMPLE, "expectedRevision": 5}
            first = journal.submit(root, initial)
            controller = PaperController()
            controller.revision = 5
            controller(
                "research",
                {
                    "requestId": ident,
                    "expectedRevision": 5,
                    "periodEnd": first["periodEnd"],
                    "profile": DEFAULT,
                },
            )
            with journal.session(root) as db:
                db.execute("INSERT INTO dispatches VALUES(?,5)", (ident,))
                db.execute(
                    "UPDATE requests SET profile=?,status='failed' WHERE id=?", (json.dumps(DEFAULT), ident)
                )
            retry = journal.submit(root, {**initial, "version": 1, "expectedRevision": 8})

            def unavailable(verb, payload=None):
                self.assertEqual(verb, "receipt")
                return 503, {"error": "offline"}

            def no_new_model(*args):
                self.fail("The existing dispatch must be reconciled first")

            failed = interpret(root, ident, retry["version"], unavailable, no_new_model)
            self.assertEqual(failed["status"], "failed")
            final = journal.submit(root, {**initial, "version": 2, "expectedRevision": 9})
            accepted = interpret(root, ident, final["version"], controller, no_new_model)
            self.assertEqual(accepted["receipt"]["revision"], 6)
            self.assertEqual(len(controller.calls), 1)
