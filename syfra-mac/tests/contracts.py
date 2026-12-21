"""Exercise the archived Python code with a disposable home and a simulated launchd."""
import fcntl
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.append(str(HERE))
from tools.install import unpack


class FakeLaunchd:
    def __init__(self):
        self.loaded = {}
        self.locks = {}
        self.count = 0

    def __call__(self, verb, target, *args, **options):
        if verb == "bootstrap":
            path = Path(args[0])
            spec = plistlib.loads(path.read_bytes())
            name = spec["Label"]
            assert name not in self.loaded
            self.loaded[name] = path
            self.count += 1
            argv = spec["ProgramArguments"]
            lock = None
            if "research.scoped_control" in argv:
                lock = Path(argv[argv.index("--state-dir")+1]) / "control-supervisor.lock"
            if "execution.worker" in argv:
                lock = launch.LIVE / "worker.lock"
            if "execution.venue_worker" in argv:
                lock = launch.LIVE / "worker-bybit.lock"
            if lock:
                handle = lock.open("a")
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.locks[name] = handle
        elif verb == "print":
            name = target.split("/")[-1]
            if name not in self.loaded:
                return SimpleNamespace(returncode=113,stderr="Could not find service")
            return SimpleNamespace(returncode=0,stdout=f"path = {self.loaded[name]}\nstate = running\npid = 123\n")
        elif verb == "bootout":
            name = target.split("/")[-1]
            del self.loaded[name]
            if name in self.locks:
                self.locks.pop(name).close()
        else:
            raise AssertionError(verb)
        return SimpleNamespace(returncode=0)

    def close(self):
        for handle in self.locks.values():
            handle.close()


class Contracts(unittest.TestCase):
    def setUp(self):
        fake = FakeLaunchd()
        self.fake = fake
        self.addCleanup(fake.close)
        patcher = patch.object(launch, "run", side_effect=fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        (launch.STATE/"syfra-power.json").unlink(missing_ok=True)

    def test_idempotent_and_scoped(self):
        launch.start_execution(launch.STATE,launch.LIVE)
        launch.start_execution(launch.STATE,launch.LIVE)
        self.assertEqual(self.fake.count,1)
        self.assertEqual(launch.execution_status(launch.STATE,launch.LIVE,None),"active")
        self.assertEqual(launch.execution_status(launch.STATE,launch.LIVE,"bybit"),"inactive")
        self.assertEqual(launch.execution_status(launch.STATE,launch.LIVE.parent,None),"unknown")
        from execution.store import ExecutionError
        with self.assertRaises(ExecutionError):
            launch.start_execution(launch.STATE.parent,launch.LIVE)
        name = next(iter(self.fake.loaded))
        self.fake.loaded[name] = launch.HOME / "foreign.plist"
        with self.assertRaises(RuntimeError):
            launch.stop("syfra-execution.service")
        self.assertIn(name,self.fake.loaded)

    def test_confirmed_power(self):
        from research import power
        services = power.Services(launch.STATE,launch.LIVE,launch.WORKER)
        launch.start("terminal","terminal",[])
        state = power.perform(services)
        self.assertFalse(state["on"])
        def command(action):
            return dict(action=action,confirmed=True,revision=state["revision"])
        with self.assertRaises(power.PowerError):
            power.perform(services,dict(command("start"),confirmed=False))
        with self.assertRaises(power.PowerError):
            power.perform(services,dict(command("start"),revision="0"*64))
        for action in ("start","restart","stop","start","stop"):
            state = power.perform(services,command(action))
            self.assertEqual(state["on"],action != "stop")
            self.assertIn(launch.label("terminal"),self.fake.loaded)
            self.assertEqual(state["targets"]["execution"],2)
        self.assertEqual(len(self.fake.loaded),1)
        self.assertFalse((launch.LIVE/"accounts.json").exists())
        self.assertFalse((launch.STATE/"control.sqlite3").exists())

    def test_rollback_on_failed_bundle_switch(self):
        from tools import install
        with tempfile.TemporaryDirectory() as temp, patch.object(install,"run"):
            root = Path(temp)
            installed = root / "Applications/Syfra.app"
            installed.mkdir(parents=True)
            (installed/"original").write_text("previous")
            old = root/"previous"
            old.mkdir()
            with patch.object(install,"BUNDLE",installed):
                with self.assertRaises(FileNotFoundError):
                    install.switch(old, root/"missing/Syfra.app")
                self.assertEqual((installed/"original").read_text(),"previous")
                candidate = root/"new.app"
                candidate.mkdir()
                install.switch(old,candidate)
                self.assertTrue(installed.is_dir())
                self.assertTrue((old/"Syfra.app/original").is_file())

    def test_updating_while_active_keeps_panel(self):
        from research import power
        from syfra_mac.upgrade import prepare
        services = power.Services(launch.STATE,launch.LIVE,launch.WORKER)
        launch.start("terminal","terminal",[])
        state = power.perform(services)
        state = power.perform(services,dict(action="start",confirmed=True,revision=state["revision"]))
        with self.assertRaises(SystemExit):
            prepare()
        self.assertIn(launch.label("terminal"),self.fake.loaded)
        power.perform(services,dict(action="stop",confirmed=True,revision=state["revision"]))
        prepare()
        self.assertEqual(self.fake.loaded,{})

    def test_unmanaged_lock(self):
        from research import power
        services = power.Services(launch.STATE,launch.LIVE,launch.WORKER)
        with (launch.STATE/"factory.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaises(power.PowerError):
                power.perform(services)

    def test_factory_and_monitor(self):
        from research.scoped_control import load_control
        control = load_control(launch.WORKER)
        with patch.object(launch,"physical_cpus",return_value=[0,1]):
            code,body = control.dispatch(launch.STATE,"capabilities",None)
            self.assertEqual(code,200)
            self.assertEqual(body["profileSchema"]["properties"]["factoryCpuCores"]["maximum"],2)
            with self.assertRaises(ValueError):
                control.select_cpus(3)
            with patch.object(control.ControlGate,"policy",return_value=dict(researchProfile=dict(factoryCpuCores=2))):
                for role in ("factory","monitor"):
                    control.ensure_unit(launch.STATE,role)
                    name = control.unit_name(launch.STATE,role)+".service"
                    job = plistlib.loads(launch.plist(name).read_bytes())
                    self.assertIn("research.worker",job["ProgramArguments"])
                    self.assertEqual(job["EnvironmentVariables"]["QUANTINSIGHT_ROOT"],str(launch.ROOT/"quantinsight-lite"))
                    self.assertNotIn("control.token",str(job))
                    if role == "factory":
                        self.assertEqual(job["ProgramArguments"][-1],"2")
            with self.assertRaises(RuntimeError):
                launch.controller(launch.STATE.parent,"factory")

    def test_native_agent_sandbox(self):
        from syfra_mac import agent
        from research.journal import ResearchError
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            with patch.object(agent,"executable",return_value=None),self.assertRaises(ResearchError):
                agent.sandbox("codex",tmp,{})
            with patch.object(agent,"executable",return_value=Path("/usr/local/bin/codex")), \
                 patch.object(agent,"SEATBELT",Path(sys.executable)), \
                 patch.dict(os.environ,{"SYFRA_RESEARCH_CODEX_API_KEY":"synthetic"}):
                env = {}
                cmd = agent.sandbox("codex",tmp,env)
                self.assertNotIn("synthetic",str(cmd))
                self.assertTrue(Path(env["HOME"]).is_relative_to(tmp.resolve()))
                self.assertNotIn(str(launch.LIVE),str(cmd))
                self.assertIn("(deny default)",str(cmd))

    def test_immutable_inputs(self):
        for project in ("syfra", "syfra_mac", "zustmme", "quantinsight-lite"):
            self.assertEqual((HERE/"LICENSE").read_bytes(), (launch.ROOT/project/"LICENSE").read_bytes())
        self.assertTrue((launch.ROOT/"syfra/THIRD_PARTY_NOTICES.md").is_file())
        for project in ("quantinsight-lite", "zustmme"):
            self.assertTrue((launch.ROOT/project/"NOTICE.md").is_file())
        lite = launch.ROOT/"quantinsight-lite"
        self.assertTrue((lite/"LICENSES/MPL-2.0.txt").read_text().startswith("Mozilla Public License Version 2.0"))
        engine = lite/"src/quantinsight/indicators/market_structure_shift/engine.py"
        self.assertIn("Mozilla Public License 2.0", engine.read_text())
        self.assertTrue((launch.ROOT/"web/fonts/LICENSE").is_file())
        for script in ("bybit_algomaker_history.py", "occ_ema_example.py"):
            self.assertTrue((launch.ROOT/"quantinsight-lite/scripts"/script).is_file())
        for p in (HERE / "syfra_mac").glob("*.py"):
            self.assertEqual(p.read_bytes(),(launch.ROOT/"syfra_mac"/p.name).read_bytes(), p.name)
        from tools.build import selected
        self.assertFalse(selected("quantinsight-lite", Path("LICENSES/other.txt")))
        self.assertFalse(selected("zustmme", Path("LICENSES/MPL-2.0.txt")))
        for name in ("execution/accounts.json", ".state/license.py","research/tests/test_x.py",
                     "execution/accounts-bybit.json", "research/.env", "configs.md"):
            self.assertFalse(selected("syfra", Path(name)))

    def test_snapshot_respects_deletions_and_rejects_linked_sources(self):
        from tools.build import snapshot
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/"src").mkdir()
            (root/"src/current.ts").write_text("export const x = 1")
            for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
                (root/name).write_text("notice")
            tracked = "src/old.ts\0src/current.ts\0execution/accounts.json\0"
            versions = ["head", "", tracked, "src/old.ts\0"]
            with patch("tools.build.command", side_effect=versions):
                data = snapshot(root,"syfra",root/"out",root/"ui")
            self.assertEqual(set(data["inputs"]), {"src/current.ts", "LICENSE", "THIRD_PARTY_NOTICES.md"})
            self.assertEqual((root/"ui/src/current.ts").read_text(), "export const x = 1")
            (root/"src/current.ts").unlink()
            (root/"src/current.ts").symlink_to(root/"LICENSE")
            with patch("tools.build.command", side_effect=versions), self.assertRaises(ValueError):
                snapshot(root,"syfra",root/"out",root/"ui")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="test syfra ") as tmp:
        home = Path(tmp).resolve()
        os.environ["HOME"] = str(home)
        root = home/"installed/runtime"
        unpack(root)
        (root.parent/"install.json").write_text(json.dumps({"node":"/opt/homebrew/bin/node"}))
        sys.path[:0] = [str(root/p) for p in ("quantinsight-lite/src","syfra","zustmme",".")]
        os.environ["QUANTINSIGHT_ROOT"] = str(root/"quantinsight-lite")
        from syfra_mac import launch
        for item in (launch.HOME,launch.STATE,launch.LIVE):
            launch.private(item)
        unittest.main(verbosity=2)
