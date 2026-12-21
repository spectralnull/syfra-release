"""Unit tests for native Flow projections, using temporary files and SQLite only."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "engine"))
import monitor_control as api

PREPARED = Path(os.environ.get("SYFRA_MONITOR_RUNTIME", str(PROJECT / "runtime"))).resolve()


@unittest.skipUnless((PREPARED / "syfra/execution/engine.py").is_file() and
                     (PREPARED / "zustmme/monitor/wallets.py").is_file(), "Prepare the pinned runtimes first.")
class NativeFlowReadTest(unittest.TestCase):
    def setUp(self):
        api.load_runtime(PREPARED)
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.monitor = self.base / "monitor"
        self.monitor.mkdir()
        owners = self.base / "account-runtimes"
        owners.mkdir()
        (owners / "legacy-owner.json").write_text(json.dumps({"venue": "paper", "accountId": None}))
        (self.monitor / "wallet-selection.lock").touch()
        (self.monitor / "paper.sqlite3").touch()

    def test_portfolio_is_bound_to_selected_wallet_without_starting_a_campaign(self):
        raw = {"wallet_id": "default", "mode": "paper", "positions": [], "orders": [],
               "equity_usdt": "1050", "available_usdt": "900"}
        path = self.monitor / "portfolio.json"
        path.write_text(json.dumps(raw))
        self.assertEqual(api.dispatch(self.base, "paper", "portfolio"), (200, raw))
        path.write_text(json.dumps({**raw, "wallet_id": "another"}))
        self.assertEqual(api.dispatch(self.base, "paper", "portfolio")[0], 503)
        self.assertFalse((self.base / "control.sqlite3").exists())

    def decisions(self):
        (self.base / "factory.json").write_text(json.dumps({"campaign_id": "first"}))
        self.status("default")
        with closing(sqlite3.connect(self.monitor / "signals.sqlite3")) as db:
            db.execute("CREATE TABLE decisions(campaign TEXT, symbol TEXT, bar_end INTEGER, "
                       "entry_key TEXT, original TEXT, variants TEXT)")
            def decision(number, campaign="first"):
                original = {"side": "long", "entry_receipt_id": str(number),
                            "receipts": {"long": {"id": str(number), "outcome": "PASS", "available_at": number+20}}}
                return campaign, "BTCUSDT", number, "key", json.dumps(original), "[]"
            db.executemany("INSERT INTO decisions VALUES(?,?,?,?,?,?)",
                           [decision(i) for i in range(1, 106)] + [decision(500, "another")])
            db.commit()

    def status(self, wallet):
        (self.monitor / "status.json").write_text(json.dumps(
            {"campaign_id": "first", "wallet_id": wallet, "heartbeat_at": "2026-12-01T00:00:00Z"}))

    def test_signal_pages_are_bound_to_campaign_and_wallet(self):
        self.decisions()
        call = lambda request: api.dispatch(self.base, "paper", "signals", request)
        code, first = call({"view": "evaluations"})
        self.assertEqual(code, 200)
        self.assertEqual(first["events"][0]["barEnd"], 105)
        first_end = first["events"][10]
        before = {"generation": first["generation"], "highWater": first["highWater"],
                  "stamp": first_end["barEnd"], "ordinal": first_end["ordinal"]}
        code, rest = call({"view": "evaluations", "before": before, "campaign": "first"})
        self.assertEqual(code, 200)
        self.assertEqual(rest["events"][0]["barEnd"], first_end["barEnd"]-1)
        _, changed = call({"view": "detected", "before": before, "campaign": "old"})
        self.assertTrue(changed["cursorExpired"])
        self.assertFalse(changed["events"])
        self.status("another")
        self.assertFalse(call({"view": "detected"})[1]["events"])

    def test_signal_detail_checks_wallet_campaign_and_immutable_receipt(self):
        self.decisions()
        code, result = api.dispatch(self.base, "paper", "signals", {"view": "detected"})
        self.assertEqual(code, 200)
        event = result["events"][0]
        request = {"view": "detail", "venue": "paper", "account": "default", "campaign": "first",
                   "id": event["id"], "receipt": event["entryReceiptId"],
                   **{k: event[k] for k in ("symbol", "entryKey", "barEnd")}}
        detail = lambda args: api.dispatch(self.base, "paper", "signal-detail", args)
        code, found = detail(request)
        self.assertEqual(code, 200)
        self.assertEqual(found["entryReceiptId"], event["entryReceiptId"])
        self.assertEqual(detail({**request, "account": "other"})[0], 403)
        self.assertEqual(detail({**request, "campaign": "old"})[0], 404)
        self.assertEqual(detail({**request, "receipt": "different"})[0], 404)
        self.status("another")
        self.assertEqual(detail(request)[0], 404)

    def test_live_reads_only_selected_registration_and_snapshot(self):
        from execution.store import open_ledger, registration
        live = self.base / "live"
        live.mkdir()
        scopes = [dict(id=name, alias=name, venue="bingx", environment="vst",
                       api_key_ref="TEST_KEY", secret_key_ref="TEST_SECRET") for name in ("desk", "other")]
        (live / "accounts.json").write_text(json.dumps(scopes))
        with closing(open_ledger(live)) as db:
            for config in scopes:
                registration(db, config)
            snapshot = {"accountId": "confirmed", "positions": [], "equity": "421.25", "available": "421.25"}
            db.execute("UPDATE accounts SET uid=?, snapshot=?, reconciled=? WHERE id='desk'",
                       ("confirmed", json.dumps(snapshot), 1))
            db.execute("UPDATE accounts SET snapshot='invalid json' WHERE id='other'")
            db.commit()
        code, result = api.dispatch(self.base, "bingx/vst/desk", "execution")
        self.assertEqual(code, 200, result)
        account, = result["live"]["accounts"]
        self.assertEqual(account["id"], "desk")
        self.assertEqual(account["equity"], "421.25")
        self.assertIsNone(account["walletDay"])
        for wrong in ("bybit/mainnet/desk", "bingx/mainnet/desk", "bingx/vst/absent"):
            self.assertEqual(api.dispatch(self.base, wrong, "execution")[0], 503)
        self.assertFalse((self.base / "control.sqlite3").exists())
        with closing(open_ledger(live)) as db:
            db.execute("UPDATE accounts SET uid='rebound' WHERE id='desk'")
            db.commit()
        self.assertEqual(api.dispatch(self.base, "bingx/vst/desk", "execution")[0], 503)


if __name__ == "__main__":
    unittest.main()
