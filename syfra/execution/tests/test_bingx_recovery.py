"""Offline reproduction of a lost acknowledgement followed by operator disarm."""
import unittest
from unittest.mock import Mock, patch

from execution.bingx_recovery import reconcile_disarmed_entry
from execution.store import ExecutionError
from execution.tests import test_bingx_monitor_protection as monitor
from execution.tests.test_engine import CFG


class Recovery(unittest.TestCase):
    def setUp(self):
        helper = monitor.BingXMonitorProtectionTests()
        self.addCleanup(helper.doCleanups)
        self.sim = h = helper.setup_sim({
            "entry": {"mode": "market"}, "exit": {"mode": "market"},
            "protection": {"stop": {"mode": "roi", "multiple": 50}, "target": {"mode": "roi", "multiple": 15}},
        })
        h.add_signal()
        with patch.object(h.v, "place", side_effect=TimeoutError):
            h.cycle()
        self.client, status = h.db.execute("SELECT client_id,status FROM orders").fetchone()
        self.assertEqual(status, "unknown")
        h.cmd("disarm")
        h.t += 7_200_000
        h.v.allow_writes = False
        h.v.call = Mock(return_value={"orders": []})
        self.config = dict(CFG, expected_uid_sha256="abcd1234")

    def resolve(self):
        def build(config, *, allow_writes):
            self.assertFalse(allow_writes)
            return self.sim.v
        reconcile_disarmed_entry(self.sim.db, self.config, self.client, build_venue=build)

    def test_expired_flat_does_not_rearm_or_replay(self):
        self.resolve()
        h = self.sim
        self.assertEqual(h.v.call.call_count, 2)
        self.assertEqual(h.db.execute("SELECT status FROM orders").fetchone()[0], "rejected")
        self.assertIn("released locally", h.db.execute("SELECT reason FROM decisions").fetchone()[0])
        self.assertRaises(ExecutionError, self.resolve)
        h.beat()
        h.cycle()
        self.assertEqual(h.db.execute("SELECT mode FROM accounts").fetchone()[0], "observe")
        self.assertEqual(h.v.calls, [])

    def test_automatic_reconciliation_waits_for_deadline_then_requires_fresh_cycle(self):
        from execution.bingx_recovery import GRACE_MS
        h = self.sim
        deadline = h.db.execute("SELECT signal_deadline FROM monitor_order_methods").fetchone()[0]
        h.t = deadline + GRACE_MS - 1
        h.beat()
        pending = h.cycle()
        self.assertEqual(pending["pendingEntry"]["clientId"], self.client)
        self.assertFalse(h.v.call.called)
        h.t += 1
        h.cycle()
        self.assertEqual(h.v.call.call_count, 2)
        self.assertEqual(h.db.execute("SELECT status FROM orders").fetchone()[0], "rejected")
        self.assertEqual(h.cycle()["mode"], "observe")
        self.assertFalse(h.v.calls)

    def test_reconcile_command_idempotent_and_scoped(self):
        h = self.sim
        self.assertRaises(ExecutionError, h.cmd, "reconcile-entry", clientId="sf"+"8"*32)
        self.assertRaises(ExecutionError, h.cmd, "reconcile-entry", clientId=self.client, force=True)
        self.assertFalse(h.v.call.called)
        cmd = h.cmd("reconcile-entry", clientId=self.client)
        h.apply(cmd)
        self.assertEqual(h.v.call.call_count, 2)
        self.assertFalse(h.v.calls)

    def test_no_automatic_release_after_partial_fill_or_native_stop(self):
        h = self.sim
        h.db.execute("UPDATE orders SET filled='0.001'")
        self.assertRaises(ExecutionError, self.resolve)
        h.db.execute("UPDATE orders SET filled='0'")
        h.db.execute("UPDATE bingx_sweep_protection SET stop_id='867'")
        self.assertRaises(ExecutionError, self.resolve)
        self.assertFalse(h.v.call.called)

    def test_any_conflict_keeps_reservation(self):
        h = self.sim
        for history in (None, {}, {"orders": [{"status": "FILLED"}]}, {"orders": [], "total": 1}):
            h.v.call.side_effect = [{"orders": []}, history]
            self.assertRaises(ExecutionError, self.resolve)
        h.v.call.side_effect = None
        for method, value in (("order", {"status": "filled"}), ("fills", [{"qty": "1"}])):
            with patch.object(h.v, method, return_value=value):
                self.assertRaises(ExecutionError, self.resolve)
        for field, value in (("accountId", "other"), ("positions", [{}]), ("openOrders", [{}]),
                             ("positionFillHistoryPending", True)):
            with patch.object(h.v, "account", return_value={**h.v.account([]), field: value}):
                self.assertRaises(ExecutionError, self.resolve)
        with patch.object(h.v, "call", side_effect=TimeoutError):
            self.assertRaises(TimeoutError, self.resolve)
        self.assertEqual(h.db.execute("SELECT status FROM orders").fetchone()[0], "unknown")

    def test_new_or_armed_and_acknowledged_entries_are_excluded(self):
        h = self.sim
        h.t -= 7_200_000
        self.assertRaises(ExecutionError, self.resolve)
        h.t += 7_200_000
        h.db.execute("UPDATE accounts SET mode='live'")
        self.assertRaises(ExecutionError, self.resolve)
        h.db.execute("UPDATE accounts SET mode='draining'")
        h.db.execute("UPDATE orders SET venue_id='123'")
        self.assertRaises(ExecutionError, self.resolve)
        self.assertFalse(h.v.call.called)

    def test_no_overwrite_if_receipt_changes_during_lookup(self):
        def changed(*args):
            self.sim.db.execute("UPDATE orders SET venue_id='123'")
            return {"orders": []}
        self.sim.v.call.side_effect = changed
        self.assertRaises(ExecutionError, self.resolve)
        self.assertEqual(self.sim.db.execute("SELECT status FROM orders").fetchone()[0], "unknown")

    def test_rollback_if_original_decision_missing(self):
        self.sim.db.execute("DELETE FROM decisions")
        self.assertRaises(ExecutionError, self.resolve)
        self.assertEqual(self.sim.db.execute("SELECT status FROM orders").fetchone()[0], "unknown")


class Dispatch(unittest.TestCase):
    def dispatch(self, reply, *, local_error=False):
        from execution.bingx import BingX
        from execution.venue_http import VenueError
        helper = monitor.BingXMonitorProtectionTests()
        self.addCleanup(helper.doCleanups)
        h = helper.setup_sim({
            "entry": {"mode": "market"}, "exit": {"mode": "market"},
            "protection": {"stop": {"mode": "roi", "multiple": 50}, "target": {"mode": "roi", "multiple": 15}},
        })
        wire = Mock(return_value=reply)
        adapter = BingX("bingx", "vst", "fixture", "fixture", True, wire, lambda: h.t)
        if local_error:
            adapter.order_params = Mock(side_effect=VenueError("private payload"))
        h.add_signal()
        with patch.object(h.v, "place", side_effect=adapter.place):
            h.cycle()
        self.assertEqual(wire.call_count, 0 if local_error else 1)
        row = h.db.execute("SELECT status,venue_id FROM orders").fetchone()
        self.assertIsNone(row["venue_id"])
        return h, row["status"], h.db.execute("SELECT reason FROM decisions").fetchone()[0]

    def test_direct_refusals_never_replay_or_leave_unknown(self):
        for code in (100001, 109425, 110206, 109429):
            h, status, reason = self.dispatch({"code": code, "msg": "private payload", "data": {}})
            self.assertEqual(status, "rejected")
            self.assertIn(str(code), reason)
            self.assertNotIn("private", reason)
            h.cycle()
            self.assertEqual(h.v.calls, [])
            self.assertEqual(h.db.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 1)

    def test_local_preflight(self):
        _, status, reason = self.dispatch(None, local_error=True)
        self.assertEqual(status, "rejected")
        self.assertIn("before dispatch", reason)
        self.assertNotIn("private", reason)

    def test_live_timeout_auto_release_preserves_authorization_and_cursor(self):
        h, status, _ = self.dispatch({"code": 109500, "data": None})
        self.assertEqual(status, "unknown")
        def auth():
            return tuple(h.db.execute("SELECT mode,campaign,policy,cursor FROM accounts").fetchone())
        before = auth()
        self.assertEqual(before[0], "live")
        h.v.call = Mock(return_value={"orders": []})
        h.v.allow_writes = False
        h.t += 240_000
        h.beat()
        h.cycle()
        self.assertEqual(auth(), before)
        self.assertEqual(h.db.execute("SELECT status FROM orders").fetchone()[0], "rejected")
        self.assertEqual(h.v.call.call_count, 2)
        self.assertEqual(h.v.calls, [])

    def test_uncertain_post_keeps_funds_and_sanitized_diagnostic(self):
        for code in (109500, 109702, 109400, 109421, 110206):
            reply = {"code": code, "msg": "untrusted signature=private",
                     "data": {"orderId": "100"} if code == 110206 else None}
            h, status, reason = self.dispatch(reply)
            self.assertEqual((status, reason), ("unknown", "entry reserved"))
            h.cycle()
            journal = [r[0] for r in h.db.execute("SELECT reason FROM account_errors")]
            self.assertTrue(any("POST /openApi/swap/v2/trade/order" in s and str(code) in s for s in journal), journal)
            self.assertNotIn("private", str(journal))
            self.assertEqual(h.db.execute("SELECT status FROM orders").fetchone()[0], "unknown")
            self.assertFalse(h.v.calls)
