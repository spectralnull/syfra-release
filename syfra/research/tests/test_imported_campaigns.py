import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from research import campaigns, imported_campaigns as imported
from research.alg_contract import DAY, digest, source_path
from research.alg_market import sha
from research.alg_runtime import WORKER, link
from research.journal import ResearchError

link()
from monitor import wallets
from ops import control


class Campaigns(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, SYFRA_CAMPAIGN_SCOPE="paper")
        env.start()
        self.addCleanup(env.stop)
        self.base = Path(temp.name)
        self.root = self.base / "account-runtimes/paper"
        self.dest = self.root / "monitor"
        self.bank = self.base / "research/alg"
        self.source = str(uuid4())
        self.run = self.bank / "runs" / self.source
        self.run.mkdir(parents=True)
        self.create("mesa", "23100", 0)
        terms = {"XYZUSDT": {}}
        members = [dict(index=i, key=str(i), symbol="XYZUSDT", name="Test", step=step, interval=interval)
                   for i, (step, interval) in enumerate([(1800000, "30m"), (7200000, "2h")])]
        (self.bank / "sources").mkdir()
        (self.bank / "revisions").mkdir()
        src = source_path(self.base, digest({}))
        src.write_bytes(b"{}")
        research = Path(imported.__file__).parent
        files = [*research.glob("alg_*.py"), research / "databank_native.py", research / "databank_factory.py",
                 WORKER / "monitor/market.py", WORKER / "monitor/alg_portfolio.py", WORKER / "factory/alg_replay.py",
                 WORKER / "whatif.py", research.parent / "execution/strategy_health.py",
                 research.parent / "execution/alg_consolidation.py"]
        rev = dict(members=members, protocol="alg.portfolio@1", name="Example", start=0, end=DAY,
                   bankId="a", recordId="b", policy=dict(workers=1, capital=7000, sizing="original",
                   venue="paper", exclude=[]), issues=[], sha256=sha(src),
                   engines=dict(algomaker="fixture", sources={p.name: sha(p) for p in files}))
        self.ident = rev["revision"] = digest(rev)
        (self.bank / "revisions" / (self.ident + ".json")).write_text(json.dumps(rev))
        receipt = dict(bankId="a", recordId="b", requestId=self.source, period=dict(revision=self.ident),
                       report=dict(approval=[], paper=dict(capital=7000), instrumentsHash=digest(terms)),
                       results=[dict(key=m["key"], parity=True) for m in members],
                       status="completed", total=2, processed=2, passed=2, failed=0, partial=0)
        (self.run / "receipt.json").write_text(json.dumps(receipt))
        (self.run / "instruments.json").write_text(json.dumps(terms))
        self.cmd = dict(sourceId=self.source, requestId=str(uuid4()), importedRevision=self.ident,
                        expectedRevision=0, walletId="mesa", walletRevision=1)

    def create(self, name, capital, revision):
        wallets.command(self.dest, dict(action="paper-create", requestId=str(uuid4()),
                        expectedRevision=revision, walletId=name, initialCapitalUsdt=capital))

    def test_catalog_only_valid_paper(self):
        rows = campaigns.campaigns(self.root)["campaigns"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["imported"]["cashUsdt"], "23100")
        self.assertEqual(rows[0]["target"], dict(venue="paper", accountId="mesa"))
        self.assertIn("30m / 2h", rows[0]["title"])
        self.assertFalse((self.root / "control.sqlite3").exists())
        with patch.dict(os.environ, SYFRA_CAMPAIGN_SCOPE="bingx/mainnet/example"):
            self.assertFalse(campaigns.campaigns(self.root)["campaigns"])
            with self.assertRaises(ResearchError):
                imported.start(self.root, self.cmd, WORKER)
        (self.run / "instruments.json").write_text("{}")
        self.assertFalse(campaigns.campaigns(self.root)["campaigns"])

    def test_metadata(self):
        self.assertEqual(campaigns.rename_campaign(self.root, self.source, "Example II")["campaigns"][0]["name"], "Example II")
        self.assertEqual(campaigns.export_campaign(self.root, self.source)["revision"], self.ident)
        self.assertFalse(campaigns.delete_campaign(self.root, self.source)["campaigns"])
        self.assertFalse(campaigns.campaigns(self.root)["campaigns"])
        self.assertTrue((self.run / "receipt.json").exists())

    def restore(self, **changes):
        with patch("research.databank.databank_request"), patch("research.scoped_control.load_control", return_value=control), \
                patch.object(control, "check_manager", return_value=None), patch.object(control, "ensure_unit"), \
                patch.object(imported, "monitor_installed", return_value=True):
            return imported.start(self.root, dict(self.cmd, **changes), WORKER)

    def test_restore_existing_wallet_idempotent_without_factory_worker(self):
        before = wallets.status(self.dest)
        receipt = self.restore()
        self.assertEqual(self.restore(), receipt)
        self.assertEqual(wallets.status(self.dest), before)
        self.assertEqual(receipt["walletId"], "mesa")
        self.assertTrue(campaigns.campaigns(self.root)["campaigns"][0]["active"])
        with self.assertRaises(ResearchError):
            campaigns.delete_campaign(self.root, self.source)
        policy = control.ControlGate(self.root).policy()
        self.assertEqual(policy["paperWalletId"], "mesa")
        report = control.read_json(self.root / "factory.json")
        self.assertEqual(len(report["approved"]), 2)
        self.assertTrue(control.factory_ended(policy, report))
        roles = []
        control.reconcile(self.root, policy, lambda root, role: roles.append(role))
        self.assertEqual(roles, ["monitor"])

    def test_conflict_before_selection(self):
        for change in (dict(importedRevision="0"*64), dict(expectedRevision=1), dict(walletRevision=0), dict(walletId="wrong")):
            with self.assertRaises(ResearchError):
                self.restore(**change)
        self.create("second", "25", 1)
        with self.assertRaises(ResearchError):
            self.restore()
        self.assertFalse((self.root / "factory.json").exists())
        self.assertEqual(control.ControlGate(self.root).policy()["revision"], 0)

    def test_open_position_blocks_start(self):
        with sqlite3.connect(wallets.db_path(self.dest, "mesa")) as db:
            db.execute("""UPDATE wallet SET value=json_set(value,'$.positions.XYZ',1)""")
        with self.assertRaisesRegex(ResearchError, "posições"):
            self.restore()
        self.assertFalse((self.root / "factory.json").exists())

    def test_multiple_setups_on_same_symbol_commit_and_close_independently(self):
        from types import SimpleNamespace
        from research.tests.test_alg_portfolio import wallet, leg, mark, STEP
        from research.imported_monitor import advance, selected

        self.restore()
        gate = control.ControlGate(self.root)
        binding = dict(selected(gate), capital="23100")
        at = (binding["startedAt"] // STEP + 2) * STEP
        state = dict(positions={}, cash="23100", imported=binding)
        fills = []
        paper = SimpleNamespace(iso=str, milliseconds=lambda: at + 1,
                                log_fill=lambda *args, **kwargs: fills.append(args),
                                save=lambda db, value: json.dumps(value))
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE observations(value TEXT)")
            db.execute("CREATE TABLE trades(symbol TEXT,opened INTEGER,value TEXT,PRIMARY KEY(symbol,opened))")
            def tick(events, funding=0):
                advance(paper, db, gate, "mesa", state, wallet(23100), "fixture", at, events, mark(rate=funding))
            tick([leg(0, at=at), leg(1, at=at)])
            self.assertEqual(set(state["positions"]), {"0", "1"})
            self.assertEqual(len(fills), 2)
            tick([leg(0, at=at)])
            self.assertEqual(len(fills), 2)
            at += STEP
            tick([leg(i, kind="close", at=at, price=101) for i in (0, 1)], 0.001)
            self.assertEqual(len(fills), 4)
            self.assertFalse(state["positions"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 2)
            self.assertAlmostEqual(float(state["cash"]), 23100 - 2 * 0.201)
            at += STEP
            state["cash"] = "1"
            with self.assertRaisesRegex(ValueError, "divergentes"):
                tick([])
