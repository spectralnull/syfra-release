import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from execution import service_scope as scope


class ExecutionServiceScopeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path("/state for tests")
        self.live = Path("/ledger for tests")
        wrapper = str(scope.PROJECT / "execution/run-worker.sh")
        self.config = [[[wrapper, [wrapper]]],
                       ["SECRET=must-not-reach-argv", "SYFRA_EXECUTION_DIR=/selected"],
                       [["/test/optional.env", True]], ["ZUSTMME_STATE_DIR"], 0]

    def test_probe_uses_the_manager_environment_and_only_passes_path_overrides(self):
        with patch.object(scope, "properties", return_value=self.config), patch("subprocess.run") as run:
            run.return_value.returncode = 0
            scope.start_scoped_unit(self.root, self.live)
        probe, start = (call.args[0] for call in run.call_args_list)
        self.assertIn("--setenv=SYFRA_EXECUTION_DIR=/selected", probe)
        self.assertIn("--property=EnvironmentFile=-/test/optional.env", probe)
        self.assertIn("--property=UnsetEnvironment=ZUSTMME_STATE_DIR", probe)
        self.assertNotIn("SECRET", str(probe))
        self.assertEqual(start, ["systemctl", "--user", "start", "syfra-execution.service"])

    def test_different_checkout_or_state_dir_prevents_start(self):
        for config in (self.config, [[["/wrong", ["/wrong"]]], [], [], [], 0]):
            with self.subTest(config=config), patch.object(scope, "properties", return_value=config), \
                    patch("subprocess.run") as run:
                run.return_value.returncode = 42
                with self.assertRaises(scope.ExecutionError) as caught:
                    scope.start_scoped_unit(self.root, self.live)
                self.assertEqual(caught.exception.status, 409)
                self.assertFalse(any(call.args[0][0] == "systemctl" for call in run.call_args_list))

    def test_running_unit_checks_the_actual_worker_before_accepting_its_state(self):
        argv = ["python3", "-B", "-m", "execution.worker", "--state-dir", str(self.live),
                "--signals-db", str(self.root / "monitor/signals.sqlite3"),
                "--factory", str(self.root / "factory.json"), "run"]
        with patch.object(Path, "read_bytes", return_value="\0".join(argv).encode()), \
                patch.object(Path, "resolve", autospec=True, side_effect=lambda p, **kw: scope.PROJECT if p.name == "cwd" else p):
            self.assertTrue(scope.running_worker_scope(123, self.root, self.live))
            self.assertFalse(scope.running_worker_scope(123, self.root, Path("/different-ledger")))

    def test_dedicated_unit_selects_only_the_bybit_process(self):
        wrapper = str(scope.PROJECT / "execution/run-worker.sh")
        config = [[[wrapper, [wrapper, "bybit"]]], [], [], [], 0]
        with patch.object(scope, "properties", return_value=config) as props, patch("subprocess.run") as run:
            run.return_value.returncode = 0
            scope.start_scoped_unit(self.root, self.live, "bybit")
            props.assert_called_once_with("bybit")
            self.assertEqual(run.call_args.args[0], ["systemctl", "--user", "start", "syfra-execution-bybit.service"])
        with patch.object(scope, "properties", return_value=self.config):
            with self.assertRaises(scope.ExecutionError):
                scope.check_unit_scope(self.root, self.live, "bybit")

    def test_probe_uses_the_same_root_precedence_as_run_worker(self):
        def check(env, root, live):
            return subprocess.run([sys.executable, "-I", "-B", "-c", scope.PATH_PROBE, root, live],
                                  env=env, cwd=scope.PROJECT).returncode
        default = str((scope.PROJECT / "../zustmme/.state").resolve())
        self.assertEqual(check({}, default, default + "/live"), 0)
        env = {"ZUSTMME_STATE_DIR": "/a", "SYFRA_STRATEGY_STATE_DIR": "/b"}
        self.assertEqual(check(env, "/b", "/b/live"), 0)
        self.assertEqual(check({**env, "SYFRA_EXECUTION_DIR": "/c"}, "/b", "/c"), 0)
        self.assertEqual(check(env, "/a", "/a/live"), 42)
