"""Offline legacy worker, synthetic account, no network or live ledger."""

import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from execution import observe
from execution import strategy_health as h
from execution.store import open_ledger
from execution.system_view import read
from execution.tests.test_replay import T, receipt


class Observer(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        directory = patch.object(observe, "DIRECTORY", self.root / "passive")
        directory.start()
        self.addCleanup(directory.stop)
        self.live = self.root / "live"
        self.db = open_ledger(self.live)
        self.addCleanup(self.db.close)
        self.db.execute("INSERT INTO account_runtime_worker VALUES(1,?)", (T,))
        self.db.execute(
            """INSERT INTO accounts(id,alias,venue,env,uid,mode,campaign,boundary,snapshot,reconciled)
            VALUES('a','A','bingx','vst','bound','live','sample',0,?,?)""",
            (json.dumps(dict(accountId="bound", equity="100", positions=[])), T),
        )
        self.account = self.db.execute("SELECT * FROM accounts").fetchone()
        self.target = dict(venue="bingx", environment="vst", accountId="a")
        self.key = observe.binding(self.live, self.account)
        spec = dict(
            receipt(T, "long", 8)["eligible_strategies"][0],
            outcome="PASS",
            campaign_id="sample",
            symbol="BTCUSDT",
            fee_bps=5,
            slippage_bps=2,
            fixed_quote_usdt=10,
            quantity_step="0.001",
        )
        (self.root / "factory.json").write_text(json.dumps(dict(campaign_id="sample", approved=[spec])))
        (self.root / "monitor").mkdir()
        self.tape = sqlite3.connect(self.root / "monitor/signals.sqlite3", isolation_level=None)
        self.addCleanup(self.tape.close)
        self.tape.execute("CREATE TABLE live_signal_events(seq INTEGER PRIMARY KEY, payload TEXT)")

    def sample(self, at=T):
        return observe.collect(self.root, self.live, self.target, self.key, at)

    def signal(self, at=T + 125):
        event = receipt(T, "long", 8)
        self.tape.execute("INSERT INTO live_signal_events VALUES(1,?)", (json.dumps(event),))
        self.db.execute(
            "INSERT INTO decisions VALUES('a',1,?,'BTCUSDT',?,'BTCUSDT:t8','fixture')",
            (at, event["entry_receipt_id"]),
        )
        self.db.execute("UPDATE accounts SET cursor=1,reconciled=?", (at,))

    def test_observe_does_not_write_source_and_resumes_exactly_once(self):
        before = list(self.db.iterdump())
        self.assertEqual(self.sample(), "observing")
        self.assertEqual(list(self.db.iterdump()), before)
        self.signal()
        before = list(self.db.iterdump())
        self.assertEqual(self.sample(T + 200), "observing")
        self.assertEqual(self.sample(T + 201), "current")
        self.assertEqual(list(self.db.iterdump()), before)
        view = read(
            self.root, self.live, dict(scope="bingx/vst/a", at=T + 205, since=0, today=0, view="book")
        )
        data = view["health"]
        self.assertEqual(data["risk"]["policy"], h.DEFAULT)
        self.assertEqual(data["observation"]["captured"], 1)
        self.assertEqual(len(data["signals"]), 1)
        self.assertFalse(data["signals"][0]["applied"])
        self.assertIsNone(observe.read_status(self.live, dict(self.account, uid="other"), T + 210))
        self.assertIsNone(observe.read_status(self.live, dict(self.account, campaign="other"), T + 210))
        self.assertIsNone(observe.read_status(self.live, self.account, T - 1))
        self.assertFalse(h.exists(self.db))

    def test_power_staleness_account_change_and_native_handoff(self):
        gate = self.root / "syfra-power.json"
        gate.write_text('{"phase":"off"}')
        self.assertEqual(self.sample(), "paused")
        gate.write_text('{"phase":"on"}')
        self.assertEqual(self.sample(T + 16000), "paused")
        self.db.execute("UPDATE account_runtime_worker SET heartbeat=?", (T + 90001,))
        self.assertEqual(self.sample(T + 90001), "stale")
        self.db.execute("UPDATE accounts SET uid='different'")
        self.assertEqual(self.sample(T + 90001), "binding-changed")
        self.db.execute("UPDATE accounts SET uid='bound',reconciled=?", (T + 90001,))
        self.assertEqual(self.sample(T + 90001), "observing")
        h.install(self.db)
        self.db.execute(
            "INSERT INTO health_wallet VALUES(?,?,?,?)", (h.live_scope(self.account), "sample", T, "{}")
        )
        self.assertEqual(self.sample(T + 90001), "native")

    def test_gap_never_uses_a_future_checkpoint(self):
        self.assertEqual(self.sample(), "observing")
        self.signal(T + 91000)
        self.db.execute("UPDATE account_runtime_worker SET heartbeat=?", (T + 91000,))
        self.assertEqual(self.sample(T + 91000), "observing")
        result = observe.read_status(self.live, self.account, T + 91000)
        self.assertEqual(result["signals"], [])
        self.assertEqual(result["observation"]["gaps"], 1)
        self.assertEqual(result["observation"]["unknown"], 1)

    def test_portfolio_links_destination_by_scope_and_receipt_before_filters(self):
        self.db.execute(
            "UPDATE accounts SET policy=?",
            (
                json.dumps(
                    dict(positionSizing="margin_per_slot", budgetUsdt=100, orderCapUsdt=100, maxPositions=1)
                ),
            ),
        )
        self.sample()
        self.signal()
        self.sample(T + 200)

        def portfolio():
            return read(
                self.root,
                self.live,
                dict(scope="bingx/vst/a", at=T + 500, since=T + 400, today=0, view="book"),
            )["health"]["portfolio"]

        self.assertEqual(portfolio()["matched"], 0)
        self.db.execute(
            "UPDATE decisions SET reason='BingX execution bid/ask spread exceeds limit. Observed 20 bps'"
        )
        self.assertEqual(portfolio()["refused"], {"spread": 1})
        self.assertEqual(portfolio()["original"]["entries"], 0)
        self.db.execute("UPDATE decisions SET reason='Insufficient depth within the price bound.'")
        self.assertIn("issue", portfolio())
        scope = h.live_scope(self.account)
        tape = observe.DIRECTORY / (h.digest([scope, "sample"]) + ".jsonl")
        row = dict(
            scope=scope,
            campaign="sample",
            receipt=h.digest(f"receipt-{T}"),
            schema="shadow.destination.v1",
            strategy="BTCUSDT:t8",
            side="long",
            symbol="BTC-USDT",
            evidence="fixture",
            received=T + 350,
            entryAt=T + 120,
            exitAt=T + 300,
            entry=10,
            exit=11,
            entryFeeRate=0,
            exitFeeRate=0,
            leverage=1,
            step=1,
            minQty=1,
            minValue=1,
            capacity=10,
            fundingComplete=True,
        )
        tape.write_text(json.dumps(row))
        self.assertEqual(portfolio()["original"]["equity"], 110)
        self.assertEqual(portfolio()["delta"]["equity"], 0)
        tape.write_text(json.dumps(dict(row, scope="other")))
        self.assertNotIn("original", portfolio())
