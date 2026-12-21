"""The server owns the terms reviewed in the terminal. No private venue or live ledger is used."""

import json
import unittest
from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from execution import engine
from execution.store import ExecutionError
from execution.tests import test_engine as fixtures
from execution.tests import test_research_activation as research_fixtures


class CampaignPolicyTest(unittest.TestCase):
    def setUp(self):
        self.sim = fixtures.EngineTest()
        self.sim.setUp()
        self.addCleanup(self.sim.doCleanups)
        self.sim.cmd("connect")
        self.sim.cmd("save-allocation", manualUsdt="0", monitorUsdt="1000")

    def account(self):
        return engine.projection(self.sim.db, {"desk": fixtures.CFG}, factory=self.sim.factory)["accounts"][0]

    def test_bingx_market_and_target_chase_have_independent_campaign_consent(self):
        from execution.campaign_policy import with_execution_terms
        self.sim.publish_policy(exitMode="sweep_wick_3r")
        doc = json.loads(self.sim.factory.read_text())
        doc["profile"]["research_profile"] = {"exitMode": "sweep_wick_3r"}
        self.sim.factory.write_text(json.dumps(doc))
        sqlite_account = self.sim.db.execute("SELECT * FROM accounts WHERE id='desk'").fetchone()
        from execution.campaign_policy import read_proposal
        base, _ = read_proposal(self.sim.factory, sqlite_account)
        refs = set()
        for terms in ({}, {"bingxEntryMode": "market"}, {"bingxExitMode": "gtc_chase"},
                      {"bingxEntryMode": "market", "bingxExitMode": "gtc_chase"}):
            proposal = with_execution_terms(base, terms, environment="mainnet")
            self.assertEqual({k: proposal["policy"].get(k) for k in terms}, terms)
            self.assertEqual(proposal["policy"]["exitMode"], "sweep_wick_3r")
            refs.add(proposal["policyRef"])
        self.assertEqual(len(refs), 4)
        with self.assertRaises(ExecutionError):
            with_execution_terms(base, {"bingxEntryMode": "passive_gtc_chase"}, environment="mainnet")
        with self.assertRaises(ExecutionError):
            with_execution_terms(base, {"bingxExitMode": "unknown"}, environment="mainnet")

    def test_projection_is_public_host_only_and_binds_account_terms_and_selection(self):
        sim = self.sim
        before = sim.db.total_changes
        reads = list(sim.v.allowed)
        account = self.account()
        preview = account["campaignPolicy"]
        self.assertEqual(
            (preview["source"], preview["campaignId"], preview["balanceCap"]),
            ("algomaker", "first", "availableAtAuthorization"),
        )
        self.assertEqual(preview["policy"]["universe"], "intersection")
        self.assertEqual(preview["policy"]["budgetUsdt"], "250")
        self.assertIsNone(account["authorizedPolicyRef"])
        self.assertEqual(sim.db.total_changes, before)
        self.assertEqual(sim.v.allowed, reads)
        self.assertNotIn("abcd1234", json.dumps(preview))
        # A fresh private preflight's available margin may be lower than the published ceilings.
        sim.v.free = Decimal("45.32")
        sim.cmd("arm", policyRef=preview["policyRef"])
        saved = self.account()
        self.assertEqual(saved["authorizedPolicyRef"], preview["policyRef"])
        self.assertEqual((saved["policy"]["budgetUsdt"], saved["policy"]["orderCapUsdt"]), ("45.32", "45.32"))
        self.assertEqual(saved["campaignPolicy"]["policyRef"], preview["policyRef"])
        sim.v.free = Decimal("300.00")
        sim.cycle()
        self.assertEqual(self.account()["policy"]["budgetUsdt"], "45.32")

    def test_three_contract_limit_matches_the_request_and_counts_pending_entries(self):
        sim = self.sim
        sim.publish_policy(maxPositions=3, orderCapUsdt="250")
        sim.v.free = Decimal("123.8894")
        doc = json.loads(sim.factory.read_text())
        doc["profile"]["research_profile"] = {"maxPositions": 3}
        doc["profile"]["execution_policy"]["limits"]["maxPositions"] = 1
        sim.factory.write_text(json.dumps(doc))
        self.assertIsNone(self.account()["campaignPolicy"])
        doc["profile"]["execution_policy"]["limits"]["maxPositions"] = 3
        sim.factory.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ExecutionError, "repartir"):
            sim.cmd("arm", policyRef=sim.policy_ref())
        from execution.worker import publish_heartbeat
        publish_heartbeat(sim.db, sim.t)
        sim.cmd("arm", policyRef=sim.policy_ref())
        authorized = self.account()["policy"]
        self.assertEqual(authorized["budgetUsdt"], "123.8894")
        self.assertEqual(authorized["orderCapUsdt"], "41.29646666")
        self.assertTrue(authorized["splitPositionBudget"])
        symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "ADAUSDT")
        for sym in symbols:
            sim.v.listed[sym] = sym[:-4] + "-USDT"
            sim.add_signal(symbol=sym)
        state = sim.cycle()
        self.assertEqual(state["policy"]["maxPositions"], 3)
        self.assertEqual([item[0] for item in sim.v.calls], ["BTC-USDT", "ETH-USDT", "SOL-USDT"])
        self.assertIn("position count", state["activity"][0]["reason"])
        reserved = [Decimal(r[0]) for r in sim.db.execute("select reserved from orders")]
        self.assertTrue(all(Decimal(40) < r <= Decimal("123.8894") / 3 for r in reserved))
        self.assertLessEqual(sum(reserved), Decimal("123.8894"))

    def test_user_cannot_choose_limits_or_repeat_a_stale_policy(self):
        ref = self.account()["campaignPolicy"]["policyRef"]
        self.sim.publish_policy(orderCapUsdt="90")
        for action in ("arm", "watch"):
            with self.subTest(action=action):
                with self.assertRaisesRegex(ExecutionError, "mudou"):
                    self.sim.cmd(action, policyRef=ref)
                with self.assertRaisesRegex(ExecutionError, "command fields"):
                    self.sim.cmd(action, policyRef=ref, policy=fixtures.POLICY)
        self.assertEqual(self.account()["mode"], "observe")
        self.assertFalse(self.account()["observing"])

    def test_native_fixed_quote_cannot_opt_a_historical_campaign_into_margin_sizing(self):
        ref = self.account()["campaignPolicy"]["policyRef"]
        self.sim.publish_policy(positionSizing="margin_per_slot", reviewedMarginUsdt="1000")
        self.assertIn("incompatível", self.account()["campaignPolicyError"])
        with self.assertRaisesRegex(ExecutionError, "incompatível"):
            self.sim.cmd("arm", policyRef=ref)
        self.assertIsNone(self.account()["authorizedPolicyRef"])

    def test_new_leverage_ceiling_requires_review_and_does_not_multiply_order_size(self):
        sim = self.sim
        sim.publish_policy(maxLeverage="1")
        old_ref = self.account()["campaignPolicy"]["policyRef"]
        sim.cmd("arm", policyRef=old_ref)
        stored = self.account()["policy"]
        sim.publish_policy(maxLeverage="10")
        current = self.account()
        preview = current["campaignPolicy"]
        self.assertNotEqual(preview["policyRef"], old_ref)
        self.assertEqual(current["authorizedPolicyRef"], old_ref)
        self.assertEqual(stored["maxLeverage"], "1")
        self.assertEqual(current["policy"], stored)
        self.assertEqual(preview["policy"]["maxLeverage"], "10")
        sim.add_signal()
        self.assertEqual(sim.cycle()["mode"], "draining")
        self.assertEqual(sim.v.calls, [])
        self.assertEqual(sim.cycle()["mode"], "observe")
        with self.assertRaisesRegex(ExecutionError, "mudou"):
            sim.cmd("arm", policyRef=old_ref)
        sim.cmd("arm", policyRef=preview["policyRef"])
        self.assertEqual(self.account()["policy"], {**stored, "maxLeverage": "10"})

    def test_invalid_or_missing_campaign_policy_blocks_new_subscriptions(self):
        ref = self.account()["campaignPolicy"]["policyRef"]
        original = json.loads(self.sim.factory.read_text())
        for field, invalid in (
            ("source", "browser"),
            ("campaignId", "other"),
            ("version", True),
            ("limits", {"symbols": ["BTCUSDT"]}),
            ("balanceCap", None),
        ):
            with self.subTest(field=field):
                doc = json.loads(json.dumps(original))
                doc["profile"]["execution_policy"][field] = invalid
                self.sim.factory.write_text(json.dumps(doc))
                self.assertIsNone(self.account()["campaignPolicy"])
                with self.assertRaises(ExecutionError):
                    self.sim.cmd("arm", policyRef=ref)
        self.sim.factory.write_text('{"campaign_id":"first"}')
        self.assertIn("Aguardando", self.account()["campaignPolicyError"])
        with self.assertRaises(ExecutionError):
            self.sim.cmd("watch", policyRef=ref)
        self.assertFalse(self.sim.v.calls)

    def test_simulated_order_policy_is_exclusive_to_paper(self):
        accepted = self.account()["campaignPolicy"]["policyRef"]
        doc = json.loads(self.sim.factory.read_text())
        doc["profile"].setdefault("research_profile", {})["paperExecution"] = {
            "entryMode": "market", "exitMode": "chase_continuous",
        }
        self.sim.factory.write_text(json.dumps(doc))
        self.assertIsNone(self.account()["campaignPolicy"])
        self.assertIn("carteira paper", self.account()["campaignPolicyError"])
        with self.assertRaises(ExecutionError):
            self.sim.cmd("arm", policyRef=accepted)
        self.assertFalse(self.sim.v.calls)

    def test_book_limits_changed_during_preflight_block_commit(self):
        ref = self.account()["campaignPolicy"]["policyRef"]
        account_read = self.sim.v.account

        def replace(symbols):
            snap = account_read(symbols)
            self.sim.publish_policy(maxSlippageBps="1")
            return snap

        with patch.object(self.sim.v, "account", replace), self.assertRaisesRegex(ExecutionError, "mudou"):
            self.sim.cmd("arm", policyRef=ref)
        self.assertIsNone(self.account()["authorizedPolicyRef"])

    def test_policy_changed_after_reservation_rejects_unsent_entry(self):
        sim = self.sim
        sim.cmd("arm")
        sim.add_signal()
        original_lock = engine.dispatch_lock

        @contextmanager
        def changed(db, ident):
            with original_lock(db, ident):
                sim.publish_policy(orderCapUsdt="80")
                yield

        with patch.object(engine, "dispatch_lock", changed):
            sim.cycle()
        self.assertFalse(sim.v.calls)
        self.assertEqual(sim.db.execute("SELECT status FROM orders").fetchone()[0], "rejected")
        self.assertEqual(sim.cycle()["mode"], "draining")

    def test_old_worker_cannot_take_a_new_campaign_authorization(self):
        self.sim.db.execute("DELETE FROM policy_worker")
        with self.assertRaisesRegex(ExecutionError, "Reload the live executor"):
            self.sim.cmd("arm")
        self.assertIsNone(self.account()["authorizedPolicyRef"])


class SettingsResearchTest(unittest.TestCase):
    def test_settings_commands_use_the_live_research_account_and_its_subscription(self):
        fixture = research_fixtures.ResearchActivationTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.accept()
        sim = fixture.sim
        snapshot = sim.factory.read_text()
        second = {**fixture.config, "id": "other", "alias": "Other"}
        sim.db.execute(
            "INSERT INTO accounts(id,venue,env,alias,uid,snapshot) SELECT ?,venue,env,?, ?,snapshot FROM accounts WHERE id='desk'",
            (second["id"], second["alias"], "another-identity"),
        )
        config = {"desk": fixture.config, "other": second}
        accounts = engine.projection(sim.db, config, factory=sim.factory)["accounts"]
        self.assertTrue(accounts[0]["campaignPolicy"])
        self.assertIsNone(accounts[1]["campaignPolicy"])
        for action in ("arm", "watch"):
            with self.subTest(action=action), self.assertRaisesRegex(ExecutionError, "not bound"):
                engine.command(
                    sim.db,
                    config,
                    {
                        "action": action,
                        "accountId": "other",
                        "policyRef": fixture.reviewed,
                        "requestId": str(uuid4()),
                        "expectedRevision": sim.db.execute("SELECT revision FROM meta").fetchone()[0],
                    },
                    sim.path,
                    sim.factory,
                    sim.adapter,
                    lambda: sim.t,
                )
        self.assertEqual(snapshot, sim.factory.read_text())
        fixture.issue("arm", policyRef=fixture.reviewed)
        self.assertEqual(fixture.account()["researchRequestId"], fixture.research)
        self.assertFalse(sim.v.calls)
