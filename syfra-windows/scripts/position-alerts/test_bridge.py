import json
import sys
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import runner
from execution import notifications as api


class TestBridge(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        old_backend=runner.BACKEND
        self.addCleanup(setattr, runner, "BACKEND", old_backend)
        runner.BACKEND="20000101000000-aaaaaaaaaaaa"
        root = Path(tmp.name)
        self.root = runner.STATE = root / "state"
        self.root.mkdir()
        self.install = root / "installation.json"
        self.install.write_text(json.dumps(dict(backend=runner.BACKEND, bingx=True)))
        (self.root / "syfra-power.json").write_text(json.dumps(dict(phase="on", generation="one")))
        self.update()
        self.db = api.database(self.root)
        self.addCleanup(self.db.close)
        self.url = "https://discord.com/api/webhooks/1234/" + "z"*25

    def update(self, **kwargs):
        health = dict(workers=dict(execution=1), at=time.time(), phase="on", generation="one")
        health.update(kwargs)
        (runner.STATE / "windows-status.json").write_text(json.dumps(health))

    def test_local_pin(self):
        path=self.root/"backend-id.txt"
        self.assertIsNone(runner.pinned_backend(path))
        path.write_text("../old")
        self.assertIsNone(runner.pinned_backend(path))
        path.write_text(runner.BACKEND+"\n")
        self.assertEqual(runner.pinned_backend(path),runner.BACKEND)
        runner.BACKEND=None
        self.assertFalse(runner.ready(self.root))
        with self.assertRaises(ValueError):
            runner.load()

    def test_pause(self):
        self.assertTrue(runner.ready(self.root))
        for change in [dict(workers={}), dict(at=time.time()-21), dict(phase="off"), dict(generation="two")]:
            self.update(**change)
            self.assertFalse(runner.ready(self.root))
        self.update()
        for install in [dict(backend="other", bingx=True), dict(backend=runner.BACKEND, bingx=True, maintenance=True)]:
            self.install.write_text(json.dumps(install))
            self.assertFalse(runner.ready(self.root))
        self.install.unlink()
        self.assertFalse(runner.ready(self.root))

    @patch.object(api, "discord", return_value=(200, 0))
    def test_once(self, send):
        runner.activate(api, self.db, self.url)
        self.assertEqual(send.call_args.args[1],dict(content="Syfra · BingX · Teste de notificações",allowed_mentions={"parse":[]}))
        self.assertEqual(runner.tick(api, self.db), "watching")
        with self.assertRaises(ValueError):
            runner.activate(api, self.db, self.url)
        self.update(phase="off")
        self.assertEqual(runner.tick(api, self.db), "paused")
        self.assertEqual(send.call_count, 1)

    @patch.object(api, "discord", return_value=(503, 0))
    def test_refused(self, send):
        with self.assertRaises(RuntimeError):
            runner.activate(api, self.db, self.url)
        self.assertEqual(runner.tick(api, self.db), "inactive")


if __name__ == "__main__":
    unittest.main()
