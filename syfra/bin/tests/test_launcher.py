import io
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from subprocess import CompletedProcess
from threading import Barrier, Event, Lock, local
from unittest.mock import patch


def load_launcher():
    script = Path(__file__).resolve().parents[1] / "syfra"
    spec = spec_from_loader("syfra_launcher", SourceFileLoader("syfra_launcher", str(script)))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HTML = "<title>syfra — Quantitative workspace</title>".encode()
CONTROL = b'{"available":true}'
URL = "http://localhost:5173/#research/actions"


class TerminalLauncherTests(unittest.TestCase):
    def setUp(self):
        self.launcher = load_launcher()
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        vite = tmp / "node_modules/vite/bin/vite.js"
        vite.parent.mkdir(parents=True)
        vite.touch()
        self.enterContext(patch.object(self.launcher, "ROOT", tmp))
        self.enterContext(patch.dict(os.environ, {"DISPLAY": ":test", "PATH": "/fake"}, clear=True))
        self.enterContext(patch.object(self.launcher.shutil, "which", side_effect=lambda name: "/fake/" + name))
        self.http = self.enterContext(patch.object(self.launcher, "get"))
        self.run_command = self.enterContext(patch.object(self.launcher.subprocess, "run"))
        self.chrome = self.enterContext(patch.object(self.launcher.subprocess, "Popen"))
        self.chrome.return_value.wait.return_value = 0
        self.enterContext(patch("sys.stdout", new_callable=io.StringIO))

    def urls_opened(self):
        return [c.args[0] for c in self.chrome.call_args_list]

    def test_existing_terminal_reuses_server_and_opens_research_actions(self):
        self.http.side_effect = lambda path, timeout: (200, {"/": HTML, "/api/strategies/control": CONTROL}[path])
        self.launcher.main()
        self.assertEqual(self.urls_opened(), [["/fake/google-chrome", "--new-tab", URL]])
        self.run_command.assert_not_called()

    def test_unrelated_listener_does_not_start_service_or_open_browser(self):
        self.http.return_value = (200, b"<title>Another dashboard</title>")
        with self.assertRaisesRegex(RuntimeError, "porta"):
            self.launcher.main()
        self.run_command.assert_not_called()
        self.chrome.assert_not_called()

    def test_static_copy_without_actions_api_is_not_reported_ready(self):
        self.http.return_value = (200, HTML)
        with self.assertRaisesRegex(RuntimeError, "ponte de controle"):
            self.launcher.main()
        self.run_command.assert_not_called()
        self.chrome.assert_not_called()

    def test_managed_panel_does_not_consume_the_users_inotify_quota(self):
        # The user's other processes may already own all available watches.
        # Only the managed terminal receives the override.
        os.environ.update(CHOKIDAR_USEPOLLING="0", CHOKIDAR_INTERVAL="10")
        self.run_command.return_value = CompletedProcess([], 0)
        self.http.return_value = (200, HTML)
        self.launcher.start_terminal()
        args = self.run_command.call_args.args[0]
        self.assertEqual([a for a in args if a.startswith("--setenv=CHOKIDAR_")], [
            "--setenv=CHOKIDAR_USEPOLLING=1", "--setenv=CHOKIDAR_INTERVAL=1500",
        ])
        self.assertEqual(os.environ["CHOKIDAR_USEPOLLING"], "0")
        self.assertEqual(os.environ["CHOKIDAR_INTERVAL"], "10")

    def test_two_simultaneous_launches_share_the_terminal_service(self):
        # Both callers see a closed port. systemd grants the named unit to one and
        # reports it as already active to the other before the HTTP listener is ready.
        probes = Barrier(2)
        starts = Barrier(2)
        ready = Event()
        lock = Lock()
        client = local()
        attempted, active_checks = [], []

        def get(path, timeout):
            if not getattr(client, "probed", False):
                client.probed = True
                probes.wait(timeout=3)
                raise ConnectionRefusedError()
            if not ready.is_set():
                raise ConnectionRefusedError()
            return 200, {"/": HTML, "/api/strategies/control": CONTROL}[path]

        def run(args, **kwargs):
            if args[0] == "systemd-run":
                with lock:
                    first = not attempted
                    attempted.append(args)
                starts.wait(timeout=3)
                return CompletedProcess(args, 0 if first else 1, stderr="" if first else "Unit already exists.")
            self.assertEqual(args, ["systemctl", "--user", "show", "--property=ActiveState", "--value", "syfra-terminal.service"])
            active_checks.append(args)
            ready.set()
            return CompletedProcess(args, 0, stdout="activating\n")

        self.run_command.side_effect = run
        self.http.side_effect = get
        with ThreadPoolExecutor(max_workers=2) as pool:
            launches = [pool.submit(self.launcher.main) for _ in range(2)]
            for launch in launches:
                launch.result(timeout=6)

        self.assertEqual(len(active_checks), 1)
        self.assertEqual(len(attempted), 2)
        for args in attempted:
            self.assertIn("--unit=syfra-terminal.service", args)
            self.assertEqual(args[args.index("--") + 1:], [
                "/fake/node", str(self.launcher.ROOT / "node_modules/vite/bin/vite.js"),
                "--host", "127.0.0.1", "--port", "5173", "--strictPort",
            ])
        self.assertEqual(self.urls_opened(), [["/fake/google-chrome", "--new-tab", URL]] * 2)
