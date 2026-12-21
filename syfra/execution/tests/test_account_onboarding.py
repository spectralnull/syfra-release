import hashlib
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from execution import account_onboarding as onboarding
from execution.credentials import credential_file, resolve_credentials
from execution.store import ExecutionError, host_accounts, open_ledger, registration
from execution.venue_http import VenueAPIError, VenueError


BINGX = dict(id="bingx-desk", alias="BingX", venue="bingx", environment="mainnet",
             api_key_ref="BINGX_KEY", secret_key_ref="BINGX_SECRET")
PAYLOAD = dict(apiKey="candidate-key", apiSecret="candidate-secret", environment="mainnet")


class VerifiedBybit:
    def __init__(self, venue, env, key, secret, *, allow_writes, expected_uid):
        assert venue == "bybit" and not allow_writes
        self.uid = hashlib.sha256(("different" if key == "wrong-uid" else "local-uid").encode()).hexdigest()
        self.key = key
        self.expected = expected_uid

    def account(self, symbols):
        if self.key == "invalid":
            raise VenueAPIError("bybit", "10003", "Bybit API code 10003")
        if self.expected and self.expected != self.uid:
            raise VenueError("Exchange account identity mismatch")
        return dict(accountId=self.uid, equity="95", available="88", canTrade=False, oneWay=True,
                    positions=[], openOrders=[], leverages={}, takerFee=None)


class OnboardingTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": str(tmp / "config")}, clear=True))
        self.root = tmp / "live"
        self.root.mkdir()
        self.reg = self.root / "accounts.json"
        self.reg.write_text(json.dumps([BINGX]))
        self.env = credential_file()
        self.env.parent.mkdir(parents=True)
        self.bingx_keys = b"# retain CRLF\r\nexport BINGX_KEY='test'\r\nBINGX_SECRET=original\r\n"
        self.env.write_bytes(self.bingx_keys)
        self.env.chmod(0o600)
        # Typical syfra desktop installation and umask.
        self.root.chmod(0o700)
        self.reg.chmod(0o664)
        self.env.parent.parent.chmod(0o700)
        self.env.parent.chmod(0o775)
        self.db = self.enterContext(closing(open_ledger(self.root)))
        registration(self.db, BINGX)
        self.db.execute("UPDATE accounts SET mode='live',uid='bingx-identity',campaign='active-bingx',cursor=27")
        self.original = tuple(self.db.execute("SELECT * FROM accounts WHERE venue='bingx'").fetchone())

    def apply(self, **args):
        return onboarding.configure_bybit(self.root, PAYLOAD | args, adapter=VerifiedBybit, clock=lambda: 1300)

    def test_hot_add_is_read_only_and_does_not_change_bingx(self):
        response = self.apply()
        self.assertEqual(response, dict(accountId="bybit-mainnet", venue="bybit", environment="mainnet", connected=True))
        registered = host_accounts(self.reg)
        self.assertEqual(registered[BINGX["id"]], BINGX)
        self.assertEqual(tuple(self.db.execute("SELECT * FROM accounts WHERE venue='bingx'").fetchone()), self.original)
        observed = self.db.execute("SELECT * FROM accounts WHERE id=?", (response["accountId"],)).fetchone()
        self.assertEqual((observed["mode"],observed["reconciled"],observed["campaign"]), ("observe",1300,None))
        self.assertFalse(json.loads(observed["snapshot"])["canTrade"])
        self.assertEqual(self.env.stat().st_mode & 0o777, 0o600)
        self.assertTrue(self.env.read_bytes().startswith(self.bingx_keys))
        self.assertNotIn(b"candidate-", self.reg.read_bytes())
        self.assertNotIn("candidate-", str(observed["snapshot"]))
        self.assertEqual(resolve_credentials("BINGX_KEY","BINGX_SECRET"), ("test", "original"))
        config = registered[response["accountId"]]
        self.assertEqual(resolve_credentials(config["api_key_ref"], config["secret_key_ref"]), ("candidate-key","candidate-secret"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM research_subscriptions").fetchone()[0], 0)

    def test_mistyped_key_preserves_working_configuration_and_history(self):
        original_registry = self.reg.read_bytes()
        with self.assertRaisesRegex(ExecutionError, "10003"):
            self.apply(apiKey="invalid")
        self.assertEqual((self.reg.read_bytes(), self.env.read_bytes()), (original_registry,self.bingx_keys))
        self.assertEqual(self.db.execute("SELECT count(*) FROM accounts").fetchone()[0], 1)
        self.assertEqual(tuple(self.db.execute("SELECT * FROM accounts").fetchone()), self.original)

    def test_key_refresh_and_retry_preserve_the_same_account_and_remove_old_managed_keys(self):
        self.apply()
        first = host_accounts(self.reg)["bybit-mainnet"]
        self.assertEqual(self.apply(apiSecret="rotated")["accountId"], first["id"])
        after = (self.env.read_bytes(), self.reg.read_bytes())
        self.assertNotIn(b"candidate-secret", after[0])
        self.assertNotIn(first["api_key_ref"].encode(), after[0])
        current = host_accounts(self.reg)["bybit-mainnet"]
        self.assertEqual(resolve_credentials(current["api_key_ref"], current["secret_key_ref"]), ("candidate-key","rotated"))
        self.apply(apiSecret="rotated")
        self.assertEqual(after, (self.env.read_bytes(), self.reg.read_bytes()))
        with self.assertRaisesRegex(VenueError, "identity"):
            self.apply(apiKey="wrong-uid")
        self.assertEqual(after, (self.env.read_bytes(), self.reg.read_bytes()))

    def test_do_not_replace_other_environment_or_registered_live_identity(self):
        registered = [BINGX,dict(BINGX, id="legacy-test", venue="bybit", environment="testnet",
                                 api_key_ref="OLD_KEY",secret_key_ref="OLD_SECRET")]
        self.reg.write_text(json.dumps(registered))
        with self.assertRaisesRegex(ExecutionError, "outro ambiente"):
            self.apply()
        self.assertEqual(json.loads(self.reg.read_text()), registered)
        registered[1].update(environment="mainnet")
        self.reg.write_text(json.dumps(registered))
        self.assertEqual(self.apply()["accountId"], "legacy-test")
        self.db.execute("UPDATE accounts SET mode='draining' WHERE id='legacy-test'")
        original = (self.env.read_bytes(), self.reg.read_bytes())
        with self.assertRaisesRegex(ExecutionError, "observação"):
            self.apply(apiSecret="rotated")
        self.assertEqual(original, (self.env.read_bytes(), self.reg.read_bytes()))

    def test_reject_shared_references_malformed_registry_and_unsafe_secret_file(self):
        registered = [BINGX, dict(BINGX, id="bybit-mainnet", venue="bybit")]
        self.reg.write_text(json.dumps(registered))
        with self.assertRaisesRegex(ExecutionError, "exclusivas"):
            self.apply()
        self.reg.write_text("{}")
        with self.assertRaisesRegex(ExecutionError, "Invalid host account registry"):
            self.apply()
        self.reg.write_text(json.dumps([BINGX]))
        self.env.chmod(0o644)
        with self.assertRaisesRegex(VenueError, "private file"):
            self.apply()
        self.assertEqual(self.env.read_bytes(), self.bingx_keys)
        self.assertEqual(tuple(self.db.execute("SELECT * FROM accounts").fetchone()), self.original)

    def test_rollback_on_registry_publication_failure(self):
        old_registry = self.reg.read_bytes()
        replace = onboarding.replace_file
        def fail(path, content):
            if path == self.reg:
                raise OSError("simulated registry I/O failure")
            return replace(path, content)
        with patch.object(onboarding, "replace_file", fail), self.assertRaises(OSError):
            self.apply()
        self.assertEqual((self.env.read_bytes(), self.reg.read_bytes()), (self.bingx_keys, old_registry))
        self.assertEqual(self.db.execute("SELECT count(*) FROM accounts").fetchone()[0], 1)
        self.assertEqual(tuple(self.db.execute("SELECT * FROM accounts").fetchone()), self.original)

    def test_concurrent_candidates_publish_only_one_verified_pair(self):
        barrier = Barrier(2, timeout=10)
        class ConcurrentVerification(VerifiedBybit):
            def account(self, symbols):
                barrier.wait()
                return super().account(symbols)

        def submit(key):
            try:
                return onboarding.configure_bybit(self.root, PAYLOAD | {"apiKey": key}, adapter=ConcurrentVerification)
            except ExecutionError as exc:
                return exc.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, ["candidate-one", "candidate-two"]))
        self.assertEqual(sum(isinstance(r, dict) and r["connected"] for r in results), 1)
        self.assertIn(409, results)
        bybit = host_accounts(self.reg)["bybit-mainnet"]
        current = resolve_credentials(bybit["api_key_ref"], bybit["secret_key_ref"])
        self.assertIn(current[0], ["candidate-one", "candidate-two"])
        self.assertEqual(self.env.read_bytes().count(b"SYFRA_BYBIT_"), 2)
        self.assertEqual(tuple(self.db.execute("SELECT * FROM accounts WHERE venue='bingx'").fetchone()), self.original)

    def test_new_installation_accepts_verified_zero_and_creates_private_credentials(self):
        root = self.root / "fresh"
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.root / "fresh-config")}):
            class ZeroBalance(VerifiedBybit):
                def account(self, symbols):
                    return super().account(symbols) | {"available":"0", "equity":"0"}
            onboarding.configure_bybit(root, PAYLOAD, adapter=ZeroBalance)
            self.assertEqual(credential_file().stat().st_mode & 0o777, 0o600)
            self.assertEqual((root / "accounts.json").stat().st_mode & 0o777, 0o600)
            with closing(open_ledger(root, read_only=True)) as db:
                row = db.execute("SELECT mode,snapshot FROM accounts").fetchone()
                self.assertEqual((row["mode"],json.loads(row["snapshot"])["available"]), ("observe","0"))
