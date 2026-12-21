import fcntl
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from execution import bybit_registry as routing
from execution.account_onboarding import configure_bybit
from execution.engine import cycle_account
from execution.store import (DEDICATED_BYBIT, ExecutionError, dedicated_account, host_accounts,
                             now_ms, open_ledger, parse_host_accounts, record_account_error,
                             registration, worker_accounts)
from execution.tests.test_account_onboarding import BINGX, PAYLOAD, VerifiedBybit


class BybitRegistryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.root / "config")}))
        self.shared, self.own = self.root / "accounts.json", self.root / "accounts-bybit.json"
        self.shared.write_text(json.dumps([BINGX]))
        self.ident = configure_bybit(self.root, PAYLOAD, adapter=VerifiedBybit)["accountId"]
        self.original = host_accounts(self.shared)[self.ident]
        self.db = self.enterContext(closing(open_ledger(self.root)))
        registration(self.db, BINGX)
        self.db.execute("""UPDATE accounts SET mode='live',snapshot=?,reconciled=?,cursor=42 WHERE id=?""",
                        (json.dumps({"positions": [{"symbol": "LINK-USDT"}], "openOrders": [{"symbol": "ETH-USDT"}]}),
                         now_ms(), BINGX["id"]))
        self.other = tuple(self.db.execute("SELECT * FROM accounts WHERE id=?", (BINGX["id"],)).fetchone())

    def assert_dedicated(self):
        self.assertEqual(worker_accounts(self.shared), {BINGX["id"]: BINGX})
        self.assertEqual(host_accounts(self.shared)[self.ident], {**self.original, DEDICATED_BYBIT: True})
        self.assertTrue(dedicated_account(self.shared, self.ident))
        self.assertEqual(parse_host_accounts(self.own.read_bytes()), {self.ident: self.original})
        self.assertEqual(tuple(self.db.execute("SELECT * FROM accounts WHERE id=?", (BINGX["id"],)).fetchone()),
                         self.other)
        self.assertFalse((self.root / ".bybit-handoff.json").exists())

    def test_stopped_owner_handoff_and_credential_rotation_preserve_account_identity(self):
        for _ in range(2):
            routing.move(self.root, self.ident)
            self.assert_dedicated()
        config = self.shared.read_bytes()
        configure_bybit(self.root, {**PAYLOAD, "apiSecret": "rotated"}, adapter=VerifiedBybit)
        self.assertEqual(self.shared.read_bytes(), config)
        self.assertNotEqual(worker_accounts(self.shared, dedicated=True)[self.ident]["secret_key_ref"],
                            self.original["secret_key_ref"])

    def test_legacy_active_worker_ack_after_previous_real_poll_is_required(self):
        with (self.root / "worker.lock").open("a+") as lock, ThreadPoolExecutor(max_workers=1) as pool:
            fcntl.flock(lock, fcntl.LOCK_EX)
            future = pool.submit(routing.move, self.root, self.ident, timeout=4)
            limit = time.monotonic() + 3
            while time.monotonic() < limit and self.ident in host_accounts(self.shared):
                time.sleep(.01)
            marker = parse_host_accounts(self.shared.read_bytes())[self.ident]  # pre-upgrade reader
            self.assertEqual(marker, routing.marker(self.original))
            self.assertFalse(future.done())
            self.assertNotIn(self.ident, worker_accounts(self.shared, dedicated=True))
            with self.assertRaisesRegex(ExecutionError, routing.ACK) as ack:
                cycle_account(self.db, marker, None, None, lambda *a, **k: self.fail("Venue access during handoff"))
            record_account_error(self.db, self.ident, str(ack.exception), now_ms())
            future.result(3)
        self.assert_dedicated()

    def test_failed_handoff_restores_source_and_cannot_migrate_exposure(self):
        with (self.root / "worker.lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(ExecutionError, "não confirmou"):
                routing.move(self.root, self.ident, timeout=0)
        self.assertEqual(host_accounts(self.shared)[self.ident], self.original)
        self.assertFalse((self.root / ".bybit-handoff.json").exists())
        self.db.execute("UPDATE accounts SET snapshot=json_set(snapshot,'$.openOrders',json('[{}]')) WHERE id=?",
                        (self.ident,))
        with self.assertRaisesRegex(ExecutionError, "pendentes"):
            routing.move(self.root, self.ident)
        self.assertFalse(self.own.exists())

    def test_rejects_forged_ownership_and_duplicates_but_still_polls_unrelated_bingx(self):
        with self.assertRaises(ExecutionError):
            parse_host_accounts(json.dumps([{**BINGX, DEDICATED_BYBIT: True}]))
        self.own.write_text(json.dumps([self.original]))
        with self.assertRaises(ExecutionError):
            host_accounts(self.shared)
        with self.assertRaises(ExecutionError):
            worker_accounts(self.shared, dedicated=True)
        self.assertEqual(worker_accounts(self.shared), {BINGX["id"]: BINGX})
        self.own.write_text("broken")
        self.assertEqual(worker_accounts(self.shared), {BINGX["id"]: BINGX})

    def test_retry_recovers_after_source_removal_even_with_legacy_ack_in_ledger(self):
        (self.root / ".bybit-handoff.json").write_text(json.dumps([self.original]))
        self.shared.write_text(json.dumps([BINGX]))
        self.db.execute("UPDATE accounts SET error=? WHERE id=?", (routing.ACK, self.ident))
        routing.move(self.root, self.ident)
        self.assert_dedicated()
        self.assertIsNone(self.db.execute("SELECT error FROM accounts WHERE id=?", (self.ident,)).fetchone()[0])

    def test_retry_invalidates_old_commands_if_sidecar_was_published_before_revision_commit(self):
        (self.root / ".bybit-handoff.json").write_text(json.dumps([self.original]))
        self.shared.write_text(json.dumps([BINGX]))
        self.own.write_text(json.dumps([self.original]))
        self.db.execute("UPDATE accounts SET error=? WHERE id=?", (routing.ACK, self.ident))
        previous = self.db.execute("SELECT revision FROM meta").fetchone()[0]
        routing.move(self.root, self.ident)
        self.assertEqual(self.db.execute("SELECT revision FROM meta").fetchone()[0], previous + 1)
        self.assertIsNone(self.db.execute("SELECT error FROM accounts WHERE id=?", (self.ident,)).fetchone()[0])
        self.assert_dedicated()

    def test_cli_requires_installed_dedicated_unit_and_validates_scope_before_transfer(self):
        with patch.object(routing, "service_status", return_value="missing"), self.assertRaisesRegex(ExecutionError, "Instale"):
            routing.move_installed(self.root.parent, self.root, self.ident)
        self.assertFalse(self.own.exists())
        with patch.object(routing, "service_status", return_value="inactive"), patch.object(routing, "check_unit_scope") as check:
            routing.move_installed(self.root.parent, self.root, self.ident)
        check.assert_called_once_with(self.root.parent, self.root, "bybit")
        self.assert_dedicated()
