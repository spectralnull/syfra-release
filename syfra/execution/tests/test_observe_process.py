"""Standalone integration exercise with a real process and disposable ledgers."""

from contextlib import closing
from pathlib import Path
import subprocess
import sys
import time
import unittest

from execution import observe, health_service as service, strategy_health as h
from execution.tests import test_health_study, test_observe
from execution.tests.test_replay import T


class ObserverLifecycle(unittest.TestCase):
    setUp = test_observe.Observer.setUp
    sample = test_observe.Observer.sample
    signal = test_observe.Observer.signal
    prepare = test_health_study.Sidecar.prepare
    poll = test_health_study.Sidecar.poll

    def test_session_process_handoff(self):
        self.prepare()
        original = observe.read_status(self.live, self.account, T)["observation"]["started"]
        code = """
from pathlib import Path
import sys
from execution import observe,health_capture
observe.DIRECTORY=Path(sys.argv.pop(1))
stamp=int(sys.argv.pop(1))
health_capture.now=lambda:stamp
raise SystemExit(observe.main())
"""
        for at in (T + 1, T + 200):
            args = [
                sys.executable,
                "-B",
                "-c",
                code,
                str(observe.DIRECTORY),
                str(at),
                "--binding",
                self.key,
                "--live",
                str(self.live),
                "--runtime",
                str(self.root),
                "--target",
                "bingx/vst/a",
                "--watch",
            ]
            proc = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                cwd=Path(observe.__file__).resolve().parents[1],
            )
            try:
                for _ in range(150):
                    if (
                        service.marker(self.key, "service", at).get("state") == "observing"
                        or proc.poll() is not None
                    ):
                        break
                    time.sleep(0.04)
                self.assertIsNone(proc.poll())
                self.assertEqual(service.marker(self.key, "service", at)["state"], "observing")
                with self.assertRaises(BlockingIOError), service.exclusive(self.key):
                    pass
            finally:
                proc.terminate()
                proc.communicate(timeout=8)
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(service.marker(self.key, "service", at)["state"], "stopped")
            if at == T + 1:
                self.signal()
        state = observe.read_status(self.live, self.account, T + 201)
        self.assertEqual((state["observation"]["started"], len(state["signals"])), (original, 1))
        with closing(observe.query(service.path(self.key, "study.sqlite3"))) as db:
            self.assertEqual(service.progress(db)["cursor"], 1)
        current = self.db.execute("SELECT * FROM accounts").fetchone()
        h.live_checkpoint(self.db, current, self.root / "factory.json", T + 202)
        self.assertEqual(self.sample(T + 203), "native")
        self.assertEqual(
            service.sample(self.root, self.live, self.target, self.key, T + 203, True, False),
            "native-sidecar",
        )
        self.assertEqual(observe.read_status(self.live, self.account, T + 204), state)
