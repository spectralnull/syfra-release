import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from research import journal
from research.campaigns import activate, campaigns, delete_campaign, export_campaign, queue_restore, rename_campaign


class CampaignManagementTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.profile = {"factoryCpuCores": 3, "oosDays": 60, "maxDrawdownPctInclusive": 15,
                        "minProfitFactorExclusive": 1.2}
        self.target = {"venue": "bybit", "environment": "testnet", "accountId": "test",
                       "identity": "private-binding", "bybitEntrySpreadCapBps": "20"}
        self.original = self.accept("research-a", 1)
        self.alias = self.accept("research-a", 2)
        self.other = self.accept("research-b", 3)
        self.text = "Teste a carteira com o perfil de pesquisa."

    def accept(self, campaign, revision, ident=None):
        ident = ident or str(uuid4())
        receipt = {"campaignId": campaign, "revision": revision, "requestId": ident,
                   "model": {"engine": "AlgoMaker", "signals": "QuantInsight", "private": "private-artifact"}}
        with journal.session(self.root) as db:
            db.execute("""INSERT INTO requests(id,body,original_hash,period_end,revision,version,status,
                          answers,profile,receipt) VALUES(?,?,?,'2026-01-01',?,1,'accepted',?,?,?)""",
                       (ident, "Teste a carteira com o perfil de pesquisa.", ident, revision,
                        json.dumps([{"question": "Qual o teto?", "answer": "20 bps"}]),
                        json.dumps(self.profile), json.dumps(receipt)))
            db.execute("INSERT INTO request_targets VALUES(?,?,?)",
                       (ident, json.dumps(self.target), json.dumps(self.target)))
        return ident

    def restore(self, source):
        return queue_restore(self.root, dict(sourceId=source, requestId=str(uuid4()),
                                             expectedRevision=3, resetId=str(uuid4())))

    def control(self, source, action):
        (self.root / "control.lock").touch()
        with closing(sqlite3.connect(self.root / "control.sqlite3")) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS commands(revision INTEGER PRIMARY KEY, request_id, command)")
            db.execute("INSERT INTO commands(request_id,command) VALUES(?,?)",
                       (source, json.dumps({"action": action})))

    def test_name_is_persisted_for_all_aliases_and_survives_accepted_restore(self):
        original = journal.execution_binding(self.root, self.original)
        result = rename_campaign(self.root, self.original, "  Sweep de dezembro  ")
        a, = (c for c in result["campaigns"] if c["campaignId"] == "research-a")
        self.assertEqual((a["sourceId"], a["name"], a["title"]), (self.alias, "Sweep de dezembro", self.text))
        self.assertEqual(a, campaigns(self.root)["campaigns"][1])
        restored = self.restore(self.alias)
        with journal.session(self.root) as db:
            db.execute("UPDATE requests SET status='accepted',receipt=? WHERE id=?",
                       (json.dumps({"revision": 4, "campaignId": "research-a"}), restored["requestId"]))
        named, other = campaigns(self.root)["campaigns"]
        self.assertEqual((named["sourceId"], named["name"], other["name"]),
                         (restored["requestId"], "Sweep de dezembro", None))
        self.assertEqual(journal.execution_binding(self.root, self.original), original)

    def test_deleting_group_removes_old_and_new_aliases_from_operations(self):
        binding = journal.execution_binding(self.root, self.original)
        removed = delete_campaign(self.root, self.alias)
        self.assertEqual([c["sourceId"] for c in removed["campaigns"]], [self.other])
        self.assertEqual(removed, delete_campaign(self.root, self.original))
        newcomer = self.accept("research-a", 4)
        for source in (self.original, self.alias, newcomer):
            for operation in (lambda: self.restore(source), lambda: rename_campaign(self.root, source, "Novo"),
                              lambda: export_campaign(self.root, source)):
                with self.assertRaises(journal.ResearchError) as error:
                    operation()
                self.assertEqual(error.exception.status, 404)
        self.assertEqual(campaigns(self.root), removed)
        self.assertEqual(journal.execution_binding(self.root, self.original), binding)

    def test_invalid_names_and_ids_cannot_change_catalog(self):
        before = campaigns(self.root)
        for value in ("  ", "x" * 81, "a\nb", "a\tb", "x\u202e", 1):
            with self.subTest(value=value), self.assertRaises(journal.ResearchError):
                rename_campaign(self.root, self.alias, value)
        with self.assertRaises(journal.ResearchError):
            delete_campaign(self.root, "../")
        self.assertEqual(campaigns(self.root), before)

    def test_active_selection_follows_request_across_pause_and_is_released_on_reset(self):
        (self.root / "factory.json").write_text(json.dumps({"campaign_id": "research-a"}))
        self.assertTrue(campaigns(self.root)["campaigns"][1]["active"])
        self.control(self.original, "research")
        self.control(str(uuid4()), "pause")
        with self.assertRaises(journal.ResearchError) as error:
            delete_campaign(self.root, self.alias)
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(rename_campaign(self.root, self.alias, "Ativa")["campaigns"][1]["name"], "Ativa")
        self.control(str(uuid4()), "reset")
        self.assertFalse(campaigns(self.root)["campaigns"][1]["active"])
        self.assertEqual(len(delete_campaign(self.root, self.original)["campaigns"]), 1)

    def test_new_controller_can_use_snapshot_but_corrupt_controller_is_reported(self):
        path = self.root / "control.sqlite3"
        (self.root / "factory.json").write_text(json.dumps({"campaign_id": "research-a"}))
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA user_version=1")
        self.assertTrue(campaigns(self.root)["campaigns"][1]["active"])
        path.write_bytes(b"invalid database header" * 100)
        with self.assertRaises(sqlite3.DatabaseError):
            campaigns(self.root)

    def test_pending_restore_keeps_source_visible(self):
        restoring = self.restore(self.original)["requestId"]
        with self.assertRaisesRegex(journal.ResearchError, "restauração"):
            delete_campaign(self.root, self.alias)
        self.assertEqual(len(campaigns(self.root)["campaigns"]), 2)
        with journal.session(self.root) as db:
            db.execute("UPDATE requests SET status='failed' WHERE id=?", (restoring,))
            row = journal.get(db, restoring)
            selection = db.execute("SELECT * FROM campaign_restores WHERE request_id=?", (restoring,)).fetchone()
        delete_campaign(self.root, self.alias)
        with self.assertRaisesRegex(journal.ResearchError, "inexistente"):
            activate(self.root, row, selection, lambda *_: self.fail("Operação excluída chegou ao Factory."))

    def test_export_contains_profile_terms_and_public_destination(self):
        rename_campaign(self.root, self.alias, "Exportada")
        exported = export_campaign(self.root, self.alias)
        self.assertEqual((exported["schemaVersion"], exported["kind"], exported["name"]),
                         (1, "syfra.campaign", "Exportada"))
        self.assertEqual(exported["researchText"], self.text)
        self.assertEqual(exported["answers"], [{"question": "Qual o teto?", "answer": "20 bps"}])
        self.assertEqual(exported["profile"], self.profile)
        self.assertEqual(exported["target"], {"venue": "bybit", "environment": "testnet", "accountId": "test"})
        self.assertEqual(exported["executionTerms"], {"bybitEntrySpreadCapBps": "20"})
        self.assertIsNone(exported["results"])
        self.assertNotIn("private-", json.dumps(exported))
