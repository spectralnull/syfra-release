import gzip
import json
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import MagicMock, patch

import market
import paper
from strategy_rules import RULE_ID, SOURCE, bind_entries


class WalletTest(unittest.TestCase):
    def test_legacy_position_source_comes_from_its_original_spec(self):
        from paper import position_zone_source
        spec = {"rule_version": "zustmme.bybit.wick_mss_guard.v2",
                "source": "quantinsight.structure_flow/pivot_wick_mss_guard"}
        self.assertEqual(position_zone_source({"spec": spec}), "pivot_proxy")
        self.assertIsNone(position_zone_source({"spec": {**spec, "source": "unknown"}}))
        self.assertIsNone(position_zone_source({}))

    def test_lifecycle_debit_fees_and_persist_on_restart(self):
        db = sqlite3.connect(":memory:")
        st = paper.ledger(db)
        spec = dict(strategy_id="s", symbol="BTCUSDT", slippage_bps=2, fee_bps=5.5, tick_size="0.1",
                    hold_bars=8, quantity_step="0.001", fixed_quote_usdt=250,
                    minimum_quantity="0.001", minimum_notional_usdt=5)
        sig = {"side": "long", "bar_end": 0, "receipts":{"long":{"id":"test", "available_at":1, "valid_until":10000,"features":{"zone_source":"heatmap_estimated"}}}}
        q = dict(event=3000, at=3005, last="100", mark="100", next_funding=9999999999)
        self.assertTrue(paper.enter(db,st,spec,sig,q))
        self.assertFalse(paper.enter(db,st,spec,sig,q))
        pos = st["positions"]["BTCUSDT"]
        self.assertEqual(Decimal(pos["price"]), Decimal("100.1"))
        self.assertEqual(pos["zone_source"],"heatmap_estimated")
        paper.update_position(db,st,pos,{**q, "last":"105","at":8*market.STEP+100})
        paper.save(db,st)
        restored = paper.ledger(db)
        fills = paper.recent(db,"fills",5)
        self.assertEqual([f["action"] for f in fills],["close","open"])
        self.assertEqual(Decimal(restored["cash"]),1000 + sum(Decimal(f["pnl_usdt"]) for f in fills))
        self.assertEqual(restored["positions"],{})
        self.assertEqual(json.loads(db.execute("SELECT value FROM trades").fetchone()[0])["zone_source"], "heatmap_estimated")

    def test_paper_accepts_exact_pf_and_drawdown_and_current_campaign_only(self):
        catalog = "a"*64
        campaign = f"bybit-{catalog[:16]}-{RULE_ID}-pf12"
        snapshot = {"campaign_id":campaign, "profile":{"catalog_id":catalog,"rule_version":RULE_ID}}
        self.assertTrue(paper.matches_campaign(snapshot))
        self.assertFalse(paper.matches_campaign({**snapshot,"campaign_id": "previous"}))
        spec = dict(outcome="PASS", ledger_complete=True, rule_version=RULE_ID,
                    source=SOURCE, zone_source="pivot_proxy", campaign_id=campaign,
                    strategy_id="BTC-wick-8",symbol="BTCUSDT",strategy_def={"name":"test"},
                    hold_bars=8,tick_size=".1",quantity_step=".001",fixed_quote_usdt=250,fee_bps=5.5,slippage_bps=2,
                    net_gains_usdt="1.20000000000000000000000000001",net_losses_usdt="1",trades=3,
                    profit_factor="1.2",max_drawdown_fraction=[1,5])
        self.assertTrue(paper.approval(spec,campaign))
        for symbol in ("ETHUSDT", "XRPUSDT"):
            self.assertTrue(paper.approval({**spec,"symbol":symbol},campaign))
        self.assertFalse(paper.approval({k:v for k,v in spec.items() if k!="zone_source"},campaign))
        for overrides in (dict(net_gains_usdt="1.20"),dict(net_losses_usdt="0"),
                          dict(max_drawdown_fraction=[200001, 1000000]),dict(ledger_complete=False),
                          dict(campaign_id="other"),dict(rule_version="old"),
                          dict(symbol="BTCUSDT",zone_source="heatmap_estimated"),
                          dict(symbol="XRPUSDT",zone_source="heatmap_estimated"),
                          dict(source="quantinsight.structure_flow/pivot_wick_mss_guard")):
            with self.subTest(overrides=overrides):
                self.assertFalse(paper.approval({**spec,**overrides},campaign))

    def test_previous_campaign_position_managed_until_original_exit(self):
        db = sqlite3.connect(":memory:")
        st = paper.ledger(db)
        spec = dict(strategy_id="v1", symbol="BTCUSDT", slippage_bps=0, fee_bps=0, tick_size=".01",
                    hold_bars=8,quantity_step="1",fixed_quote_usdt=200,minimum_quantity=1,minimum_notional_usdt=1)
        sig = {"bar_end":0, "side":"long", "receipts":{"long":{"id":"old","available_at":0,"valid_until":3000}}}
        quote = {"event":2,"at":3,"last":"100","mark":"100","next_funding":market.STEP*16}
        self.assertTrue(paper.enter(db,st,spec,sig,quote))
        paper.save(db,st)
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        stale = {"campaign_id":"previous","approved":[dict(spec,profit_factor="2",outcome="PASS")]}
        (root/"factory.json").write_text(json.dumps(stale))
        feed = MagicMock()
        now = market.STEP*8+100
        with patch.object(paper,"milliseconds",return_value=now),patch.object(paper,"quote",return_value={
                **quote,"at":now,"last":"105","mark":"105"}):
            status = paper.cycle(db,feed,root)
        feed.signals.assert_not_called()
        self.assertEqual(status["approved_count"],0)
        self.assertEqual(status["positions"],[])
        self.assertEqual(status["equity_usdt"],1010)
        self.assertEqual(status["trades"][0]["strategy_id"],"v1")

    def test_pending_funding_on_closed_position_settles_once(self):
        db = sqlite3.connect(":memory:")
        st = paper.ledger(db)
        spec = dict(strategy_id="s", symbol="BTCUSDT", slippage_bps=0, fee_bps=0, tick_size=".01",
                    hold_bars=8, quantity_step="1", fixed_quote_usdt=200, minimum_quantity=1, minimum_notional_usdt=1)
        sig = {"side":"short","bar_end":0,"receipts":{"short":{"id":"r","available_at":1,"valid_until":999}}}
        q = {"event":5,"at":15,"last":"100","mark":"100","next_funding":1500}
        self.assertTrue(paper.enter(db,st,spec,sig,q))
        paper.update_position(db,st,st["positions"]["BTCUSDT"],{**q,"at":8*market.STEP+1,"next_funding":100*market.STEP})
        paper.save(db,st)
        self.assertEqual(len(st["funding"]),1)
        with patch.object(market,"public",return_value=({"list":[{"symbol":"BTCUSDT","fundingRateTimestamp":"1500"}]},None,None,None)), \
             patch.object(paper,"funding_record",return_value=(Decimal(".01"),Decimal(100))):
            paper.reconcile(st,db)
            paper.reconcile(st,db)
        self.assertEqual(Decimal(st["cash"]), Decimal(1002))
        stored = json.loads(db.execute("SELECT value FROM trades").fetchone()[0])
        self.assertEqual(Decimal(stored["funding_usdt"]),Decimal(2))
        self.assertEqual(len(paper.recent(db,"fills",20)),3)

    def test_observed_native_receipt_from_public_xrp_fixture(self):
        from mm_engine.strategy.ast import StrategyDef, SeriesNode, cmp_gt, const
        from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
        import quantinsight
        fixtures = Path(quantinsight.__file__).resolve().parents[2] / "tests/fixtures/structure_flow"
        with gzip.open(fixtures / "bybit_crypto_universe_20261127.json.gz","rt") as f:
            catalog = BybitUniverseSnapshot.from_dict(json.load(f))
        with gzip.open(fixtures / "bybit_xrpusdt_kline_20261127.json.gz","rt") as f:
            rows = sorted(json.load(f)["response"]["result"]["list"], key=lambda r:int(r[0]))
        end = (catalog.available_at_ms // market.STEP + 1) * market.STEP
        now = end + 1100
        db = sqlite3.connect(":memory:")
        feed = market.Feed(db)
        self.addCleanup(feed.close)
        feed.catalog = catalog
        member = catalog.contract_at("XRPUSDT",decision_at_ms=now,max_age_ms=market.DAY)
        # Replay the recorded prices at aligned synthetic receipt times only within this test.
        for index,row in enumerate(rows):
            opened = end - (len(rows)-index)*market.STEP
            db.execute("INSERT INTO observed_bars VALUES(?,?,?,?)",
                       ("XRPUSDT",opened,json.dumps([str(opened),*row[1:]]), opened+market.STEP+1000))
        yes = cmp_gt(SeriesNode(field="close"),const(0))
        spec = dict(symbol="XRPUSDT",tick_size=str(member.tick_size), quantity_step=str(member.quantity_step),
                    minimum_quantity=str(member.minimum_quantity),minimum_notional_usdt=str(member.minimum_notional),
                    strategy_def=bind_entries(StrategyDef(long_only=False,entry_long=yes,entry_short=yes)).model_dump(mode="json"))
        with patch.object(market,"milliseconds", return_value=now):
            sig = feed.signals(spec)
        self.assertEqual(sig["bar_end"],end)
        for side,r in sig["receipts"].items():
            self.assertIn(r["outcome"],("PASS","FAIL","UNAVAILABLE"))
            self.assertEqual(r["available_at"],now)
            self.assertTrue(r["id"])
            self.assertIn("wick_clusters", r["features"])
            self.assertEqual(r["features"]["required_zone_source"],"pivot_proxy")

    def test_btc_eth_and_alt_prepare_only_last_price_bars_once(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        feed = market.Feed(db)
        self.addCleanup(feed.close)
        from concurrent.futures import Future
        with patch.object(feed.pool, "submit", side_effect=lambda *a, **kw: Future()) as submit:
            feed.prepare(["BTCUSDT","ETHUSDT","XRPUSDT","BTCUSDT"])
            feed.prepare(["BTCUSDT"])
        self.assertEqual([c.args[:2] for c in submit.call_args_list],
                         [(feed.candles.fetch, s) for s in ("BTCUSDT","ETHUSDT","XRPUSDT")])
        self.assertTrue(all(c.args[2] % market.STEP == 0 and c.args[3] == 384 for c in submit.call_args_list))

    def test_completed_backfill_is_persisted_even_without_an_eligible_signal(self):
        from concurrent.futures import Future
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        feed = market.Feed(db)
        self.addCleanup(feed.close)
        end = 100 * market.STEP
        done, pending = Future(), Future()
        bar = [str(end - market.STEP), "100", "101", "99", "100", "40", "4000"]
        done.set_result(({"symbol":"BTCUSDT", "list":[bar]}, end+50, end+700, end+300))
        feed.requests.update(BTCUSDT=(end, done), ETHUSDT=(end, pending))
        with patch.object(market, "milliseconds", return_value=end+50_000), patch.object(feed.pool, "submit") as submit:
            feed.prepare(["ETHUSDT", "BTCUSDT"])
            submit.assert_not_called()
        self.assertEqual(list(feed.requests), ["ETHUSDT"])
        self.assertEqual(db.execute("select symbol,opened,received from observed_bars").fetchall(),
                         [("BTCUSDT",end-market.STEP,end+700)])

    def test_bybit_throttling_respects_response_headers(self):
        from io import BytesIO
        from urllib.error import HTTPError
        now = 100_000
        for status in (200, 429):
            with self.subTest(status=status):
                headers = {"Retry-After": "2", "X-Bapi-Limit-Reset-Timestamp": "103500"}
                body = BytesIO(b'{"retCode":10006}')
                body.headers = headers
                failure = HTTPError("https://example.invalid", status, "", headers, body) if status == 429 else None
                with patch.object(market, "urlopen", return_value=body, side_effect=failure), \
                     patch.object(market, "milliseconds", return_value=now), \
                     self.assertRaises(market.KlineRateLimit) as raised:
                    market.public("kline")
                self.assertEqual(raised.exception.delay, 3.5)

    def test_candle_requests_reuse_transport_and_release_it_on_stop(self):
        feed = market.CandleRequests()
        self.addCleanup(feed.close)
        now = 2 * market.STEP
        with patch.object(market.requests, "Session") as make_session, patch.object(market, "milliseconds", return_value=now):
            session = make_session.return_value
            response = session.get.return_value.__enter__.return_value
            response.is_redirect = False
            response.status_code = 200
            response.json.return_value = {"retCode": 0, "time": now, "result": {"category": "linear"}}
            for symbol in ("CVCUSDT", "BTCUSDT"):
                observed = feed.fetch(symbol, now, 2)
                self.assertEqual(observed[1:], (now, now, now))
                self.assertIn("symbol=" + symbol, session.get.call_args.args[0])
            make_session.assert_called_once()
            response.status_code = 429
            response.headers = {"Retry-After": "3"}
            with self.assertRaises(market.KlineRateLimit) as limited:
                feed.request("BTCUSDT", now, 2)
            self.assertEqual(limited.exception.delay, 3)
            feed.close()
            session.close.assert_called_once()
            with self.assertRaisesRegex(RuntimeError, "collection stopped"):
                feed.fetch("BTCUSDT", now, 2)

    def test_rate_limit_shared_by_symbols_and_attributed_to_the_correct_bar(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        clock = [100.0]
        cooldown_started = threading.Event()
        both_waiting = threading.Barrier(3)
        release = threading.Event()
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        feed = market.Feed(db)
        self.addCleanup(feed.close)
        end = market.STEP * 100
        def wait_for_reset(delay):
            cooldown_started.set()
            both_waiting.wait(3)
            if not release.wait(3):
                raise AssertionError("retry never released")
        throttle = market.KlineRateLimit({"Retry-After": "2"})
        with patch.object(market.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(feed.candles.closed, "wait", side_effect=wait_for_reset), \
             patch.object(market, "public", side_effect=[throttle, "ok", "ok"]) as fetch, \
             ThreadPoolExecutor(max_workers=2) as jobs:
            first = jobs.submit(feed.candles.fetch, "AAAUSDT", end, 2)
            self.assertTrue(cooldown_started.wait(3))
            second = jobs.submit(feed.candles.fetch, "BBBUSDT", end, 2)
            try:
                both_waiting.wait(3)
                self.assertEqual(fetch.call_count, 1)
                limited = fetch.call_args.kwargs["symbol"]
                waiting = "BBBUSDT" if limited == "AAAUSDT" else "AAAUSDT"
                for symbol, issue in [(limited, "bybit_kline_request_failed"),
                                      (waiting, "bybit_kline_deferred_by_rate_limit")]:
                    with patch.object(feed, "capture"), patch.object(market, "milliseconds", return_value=end+31_000):
                        receipt = feed.signals({"symbol":symbol, "campaign_id":"test"})["receipts"]["long"]
                    self.assertEqual(receipt["outcome"], "UNAVAILABLE")
                    self.assertEqual(receipt["reasons"], ["last_candle_unavailable_by_deadline", issue])
                    self.assertEqual("collection_error" in receipt["features"], symbol == limited)
                    self.assertIsNone(feed.candles.issue(symbol, end + market.STEP))
                clock[0] += 2
            finally:
                release.set()
            self.assertEqual([f.result(3) for f in (first, second)], ["ok", "ok"])
            self.assertEqual(fetch.call_count, 3)

    def test_receipt_admitted_after_another_bar_but_never_after_scheduled_exit(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        st = paper.ledger(db)
        spec = dict(strategy_id="s", symbol="BTCUSDT", tick_size=".1", quantity_step=".001",
                    hold_bars=2, entry_window_seconds=3600, fixed_quote_usdt=250, minimum_quantity=".001",
                    minimum_notional_usdt=5, slippage_bps=0, fee_bps=0)
        sig = dict(side="long", bar_end=0, receipts={"long": dict(id="receipt", available_at=1, valid_until=3_600_001)})
        quote = dict(last="100", mark="100", next_funding=99999999)
        reason = {}
        self.assertFalse(paper.enter(db, st, spec, sig, dict(quote, event=2*market.STEP, at=2*market.STEP), reason))
        self.assertEqual(reason["paper_entry_reason"], "scheduled_exit_reached")
        self.assertTrue(paper.enter(db, st, spec, sig, dict(quote, event=market.STEP + 1, at=market.STEP + 1)))

    def test_one_hour_window_allows_journal_warmup_after_candle_capture(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        feed = market.Feed(db)
        self.addCleanup(feed.close)
        symbol = "BTCUSDT"
        spec = {"symbol": symbol, "entry_window_seconds": 3600}
        db.execute("INSERT INTO observed_bars VALUES(?,?,?,?)", (symbol, 0, "[]", market.STEP))
        with patch.object(market, "milliseconds", return_value=market.STEP + 120_000), patch.object(feed, "advance_model") as warm:
            feed.requests[symbol] = (market.STEP, None)
            feed.warmup({symbol: spec})
            warm.assert_not_called()
            del feed.requests[symbol]
            feed.warmup({symbol: spec})
            warm.assert_called_once_with(spec, 0, limit=64)

    def test_previous_candle_error_is_not_published_on_the_next_close(self):
        from concurrent.futures import Future
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        feed = market.Feed(db)
        self.addCleanup(feed.close)
        end = 100 * market.STEP
        lost = Future()
        lost.set_exception(ValueError("previous request failed"))
        feed.requests["BTCUSDT"] = (end-market.STEP, lost)
        with patch.object(market, "milliseconds", return_value=end+31_000), \
             patch.object(feed.pool, "submit", return_value=Future()) as submit:
            sig = feed.signals({"symbol":"BTCUSDT", "campaign_id":"test"})
        submit.assert_called_once()
        self.assertEqual(sig["receipts"]["long"]["reasons"], ["last_candle_unavailable_by_deadline"])

    def test_last_received_after_deadline_cannot_authorize_either_side(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        feed = market.Feed(db)
        self.addCleanup(feed.close)
        end = 100 * market.STEP
        db.execute("insert into observed_bars values (?,?,?,?)",("BTCUSDT",end-market.STEP,"[]",end+30_001))
        with patch.object(market, "milliseconds", return_value=end+31_000):
            decision = feed.signals({"symbol":"BTCUSDT","campaign_id":"v5"})
        self.assertIsNone(decision["side"])
        for receipt in decision["receipts"].values():
            self.assertEqual(receipt["reasons"], ["last_candle_received_after_deadline"])
            self.assertEqual(receipt["features"]["bar_received_ms"], end+30_001)

    def test_monitor_starts_without_heatmap_or_derivative_collector(self):
        with TemporaryDirectory() as tmp, patch.dict("sys.modules", {"heatmap_inputs": None, "derivative_inputs": None}), \
                patch("sys.argv", ["paper.py","--state-dir",tmp,"--once"]), patch.object(market, "public") as fetch:
            paper.main()
            status = json.loads((Path(tmp) / "monitor/status.json").read_text())
            self.assertEqual(status["rule_version"], RULE_ID)
            self.assertEqual(status["errors"], [])
            self.assertFalse((Path(tmp) / "heatmaps").exists())
            fetch.assert_not_called()

    def test_unready_price_future_is_nonblocking_and_a_missed_close_has_a_receipt(self):
        from concurrent.futures import Future
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        feed = market.Feed(db)
        self.addCleanup(feed.close)
        spec = {"symbol":"BTCUSDT","campaign_id":"test-v5"}
        end = 100 * market.STEP
        feed.requests["BTCUSDT"] = (end, Future())
        with patch.object(market, "milliseconds", return_value=end+10):
            self.assertFalse(feed.capture("BTCUSDT"))
            with self.assertRaises(market.CapturePending):
                feed.signals(spec)
        with patch.object(market, "milliseconds", return_value=end+30_000):
            missed = feed.signals(spec)
        self.assertIsNone(missed["side"])
        self.assertEqual(missed["bar_end"],end)
        for receipt in missed["receipts"].values():
            self.assertEqual(receipt["outcome"],"UNAVAILABLE")
            self.assertEqual(receipt["reasons"],["last_candle_unavailable_by_deadline"])
            self.assertEqual(receipt["features"]["required_zone_source"],"pivot_proxy")


if __name__ == "__main__":
    unittest.main()
