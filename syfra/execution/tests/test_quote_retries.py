import json
import unittest
from unittest.mock import patch

from execution import engine, quote_retries
from execution.research_binding import ResearchPaused
from execution.signal_outcomes import live_outcomes
from execution.store import open_ledger
from execution.tests import test_bybit_monitor_market, test_engine


class QuoteRetryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(test_engine.CFG, venue="bybit", environment="mainnet"))
        self.sim = test_engine.EngineTest()
        self.sim.setUp()
        self.addCleanup(self.sim.doCleanups)
        self.venue = self.sim.v = test_bybit_monitor_market.MarketVenue(lambda: self.sim.t)
        self.sim.connect_arm()
        self.bar = 100 * test_engine.BAR
        self.enterContext(patch("execution.engine.time.sleep"))

    def enqueue(self):
        sim = self.sim
        sim.add_signal()
        self.expiry = self.bar + 120_001
        with sim.src:
            sim.src.execute("""UPDATE live_signal_events SET payload=json_set(payload,
                '$.entry_window_seconds',120,'$.valid_until_ms',?,'$.available_at_ms',?)""",
                            (self.expiry, self.bar + 12_326))
        sim.t = self.bar + 19_326
        sim.beat()
        self.venue.stale = True
        with patch.object(self.venue, "monitor_top_book", side_effect=self.venue.book):
            view = sim.cycle()
        self.venue.stale = False
        self.assertIsNone(view["error"])
        self.assertEqual(view["orders"], [])
        self.assertEqual(view["activity"][0]["reason"], quote_retries.WAITING)
        row = sim.db.execute("SELECT seq,expires FROM bybit_quote_retries").fetchone()
        self.assertEqual(tuple(row), (1, self.expiry))
        self.assertEqual(sim.db.execute("SELECT cursor FROM accounts WHERE id='desk'").fetchone()[0], 1)
        receipt = json.loads(sim.src.execute("SELECT payload FROM live_signal_events WHERE seq=1").fetchone()[0])
        self.assertEqual(live_outcomes(sim.db, 1, "bybit", "desk", "first", "BTCUSDT", self.bar, "long",
                                       receipt["entry_receipt_id"])[0]["status"], "awaiting_quote")

    def assert_retired(self):
        self.assertEqual(self.sim.db.execute("SELECT count(*) FROM bybit_quote_retries").fetchone()[0], 0)

    def test_reopens_ledger_and_dispatches_once_with_original_deadline(self):
        self.enqueue()
        sim = self.sim
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        sim.t = self.expiry - 1
        sim.beat()
        self.assertEqual(sim.cycle()["activity"][0]["reason"], "entry dispatched")
        self.assert_retired()
        self.assertEqual(self.venue.entry_expiries, [self.expiry])
        sim.cycle()
        self.assertEqual(len(self.venue.calls), 1)

    def test_expired_retry_becomes_final_even_when_reconciliation_fails(self):
        self.enqueue()
        sim = self.sim
        old_id = sim.db.execute("SELECT rowid FROM decisions").fetchone()[0]
        sim.t = self.expiry
        sim.beat()
        with patch.object(self.venue, "account", side_effect=ValueError("unavailable")):
            sim.cycle()
        reason, final_id = sim.db.execute("SELECT reason,rowid FROM decisions").fetchone()
        self.assertEqual(reason, quote_retries.EXPIRED)
        self.assertGreater(final_id, old_id)
        self.assert_retired()
        sim.cycle()
        self.assertEqual(self.venue.calls, [])

    def test_new_receipt_goes_first_and_real_admission_denial_is_final(self):
        self.enqueue()
        sim = self.sim
        self.venue.listed["ETHUSDT"] = "ETHUSDT"
        sim.add_signal(symbol="ETHUSDT")
        with sim.src:
            sim.src.execute("""UPDATE live_signal_events SET payload=json_set(payload,
                '$.entry_receipt_id','eth-receipt') WHERE seq=2""")
        sim.t = self.bar + 24_000
        sim.beat()
        read = self.venue.book

        def book(symbol):
            levels = read(symbol)
            if symbol == "BTCUSDT":
                levels["asks"] = [("115", "10")]
            return levels

        with patch.object(self.venue, "book", side_effect=book) as books:
            sim.cycle()
        self.assertEqual([call.args[0] for call in books.call_args_list], ["ETHUSDT", "BTCUSDT"])
        self.assertEqual([call[0] for call in self.venue.calls], ["ETHUSDT"])
        self.assertIn("bid/ask spread exceeds limit",
                      sim.db.execute("SELECT reason FROM decisions WHERE seq=1").fetchone()[0])
        self.assert_retired()
        sim.cycle()
        self.assertEqual(len(self.venue.calls), 1)

    def test_disarm_rearm_between_cycles_does_not_revive_original_receipt(self):
        self.enqueue()
        self.sim.db.execute("UPDATE accounts SET mode='observe' WHERE id='desk'")
        self.sim.db.execute("UPDATE accounts SET mode='live' WHERE id='desk'")
        self.assertEqual(self.sim.cycle()["activity"][0]["reason"], quote_retries.REVOKED)
        self.assert_retired()
        self.assertEqual(self.venue.calls, [])

    def test_reauthorization_while_reading_books_cancels_retry_reservation(self):
        self.enqueue()
        read = self.venue.book

        def change_subscription(symbol):
            for mode in ("observe", "live"):
                self.sim.db.execute("UPDATE accounts SET mode=? WHERE id='desk'", (mode,))
            return read(symbol)

        with patch.object(self.venue, "book", side_effect=change_subscription):
            view = self.sim.cycle()
        self.assertEqual(view["activity"][0]["reason"], quote_retries.REVOKED)
        self.assertEqual(view["orders"], [])
        self.assert_retired()
        self.assertEqual(self.venue.calls, [])

    def test_paused_campaign_retires_work_before_resume(self):
        self.enqueue()
        with patch("execution.engine.bound_selection", side_effect=ResearchPaused("paused")):
            view = self.sim.cycle()
        self.assertIn("Resume the research campaign", view["activity"][0]["reason"])
        self.assert_retired()
        self.sim.cycle()
        self.assertEqual(self.venue.calls, [])

    def test_ambiguous_dispatch_consumes_pending_retry(self):
        self.enqueue()
        self.venue.fail_after_send = True
        view = self.sim.cycle()
        self.assert_retired()
        self.assertEqual(view["orders"][0]["status"], "unknown")
        self.sim.cycle()
        self.assertEqual(len(self.venue.calls), 1)

    def test_quote_expiring_before_commit_rolls_back_and_can_be_repriced(self):
        self.enqueue()
        original_quote = engine.quote

        def quote(book, at, max_age, *, source=None):
            if self.sim.db.execute("SELECT 1 FROM orders WHERE status='dispatching'").fetchone():
                raise engine.QuoteTimingError("Stale market quote.")
            return original_quote(book, at, max_age, source=source)

        with (patch("execution.engine.quote", side_effect=quote),
              patch.object(self.venue, "monitor_top_book", side_effect=self.venue.book)):
            view = self.sim.cycle()
        self.assertEqual(view["orders"], [])
        self.assertEqual(view["activity"][0]["reason"], quote_retries.WAITING)
        self.assertEqual(self.venue.calls, [])
        view = self.sim.cycle()
        self.assert_retired()
        self.assertEqual(view["activity"][0]["reason"], "entry dispatched")
        self.sim.cycle()
        self.assertEqual(len(self.venue.calls), 1)


class BingXDepthRetryTests(unittest.TestCase):
    """No exchange, service or persisted user configuration participates in these cycles."""

    def setUp(self):
        self.sim = sim = test_engine.EngineTest()
        sim.setUp()
        self.addCleanup(sim.doCleanups)
        self.v = sim.v
        self.v.listed.update(ETHUSDT="ETH-USDT", SOLUSDT="SOL-USDT")
        sim.connect_arm()
        sim.db.execute("""UPDATE accounts SET policy=json_set(policy,'$.bingxEntryMode','market',
                       '$.maxSlippageBps','2','$.bingxEntrySpreadCapBps','15')""")
        self.bar = 100 * test_engine.BAR
        self.thin = {"BTC-USDT"}
        self.read = self.v.book
        self.book = self.enterContext(patch.object(self.v, "book", side_effect=self.levels))
        self.sleep = self.enterContext(patch("execution.engine.time.sleep", side_effect=AssertionError("inline wait")))

    def levels(self, sym):
        book = self.read(sym)
        if sym in self.thin:
            # A large amount just beyond the 2 bps bound must not be used.
            book.update(bids=[("100", ".1"), ("99.97", "500")],
                        asks=[("100.05", ".2"), ("100.08", "500")])
        return book

    def signal(self, symbol="BTCUSDT", side="short"):
        self.sim.add_signal(symbol=symbol, side=side)
        with self.sim.src:
            self.sim.src.execute("""UPDATE live_signal_events SET payload=json_set(payload,
                '$.entry_receipt_id',?,'$.entry_window_seconds',120,'$.valid_until_ms',?,'$.available_at_ms',?)
                WHERE seq=(SELECT max(seq) FROM live_signal_events)""", (symbol, self.bar + 120001, self.bar + 2116))

    def cycle(self, elapsed, *, listen=False):
        sim = self.sim
        sim.t = self.bar + elapsed
        sim.beat()
        if not listen:
            return sim.cycle()
        engine.cycle_account(sim.db, test_engine.CFG, sim.path, sim.factory, sim.adapter,
                             lambda: sim.t, wait_for_signals=True)
        return engine.projection(sim.db, {"desk": test_engine.CFG})["accounts"][0]

    def outcome(self):
        return live_outcomes(self.sim.db, 1, "bingx", "desk", "first", "BTCUSDT",
                             self.bar, "short", "BTCUSDT")[0]

    def enqueue(self):
        self.signal()
        view = self.cycle(6396, listen=True)
        self.assertIsNone(view["error"])
        self.assertEqual(view["activity"][0]["reason"], quote_retries.WAITING_DEPTH)
        self.assertEqual(self.v.calls, [])
        self.assertEqual(view["orders"], [])
        self.assertEqual(self.sim.db.execute("SELECT cursor FROM accounts").fetchone()[0], 1)
        self.assertEqual(self.book.call_count, 1)
        self.sleep.assert_not_called()

    def test_market_short_recovers_at_last_millisecond_after_restart_with_new_terms(self):
        self.enqueue()
        outcome = self.outcome()
        self.assertEqual(outcome["status"], "awaiting_depth")
        self.assertEqual(outcome["strategyId"], "BTCUSDT:t16")
        self.assertIn("0.1 de 0.999", outcome["depthNote"])
        self.assertIn("99.98 USDT", outcome["depthNote"])
        self.assertEqual(outcome["entryDeadlineMs"], self.bar + 120001)
        sim = self.sim
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        self.book.side_effect = lambda sym: {**self.read(sym), "bids": [("200", ".1"), ("199.96", ".399")],
                                             "asks": [("200.02", "5")]}
        with patch.object(self.v, "place", wraps=self.v.place) as post:
            view = self.cycle(120000)
            self.assertEqual(view["activity"][0]["reason"], "entry dispatched")
            self.assertEqual(post.call_args.kwargs["entry_expires_at"], self.bar + 120001)
        self.assertEqual(self.v.calls[0][1:4], ("sell", engine.D(".499"), None))
        self.assertLess(engine.D(view["activity"][0]["spreadBps"]), 2)
        self.assertEqual(self.outcome()["status"], "pending")
        self.assertIn("0.1 de 0.999", self.outcome()["depthNote"])
        self.cycle(121000)
        self.assertEqual(len(self.v.calls), 1)
        self.assertIsNone(sim.db.execute("SELECT 1 FROM bybit_quote_retries").fetchone())

    def test_expiry_is_terminal_even_without_reconciliation(self):
        self.enqueue()
        self.cycle(7000)
        self.assertEqual(self.book.call_count, 1)
        self.cycle(8396)
        self.assertEqual(self.book.call_count, 2)
        self.thin.clear()
        with patch.object(self.v, "account", side_effect=ValueError("offline")):
            self.cycle(120001)
        self.assertEqual(self.outcome()["status"], "not_sent")
        self.assertIn("venceu", self.outcome()["message"])
        self.assertIn("insuficientes 2", self.outcome()["depthNote"])
        self.assertEqual(self.cycle(122000)["activity"][0]["reason"], quote_retries.DEPTH_EXPIRED)
        self.assertEqual(self.v.calls, [])
        self.assertEqual(self.book.call_count, 2)

    def test_thin_long_and_short_rotate_one_per_idle_cycle_and_leave_new_signals_first(self):
        self.thin.add("ETH-USDT")
        self.signal()
        self.signal("ETHUSDT", "long")
        self.cycle(6396, listen=True)
        self.assertEqual(self.book.call_count, 2)
        self.cycle(9000, listen=True)
        self.thin.remove("ETH-USDT")
        self.cycle(12000, listen=True)
        self.signal("SOLUSDT")
        self.cycle(15000)
        self.assertEqual([call.args[0] for call in self.book.call_args_list],
                         ["BTC-USDT", "ETH-USDT", "BTC-USDT", "ETH-USDT", "SOL-USDT"])
        self.assertEqual([call[:2] for call in self.v.calls], [("ETH-USDT", "buy"), ("SOL-USDT", "sell")])
        self.thin.clear()
        self.cycle(18000)
        self.assertIn("already reserved", self.outcome()["message"])
        self.assertEqual(len(self.v.calls), 2)
        self.sleep.assert_not_called()

    def test_same_batch_does_not_block_behind_thin_book(self):
        self.signal()
        self.signal("ETHUSDT")
        self.cycle(6396, listen=True)
        self.assertEqual([c[0] for c in self.v.calls], ["ETH-USDT"])
        self.assertEqual(self.outcome()["status"], "awaiting_depth")
        self.assertEqual(self.sim.db.execute("SELECT cursor FROM accounts").fetchone()[0], 2)
        self.sleep.assert_not_called()

    def test_publication_during_retry_wins_before_reservation(self):
        self.enqueue()
        self.thin.clear()

        def publish(sym):
            self.assertFalse(self.sim.db.in_transaction)
            now = self.sim.t
            if sym == "BTC-USDT":
                self.signal("ETHUSDT")
            self.sim.t = now
            self.sim.beat()
            return self.read(sym)

        self.book.side_effect = publish
        self.cycle(9000)
        self.assertEqual(self.outcome()["status"], "awaiting_depth")
        self.assertEqual([c[0] for c in self.v.calls], ["ETH-USDT"])
        self.book.side_effect = self.read
        self.cycle(12000)
        self.cycle(15000)
        self.assertEqual([c[0] for c in self.v.calls], ["ETH-USDT", "BTC-USDT"])

    def test_manual_work_and_urgent_exit_chase_preempt_retry(self):
        self.enqueue()
        self.thin.clear()
        with patch("execution.ticket_dispatch.pending", side_effect=[False, True]):
            self.cycle(9000)
        with patch("execution.monitor_methods.urgent_exit_chase", return_value=True):
            self.cycle(12000)
        self.assertEqual(self.book.call_count, 1)
        self.assertEqual(self.outcome()["status"], "awaiting_depth")
        self.cycle(15000)
        self.assertEqual(len(self.v.calls), 1)

    def test_preexisting_position_gets_its_exit_before_retry(self):
        self.signal("ETHUSDT")
        first = self.cycle(6396)["orders"][0]
        self.v.fill(first["clientId"], engine.D(first["quantity"]), "filled")
        self.sim.db.execute("UPDATE orders SET due=? WHERE client_id=?", (self.bar + 15000, first["clientId"]))
        self.signal()
        self.cycle(8000)
        self.thin.clear()
        self.cycle(12000)
        self.assertEqual(len(self.v.calls), 1)
        self.cycle(15000)
        self.assertEqual((self.v.calls[1][0], self.v.calls[1][-1]), ("ETH-USDT", True))
        self.assertEqual(len(self.v.calls), 2)

    def test_stale_book_on_retry_yields_without_sleep_and_spread_veto_stays_final(self):
        self.enqueue()
        self.v.stale = True
        self.cycle(9000)
        self.assertEqual(self.book.call_count, 2)
        self.sleep.assert_not_called()
        self.assertEqual(self.outcome()["status"], "awaiting_depth")
        self.v.stale = False
        self.book.side_effect = lambda sym: {**self.read(sym), "asks": [("100.2", "50")]}
        self.cycle(12000)
        self.assertIn("spread exceeds", self.outcome()["message"])
        self.book.side_effect = self.read
        self.cycle(15000)
        self.assertEqual(self.v.calls, [])
        self.assertEqual(self.book.call_count, 3)

    def test_rearm_during_recheck_cannot_commit_an_intent(self):
        self.enqueue()

        def revoke(sym):
            for mode in ("observe", "live"):
                self.sim.db.execute("UPDATE accounts SET mode=?", (mode,))
            return self.read(sym)

        self.book.side_effect = revoke
        view = self.cycle(9000)
        self.assertEqual(view["activity"][0]["reason"], quote_retries.REVOKED)
        self.assertEqual(view["orders"], [])
        self.cycle(12000)
        self.assertEqual(self.v.calls, [])

    def test_paused_campaign_cannot_resurrect_pending_signal(self):
        self.enqueue()
        with patch("execution.engine.bound_selection", side_effect=ResearchPaused("paused")):
            view = self.cycle(9000)
        self.assertIn("Resume the research campaign", view["activity"][0]["reason"])
        self.thin.clear()
        self.cycle(12000)
        self.assertEqual(self.v.calls, [])

    def test_ambiguous_post_never_requeues(self):
        self.enqueue()
        self.thin.clear()
        self.v.fail_after_send = True
        view = self.cycle(9000)
        self.assertEqual(view["orders"][0]["status"], "unknown")
        self.assertIsNone(self.sim.db.execute("SELECT 1 FROM bybit_quote_retries").fetchone())
        self.cycle(12000)
        self.assertEqual(len(self.v.calls), 1)

    def test_v6_short_preserves_winner_deadline_and_rechecks_side_leverage_per_slot(self):
        from research.validation import V6_PRESET

        sim = self.sim
        campaign = V6_PRESET + "-fixture"
        sim.factory.write_text(sim.factory.read_text().replace('"first"', json.dumps(campaign)))
        sim.db.execute("""UPDATE accounts SET campaign=?,policy=json_set(policy,
                       '$.budgetUsdt','100','$.orderCapUsdt','5','$.maxPositions',20,
                       '$.positionSizing','margin_per_slot','$.maxLeverage','10','$.useVenueLeverage',json('true'))""",
                       (campaign,))
        sim.db.execute("UPDATE balance_allocations SET monitor='100'")
        sim.db.execute("UPDATE policy_subscriptions SET policy_ref=?", (sim.policy_ref(),))
        self.signal()
        event = json.loads(sim.src.execute("SELECT payload FROM live_signal_events").fetchone()[0])
        event.update(campaign_id=campaign, rule_version=V6_PRESET, execution_venue="bingx")
        for spec in event["eligible_strategies"]:
            spec.update(strategy_id="BTCUSDT:wick_sweep_v6a_t" + str(spec["hold_bars"]), rule_version=V6_PRESET)
        with sim.src:
            sim.src.execute("UPDATE live_signal_events SET payload=?", (json.dumps(event),))
        self.v.leverage = {"short": engine.D(5), "long": engine.D(10)}
        view = self.cycle(6396)
        self.assertIsNone(view["error"])
        self.assertEqual(view["activity"][0]["reason"], quote_retries.WAITING_DEPTH)
        self.assertEqual(view["activity"][0]["strategyId"], "BTCUSDT:wick_sweep_v6a_t16")
        self.assertIsNone(sim.db.execute("SELECT * FROM monitor_margin_entries").fetchone())
        self.v.leverage["short"] = engine.D(4)
        self.thin.clear()
        view = self.cycle(8396)
        self.assertEqual(view["activity"][0]["reason"], "entry dispatched")
        order = view["orders"][0]
        self.assertEqual((order["strategyId"], order["exitDueMs"]),
                         ("BTCUSDT:wick_sweep_v6a_t16", self.bar + 16 * test_engine.BAR))
        row = sim.db.execute("SELECT leverage,reserved FROM orders JOIN monitor_margin_entries USING(client_id)").fetchone()
        self.assertEqual(engine.D(row["leverage"]), 4)
        self.assertLessEqual(engine.D(row["reserved"]), 5)
        self.assertEqual(len(self.v.calls), 1)

    def test_duplicate_publication_neither_takes_two_turns_nor_duplicates_a_post(self):
        self.signal()
        self.signal()
        self.cycle(6396)
        self.assertEqual(self.book.call_count, 1)
        self.assertEqual(self.sim.db.execute("SELECT count(*) FROM bybit_quote_retries").fetchone()[0], 1)
        self.thin.clear()
        self.cycle(8396)
        self.cycle(10396)
        self.assertEqual(len(self.v.calls), 1)
        self.assertEqual(self.sim.db.execute("SELECT cursor FROM accounts").fetchone()[0], 2)

    def test_partial_fill_after_recheck_does_not_reopen_the_remainder(self):
        self.enqueue()
        self.thin.clear()
        order = self.cycle(9000)["orders"][0]
        self.v.fill(order["clientId"], engine.D(".2"), "cancelled")
        self.cycle(12000)
        self.cycle(15000)
        self.assertEqual(self.outcome()["status"], "partial")
        self.assertEqual(len(self.v.calls), 1)

    def test_other_account_cannot_take_or_expire_the_receipt(self):
        self.enqueue()
        db = self.sim.db
        db.execute("""INSERT INTO accounts(id,venue,env,alias,uid,mode,campaign,policy,boundary)
                      SELECT 'other',venue,env,'other','second',mode,campaign,policy,boundary FROM accounts""")
        other = db.execute("SELECT * FROM accounts WHERE id='other'").fetchone()
        self.assertIsNone(quote_retries.depth_candidate(db, other))
        quote_retries.retire(db, other, self.bar + 120001)
        self.assertEqual(self.outcome()["status"], "awaiting_depth")
        self.thin.clear()
        self.cycle(10396)
        self.assertEqual([r[0] for r in db.execute("SELECT account FROM orders")], ["desk"])
