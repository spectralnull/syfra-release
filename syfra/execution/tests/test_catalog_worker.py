import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from execution import worker


class CatalogWorkerTests(unittest.TestCase):
    def test_public_refresh_needs_no_account_and_does_not_create_a_trading_ledger(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            args = ["worker", "--state-dir", temp, "--signals-db", "unused", "--factory", "unused", "command"]
            payload = {
                "action": "refresh-catalog",
                "requestId": "2a34d1b5-e768-4d83-a19f-ac4e7424c4a7",
                "expectedRevision": 0,
                "environment": "vst",
            }
            stdin = SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode()))
            with (
                patch.object(sys, "argv", args),
                patch.object(sys, "stdin", stdin),
                redirect_stdout(io.StringIO()) as output,
                patch("execution.worker.refresh_catalog") as refresh,
                patch("execution.worker.command") as account_command,
                patch("execution.venues.build_venue") as venue,
                patch("execution.worker.os.umask"),
            ):
                self.assertEqual(worker.main(), 0)
            refresh.assert_called_once_with(root, "vst", force=True)
            venue.assert_not_called()
            account_command.assert_not_called()
            self.assertEqual(list(root.iterdir()), [])
            state = json.loads(output.getvalue())
            self.assertEqual(state["accounts"], [])
            self.assertEqual(set(state["catalogs"]), {"mainnet", "vst"})

    def test_background_loop_respects_next_deadline_and_recovers_after_a_failure(self):
        root = Path("unused")
        stop = Mock()
        stop.is_set.side_effect = [False, False, True]
        with (
            patch("execution.worker.now_ms", return_value=1_000_000),
            patch(
                "execution.worker.refresh_catalog",
                side_effect=[OSError("source unavailable"), {"nextRefreshMs": 4_600_000}],
            ) as refresh,
            patch("sys.stderr", new_callable=io.StringIO),
        ):
            worker.sync_listings(root, "mainnet", stop)
        self.assertEqual([c.args for c in refresh.call_args_list], [(root, "mainnet")] * 2)
        self.assertEqual([c.args[0] for c in stop.wait.call_args_list], [60, 3600])
