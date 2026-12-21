import gzip
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from research.account_runtime import runtime_root
from research.admission import AdmissionNotice, check_submission, guard_dispatch, scope_key
from research.campaigns import campaigns, export_campaign, queue_restore
from research.journal import session, submit
from research.legacy_campaigns import has_source, import_saved, restore_artifacts


BYBIT = {"venue": "bybit", "environment": "mainnet", "accountId": "bb"}
BINGX = {"venue": "bingx", "environment": "mainnet", "accountId": "bx"}


class AccountAdmissionTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.root = runtime_root(self.base, BINGX)
        self.scope = scope_key(BINGX)
        self.enterContext(patch.dict(os.environ, SYFRA_CAMPAIGN_SCOPE=self.scope))
        self.cmd = dict(requestId=str(uuid4()), expectedRevision=0, text="Use 1 CPU", target=BINGX)

    def test_confirm_keeps_operator_allocation_and_survives_a_process_restart(self):
        peers = [{**BYBIT, "factoryCpuCores": 3}]
        with patch('research.admission.active_other_accounts', return_value=peers):
            with self.assertRaises(AdmissionNotice) as ctx:
                check_submission(self.base, self.root, self.scope, self.cmd)
            self.assertEqual(ctx.exception.reply["campaigns"], [{**BYBIT, "cores": 3}])
            self.assertFalse((self.root / "research" / "requests.sqlite3").exists())
            check_submission(self.base, self.root, self.scope, self.cmd, confirmation=self.cmd["requestId"])
            record = submit(self.root, self.cmd, confirm_cpu=True)
            run = Mock(return_value=(202, {}))
            call = guard_dispatch(self.base, self.root, self.scope, run)
            payload = {"requestId": record["requestId"], "profile": {"factoryCpuCores": 1}}
            self.assertEqual(call("research", payload)[0], 202)
            run.assert_called_once_with("research", payload)
            # A duplicate delivery of the same request gets its existing receipt.
            check_submission(self.base, self.root, self.scope, self.cmd)

    def test_second_start_during_interpretation_requires_own_ack(self):
        submit(self.root, self.cmd)
        run = Mock()
        call = guard_dispatch(self.base, self.root, self.scope, run)
        with patch('research.admission.active_other_accounts', return_value=[{**BYBIT, "factoryCpuCores": 2}]):
            self.assertEqual(call("research", {"requestId": self.cmd["requestId"]})[0], 409)
        run.assert_not_called()

    def test_text_target_cannot_submit_to_or_reset_the_other_controller(self):
        with patch('research.admission.resolve_target', return_value=BYBIT):
            with self.assertRaises(AdmissionNotice) as ctx:
                check_submission(self.base, self.root, self.scope, self.cmd)
            self.assertEqual(ctx.exception.reply["target"], BYBIT)
            self.assertEqual(ctx.exception.reply["code"], "campaign_scope_changed")

    def test_contract_candles_do_not_override_an_explicit_execution_destination(self):
        from research.targets import destination_clause, resolve_target, TargetIssue
        source = "Execute a pesquisa com candles LAST fechados de 15 minutos dos perpétuos cripto da Bybit Linear."
        self.assertIsNone(destination_clause(source, [], None, market_entry=False))
        for route in ("Execute na Bybit.", "Use a conta Bybit para as ordens."):
            self.assertIn("bybit", destination_clause(source + " " + route, [], None, market_entry=False))
            request = {"body": source + " Use Paper. " + route, "answers": "[]",
                       "selected_target": json.dumps({"venue": "paper", "accountId": None})}
            with self.assertRaisesRegex(TargetIssue, "mais de um destino"):
                resolve_target(self.base, request, destination_only=True)

    def test_account_conflict_precedes_sizing_clarification(self):
        paper = {"venue": "paper", "accountId": "test-wallet"}
        text = ("Liquidity Sweep V6-A da QuantInsight. Analise candles da Bybit.\n"
                "Utilize a conta BingX Mainnet selecionada na topbar como destino da execução live.\n"
                "Divida a margem dedicada ao Monitor em 27 parcelas iguais (maxPositions=27).\n"
                "Utilize no máximo uma parcela de margem por posição.")
        cmd = dict(self.cmd, text=text, target=paper)
        with patch.dict(os.environ, SYFRA_CAMPAIGN_SCOPE="paper"), patch(
                "research.targets.live_accounts", return_value=[dict(BINGX, alias="Teste", identity="private")]):
            with self.assertRaises(AdmissionNotice) as ctx:
                check_submission(self.base, self.base, "paper", cmd)
            self.assertEqual(ctx.exception.reply["code"], "campaign_scope_changed")
            self.assertEqual(ctx.exception.reply["target"], BINGX)
            self.assertFalse((self.base / "research/requests.sqlite3").exists())
            # A market data source alone does not change the execution account.
            with patch("research.targets.paper_wallet", return_value=paper):
                check_submission(self.base, self.base, "paper", dict(cmd, text="Analise candles da Bybit."))
        with patch("research.targets.live_accounts", return_value=[dict(BINGX, alias="Teste", identity="private")]), \
                patch("research.admission.active_other_accounts", return_value=[]):
            check_submission(self.base, self.root, self.scope, dict(cmd, target=BINGX))

    def test_restored_checkpoint_can_change_without_touching_original(self):
        archive = self.base / "campaigns" / "run1"
        (archive / "results").mkdir(parents=True)
        (archive / "results" / "BTC.json").write_text("accepted")
        with gzip.open(archive / "catalog.json.gz", "wt") as file:
            json.dump({"snapshot_id": "a", "available_at_ms": 0}, file)
        restore_artifacts(self.base, self.root, "1970-01-01", "run1")
        copy = self.root / "campaigns" / "run1" / "results" / "BTC.json"
        self.assertEqual(copy.read_text(), "accepted")
        copy.write_text("new")
        restore_artifacts(self.base, self.root, "1970-01-01", "run1")
        self.assertEqual(copy.read_text(), "new")
        self.assertEqual((archive / "results" / "BTC.json").read_text(), "accepted")

    def test_legacy_catalog_only_imports_accepted_receipts_of_its_account(self):
        profile = {"factoryCpuCores": 1, "minProfitFactorExclusive": 1.2, "maxDrawdownPctInclusive": 15}
        with session(self.base) as db:
            for target in (BYBIT, BINGX):
                ident = str(uuid4())
                db.execute("""INSERT INTO requests(id,body,original_hash,period_end,revision,version,status,profile,receipt)
                              VALUES(?,?,?,'2026-01-01',0,1,'accepted',?,?)""",
                           (ident, target["venue"], ident, json.dumps(profile),
                            json.dumps({"campaignId":target["venue"], "revision":1})))
                db.execute("INSERT INTO request_targets VALUES(?,?,?)",
                           (ident, json.dumps(target), json.dumps(target)))
        import_saved(self.base, self.root, self.scope)
        import_saved(self.base, self.root, self.scope)
        listed, = campaigns(self.root)["campaigns"]
        self.assertEqual(listed["target"], BINGX)
        with session(self.root) as db:
            self.assertTrue(has_source(db, ident))
        (self.base / "factory.json").write_text(json.dumps({"campaign_id":"bingx", "approved":[]}))
        self.assertEqual(export_campaign(self.root, ident)["results"]["approvedCount"], 0)
        restore = queue_restore(self.root, {"requestId": str(uuid4()), "expectedRevision": 0,
                                             "sourceId": ident, "resetId": str(uuid4())})
        self.assertEqual(restore["target"], BINGX)
