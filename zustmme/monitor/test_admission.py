import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from ops.control_state import ControlGate
import paper
from test_shared_entries import Feed, CATALOG, CAMPAIGN, END, spec
from strategy_rules import RULE_ID
from market import STEP


class PaperControlTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.gate = ControlGate(self.root)
        self.db = sqlite3.connect(self.root/"paper.sqlite3")
        self.addCleanup(self.db.close)
        self.feed = Feed()
        (self.root/"factory.json").write_text(json.dumps({"campaign_id":CAMPAIGN,
            "profile":{"catalog_id":CATALOG,"rule_version":RULE_ID},
            "approved":[spec(), spec(hold=16)]}))

    def command(self, action, now):
        policy = self.gate.policy()
        return self.gate.store(dict(action=action,requestId=str(uuid4()),expectedRevision=policy["revision"]),
                               lambda p: None, lambda: None, lambda policy: policy, now=now)

    def cycle(self, now, pause_in_quote=False):
        self.feed.now = now
        def quote(symbol):
            if pause_in_quote:
                self.command("pause", now)
            return {"event":now, "at":now,"last":"100","mark":"100","next_funding":END+20*STEP}
        with patch.object(paper, "milliseconds", return_value=now), patch.object(paper, "quote", side_effect=quote):
            return paper.cycle(self.db,self.feed,self.root,gate=self.gate)

    def test_pause_during_quote_blocks_fill_resume_requires_a_new_close(self):
        self.command("start", END+100)
        self.cycle(END+200)
        interrupted = self.cycle(END+STEP+100, pause_in_quote=True)
        self.assertFalse(interrupted["fills"])
        self.assertEqual(interrupted["admission_state"], "blocked")
        self.assertTrue(interrupted["heartbeat_at"])
        self.command("start", END+STEP+200)
        resumed = self.cycle(END+STEP+300)
        self.assertFalse(resumed["fills"])
        self.assertEqual(resumed["admission_state"],"warming")
        opened = self.cycle(END+2*STEP+100)
        self.assertEqual([fill["action"] for fill in opened["fills"]], ["open"])
        receipts = [r for r in opened["observations"] if r["bar_end"] == END+2*STEP]
        self.assertEqual(len(receipts), 2)
        self.assertEqual(receipts[0]["entry_receipt_id"], receipts[1]["entry_receipt_id"])
        self.command("pause", END+2*STEP+200)
        closed = self.cycle(opened["positions"][0]["exit_ms"]+100)
        self.assertFalse(closed["positions"])
        self.assertEqual([fill["action"] for fill in closed["fills"]], ["close", "open"])
        self.assertEqual(closed["admission_state"], "blocked")
