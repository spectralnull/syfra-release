"""Admission integration against synthetic campaign state and the packaged, unmodified workers."""
from contextlib import ExitStack
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from uuid import uuid4
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "engine"))
import monitor_control as api
from windows_locks import install

PREPARED = Path(os.environ.get("SYFRA_MONITOR_RUNTIME", str(PROJECT / "runtime")))


class NativeFileLockTest(unittest.TestCase):
    def test_shared_readers_writer_exclusion_and_crash_release(self):
        install()
        import fcntl
        driver = """import sys
sys.path.insert(0, sys.argv[1])
import windows_locks
windows_locks.install()
import fcntl
with open(sys.argv[2], 'a+b') as guard:
    mode = fcntl.LOCK_SH if sys.argv[3] == 'read' else fcntl.LOCK_EX
    try:
        fcntl.flock(guard, mode | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(3)
    if sys.argv[3] == 'hold':
        print('locked', flush=True)
        sys.stdin.read()
"""
        with TemporaryDirectory() as tmp:
            lock = Path(tmp) / "guard"
            args = [sys.executable, "-I", "-B", "-c", driver, str(PROJECT / "engine"), str(lock)]
            with lock.open("a+b") as guard:
                fcntl.flock(guard, fcntl.LOCK_SH)
                self.assertEqual(subprocess.run(args + ["read"]).returncode, 0)
                self.assertEqual(subprocess.run(args + ["write"]).returncode, 3)
            with subprocess.Popen(args + ["hold"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as owner:
                try:
                    self.assertEqual(owner.stdout.readline().strip(), "locked")
                    self.assertEqual(subprocess.run(args + ["read"]).returncode, 3)
                finally:
                    owner.kill()
                    owner.wait(timeout=5)
            deadline = time.monotonic() + 3
            while True:
                result = subprocess.run(args + ["write"]).returncode
                if result != 3 or time.monotonic() >= deadline:
                    self.assertEqual(result, 0)
                    break
                time.sleep(0.05)


@unittest.skipUnless((PREPARED / "syfra" / "execution" / "factory_start.py").exists()
                     and (PREPARED / "zustmme" / "ops" / "control.py").is_file(),
                     "Prepare both runtime source trees or set SYFRA_MONITOR_RUNTIME.")
class NativeMonitorControlTest(unittest.TestCase):
    def setUp(self):
        api.load_runtime(PREPARED)
        import fcntl
        from ops.control import dispatch
        from ops.control_state import atomic_json

        stack = self.enterContext(ExitStack())
        self.root = Path(stack.enter_context(TemporaryDirectory())).resolve()
        (self.root / "account-runtimes").mkdir()
        atomic_json(self.root / "account-runtimes/legacy-owner.json", {"venue": "paper", "accountId": None})
        self.dest = self.root / "monitor"
        self.dest.mkdir()
        reply = dispatch(self.root, "command", dict(action="start", expectedRevision=0, requestId=str(uuid4())),
                         manager=lambda: None, ensure=lambda *_: None)
        self.assertEqual(reply[0], 202)
        for path in [self.root / "control-supervisor.lock", self.dest / "monitor.lock"]:
            lock = stack.enter_context(path.open("a+b"))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.stamp = datetime.now(timezone.utc)
        atomic_json(self.root / "factory.json", {"campaign_id": "first", "status": "completed"})
        atomic_json(self.root / "control-runtime.json", {"monitor_control_protocol": 1, "heartbeat": self.stamp.isoformat()})
        self.beat(self.stamp)

    def beat(self, timestamp):
        from ops.control_state import atomic_json
        atomic_json(self.dest / "status.json", {"monitor_control_protocol": 1, "monitor_methods_protocol": 1,
                    "wallet_id": "default", "heartbeat_at": timestamp.isoformat(), "campaign_id": "first"})

    def command(self, action, rev, **more):
        return {"action": action, "expectedRevision": rev, "requestId": str(uuid4()), "campaignId": "first",
                "paperWalletId": "default", **more}

    def send(self, command):
        return api.dispatch(self.root, "paper", "command", command)

    def test_durable_pause_configure_resume_for_all_modes(self):
        from ops.control_state import ControlGate, allows_entries
        modes = [{"mode": m} for m in ("market", "ioc", "limit_gtc")]
        modes += [{"mode": "chase_once", "expirySeconds": 11},
                  {"mode": "chase_continuous", "maxAttempts": 3, "expirySeconds": 21}]
        self.assertTrue(api.dispatch(self.root, "paper", "status")[1]["monitorControlSupported"])
        self.assertEqual(self.send(self.command("configure-monitor", 1,
                         monitorExecution={"entry": modes[0], "exit": modes[0]}))[0], 409)
        pause = self.command("pause-monitor", 1)
        receipt = self.send(pause)
        self.assertEqual(receipt[0], 202)
        self.assertEqual(self.send(pause), receipt)
        for i, entry in enumerate(modes):
            methods = {"entry": entry, "exit": modes[-i-1]}
            self.assertEqual(self.send(self.command("configure-monitor", i+2, monitorExecution=methods))[0], 202)
        self.assertTrue(self.send(self.command("resume-monitor", 7))[1]["monitorPaused"] is False)
        state = ControlGate(self.root).policy()
        self.assertFalse(allows_entries(state, state["monitorResumeAfterMs"], None))
        self.assertTrue(allows_entries(state, state["monitorResumeAfterMs"]+1, None))
        self.assertEqual(state["factoryRevision"], 1)

    def test_scope_stale_heartbeat_revision_and_method_boundaries(self):
        command = self.command("pause-monitor", 1)
        self.assertEqual(self.send({**command, "paperWalletId": "wrong"})[0], 409)
        self.assertEqual(self.send({**command, "expectedRevision": 0})[0], 409)
        self.assertEqual(api.dispatch(self.root, "bingx/mainnet/../../other", "status")[0], 400)
        self.assertEqual(api.dispatch(self.root, "bybit/mainnet/CON", "status")[0], 400)
        self.assertEqual(self.send({**command, "action": "reset"})[0], 400)
        self.beat(self.stamp - timedelta(minutes=3))
        self.assertFalse(api.dispatch(self.root, "paper", "status")[1]["monitorControlSupported"])
        self.assertEqual(self.send(command)[0], 409)
        self.beat(self.stamp)
        self.assertEqual(self.send(command)[0], 202)
        bad = {"entry": {"mode": "chase_once"}, "exit": {"mode": "ioc"}}
        self.assertEqual(self.send(self.command("configure-monitor", 2, monitorExecution=bad))[0], 400)

    def test_bingx_requires_live_order_worker_lock_and_matching_capability(self):
        import fcntl
        from unittest.mock import patch
        from execution.tests.test_research_activation import ResearchActivationTest
        fixture = ResearchActivationTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        root = fixture.sim.root
        registry = root / "account-runtimes"
        registry.mkdir(exist_ok=True)
        target = {"accountId": "desk", "venue": "bingx", "environment": "vst"}
        (registry / "legacy-owner.json").write_text(json.dumps(target))
        fixture.accept()
        with patch("execution.factory_start.now_ms", return_value=fixture.sim.t):
            self.assertIsNone(api.live_capability(root, target)["monitorCampaignId"])
            with (root / "live/worker.lock").open("a+") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(api.live_capability(root, target)["monitorCampaignId"], "first")
                self.assertIsNone(api.live_capability(root, {**target, "accountId": "other"})["monitorCampaignId"])
                fixture.sim.db.execute("DELETE FROM monitor_methods_worker")
                self.assertIsNone(api.live_capability(root, target)["monitorCampaignId"])

    def test_windows_snapshot_publication_retries_sharing_errors_only(self):
        from ops.state_io import replace_snapshot
        from unittest.mock import patch
        locked = PermissionError("transient sharing violation")
        locked.winerror = 32
        with patch("ops.state_io.time.sleep") as sleep, patch("ops.state_io.os.replace", side_effect=[locked, None]):
            replace_snapshot("temp", "status")
            sleep.assert_called_once_with(0.01)
        with patch("ops.state_io.time.sleep") as sleep, patch("ops.state_io.os.replace", side_effect=locked):
            with self.assertRaises(PermissionError):
                replace_snapshot("temp", "status")
            self.assertEqual(sleep.call_count, 5)
        with patch("ops.state_io.time.sleep") as sleep, patch("ops.state_io.os.replace", side_effect=FileNotFoundError()):
            with self.assertRaises(FileNotFoundError):
                replace_snapshot("missing", "status")
            sleep.assert_not_called()

    def test_portfolio_uses_current_paper_wallet_and_complete_snapshot(self):
        from ops.control_state import atomic_json
        (self.dest / "wallet-selection.lock").touch()
        # Even a cached snapshot cannot create an implicit wallet.
        self.assertEqual(api.dispatch(self.root, "paper", "portfolio")[0], 503)
        self.assertFalse((self.dest / "paper.sqlite3").exists())
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.dest / "paper.sqlite3")) as db:
            db.execute("CREATE TABLE wallet(id INTEGER PRIMARY KEY,value TEXT)")
        raw = {"mode": "paper", "wallet_id": "default", "fills": [], "orders": [{"status": "cancelled"}]}
        atomic_json(self.dest / "portfolio.json", raw)
        self.assertEqual(api.dispatch(self.root, "paper", "portfolio"), (200, raw))
        self.assertEqual(api.dispatch(self.root, "bingx/vst/desk", "portfolio")[0], 400)
        atomic_json(self.dest / "portfolio.json", {**raw, "wallet_id": "other"})
        self.assertEqual(api.dispatch(self.root, "paper", "portfolio")[0], 503)

    def test_console_status_does_not_create_missing_state(self):
        missing = self.root / "empty"
        result = subprocess.run([sys.executable, "-I", "-B", str(PROJECT / "engine/monitor_control.py"),
                                 "--state-dir", str(missing), "--scope", "paper", "--runtime", str(PREPARED), "status"],
                                 check=True, capture_output=True, text=True)
        self.assertFalse(json.loads(result.stdout)["body"]["monitorControlSupported"])
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
