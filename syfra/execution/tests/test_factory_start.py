import json
import sqlite3
import subprocess
import unittest
from contextlib import closing
from unittest.mock import Mock, patch
from pathlib import Path
from uuid import uuid4

from execution.factory_start import perform, service_status
from execution.research_binding import selection_lock
from execution.store import ExecutionError
from execution.tests import test_research_activation as fixtures
from execution.tests import test_engine as engine_fixtures


class FactoryStartTest(unittest.TestCase):
    def setUp(self):
        f = self.fixture = fixtures.ResearchActivationTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.accept()
        self.root = f.sim.root
        self.live = self.root / "live"
        self.check = {"executionTarget": {"accountId": "desk", "venue": "bingx", "environment": "vst"},
                      "campaignId": "first", "revision": 1, "requestId": str(uuid4()), "expectedRevision": 1}
        self.start = Mock()
        self.scope = Mock()

    def ensure(self, check=None, state="inactive"):
        status = Mock(side_effect=[state, "active"])
        command = check or {**self.check, "requestId": str(uuid4())}
        return perform("ensure", self.root, self.live, command, status, self.start, self.scope)

    def test_confirmed_retry_preserves_a_later_service_stop_and_rejects_another_destination(self):
        self.fixture.arm()
        self.assertEqual(self.ensure(self.check)["state"], "active")
        self.assertEqual(self.ensure(self.check), {"state": "inactive", "confirmed": True})
        changed = {**self.check, "executionTarget": {**self.check["executionTarget"], "accountId": "other"}}
        with self.assertRaisesRegex(ExecutionError, "Request ID"):
            self.ensure(changed)
        self.start.assert_called_once()

    def test_resumes_armed_account_without_recent_heartbeat_or_free_balance(self):
        f = self.fixture
        f.arm()
        f.sim.db.execute("UPDATE meta SET heartbeat=NULL")
        f.sim.db.execute("""UPDATE accounts SET snapshot=json_set(snapshot,'$.available','0')""")
        activity = f.sim.db.total_changes
        self.assertEqual(self.ensure(), {"state": "active", "mode": "live"})
        self.start.assert_called_once_with(self.root, self.live)
        self.assertEqual(self.ensure(state="active")["mode"], "live")
        self.start.assert_called_once()
        self.assertEqual(f.sim.db.total_changes, activity)

    def test_observation_can_bootstrap_authorization_but_does_not_arm(self):
        self.assertEqual(self.ensure()["mode"], "observe")
        self.fixture.assert_observing()
        self.start.assert_called_once()

    def test_monitor_control_support_tracks_the_account_campaign_and_fresh_worker(self):
        target = self.check["executionTarget"]
        def status(destination):
            return perform("status", self.root, self.live, {"executionTarget": destination},
                           status=lambda: "active")
        with patch("execution.factory_start.now_ms", return_value=self.fixture.sim.t):
            self.assertEqual(status(target)["monitorCampaignId"], "first")
            self.assertIsNone(status({**target, "environment": "mainnet"})["monitorCampaignId"])
            self.fixture.sim.db.execute("DELETE FROM monitor_methods_worker")
            self.assertIsNone(status(target)["monitorCampaignId"])
        self.start.assert_not_called()

    def test_active_executor_start_checks_the_saved_bingx_protection(self):
        f = self.fixture
        methods = {
            "entry": {"mode": "market"},
            "exit": {"mode": "limit_gtc"},
            "protection": {"stop": {"mode": "roi", "multiple": 5}, "target": {"mode": "rr", "multiple": 2}},
        }
        f.selection({"requestId": str(uuid4()), "action": "configure-monitor"},
                    {**f.policy, "revision": 2, "monitorExecution": methods})
        f.sim.db.execute("DELETE FROM bingx_protection_worker")
        command = {**self.check, "revision": 2, "expectedRevision": 2}
        with self.assertRaisesRegex(ExecutionError, "proteção salva"):
            self.ensure(command, state="active")
        self.start.assert_not_called()
        self.assertEqual(self.ensure(command)["mode"], "observe")
        f.assert_observing()

    def test_existing_campaign_resume_checks_the_consented_passive_variant_and_worker(self):
        f = self.fixture
        from execution.engine import projection
        offer = projection(f.sim.db, {"desk": f.config}, clock=lambda: f.sim.t, factory=f.sim.factory)["accounts"][0]
        f.arm(policyRef=offer["campaignPolicy"]["passiveChaseRef"])
        self.assertEqual(self.ensure(state="active")["mode"], "live")
        f.sim.db.execute("DELETE FROM monitor_passive_chase_worker")
        with self.assertRaisesRegex(ExecutionError, "Atualize o executor para usar GTC"):
            self.ensure(state="active")
        self.start.assert_not_called()

    def test_no_monitor_allocation_never_starts_live_executor(self):
        self.fixture.sim.db.execute("UPDATE balance_allocations SET monitor='0'")
        with self.assertRaisesRegex(ExecutionError, "maior que zero"):
            self.ensure()
        self.fixture.sim.db.execute("DELETE FROM balance_allocations")
        with self.assertRaisesRegex(ExecutionError, "divisão de saldo"):
            self.ensure()
        self.start.assert_not_called()

    def test_launch_excludes_a_concurrent_selection_or_account_authorization(self):
        def launch(root, _live):
            with self.assertRaisesRegex(ExecutionError, "selection is in progress"):
                with selection_lock(root / "factory.json"):
                    self.fail("Another account could be armed while bringing up the shared executor.")

        self.start.side_effect = launch
        self.ensure()
        with selection_lock(self.root / "factory.json"):
            with self.assertRaisesRegex(ExecutionError, "selection is in progress"):
                self.ensure()
        self.start.assert_called_once()

    def test_recognizes_bybit_testnet_and_legacy_settings_authorization(self):
        f = fixtures.ResearchActivationTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.accept(venue="bybit")
        f.arm()
        bybit = {**self.check, "executionTarget": {"venue": "bybit", "environment": "testnet", "accountId": "desk"}}
        state = perform("ensure", f.sim.root, f.sim.root / "live", bybit, lambda: "active", self.start, self.scope)
        self.assertEqual(state, {"state": "active", "mode": "live"})

        # A Settings authorization can predate the live research destination.
        sim = engine_fixtures.EngineTest()
        sim.setUp()
        self.addCleanup(sim.doCleanups)
        with closing(sqlite3.connect(sim.root / "control.sqlite3")) as db, db:
            start = {"action": "start", "expectedRevision": 0, "requestId": str(uuid4())}
            db.execute("INSERT INTO commands VALUES(1,?,?,?,?)",
                       (start["requestId"], json.dumps(start), '{"revision":1,"intent":"start"}', '{}'))
        (sim.root / "live" / "accounts.json").write_text(json.dumps([engine_fixtures.CFG]))
        sim.cmd("connect")
        sim.cmd("arm")
        legacy = perform("ensure", sim.root, sim.root / "live", self.check, lambda: "active", self.start, self.scope)
        self.assertEqual(legacy, {"state": "active", "mode": "live"})
        self.start.assert_not_called()

    def test_bybit_resume_matches_consented_market_variant_and_worker(self):
        f = fixtures.ResearchActivationTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.accept(venue="bybit")
        from execution.engine import projection
        offer = projection(f.sim.db, {"desk": f.config}, clock=lambda: f.sim.t, factory=f.sim.factory)["accounts"][0]
        f.arm(policyRef=offer["campaignPolicy"]["marketEntryRef"])
        check = {**self.check, "executionTarget": {"venue": "bybit", "environment": "testnet", "accountId": "desk"}}
        state = perform("ensure", f.sim.root, f.sim.root / "live", check, lambda: "active", self.start, self.scope)
        self.assertEqual(state, {"state": "active", "mode": "live"})
        f.sim.db.execute("DELETE FROM bybit_market_entry_worker")
        with self.assertRaisesRegex(ExecutionError, "Atualize o executor"):
            perform("ensure", f.sim.root, f.sim.root / "live", {**check, "requestId": str(uuid4())},
                    lambda: "active", self.start, self.scope)
        self.start.assert_not_called()

    def test_resume_rechecks_research_leverage_with_the_selected_entry_mode(self):
        from execution.engine import projection
        from research import journal
        f = self.fixture
        f.sim.publish_policy(maxLeverage="10")
        with journal.session(self.root) as db:
            db.execute("""UPDATE request_targets SET resolved=json_set(resolved, '$.maxLeverage','5')
                          WHERE request_id=?""", (f.research,))
        reviewed = projection(f.sim.db, {"desk": f.config}, clock=lambda: f.sim.t, factory=f.sim.factory)["accounts"][0]
        f.arm(policyRef=reviewed["campaignPolicy"]["passiveChaseRef"])
        self.assertEqual(self.ensure(state="active")["mode"], "live")
        with journal.session(self.root) as db:
            db.execute("""UPDATE request_targets SET resolved=json_set(resolved, '$.maxLeverage','7')
                          WHERE request_id=?""", (f.research,))
        with self.assertRaisesRegex(ExecutionError, "authorization does not match"):
            self.ensure(state="active")
        self.start.assert_not_called()

    def test_other_destination_other_armed_account_and_policy_changes_are_refused(self):
        f = self.fixture
        f.arm()
        for check in [
            {**self.check, "revision": 2},
            {**self.check, "campaignId": "different"},
            {**self.check, "executionTarget": {**self.check["executionTarget"], "environment": "mainnet"}},
        ]:
            with self.assertRaises(ExecutionError):
                self.ensure(check)
        f.sim.db.execute("INSERT INTO accounts(id,alias,env,venue,mode) VALUES('second','Second','vst','bingx','draining')")
        registry = self.live / "accounts.json"
        original = registry.read_text()
        registry.write_text(json.dumps([*json.loads(original), {**f.config, "id": "second", "alias": "Second"}]))
        with self.assertRaisesRegex(ExecutionError, "shares the stopped executor"):
            self.ensure()
        registry.write_text(original)
        f.sim.db.execute("UPDATE policy_subscriptions SET policy_ref=?", ("f" * 64,))
        with self.assertRaisesRegex(ExecutionError, "authorization"):
            self.ensure()
        self.start.assert_not_called()

    def test_removed_account_history_does_not_block_start_of_registered_account(self):
        db = self.fixture.sim.db
        db.execute("INSERT INTO accounts(id,alias,env,venue,mode) VALUES('archived','Archived','mainnet','bingx','draining')")
        self.assertEqual(self.ensure()["mode"], "observe")
        self.start.assert_called_once_with(self.root, self.live)
        self.assertEqual(db.execute("SELECT mode FROM accounts WHERE id='archived'").fetchone()[0], "draining")
        self.assertEqual(db.execute("SELECT mode FROM accounts WHERE id='desk'").fetchone()[0], "observe")
        self.assertFalse(self.fixture.sim.v.calls)

    def test_concurrent_pause_prevents_start_and_preflight_does_not_require_running(self):
        f = self.fixture
        f.arm()
        pause = {"action": "pause", "requestId": str(uuid4()), "expectedRevision": 1}
        f.selection(pause, {**f.policy, "intent": "pause", "revision": 2})
        check = {**self.check, "revision": 2}
        result = perform("check", self.root, self.live, check, lambda: "inactive", self.start, self.scope)
        self.assertEqual(result["mode"], "live")
        with self.assertRaisesRegex(ExecutionError, "paused"):
            self.ensure(check)
        self.start.assert_not_called()

    def test_corrupted_or_replaced_research_target_blocks_preparation(self):
        f = self.fixture
        with fixtures.journal.session(self.root) as db:
            db.execute("UPDATE request_targets SET resolved=? WHERE request_id=?",
                       (json.dumps({"venue": "paper", "accountId": None}), f.research))
        with self.assertRaisesRegex(ExecutionError, "not bound"):
            self.ensure()
        self.start.assert_not_called()

    def test_reports_unconfirmed_start_and_unknown_service(self):
        with self.assertRaisesRegex(ExecutionError, "did not start"):
            perform("ensure", self.root, self.live, self.check, lambda: "inactive", self.start, self.scope)
        self.start.assert_called_once()
        for state in ("missing", "deactivating", "unknown"):
            with self.assertRaisesRegex(ExecutionError, state):
                self.ensure(state=state)
        self.start.assert_called_once()

    def test_service_state_distinguishes_uninstalled_unit_from_inactive_one(self):
        for load, active, expected in (("loaded", "inactive", "inactive"), ("not-found", "inactive", "missing"),
                                       ("masked", "inactive", "unknown"), ("loaded", "reloading", "unknown")):
            result = subprocess.CompletedProcess([], 0, f"ActiveState={active}\nLoadState={load}\n")
            with patch("execution.factory_start.subprocess.run", return_value=result):
                self.assertEqual(service_status(), expected)

    def test_active_service_is_reported_only_for_this_worker_and_ledger(self):
        result = subprocess.CompletedProcess([], 0, "LoadState=loaded\nActiveState=active\nMainPID=123\n")
        for match, expected in ((True, "active"), (False, "unknown"), (None, "unknown")):
            with (
                patch("execution.factory_start.subprocess.run", return_value=result),
                patch("execution.service_scope.running_worker_scope", return_value=match) as scope,
            ):
                self.assertEqual(service_status(Path("/research"), Path("/live")), expected)
                scope.assert_called_once_with(123, Path("/research"), Path("/live"))
