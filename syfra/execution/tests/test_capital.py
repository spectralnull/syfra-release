"""Offline transport → account journal → 5:system, without an Observe service or campaign."""

import json
import tempfile
import unittest
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from execution import capital as c
from execution import strategy_health as h
from execution.bingx import BingX
from execution.store import open_ledger
from execution.system_view import read

T = 1_800_000_000_000
MINUTE = 60_000


class Capital(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = open_ledger(self.root)
        self.addCleanup(self.ledger.close)
        self.time = T
        self.stop = Event()
        self.config = dict(id="sub01", venue="bingx", environment="mainnet")
        self.calls, self.data, self.fail = [], {s: [] for s in c.STREAMS}, {}
        self.venue = BingX("bingx", "mainnet", "key", "secret", False, self.wire, lambda: self.time)
        self.uid = "123456"
        self.ledger.execute(
            "INSERT INTO accounts(id,alias,venue,env,uid) VALUES('sub01','A','bingx','mainnet',?)",
            (self.venue.identity(self.uid),),
        )
        self.mark("100")
        self.file = c.location(self.root, self.account())

    def account(self):
        return self.ledger.execute("SELECT * FROM accounts").fetchone()

    def mark(self, equity, flat=True):
        snap = dict(
            accountId=self.account()["uid"],
            positions=[],
            equity=equity,
            unrealizedPnl="0" if flat else "2",
            positionSnapshotMs=self.time,
        )
        self.ledger.execute("UPDATE accounts SET snapshot=?, reconciled=?", (json.dumps(snap), self.time))

    def wire(self, method, host, url, headers, body):
        self.assertEqual((method, host, body), ("GET", self.venue.host, None))
        route = urlsplit(url)
        params = parse_qs(route.query)
        self.assertEqual(headers["X-BX-APIKEY"], "key")
        self.assertIn("signature", params)
        if route.path == "/openApi/account/v1/uid":
            return dict(code=0, data=dict(uid=self.uid))
        stream = {
            "/openApi/swap/v2/user/income": "futures",
            "/openApi/api/v3/capital/deposit/hisrec": "deposit",
            "/openApi/api/v3/capital/withdraw/history": "withdrawal",
        }[route.path]
        a, b = (int(params[k][0]) for k in ("startTime", "endTime"))
        self.assertTrue(a <= b <= self.time and b - a < 7 * h.DAY)
        self.calls.append((stream, a, b))
        if stream == "futures":
            if "incomeType" not in params:
                return self.fail.get("all", self.fail[stream])
            self.assertEqual(params["incomeType"], ["TRANSFER"])
            self.assertNotIn("symbol", params)
        else:
            self.assertEqual((params["coin"], params["status"]), (["USDT"], ["6"]))
        if stream in self.fail:
            return self.fail[stream]
        items = [row for at, row in self.data[stream] if a <= at <= b]
        return dict(code=0, data=items) if stream == "futures" else items

    def factory(self, config, *, allow_writes):
        self.assertIs(allow_writes, False)
        return self.venue

    def poll(self):
        c.synchronize(self.root, self.account(), self.config, self.factory, self.stop, lambda: self.time)

    def view(self, at=None, since=T):
        q = dict(scope="bingx/mainnet/sub01", at=at or self.time, since=since, today=T, view="book")
        return read(self.root, self.root, q)

    def transfer(self, at, amount, key="private-transfer"):
        self.data["futures"].append(
            (
                at,
                dict(
                    incomeType="TRANSFER", asset="USDT", time=at, tranId=key, income=amount, info="private-note"
                ),
            )
        )

    def test_wallet_and_futures_are_never_summed_or_booked_as_trading_pnl(self):
        self.assertIn("issue", self.view()["capital"])
        self.poll()
        self.time += MINUTE
        self.mark("95")
        self.poll()
        self.data["deposit"].append(
            (
                self.time + 1,
                dict(
                    insertTime=self.time + 1,
                    txId="private-deposit",
                    address="private-address",
                    network="ETH",
                    coin="USDT",
                    status=6,
                    amount="100.00000000",
                ),
            )
        )
        self.transfer(self.time + 2, "100")
        self.time += MINUTE
        self.mark("195")
        self.poll()
        self.poll()
        book = self.view()
        self.assertEqual((book["costs"], book["trades"], book["today"]), ([], [], None))
        cap = book["capital"]
        self.assertEqual(cap["count"], 2)
        self.assertEqual(cap["items"][1]["amount"], "100.00000000")
        self.assertEqual(cap["streams"]["futures"]["total"], 100)
        self.assertEqual(cap["streams"]["deposit"]["total"], 100)
        self.assertEqual(cap["streams"]["withdrawal"]["total"], 0)
        result = cap["account"]
        self.assertEqual((result["nominal"], result["flow"], result["returnPct"]), (195, 100, -5))
        self.assertEqual((result["adjustedDD"], result["adjustedMaxDD"]), (5, 5))
        self.transfer(self.time + 1, "-25", "out")
        stamp = datetime.fromtimestamp(self.time / 1000, UTC).strftime("%Y-%m-%d %H:%M:%S")
        self.data["withdrawal"].append(
            (
                self.time,
                dict(
                    coin="USDT",
                    status="6",
                    id="private-withdrawal",
                    amount="24.5",
                    applyTime=stamp,
                    transactionFee="0.5",
                ),
            )
        )
        self.time += MINUTE
        self.mark("170")
        self.poll()
        cap = self.view()["capital"]
        self.assertEqual(cap["streams"]["withdrawal"]["total"], -24.5)
        self.assertEqual((cap["account"]["flow"], cap["account"]["returnPct"]), (75, -5))
        self.assertNotIn("private", h.encode(cap))
        with closing(c.query(self.file)) as db:
            self.assertNotIn("private", str(list(db.iterdump())))
        self.assertFalse(self.ledger.execute("SELECT 1 FROM orders").fetchone())
        self.assertFalse(self.ledger.execute("SELECT 1 FROM balance_allocations").fetchone())

    def test_valuation_needs_flat_and_exact_balance(self):
        self.poll()
        self.time += MINUTE
        self.transfer(T + 1000, "10.01234567")
        self.mark("110.01234567", flat=False)
        self.poll()
        result = self.view()["capital"]["account"]
        self.assertIsNone(result["adjustedDD"])
        self.assertIsNone(result["returnPct"])
        self.assertEqual(result["flow"], 10.01234567)

    def test_stale_partial_denied_and_invalid_responses_remain_unknown(self):
        self.poll()
        report = self.view(since=T - 30 * h.DAY)["capital"]["streams"]["futures"]
        self.assertFalse(report["complete"])
        self.assertIsNone(report["total"])
        self.assertIsNone(self.view(T + 4 * MINUTE)["capital"]["streams"]["deposit"]["total"])
        self.fail["deposit"] = dict(code=100004, msg="private")
        self.fail["withdrawal"] = [dict(status=4, coin="USDT")]
        self.transfer(T, "7")
        self.time += MINUTE
        self.poll()
        cap = self.view()["capital"]
        self.assertEqual(cap["streams"]["futures"]["total"], 7)
        for name in ("withdrawal", "deposit"):
            self.assertIsNone(cap["streams"][name]["total"])
            self.assertTrue(cap["streams"][name]["issue"])
        self.assertNotIn("private", h.encode(cap))
        for payload in (
            dict(code=0),
            dict(code=0, data=None),
            dict(code=0, data=[dict(incomeType="FUNDING_FEE")]),
        ):
            self.fail["futures"] = payload
            self.poll()
            cap = self.view()["capital"]
            self.assertIsNone(cap["streams"]["futures"]["total"])
            self.assertEqual(cap["count"], 1)

    def test_conflicts_disappearance_and_atomic_recovery(self):
        self.transfer(T, "5")
        self.poll()
        self.data["futures"].clear()
        self.poll()
        self.assertIsNone(self.view()["capital"]["streams"]["futures"]["total"])
        self.transfer(T, "6", "another")
        self.transfer(T, "4")
        self.poll()
        self.assertEqual(self.view()["capital"]["count"], 1)
        self.data["futures"].pop()
        self.transfer(T, "5.00")
        self.poll()
        self.assertEqual(self.view()["capital"]["streams"]["futures"]["total"], 11)

    def test_backfill_and_late_discovery_obey_known_time(self):
        self.poll()
        self.time += MINUTE
        self.transfer(T, "1")
        self.poll()
        self.assertEqual(self.view(T)["capital"]["items"], [])
        self.assertEqual(self.view()["capital"]["items"][0]["known"], self.time)
        self.transfer(T - 15 * h.DAY, "2", "older")
        self.time += 5 * MINUTE
        self.poll()
        self.assertEqual(self.view(since=T - 16 * h.DAY)["capital"]["streams"]["futures"]["total"], 3)

    def test_saturated_window_and_split(self):
        self.transfer(T - 2, "1")
        self.transfer(T, "2", "second")
        with patch.object(c, "LIMIT", 2), patch.object(self.stop, "wait", return_value=False):
            self.assertEqual(len(c.history(self.venue, "futures", T - 2, T, self.stop)), 2)
            self.transfer(T, "2", "third")
            with self.assertRaises(ValueError):
                c.history(self.venue, "futures", T, T, self.stop)

    def test_null_transfer_requires_complete_income_confirmation(self):
        self.fail["futures"] = dict(code=0, data=None)
        self.fail["all"] = dict(code=0, data=[])
        self.poll()
        self.assertEqual(self.view()["capital"]["streams"]["futures"]["total"], 0)
        self.time += MINUTE
        self.fail["all"]["data"] = [dict(time=T, asset="USDT", incomeType="TRADING_FEE", income="-1")]
        self.poll()
        self.assertEqual(self.view()["capital"]["count"], 0)

    def test_archive_failure_does_not_erase_verified_recent_window(self):
        def recent_only(stream, start, end, limit):
            if end < self.time:
                raise ValueError("Historical interval unavailable")
            return []

        with patch.object(self.venue, "capital_page", side_effect=recent_only):
            self.poll()
            self.time += MINUTE
            self.mark("102")
            self.poll()
        cap = self.view()["capital"]
        self.assertEqual(cap["streams"]["futures"]["total"], 0)
        self.assertEqual(cap["account"]["returnPct"], 2)
        self.assertIsNone(self.view(since=T - 9 * h.DAY)["capital"]["streams"]["futures"]["total"])

    def test_simultaneous_flows_and_trading_in_same_interval(self):
        self.poll()
        self.transfer(T + 1, "5")
        self.transfer(T + 1, "-1", "second")
        self.time += MINUTE
        self.mark("104")
        self.poll()
        self.assertEqual(self.view()["capital"]["account"]["returnPct"], 0)
        self.ledger.execute(
            "INSERT INTO funding VALUES('sub01','X-USDT','fee',?,?)",
            (T + 2, json.dumps(dict(amount="1", asset="USDT"))),
        )
        self.assertIsNone(self.view()["capital"]["account"]["returnPct"])

    def test_corrupt_sidecar_or_swapped_file_cannot_hide_trades_or_leak_cash(self):
        self.transfer(T, "15")
        self.poll()
        with closing(c.database(self.root, self.account())) as db, db:
            db.execute("UPDATE progress SET body='{}' WHERE key='scope'")
        self.assertIn("issue", self.view()["capital"])
        self.assertEqual(self.view()["trades"], [])
        with self.assertRaises(ValueError):
            self.poll()

    def test_fresh_worker_restores_history_without_starting_observe(self):
        self.transfer(T, "31")

        def halt(delay):
            self.stop.set()
            return True

        with (
            patch.object(c, "worker_accounts", return_value={"sub01": self.config}),
            patch.object(self.stop, "wait", side_effect=halt),
            patch.object(c, "now_ms", return_value=self.time),
        ):
            c.watch(self.root, self.factory, self.stop)
        self.assertEqual(self.view()["capital"]["count"], 1)
        self.stop.clear()
        self.poll()
        self.assertEqual(self.view()["capital"]["count"], 1)

    def test_context_uid_and_worker_stop(self):
        self.uid = "654321"
        self.poll()
        self.assertEqual(self.calls, [])
        self.assertIsNone(self.view()["capital"]["streams"]["futures"]["total"])
        self.uid = "123456"
        self.transfer(T, "19")
        self.poll()
        self.assertEqual(self.view()["capital"]["count"], 1)
        self.ledger.execute("UPDATE accounts SET uid=?", (self.venue.identity("another"),))
        self.mark("200")
        self.assertIn("issue", self.view()["capital"])
        self.calls.clear()
        for venue, env in (("bingx", "vst"), ("bybit", "mainnet")):
            self.ledger.execute("UPDATE accounts SET venue=?,env=?", (venue, env))
            self.config.update(venue=venue, environment=env)
            self.poll()
            q = dict(scope=venue + "/" + env + "/sub01", at=T, since=T, today=T, view="book")
            self.assertIsNone(read(self.root, self.root, q)["capital"])
        self.stop.set()
        c.watch(self.root, self.factory, self.stop)
        self.assertEqual(self.calls, [])
