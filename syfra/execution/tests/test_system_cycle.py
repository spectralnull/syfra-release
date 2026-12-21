"""Temporary cycles and simulated public transports. No orders or secret files."""
from contextlib import closing
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from research import journal
from research.tests.test_omex_tunnel_market import FixtureOpener, market_row, native_candle, funding_row
from execution import system_context as ctx, system_market, system_view, strategy_health as h
from execution import health_service as service, health_capture, observe, shadow_study, shadow_portfolio
from execution.account_worker import publish_account_heartbeat
from execution.tests import test_observe
from execution.tests.test_health_study import initial, opportunity, close, settings
from execution.tests.test_replay import T, receipt, book
from execution.tests.test_strategy_health import SPEC, B

ORIGIN = "http://127.0.0.1:18501"
NOW = 500 * ctx.DAY + 20000


class Data(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for obj in (patch.dict(os.environ, {"SYFRA_OMEX_URL": ORIGIN}), patch.object(ctx, "clock", return_value=NOW)):
            obj.start()
            self.addCleanup(obj.stop)
        (self.root / "factory.json").write_text(json.dumps(dict(
            profile=dict(venue="Bybit Linear"), campaign_id="c", approved=[
                dict(spec, outcome="PASS", symbol="BTCUSDT") for spec in (SPEC, B)
            ] + [dict(SPEC, outcome="FAIL"), dict(B, outcome="PASS", campaign_id="foreign")])))

    def test_intent_is_automatic_idempotent_and_separate_from_profile(self):
        cmd = dict(requestId=str(uuid4()), text="Estudar uma combinação inédita", expectedRevision=0)
        first = journal.submit(self.root, cmd)
        self.assertEqual(first["system"], journal.submit(self.root, cmd)["system"])
        self.assertEqual(first["system"]["defaultMode"], "observe")
        self.assertEqual(first["system"]["authorization"], "none")
        self.assertNotIn("profile", first)
        with journal.session(self.root) as db:
            db.execute("UPDATE requests SET status='accepted',receipt=?", (json.dumps(dict(campaignId="c")),))
            db.execute("UPDATE request_targets SET resolved=?", (json.dumps(dict(venue="paper", accountId="w")),))
        q = dict(wallet="w", at=first["system"]["received"])
        self.assertEqual(system_view.research_origin(self.root, "c", q, None)["requestId"], cmd["requestId"])
        self.assertIsNone(system_view.research_origin(self.root, "c", dict(q, wallet="y"), None))
        self.assertIsNone(system_view.research_origin(self.root, "other", q, None))
        with self.assertRaises(journal.ResearchError):
            journal.submit(self.root, dict(cmd, system={"defaultMode": "live"}))

    def test_previous_journal_execution_binding_is_independent_of_system_intent(self):
        ident = str(uuid4())
        journal.submit(self.root, dict(requestId=ident, text="Pesquisa", expectedRevision=0))
        with journal.session(self.root) as db:
            db.execute("DROP TABLE system_intent")
        self.assertEqual(journal.execution_binding(self.root, ident)["status"], "received")

    def test_shared_catalog_closed_daily_incremental_and_funding(self):
        end = NOW // ctx.DAY * ctx.DAY
        candles = [market_row(native_candle(end - n * ctx.DAY, minutes=1440)) for n in range(31, -1, -1)]
        http = FixtureOpener({"1d": candles}, [funding_row(end - 1000)])
        catalog = dict(offset=0, total=1, items=[dict(
            venue="bybit", product="perpetuals", symbol="BTCUSDT", quoteAsset="USDT", active=True,
            capabilities=dict(historicalOhlcv=True, funding=True), timeframes=[dict(id="1d")])])
        requests = []

        def get(url, *, timeout):
            requests.append(url)
            if ctx.CATALOG in url:
                return io.BytesIO(json.dumps(catalog).encode())
            return http.open(url, timeout=timeout)

        status = dict(items=[dict(ref=dict(source="BTCUSDT"))])
        self.assertEqual(ctx.universe(self.root), {"BTCUSDT"})
        with patch.object(ctx, "tunnel_opener") as transport:
            transport.return_value.open.side_effect = get
            ctx.sync(self.root, ORIGIN, NOW)
            ctx.sync(self.root, ORIGIN, NOW)
            self.assertEqual(len(requests), 3)
            result = ctx.context(self.root, status, NOW)
            self.assertEqual(result["state"], "ready")
            self.assertEqual(result["rows"][0]["funding"], .00025)
            self.assertEqual(result["rows"][0]["event"], end - 1000)
            self.assertEqual(ctx.context(self.root, status, NOW - 1)["rows"], [])
            self.assertEqual(len(ctx.series(self.root, "BTCUSDT", 1440, end - 31 * ctx.DAY, end)), 31)
            with patch.object(ctx, "clock", return_value=NOW + ctx.DAY):
                ctx.sync(self.root, ORIGIN, NOW + ctx.DAY)
            self.assertEqual([call[-1] for call in http.calls if call[1] == "1d"], [400, 2])
            (self.root / "syfra-power.json").write_text('{"phase":"off"}')
            ctx.sync(self.root, ORIGIN, NOW + 2 * ctx.DAY)
            self.assertEqual(len(requests), 6)  # includes the next catalog revision
            self.assertEqual(ctx.series(self.root, "BTCUSDT", 1440, 0, NOW), [])

    def test_venue_clock_replay_and_fallback(self):
        q = dict(scope="bybit/mainnet/a", view="bars", symbol="BTCUSDT", since=0, end=900000,
                 minutes=15, at=NOW, wallet="default")
        data = [[0, 2, 3, 1, 2]]
        with (patch.object(ctx, "series", return_value=data) as remote,
              patch.object(system_market, "candles", return_value=data) as native):
            self.assertIn("OMEX", system_market.market(self.root, q)["source"])
            native.assert_not_called()
            remote.side_effect = ValueError("wrong symbol")
            self.assertNotIn("OMEX", system_market.market(self.root, q)["source"])
            for scope in ("bybit/testnet/a", "bingx/mainnet/a", "bingx/vst/a"):
                system_market.market(self.root, dict(q, scope=scope))
                self.assertEqual(native.call_args.args[:2], tuple(scope.split("/")[:2]))
            folder = self.root / "monitor"
            folder.mkdir()
            (folder / "status.json").write_text(json.dumps(dict(mode="paper", venue="Bybit Linear")))
            self.assertEqual(system_market.market(self.root, dict(q, scope="paper", replay=True))["bars"], [])
            self.assertEqual(remote.call_count, 2)

    def test_reject_foreign_catalog_and_backoff(self):
        with patch.object(ctx, "tunnel_opener") as transport:
            transport.return_value.open.return_value = io.BytesIO(
                b'{"items":[{"symbol":"BTCUSDT","venue":"foreign"}],"total":1,"offset":0}')
            ctx.sync(self.root, ORIGIN, NOW)
            ctx.sync(self.root, ORIGIN, NOW + 20000)
            self.assertEqual(transport.return_value.open.call_count, 1)
            with closing(ctx.reader(self.root, ORIGIN)) as db:
                self.assertEqual(ctx.cached(db, "", "catalog")[2], {})

    def test_paper_t0_no_backdating_or_lookahead(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE trades(value TEXT)")
        state = dict(positions={}, funding=[], cash="100", pending_entries={"XUSDT": {}})
        spec = dict(SPEC, max_positions=1)
        key = h.paper_scope("default"), "c"
        h.paper_checkpoint(db, "default", T, [spec, B], {}, "c", state, "100")
        report = h.report(db, key[0], T)
        evidence = system_view.Book(T + 1000, 0, 0)
        self.assertNotIn("since", shadow_portfolio.fixed_forward(db, key[0], report, evidence))
        state["pending_entries"] = {}
        h.paper_checkpoint(db, "default", T + 1, [spec, B], {}, "c", state, "100")
        db.execute("UPDATE health_state SET body=json_set(body,'$.state','Suspended') WHERE strategy='x'")
        signal = dict(bar_end=T + 100, side="long", receipts={"long": {"id": "one"}})
        self.assertIsNone(h.paper_veto(db, "default", spec, signal, T + 101, "select"))
        evidence.trades = [dict(id="1", campaign="c", strategy="x", symbol="XUSDT", opened=T + 102,
                                origin="monitor", closed=T + 500, net=-4.2, fee=.1, funding=-.1, side="long")]
        evidence.receipts = {"1": "one"}
        summary = shadow_portfolio.fixed_forward(db, key[0], report, evidence)
        self.assertEqual(summary["since"], T + 1)
        self.assertEqual((summary["original"]["equity"], summary["delta"]["equity"]), (95.8, 4.2))
        self.assertEqual(summary["shadow"]["dd"], 0)
        evidence.trades[0]["funding"] = None
        self.assertNotIn("delta", shadow_portfolio.fixed_forward(db, key[0], report, evidence))
        evidence.receipts = {}
        self.assertIn("Unmatched", shadow_portfolio.fixed_forward(db, key[0], report, evidence)["issue"])


class Live(unittest.TestCase):
    setUp = test_observe.Observer.setUp

    def test_both_destinations_scope_baseline_and_dedicated_heartbeat(self):
        for venue, env in (("bingx", "vst"), ("bingx", "mainnet"), ("bybit", "mainnet"), ("bybit", "testnet")):
            with self.subTest(venue=venue, env=env):
                config = dict(id="a", venue=venue, environment=env, _dedicatedBybit=venue == "bybit")
                snap = dict(accountId="bound", positions=[], openOrders=[], equity="100", available="100")
                self.db.execute("UPDATE accounts SET venue=?,env=?,policy=?,snapshot=?",
                                (venue, env, json.dumps(settings()), json.dumps(snap)))
                acct = self.db.execute("SELECT * FROM accounts").fetchone()
                from execution.store import account_binding
                self.db.execute("INSERT OR REPLACE INTO balance_allocations VALUES('a',?,'20','80')",
                                (account_binding(acct),))
                h.live_checkpoint(self.db, acct, self.root / "factory.json", T)
                key = observe.binding(self.live, acct)
                target = dict(config, accountId="a")
                if venue == "bybit":
                    self.db.execute("DELETE FROM account_runtime_worker")
                    self.assertEqual(observe.collect(self.root, self.live, target, key, T), "paused")
                    publish_account_heartbeat(self.db, config, T)
                self.assertEqual(observe.collect(self.root, self.live, target, key, T), "native")
                with (patch("execution.store.worker_accounts", return_value={"a": config}),
                      patch("research.account_runtime.runtime_root", return_value=self.root)):
                    self.assertEqual(service.subscriptions(self.root, self.live, dedicated=venue == "bybit")["a"][-1], key)
                q = dict(scope=f"{venue}/{env}/a", view="book", at=T + 90, since=0, today=0)
                health = system_view.read(self.root, self.live, q)["health"]
                self.assertEqual(health["fixed"]["since"], T)
                self.assertEqual(health["fixed"]["initial"], 80)
                self.assertEqual(health["fixed"]["authorization"], "none")
                self.assertEqual(health["risk"]["mode"], "observe")
                self.assertEqual(health["items"][0]["symbol"], "BTCUSDT" if venue == "bybit" else "BTC-USDT")
                self.assertFalse(self.db.execute("SELECT count(*) FROM orders").fetchone()[0])

    def test_bybit_depth_requires_reference_and_preserves_bingx_semantics(self):
        base = dict(initial(), venue="bybit")
        row = opportunity(symbol="BTCUSDT")
        row["conditions"]["instrument"]["maxMarketQty"] = "100"
        self.assertIn("reference", shadow_study.paired(base, [row], T + 110)["issue"])
        row["book"] = row["referenceBook"] = book("bybit", row["at"], "99", "100")
        result = shadow_study.paired(base, [row, close(row)], T + 300)
        self.assertNotIn("issue", result)
        self.assertEqual(result["delta"]["equity"], 0)
        foreign = dict(row, referenceBook=dict(row["book"], receivedAt=T + 101))
        self.assertIn("reference", shadow_study.paired(base, [foreign], T + 110)["issue"])
        row = opportunity()
        self.assertEqual(shadow_study.paired(initial(), [row, close(row)], T + 300)["delta"]["equity"], 0)

    def test_automatic_trace_never_crosses_account_or_campaign(self):
        sink = health_capture.Capture(self.live, self.key, observe.DIRECTORY)
        with patch.dict(health_capture.AUTO, {"a": sink}):
            @health_capture.traced
            def decide(db, account, seq, event):
                return seq
            event = receipt(T, "long", 8)
            acct = dict(self.account, policy=json.dumps(settings()))
            for change in (dict(id="b"), dict(uid="other"), dict(campaign="other"), dict(env="mainnet")):
                self.assertEqual(decide(None, dict(acct, **change), 1, event), 1)
            self.assertEqual(sink.queue.qsize(), 0)
            self.assertEqual(decide(None, acct, 2, event), 2)
            self.assertEqual(sink.queue.qsize(), 2)

    def test_bybit_dedicated_paired_capture_through_native_exit(self):
        from execution import health_projection
        from execution.store import account_binding
        from execution.tests.test_replay import BAR

        snap = dict(accountId="bound", positions=[], openOrders=[], equity="120", available="120")
        self.db.execute("UPDATE accounts SET venue='bybit',env='testnet',policy=?,snapshot=?",
                        (h.encode(settings()), h.encode(snap)))
        a = self.db.execute("SELECT * FROM accounts").fetchone()
        self.db.execute("INSERT INTO balance_allocations VALUES('a',?,'20','100')", (account_binding(a),))
        target = dict(venue="bybit", environment="testnet", accountId="a", _dedicatedBybit=True)
        key = observe.binding(self.live, a)
        publish_account_heartbeat(self.db, dict(target, id="a"), T)
        health_capture.private_dir(observe.DIRECTORY)
        health_capture.write_status(service.path(key, "writer.json"), dict(binding=key, at=T, running=True))
        h.live_checkpoint(self.db, a, self.root / "factory.json", T)
        self.assertEqual(service.sample(self.root, self.live, target, key, T, True, True), "native-sidecar")
        test_observe.Observer.signal(self)
        self.db.execute("UPDATE decisions SET reason='entry dispatched'")
        sink = health_capture.Capture(self.live, key, observe.DIRECTORY)
        sink.clock = lambda: T + 110
        with patch.dict(health_capture.AUTO, {"a": sink}):
            @health_capture.traced
            def dispatch(db, acct, seq, event):
                terms = opportunity(symbol="BTCUSDT")["conditions"]
                terms["instrument"]["maxMarketQty"] = "10"
                health_capture.stage("conditions", **terms)
                depth = book("bybit", T + 111, "99", "100")
                health_capture.books(1, depth, depth)
                health_capture.stage("check", atDecision=T + 115)
            dispatch(self.db, a, 1, receipt(T, "long", 8))
        with closing(health_capture.database(sink.path)) as db, db:
            for item in sink.queue.queue:
                health_capture.record(db, *item)
        service.sample(self.root, self.live, target, key, T + 200, True, True)

        def public(venue, env, path, **params):
            self.assertEqual((venue, env, params["symbol"]), ("bybit", "testnet", "BTCUSDT"))
            if path.endswith("orderbook"):
                return dict(s="BTCUSDT", b=[["110", "5"]], a=[["111", "5"]], ts=t)
            if path.endswith("funding/history"):
                return dict(category="linear", list=[])
            return dict(category="linear", _responseTime=t,
                        list=[dict(symbol="BTCUSDT", markPrice="109", nextFundingTime=T + 17 * BAR)])

        for t in [T + 1000, T + 2000, T + 3000, *range(T + 31000, T + 8 * BAR, 60000), T + 8 * BAR]:
            service.passive_tick(key, "testnet", lambda: t, public, venue="bybit")
        self.db.execute("UPDATE accounts SET reconciled=?", (t + 20,))
        h.live_checkpoint(self.db, a, self.root / "factory.json", t + 20)
        service.sample(self.root, self.live, target, key, t + 20, True, True)
        report = health_projection.project(key, t + 20)
        self.assertEqual(report["coverage"]["exitsCovered"], 1)
        self.assertEqual(report["original"]["trades"], 1, report.get("issue"))
        self.assertEqual(report["delta"]["equity"], 0)
