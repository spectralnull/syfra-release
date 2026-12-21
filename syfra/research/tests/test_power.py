"""Service lifecycle tests use only isolated files and a fake user service manager."""
import fcntl
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from research.power import LOCK, STATE, perform, read
from research.power_services import CATALOG, TIMER, PROJECT, PowerError, Services, detached_job
from execution.service_scope import UNIT, unit_name


class FakeControl:
    def __init__(self):
        self.policies = {}
        self.ended = set()

    def unit_name(self, root, role):
        return root.name + "-" + role

    def ControlGate(self, root):
        return SimpleNamespace(policy=lambda: self.policies.get(root, dict(revision=0, intent=None)))

    def read_json(self, path):
        return path.parent

    def factory_ended(self, policy, root):
        return root in self.ended


class FakeServices(Services):
    def __init__(self, root, control, paper=False):
        with patch("research.power_services.load_control", return_value=control):
            super().__init__(root, root / "live", root / "runtime", paper)
        self.active = set()
        self.tasks = {}
        self.calls = []
        self.fail = set()

    def running(self):
        return self.active.copy()

    def jobs(self):
        return self.tasks.copy()

    def stop_jobs(self, jobs):
        if jobs:
            self.calls.append(("jobs", set(jobs)))
            self.tasks.clear()

    def validate(self, names, running):
        if self.fail & names:
            raise PowerError("Instalação divergente")

    def stop(self, names):
        self.calls.append(("stop", names))
        self.active -= names

    def start(self, name):
        self.calls.append(("start", name))
        self.active |= self.targets({name}, self.policies())

    def ready(self, names):
        return True


class PowerTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.account = self.base / "account-runtimes/bybit/testnet/fixture"
        self.account.mkdir(parents=True)
        (self.base / "account-runtimes/legacy-owner.json").write_text('{"venue":"paper","accountId":null}')
        self.control = FakeControl()
        self.control.policies = {self.base: dict(revision=7,intent="start"),
                                self.account: dict(revision=3,intent="pause",monitorPaused=True)}
        self.manager = FakeServices(self.base, self.control)
        self.manager.active = {self.manager.name(root, role) for root in [self.account,self.base]
                               for role in ("control","monitor")}
        self.manager.active.update({self.manager.name(self.base, "factory"), UNIT, TIMER})

    def command(self, action):
        return dict(action=action, revision=perform(self.manager)["revision"], confirmed=True)

    def test_enrolled_observe_is_stopped_and_restored_without_crossing_targets(self):
        marker = self.base / ("a"*64 + ".enabled")
        marker.write_text(json.dumps(dict(live=str(self.base/"live"), runtime=str(self.account))))
        with patch("execution.observe.DIRECTORY", self.base):
            self.manager = FakeServices(self.base, self.control)
            unit = "syfra-observe@" + marker.stem + ".service"
            self.assertNotIn(unit, FakeServices(self.base, self.control, True).units)
            self.manager.active.update([unit, UNIT])
            self.assertFalse(perform(self.manager, self.command("stop"))["on"])
            self.manager = FakeServices(self.base, self.control)
            self.assertTrue(perform(self.manager, self.command("start"))["on"])
            self.assertEqual(self.manager.active, {unit, UNIT})
            self.assertEqual(self.manager.calls[-1], ("start",unit))
            marker.rename(marker.with_suffix(".enabled.disabled.1"))
            self.manager = FakeServices(self.base,self.control)
            self.manager.active.add(UNIT)
            self.assertTrue(perform(self.manager)["on"])

    def test_global_shutdown_then_restore_across_reload(self):
        before = self.manager.active.copy()
        self.manager.tasks = {123:"sample"}
        self.manager.active.add(CATALOG)
        receipt = self.command("stop")
        self.assertFalse(perform(self.manager, receipt)["on"])
        self.assertEqual(self.manager.calls[0], ("jobs", {123}))
        self.assertEqual(self.manager.calls[1], ("stop", {TIMER, self.manager.name(self.base,"control"),
                                                          self.manager.name(self.account,"control")}))
        self.assertEqual(self.manager.active, set())
        self.assertEqual(read(self.base)["phase"], "off")
        self.manager = FakeServices(self.base, self.control)
        with self.assertRaises(PowerError):
            perform(self.manager, receipt)
        result = perform(self.manager, self.command("start"))
        self.assertTrue(result["on"])
        self.assertEqual(self.manager.calls[0], ("start", UNIT))
        self.assertEqual(self.manager.active, before)
        self.assertEqual(self.control.policies[self.account], dict(revision=3,intent="pause",monitorPaused=True))
        self.assertNotIn(unit_name("bybit"), self.manager.active)
        self.assertEqual(result["targets"]["execution"], 1)

    def test_restart_all_without_resetting_policies_or_rerunning_completed_mining(self):
        self.control.ended.add(self.base)
        self.manager.active.add(unit_name("bybit"))
        self.manager.active.remove(self.manager.name(self.base, "factory"))
        expected = self.manager.active.copy()
        command = self.command("restart")
        result = perform(self.manager, command)
        self.assertEqual(result["targets"]["factory"], 0)
        self.assertEqual(self.manager.active, expected)
        self.assertEqual([k for k,_ in self.manager.calls[:2]], ["stop","stop"])
        self.assertEqual(self.control.policies[self.base]["revision"], 7)
        with self.assertRaises(PowerError):
            perform(self.manager, command)

    def test_initial_boot_uses_only_existing_intent_and_never_arms_an_executor(self):
        self.manager.active.clear()
        self.control.policies.clear()
        self.assertFalse(perform(self.manager)["on"])
        self.assertFalse((self.base / STATE).exists())
        perform(self.manager, self.command("start"))
        self.assertEqual(self.manager.active, {self.manager.name(self.base,"control")})
        self.assertFalse(self.control.policies)

    def test_orphaned_workers_follow_saved_intent_on_restart(self):
        self.manager.active = {self.manager.name(self.account, "monitor"), self.manager.name(self.account, "factory")}
        result = perform(self.manager, self.command("restart"))
        self.assertEqual(result["targets"]["factory"], 0)
        self.assertEqual(self.manager.active, {self.manager.name(self.account, role) for role in ("control", "monitor")})

    def test_scope_drift_stale_revision_bad_confirmation_and_busy_are_rejected(self):
        command = self.command("stop")
        for bad in [dict(command, confirmed=False),dict(command, action="reset"),dict(command, unit=UNIT),
                    dict(command, revision="stale"),dict(command, action="start")]:
            with self.assertRaises(PowerError):
                perform(self.manager, bad)
        self.control.policies[self.base]["revision"] += 1
        with self.assertRaises(PowerError):
            perform(self.manager, command)
        command = self.command("stop")
        with (self.base / LOCK).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertTrue(perform(self.manager)["busy"])
            with self.assertRaises(PowerError):
                perform(self.manager, command)
        self.manager.fail.add(UNIT)
        with self.assertRaises(PowerError):
            perform(self.manager, command)
        self.assertEqual(self.manager.calls, [])
        self.assertFalse((self.base / STATE).exists())

    def test_partial_stop_preserves_original_set_for_recovery(self):
        before = self.manager.active.copy()
        stop = self.manager.stop
        def fail_second(names):
            if UNIT in names:
                raise PowerError("falha")
            stop(names)
        with patch.object(self.manager, "stop", fail_second):
            with self.assertRaises(PowerError):
                perform(self.manager, self.command("restart"))
        self.assertTrue(perform(self.manager)["incomplete"])
        self.assertEqual(set(read(self.base)["units"]), before)
        perform(self.manager, self.command("restart"))
        self.assertEqual(self.manager.active, before)

    def test_paper_scope_does_not_touch_live_or_external_services(self):
        paper = FakeServices(self.base, self.control, paper=True)
        self.assertEqual(paper.roots, [self.base])
        self.assertTrue(all(u.role in ("control","monitor","factory") for u in paper.units.values()))
        with patch("research.power_services.systemctl", return_value="other.service loaded active running invalid"):
            with self.assertRaises(PowerError):
                Services.running(paper)
        with patch("research.power_services.systemctl", return_value=UNIT+" loaded active running local"):
            self.assertEqual(Services.running(self.manager), {UNIT})

    def test_worker_origin_and_external_lock(self):
        name = self.manager.name(self.base, "control")
        args = ["/usr/bin/python3","-B","-m","research.scoped_control","--runtime",
                str(self.manager.runtime),"--state-dir",str(self.base),"supervise"]
        with patch("research.power_services.service_properties", side_effect=[[[["python",args]]],[str(PROJECT)]]):
            Services.validate(self.manager, {name}, {name})
        with patch("research.power_services.service_properties", return_value=[[["python",args[:-1]+["status"]]]]):
            with self.assertRaises(PowerError):
                Services.validate(self.manager, {name}, {name})
        with (self.base / "factory.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaises(PowerError):
                Services.validate(self.manager, set(), set())
            self.manager.active.clear()
            with patch.object(self.manager, "validate", Services.validate.__get__(self.manager)):
                with self.assertRaises(PowerError):
                    perform(self.manager)

    def test_no_service_names_accepted_from_files_or_client(self):
        perform(self.manager, self.command("stop"))
        saved = read(self.base)
        saved["units"].append("unrelated.service")
        (self.base / STATE).write_text(json.dumps(saved))
        with self.assertRaises(PowerError):
            perform(self.manager)

    def test_jobs_must_be_own_isolated_session_with_matching_root_runtime_and_request(self):
        ident = "a88af785-b3a1-4ace-976a-b55b1008ae9f"
        args = ["python3","-B","-m","research.service","--state-dir",str(self.base),"--runtime",
                str(self.manager.runtime),"interpret",ident,"1"]
        with (patch("research.power_services.os.getsid", return_value=23),
              patch("research.power_services.os.getpgid", return_value=23),
              patch("research.power_services.os.geteuid", return_value=7),
              patch.object(Path, "stat", return_value=SimpleNamespace(st_uid=7)),
              patch.object(Path, "resolve", return_value=PROJECT),
              patch.object(Path, "read_bytes", return_value="\0".join(args).encode())):
            self.assertEqual(detached_job(23, [self.base], self.manager.runtime), ident)
            self.assertIsNone(detached_job(23, [self.account], self.manager.runtime))
            self.assertIsNone(detached_job(23, [self.base], self.account))
            self.assertIsNone(detached_job(24, [self.base], self.manager.runtime))
