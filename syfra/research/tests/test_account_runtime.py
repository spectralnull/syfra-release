from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4
from datetime import datetime, timezone

from research.account_runtime import PAPER, active_other_accounts, base_root, legacy_owner, runtime_root, target_key
from research.scoped_control import install_monitor_protection, scoped_unit_command
from research.controller import Controller


BYBIT = dict(venue="bybit", environment="mainnet", accountId="main-bybit")
BINGX = dict(venue="bingx", environment="mainnet", accountId="main-bingx")


def write_policy(root, target, cores=2, intent="start", revision=1):
    root.mkdir(parents=True, exist_ok=True)
    ident = f"request-{revision}"
    command = {"action": "research", "paperEntries": target == PAPER}
    policy = {"intent": intent, "researchProfile": {"factoryCpuCores": cores}}
    with closing(sqlite3.connect(root / "control.sqlite3")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS commands(revision,request_id,command,policy)")
        db.execute("INSERT INTO commands VALUES(?,?,?,?)", (revision, ident, json.dumps(command), json.dumps(policy)))
    (root / "research").mkdir(exist_ok=True)
    with closing(sqlite3.connect(root / "research/requests.sqlite3")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS request_targets(request_id,resolved)")
        db.execute("INSERT INTO request_targets VALUES(?,?)", (ident, json.dumps(target)))


class AccountRuntime(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def test_scopes_include_account_environment_and_exchange(self):
        self.assertEqual(runtime_root(self.base, PAPER), self.base)
        testnet = dict(BYBIT, environment="testnet")
        other = dict(BYBIT, accountId="secondary")
        dirs = {runtime_root(self.base, target) for target in (BYBIT, BINGX, testnet, other)}
        self.assertEqual(len(dirs), 4)
        self.assertNotIn(self.base, dirs)
        self.assertTrue(all(base_root(d) == self.base for d in dirs))
        for wording in ("bybit/mainnet/..", "bybit/mainnet/one/more", "bybit/vst/name", "other/mainnet/name"):
            with self.assertRaises(ValueError):
                target_key(wording)

    def test_legacy_live_worker_preserved_across_reset_and_new_selections(self):
        write_policy(self.base, BYBIT)
        self.assertEqual(runtime_root(self.base, BYBIT), self.base)
        self.assertNotEqual(runtime_root(self.base, BINGX), self.base)
        # Legacy ownership is immutable even after a later policy/pause or journal cleanup.
        with closing(sqlite3.connect(self.base / "control.sqlite3")) as db, db:
            db.execute("DELETE FROM commands")
        self.assertEqual(legacy_owner(self.base), BYBIT)
        self.assertNotEqual(runtime_root(self.base, PAPER), self.base)

    def test_concurrent_first_reads_freeze_one_owner(self):
        write_policy(self.base, BINGX)
        (self.base / "control.lock").touch()
        with ThreadPoolExecutor(max_workers=8) as workers:
            result = list(workers.map(lambda t: runtime_root(self.base, t), [BINGX, BYBIT] * 8))
        self.assertEqual(set(result[::2]), {self.base})
        self.assertEqual(set(result[1::2]), {self.base / "account-runtimes/bybit/mainnet/main-bybit"})

    def test_missing_historical_snapshot_cannot_claim_an_armed_ledger_for_paper(self):
        live = self.base / "custom-live"
        live.mkdir()
        with closing(sqlite3.connect(live / "execution.sqlite3")) as db, db:
            db.execute("CREATE TABLE accounts(venue,env,id,campaign,mode)")
            db.execute("INSERT INTO accounts VALUES('bingx','mainnet','main-bingx','campaign-a','live')")
        with self.assertRaises(FileNotFoundError):
            runtime_root(self.base, BINGX, live=live)
        self.assertFalse((self.base / "account-runtimes/legacy-owner.json").exists())
        (self.base / "factory.json").write_text(json.dumps({"campaign_id": "campaign-a"}))
        self.assertEqual(runtime_root(self.base, BINGX, live=live), self.base)

    def test_paper_wallet_recovered_once_without_copying_the_live_outbox(self):
        write_policy(self.base, BINGX)
        monitor = self.base / "monitor"
        monitor.mkdir()
        with closing(sqlite3.connect(monitor / "paper.sqlite3")) as db, db:
            db.execute("CREATE TABLE test_wallet(amount)")
            db.execute("INSERT INTO test_wallet VALUES(123)")
        (monitor / "signals.sqlite3").touch()
        paper = runtime_root(self.base, PAPER)
        self.assertNotEqual(paper, self.base)
        with closing(sqlite3.connect(paper / "monitor/paper.sqlite3")) as db, db:
            self.assertEqual(db.execute("SELECT amount FROM test_wallet").fetchone()[0], 123)
            db.execute("UPDATE test_wallet SET amount=100")
        self.assertFalse((paper / "monitor/signals.sqlite3").exists())
        self.assertEqual(runtime_root(self.base, PAPER), paper)
        with closing(sqlite3.connect(paper / "monitor/paper.sqlite3")) as db, db:
            self.assertEqual(db.execute("SELECT amount FROM test_wallet").fetchone()[0], 100)
        with closing(sqlite3.connect(monitor / "paper.sqlite3")) as db, db:
            self.assertEqual(db.execute("SELECT amount FROM test_wallet").fetchone()[0], 123)

    def test_warning_tracks_other_monitor_and_never_requires_math_to_fit_host(self):
        write_policy(self.base, BYBIT, 3)
        # Simulate a Monitor continuing to hold its lock after the Factory finished.
        monitor = self.base / "monitor"
        monitor.mkdir()
        with (monitor / "monitor.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(active_other_accounts(self.base, BINGX), [{**BYBIT, "factoryCpuCores": 3}])
            self.assertEqual(active_other_accounts(self.base, BYBIT), [])
            write_policy(self.base, BYBIT, 3, "pause", revision=2)
            self.assertEqual(active_other_accounts(self.base, BINGX), [])

    def test_monitor_protection_reaches_only_the_bound_bingx_controller(self):
        controller = SimpleNamespace(valid_monitor_execution=lambda methods: set(methods) == {"entry", "exit"})
        delegate = []
        def dispatch(root, verb, command):
            if not controller.valid_monitor_execution(command["monitorExecution"]):
                return 400, {}
            delegate.append((root, verb, command))
            return 202, {}
        controller.dispatch = dispatch
        install_monitor_protection(controller)
        command = {"action": "configure-monitor", "monitorExecution": {
            "entry": {"mode": "market"}, "exit": {"mode": "market"},
            "protection": {"stop": {"mode": "roi", "multiple": 25}, "target": {"mode": "roi", "multiple": 50}},
        }}
        write_policy(self.base, BYBIT)
        bybit = runtime_root(self.base, BYBIT)
        bingx = runtime_root(self.base, BINGX)
        paper = runtime_root(self.base, PAPER)
        self.assertEqual(controller.dispatch(bybit, "command", command)[0], 409)
        self.assertEqual(controller.dispatch(paper, "command", command)[0], 409)
        self.assertEqual(controller.dispatch(bingx, "command", {**command, "paperWalletId": "wallet"})[0], 409)
        self.assertEqual(controller.dispatch(bingx, "command", command)[0], 202)
        self.assertEqual(delegate, [(bingx, "command", command)])
        plain = {"action": "configure-monitor", "monitorExecution": {"entry": {"mode": "market"},
                                                                   "exit": {"mode": "market"}}}
        self.assertEqual(controller.dispatch(paper, "command", plain)[0], 202)

    @unittest.skipUnless((Path(__file__).resolve().parents[3] / "zustmme/ops/control.py").exists(),
                         "requires the installed AlgoMaker controller")
    def test_installed_controller_accepts_two_campaigns_and_resets_only_one(self):
        runtime = Path(__file__).resolve().parents[3] / "zustmme"
        fake_bin = self.base / "bin"
        fake_bin.mkdir()
        for name, script in (("systemctl", 'case "$*" in *is-active*) exit 3 ;; esac\nexit 0'),
                             ("systemd-run", 'echo "$@" >> "$UNIT_CALLS"')):
            path = fake_bin / name
            path.write_text("#!/bin/sh\n" + script)
            path.chmod(0o755)
        env = {"PATH": str(fake_bin) + os.pathsep + os.environ["PATH"], "UNIT_CALLS": str(self.base / "calls")}
        with patch.dict(os.environ, env):
            bybit = Controller(runtime_root(self.base, BYBIT), runtime)
            bingx = Controller(runtime_root(self.base, BINGX), runtime)
            code, manifest = bybit("capabilities")
            self.assertEqual(code, 200)
            ids = [str(uuid4()), str(uuid4())]
            for index, controller in enumerate((bybit, bingx)):
                profile = {**manifest["defaults"], "factoryCpuCores": 1, "runId": ids[index]}
                code, reply = controller("research", {
                    "expectedRevision": 0, "requestId": ids[index], "periodEnd": datetime.now(timezone.utc).date().isoformat(),
                    "profile": profile, "paperEntries": False,
                })
                self.assertEqual((code, reply.get("revision")), (202, 1), reply)
            launches = (self.base / "calls").read_text().splitlines()
            self.assertEqual(len(launches), 2)
            self.assertTrue(all("--setenv=QUANTINSIGHT_ROOT" in launch for launch in launches))
            self.assertIn(str(bybit.root), launches[0])
            self.assertIn(str(bingx.root), launches[1])
            self.assertNotEqual(launches[0].split("--unit ")[1].split()[0],
                                launches[1].split("--unit ")[1].split()[0])
            for action, revision in (("pause", 1), ("reset", 2)):
                self.assertEqual(bybit("command", {"action": action, "expectedRevision": revision,
                                                    "requestId": str(uuid4())})[0], 202)
            self.assertEqual(bingx("status")[1]["revision"], 1)
            self.assertEqual(bingx("status")[1]["intent"], "start")
            self.assertEqual(bingx("receipt", {"requestId": ids[0]})[0], 404)


class ScopedServiceArguments(unittest.TestCase):
    def test_missing_runtime_cannot_use_a_controller_from_pythonpath(self):
        from research.scoped_control import load_control
        with TemporaryDirectory() as folder, patch.dict(sys.modules, {"ops": SimpleNamespace(control=SimpleNamespace())}):
            root = Path(folder)
            with self.assertRaises(ImportError):
                load_control(root)

    def test_controller_propagates_lite_default_and_explicit_override(self):
        from research.alg_runtime import link_quantinsight
        default = (Path(__file__).resolve().parents[3] / "quantinsight-lite").resolve()
        controller = Controller("/state", "/runtime")
        with patch.dict(os.environ), patch("research.controller.subprocess.run") as run:
            run.return_value.stdout = '{"status":200,"body":{}}'
            os.environ.pop("QUANTINSIGHT_ROOT", None)
            for expected in (default, Path("/selected-engine")):
                with patch.object(sys, "path", sys.path.copy()):
                    link_quantinsight()
                    self.assertEqual(sys.path[0], str(expected / "src"))
                for action in ("prepare", "grammar", "status"):
                    self.assertEqual(controller(action), (200, {}))
                    self.assertEqual(run.call_args.kwargs["env"]["QUANTINSIGHT_ROOT"], str(expected))
                os.environ["QUANTINSIGHT_ROOT"] = "/selected-engine"

    def test_two_plus_two_and_one_plus_three_can_use_four_independent_cores(self):
        runtime = Path("/runtime")
        cpus = lambda: [1, 3, 5, 7]
        for allocation in ((2, 2), (1, 3)):
            for owner, count in zip(("a", "b"), allocation):
                old = ["systemd-run", "--user", "--unit", f"factory-{owner}", "--working-directory", str(runtime),
                       "--property=CPUAffinity=1 3", "--", "/runtime/ops/start-worker.sh",
                       "factory", f"/state/{owner}", str(count)]
                new = scoped_unit_command(old, runtime, cpus)
                self.assertIn("--property=CPUAffinity=1 3 5 7", new)
                self.assertIn(f"--property=CPUQuota={100 * count}%", new)
                self.assertIn(f"factory-{owner}", new)
                self.assertEqual(new[-3:], ["factory", f"/state/{owner}", str(count)])
                self.assertEqual(sum("CPUAffinity=" in option for option in new), 1)

    def test_durable_supervisor_uses_same_scoped_adapter(self):
        runtime = Path("/runtime")
        options = ["systemd-run", "--user", "--unit", "control-b", "--working-directory", "/runtime", "--"]
        command = [*options, sys.executable, "-B", "/runtime/ops/control.py", "--state-dir", "/state/b", "supervise"]
        new = scoped_unit_command(command, runtime, lambda: [])
        self.assertIn("research.scoped_control", new)
        self.assertIn("control-b", new)
        self.assertIn("/runtime", new)
        self.assertEqual(new[-3:], ["--state-dir", "/state/b", "supervise"])
        other = ["systemctl", "--user", "stop", "unrelated"]
        self.assertEqual(scoped_unit_command(other, runtime, lambda: []), other)
