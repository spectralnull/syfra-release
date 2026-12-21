import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

root = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root/"deployment/service"),str(root/"engine"),str(root.parent/"syfra"),str(root.parent/"zustmme")]
from guard import check
from lifecycle import power, snapshot, PowerError
from supervisor import Workers
from ops.control_state import ControlGate


class Safety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.gate = ControlGate(self.root)

    def test_shutdown_survives_recovery(self):
        (self.root/"syfra-power.json").write_text('{"phase":"off","generation":"abc"}')
        for _ in range(2):
            workers = Workers(self.root)
            with patch.object(workers,"launch") as launch:
                workers.tick(self.gate)
                launch.assert_not_called()
        with patch("lifecycle.active_lock",return_value=True):
            self.assertFalse(snapshot(self.root)["on"])
            for confirmed in (False, True):
                with self.assertRaises(PowerError):
                    power(self.root,dict(action="start",confirmed=confirmed,revision="stale"))

    def test_guard(self):
        check(self.root)
        path = self.root/"live/execution.sqlite3"
        path.parent.mkdir()
        path.touch()
        with self.assertRaises(ValueError):
            check(self.root)
        path.unlink()
        (self.root/"bad.sqlite3").write_bytes(b"malformed state")
        with self.assertRaises(sqlite3.DatabaseError):
            check(self.root)

    def test_unknown_power_fails_closed(self):
        with self.assertRaises(ValueError):
            Workers(self.root).tick(self.gate)

    def test_no_duplicate_child(self):
        workers = Workers(self.root)
        with patch("supervisor.subprocess.Popen") as spawn, patch("supervisor.subprocess.CREATE_NO_WINDOW",0,create=True):
            spawn.return_value.poll.return_value = None
            spawn.return_value.pid = 42
            workers.launch(self.root,"monitor")
            workers.launch(self.root,"monitor")
            spawn.assert_called_once()
            workers.stop("monitor")
            spawn.return_value.stdin.close.assert_called_once()
            spawn.return_value.wait.assert_called_once()

    def test_persistent_queue(self):
        from jobs import pending
        from uuid import uuid4
        folder = self.root/"research/databank-tests"
        folder.mkdir(parents=True)
        ident = str(uuid4())
        path = folder/(ident+".json")
        for state in ("queued","running","completed"):
            path.write_text(json.dumps(dict(status=state,requestId=ident,period={})))
            self.assertEqual(list(pending(self.root)), [] if state=="completed" else ["databank:"+ident])
            if state != "completed":
                with self.assertRaises(ValueError):
                    check(self.root)
        check(self.root)
        (folder/"other.json").write_text('{"status":"queued"}')
        self.assertEqual(list(pending(self.root)),[])
