"""The dedicated worker must never claim the other venue or its capabilities."""
import fcntl
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from contextlib import closing
import unittest
from unittest.mock import patch

from execution import venue_worker
from execution.store import ExecutionError, open_ledger


class VenueWorkerTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.stop = Event()
        self.bybit = {"id": "isolated", "venue": "bybit", "environment": "testnet"}

    def run_worker(self):
        venue_worker.run(self.root, self.root / "signals", self.root / "factory", "bybit", object(), self.stop)

    def test_only_polls_dedicated_bybit_and_leaves_global_heartbeat_intact(self):
        with closing(open_ledger(self.root)) as db:
            db.execute("UPDATE meta SET heartbeat=123 WHERE id=1")
        dispatched = []

        def poll(root, config, signals, factory, venue):
            dispatched.append((config["id"], signals, factory))
            self.stop.set()
            return "observe", None

        with (patch.object(venue_worker, "worker_accounts", return_value={"isolated": self.bybit}) as registry,
              patch.object(venue_worker, "publish_account_heartbeat") as heartbeat,
              patch.object(venue_worker, "poll_account", side_effect=poll)):
            self.run_worker()
        registry.assert_called_with(self.root / "accounts.json", dedicated=True)
        self.assertEqual(dispatched, [("isolated", self.root / "signals", self.root / "factory")])
        self.assertIsInstance(heartbeat.call_args_list[0].args[2], int)
        self.assertEqual(heartbeat.call_args_list[-1].args[1:], (self.bybit, None))
        with closing(open_ledger(self.root, read_only=True)) as db:
            self.assertEqual(db.execute("SELECT heartbeat FROM meta WHERE id=1").fetchone()[0], 123)

    def test_queued_poll_rechecks_registration_before_accessing_account(self):
        with (patch.object(venue_worker, "worker_accounts", return_value={}),
              patch.object(venue_worker, "poll_account") as poll):
            self.assertEqual(venue_worker.poll_registered(self.root, self.bybit, None, None, None), ("observe", None))
            poll.assert_not_called()

    def test_dedicated_worker_gives_active_exit_chase_a_quarter_second_retry(self):
        def wait_polls(stop, _accounts, running, retry_at):
            if running:
                running["isolated"].result(timeout=2)
            else:
                self.assertEqual(retry_at["isolated"], 10.25)
                stop.set()

        with (patch.object(venue_worker, "worker_accounts", return_value={"isolated": self.bybit}),
              patch.object(venue_worker, "publish_account_heartbeat"),
              patch.object(venue_worker, "poll_account", return_value=("monitor_exit_chase", None)),
              patch.object(venue_worker, "wait_account_polls", side_effect=wait_polls),
              patch.object(venue_worker.time, "monotonic", return_value=10)):
            self.run_worker()

    def test_rejects_foreign_venue_and_duplicate_dedicated_worker_before_dispatch(self):
        bad = dict(self.bybit, venue="bingx")
        with (patch.object(venue_worker, "worker_accounts", return_value={"isolated": bad}),
              patch.object(venue_worker, "publish_account_heartbeat") as beat,
              patch.object(venue_worker, "poll_account") as poll):
            with self.assertRaisesRegex(ExecutionError, "outside"):
                self.run_worker()
            with (self.root / "worker-bybit.lock").open("a+") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with self.assertRaisesRegex(ExecutionError, "already running"):
                    self.run_worker()
            beat.assert_not_called()
            poll.assert_not_called()
