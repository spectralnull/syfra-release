from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch
from uuid import uuid4

from campaign import schedule, start_campaign
from market import load
from ops.control import projection
from ops.control_state import ControlGate


class FactoryControlTest(unittest.TestCase):
    def test_worker_launch_during_period_commit_reads_the_committed_catalog(self):
        with TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=1) as pool:
            state = Path(tmp)
            gate = ControlGate(state)
            attempted_policy_lock = Event()
            selected = []
            launches = []
            class WorkerGate(ControlGate):
                def lock(self, **kwargs):
                    attempted_policy_lock.set()
                    return super().lock(**kwargs)
            def read_catalog(state, workers, gate, period_end, error_file):
                selected.append(period_end)
            def start_during_commit():
                launches.append(pool.submit(start_campaign, state, 3))
                self.assertTrue(attempted_policy_lock.wait(3))
                self.assertFalse(selected)
            body = dict(action="period", periodEnd="2026-11-28", requestId=str(uuid4()),expectedRevision=0)
            with patch("campaign.ControlGate", WorkerGate), patch("campaign.research", read_catalog):
                status, _ = gate.store(body, lambda _: None, start_during_commit, lambda p:p)
                self.assertEqual(status,202)
                launches[0].result(timeout=3)
            self.assertEqual(selected, [body["periodEnd"]])

    def test_catalog_error_after_revision_change_is_reported_to_current_operator(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            gate = ControlGate(state)
            def command(action, revision):
                return gate.store(dict(action=action, expectedRevision=revision, requestId=str(uuid4())),
                                  lambda _:None, lambda:None, lambda p:p)
            def failed_catalog(*_):
                command("pause", 1)
                raise ValueError("catalog receipt unavailable")
            command("start", 0)
            with patch("campaign.research", failed_catalog), self.assertRaisesRegex(ValueError,"receipt"):
                start_campaign(state,3)
            observed = projection(state, gate.policy())["factory"]
            self.assertEqual(observed,dict(state="paused",reason="catalog receipt unavailable",appliedRevision=2))

    def test_pause_drains_pool_and_resume_reuses_checkpoints(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            gate = ControlGate(state)
            def command(action):
                previous = gate.policy()
                gate.store(dict(action=action,requestId=str(uuid4()),expectedRevision=previous["revision"]),
                           lambda p: None, lambda: None, lambda policy: policy)
            command("start")
            full, release = Event(), Event()
            symbols = ["BTC","ETH","SOL","XRP","SUI"]
            statuses, executed, rows = [], [], []
            def publish(active, status, revision):
                statuses.append((status, revision))
                if len(list(active)) == 3:
                    full.set()
            def evaluate(root, symbol, profile, data_root):
                executed.append(symbol)
                assert release.wait(5)
                return dict(symbol=symbol, status="evaluated", strategies=[])
            def run():
                schedule(state, 3, gate, {"campaign_id":"isolated"}, state, state, symbols, rows,
                         publish, pool_type=ThreadPoolExecutor, evaluate=evaluate)
            work = Thread(target=run)
            work.start()
            self.assertTrue(full.wait(5))
            command("pause")
            release.set()
            work.join(5)
            self.assertFalse(work.is_alive())
            self.assertEqual(statuses[-1], ("paused", 2))
            self.assertEqual(set(executed), set(symbols[:3]))
            rows[:] = [load(state/(symbol+".json")) for symbol in symbols[:3]]
            command("start")
            run()
            self.assertEqual(statuses[-1], ("completed", 3))
            self.assertCountEqual(executed, symbols)
