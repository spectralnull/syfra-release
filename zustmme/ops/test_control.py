import concurrent.futures
from datetime import datetime, timezone
import fcntl
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from ops.control import dispatch, projection, reconcile
from ops.control_state import ControlGate, allows_entries, atomic_json, valid_monitor_execution


class ControllerTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.units = []

    def request(self, verb="status", obj=None):
        def start(root, role):
            if role not in self.units:
                self.units.append(role)
        return dispatch(self.root, verb, obj, manager=lambda: None, ensure=start)

    def command(self, action, revision):
        return dict(action=action, expectedRevision=revision, requestId=str(uuid4()))

    def test_concurrent_duplicate_receipts_and_stale_client(self):
        status, data = self.request()
        self.assertEqual((status, data["revision"], data["intent"]), (200, 0, None))
        self.assertFalse((self.root/"control.sqlite3").exists())
        start = self.command("start", 0)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda _: self.request("command", start), range(2)))
        self.assertEqual(replies[0], replies[1])
        self.assertEqual(replies[0][0], 202)
        self.assertEqual(self.units, ["control"])
        self.assertEqual(self.request("command", self.command("pause", 0))[0], 409)
        self.assertEqual(self.request("command", {**start, "action":"pause"})[0], 409)
        self.assertEqual(self.request("command", self.command("pause", 1))[0], 202)
        self.assertEqual(self.request("command", start), replies[0])
        policy = ControlGate(self.root).policy()
        self.assertEqual((policy["intent"], policy["revision"]), ("pause", 2))
        self.assertFalse((self.root/"monitor/paper.sqlite3").exists())

    def test_supervisor_repairs_a_partial_start_and_preserves_completed_research(self):
        self.request("command", self.command("start", 0))
        policy = ControlGate(self.root).policy()
        def failing_unit(root, role):
            self.units.append(role)
            if role == "monitor":
                raise RuntimeError("fixture monitor failed")
        reconcile(self.root, policy, failing_unit)
        self.assertEqual(projection(self.root, policy)["executor"]["reason"], "fixture monitor failed")
        self.assertIn("factory", self.units)
        atomic_json(self.root/"factory.json", {"status":"completed", "campaign_id":"recorded"})
        self.units.clear()
        reconcile(self.root, policy, lambda root, role: self.units.append(role))
        self.assertEqual(self.units, ["monitor"])
        self.assertEqual(self.request()[1]["factory"]["state"], "completed")
        self.request("command", self.command("pause", 1))
        self.assertEqual(self.request()[1]["factory"]["state"], "completed")
        self.assertEqual(self.request()[1]["admission"]["state"], "pausing")

    def test_failed_research_retries_only_after_a_new_start_and_paper_reports_its_state(self):
        self.request("command", self.command("start", 0))
        policy = ControlGate(self.root).policy()
        atomic_json(self.root/"factory.json", {"status":"completed_with_errors","applied_revision":1})
        def launch(root, role):
            self.units.append(role)
        self.units.clear()
        reconcile(self.root,policy,launch)
        self.assertNotIn("factory",self.units)
        self.request("command",self.command("start",1))
        reconcile(self.root,ControlGate(self.root).policy(),launch)
        self.assertIn("factory",self.units)
        dest = self.root/"monitor"
        dest.mkdir()
        with (dest/"monitor.lock").open("a") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            for status in ("waiting_approval","degraded"):
                atomic_json(dest/"status.json", {"status":status,"heartbeat_at":datetime.now(timezone.utc).isoformat(),
                                                "errors":["Known cause"] if status=="degraded" else []})
                executor = self.request()[1]["executor"]
                self.assertEqual(executor["state"],status)
                self.assertEqual(executor["reason"],"Known cause" if status == "degraded" else None)

    def test_new_period_needs_explicit_selection_and_preserves_history(self):
        today = datetime.now(timezone.utc).date().isoformat()
        old = {"status":"completed","campaign_id":"old","profile":{"oos_end_exclusive":"2020-01-01T00:00:00Z"}}
        atomic_json(self.root/"factory.json",old)
        body = dict(periodEnd=today, requestId=str(uuid4()), expectedRevision=0)
        with (self.root/"factory.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.request("period", body)[0],409)
        self.assertEqual(self.request("period", {**body, "periodEnd":"2000-01-01"})[0],400)
        status, accepted = self.request("period", body)
        self.assertEqual((status, accepted["periodEnd"], accepted["intent"]), (202,today,"start"))
        self.assertEqual(self.request("period", body), (status, accepted))
        self.assertEqual(self.request("period", {**body, "requestId":str(uuid4()), "expectedRevision":1})[0],409)
        self.assertEqual(self.request()[1]["campaignId"],"old")
        reconcile(self.root, ControlGate(self.root).policy(), lambda root, role: self.units.append(role))
        self.assertIn("factory", self.units)

    def test_pause_configure_resume_only_this_monitor_and_skip_old_receipts(self):
        self.request("command", self.command("start", 0))
        atomic_json(self.root / "factory.json", {"campaign_id": "test", "status": "completed_with_errors",
                                                 "applied_revision": 1})
        dest = self.root / "monitor"
        dest.mkdir()
        methods = {"entry": {"mode": "chase_once", "expirySeconds": 20},
                   "exit": {"mode": "chase_continuous", "expirySeconds": 4, "maxAttempts": 2}}
        def command(action, revision, **fields):
            return {**self.command(action, revision), "campaignId": "test", "paperWalletId": "default", **fields}
        pause = command("pause-monitor", 1)
        self.assertEqual(self.request("command", pause)[0], 409)
        with (dest / "monitor.lock").open("a") as monitor, (self.root / "control-supervisor.lock").open("a") as supervisor:
            for guard in (monitor, supervisor):
                fcntl.flock(guard, fcntl.LOCK_EX)
            heartbeat = datetime.now(timezone.utc).isoformat()
            atomic_json(dest / "status.json", {"monitor_control_protocol": 1, "monitor_methods_protocol": 1,
                                              "wallet_id": "default", "heartbeat_at": heartbeat, "campaign_id": "test"})
            atomic_json(self.root / "control-runtime.json", {"monitor_control_protocol": 1, "heartbeat": heartbeat})
            self.assertTrue(self.request()[1]["monitorControlSupported"])
            self.assertEqual(self.request("command", command("configure-monitor", 1, monitorExecution=methods))[0], 409)
            self.assertEqual(self.request("command", {**pause, "campaignId": "another"})[0], 409)
            status, accepted = self.request("command", pause)
            self.assertEqual((status, accepted["intent"], accepted["monitorPaused"]), (202, "start", True))
            self.assertEqual(self.request("command", pause), (status, accepted))
            with closing(sqlite3.connect(dest / "wallet-registry.sqlite3")) as registry, registry:
                registry.executescript("CREATE TABLE selection(id,revision,active); CREATE TABLE accounts(name);"
                                       "INSERT INTO selection VALUES(1,1,'other');")
            self.assertFalse(self.request()[1]["monitorControlSupported"])
            self.assertEqual(self.request("command", pause)[0], 409)
            self.assertEqual(self.request("command", command("resume-monitor", 2, paperWalletId="other"))[0], 409)
            with closing(sqlite3.connect(dest / "wallet-registry.sqlite3")) as registry, registry:
                registry.execute("UPDATE selection SET active='default', revision=2")
            gate = ControlGate(self.root)
            bar = gate.policy()["resumeAfterMs"] + 1
            self.assertFalse(allows_entries(gate.policy(), bar, None))
            self.assertTrue(allows_entries(gate.policy(), bar, None, already_admitted=True))
            self.assertEqual(self.request("command", command("configure-monitor", 2, monitorExecution=methods))[0], 202)
            self.units.clear()
            reconcile(self.root, gate.policy(), lambda root, role: self.units.append(role))
            self.assertEqual(self.units, [])
            self.assertEqual(self.request("command", command("resume-monitor", 3))[0], 202)
            policy = gate.policy()
            self.assertEqual((policy["intent"], policy["monitorExecution"], policy["monitorPaused"]), ("start", methods, False))
            self.assertFalse(allows_entries(policy, policy["monitorResumeAfterMs"], None))
            self.assertTrue(allows_entries(policy, policy["monitorResumeAfterMs"] + 1, None))
            self.assertEqual(self.request("command", self.command("reset", 4))[0], 202)
            self.assertNotIn("monitorExecution", gate.policy())

    def test_execution_methods_reject_extra_fields_and_invalid_attempts(self):
        for leg in ({}, {"mode": "chase_once"}, {"mode": "market", "expirySeconds": 5},
                    {"mode": "chase_continuous", "expirySeconds": 1, "maxAttempts": True},
                    {"mode": "chase_once", "expirySeconds": 0}, {"mode": "ioc", "maxAttempts": 2}):
            self.assertFalse(valid_monitor_execution({"entry": leg, "exit": {"mode": "limit_gtc"}}))
