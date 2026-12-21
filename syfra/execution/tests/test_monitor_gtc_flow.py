import unittest
from decimal import Decimal as D
from unittest.mock import patch

from execution import engine
from execution.allocation import bucket_room, exposure
from execution.campaign_policy import passive_chase_proposal
from execution.store import ExecutionError, open_ledger
from execution.tests import test_engine as fixtures, test_research_activation as research


class PassiveMonitorEntryTests(unittest.TestCase):
    def test_passive_prices_and_sizing_on_both_sides_do_not_need_taker_depth(self):
        at = 100_000
        inst = {"tick": D(".1"), "step": D(".01"), "minQty": D(".01"), "maxQty": None, "minNotional": D("1")}
        snap = {"available": D("40"), "takerFee": D(".001")}
        dest = {"time": at, "receivedAt": at, "bids": [(D("99.9"), D(".001"))],
                "asks": [(D("100"), D(".001"))]}
        policy = {**fixtures.POLICY, "maxSlippageBps": "2", "bingxEntrySpreadCapBps": "12"}
        for buying, initial, worst in ((True, "99.7", "100.0"), (False, "100.2", "99.9")):
            with self.subTest(buying=buying):
                self.assertEqual(engine.monitor_chase_prices(D("99.9"), D("100"), inst["tick"], buying, D(".0002")),
                                 (D(initial), D(worst)))
                qty, limit, reserved = engine.entry_terms(policy, inst, dest, None, snap, buying, at, D("33.33"),
                                                          execution_venue="bingx", passive_chase=True)
                self.assertEqual(limit, D(initial))
                self.assertLessEqual(reserved, D("33.33"))
                self.assertGreaterEqual(reserved, max(limit, D(worst)) * qty * D("1.002"))
                with self.assertRaisesRegex(ExecutionError, "Insufficient depth"):
                    engine.entry_terms(policy, inst, dest, None, snap, buying, at, D("33.33"), execution_venue="bingx")
                with self.assertRaisesRegex(ExecutionError, "spread exceeds limit"):
                    engine.entry_terms({**policy, "bingxEntrySpreadCapBps": "6"}, inst, dest, None, snap, buying,
                                       at, D("33.33"), execution_venue="bingx", passive_chase=True)

    def setUp(self):
        self.campaign = research.ResearchActivationTest()
        self.campaign.setUp()
        self.addCleanup(self.campaign.doCleanups)
        self.sim = self.campaign.sim

    def authorize(self):
        self.campaign.accept(text="Use spread máximo de 6 bps na BingX.")
        sim = self.sim
        proposal = engine.projection(sim.db, {"desk": self.campaign.config}, clock=lambda: sim.t,
                                     factory=sim.factory)["accounts"][0]["campaignPolicy"]
        self.campaign.arm(policyRef=passive_chase_proposal(proposal)["policyRef"])

    def test_authorized_gtc_keeps_the_price_and_stops_at_the_signal_deadline(self):
        sim = self.sim
        self.campaign.accept()
        proposal = engine.projection(sim.db, {"desk": self.campaign.config}, clock=lambda: sim.t,
                                     factory=sim.factory)["accounts"][0]["campaignPolicy"]
        self.campaign.arm(policyRef=proposal["gtcEntryRef"])
        sim.add_signal()
        state = sim.cycle()
        order, = state["orders"]
        self.assertEqual((order["timeInForce"], D(order["limitPrice"])), ("GTC", D(100)))
        sim.t += 4000
        sim.cycle()
        self.assertFalse(sim.v.cancellations)
        sim.t = sim.db.execute("SELECT expires FROM monitor_chase_plans").fetchone()[0]
        sim.cycle()
        self.assertEqual(len(sim.v.calls), 1)
        self.assertEqual(len(sim.v.cancellations), 1)

    def test_authorized_fok_is_distinct_from_ioc_and_does_not_start_chase(self):
        self.campaign.accept()
        sim = self.sim
        proposal = engine.projection(sim.db, {"desk": self.campaign.config}, clock=lambda: sim.t,
                                     factory=sim.factory)["accounts"][0]["campaignPolicy"]
        self.assertNotEqual(proposal["fokEntryRef"], proposal["policyRef"])
        self.campaign.arm(policyRef=proposal["fokEntryRef"])
        sim.add_signal()
        order, = sim.cycle()["orders"]
        self.assertEqual(order["timeInForce"], "FOK")
        self.assertEqual(sim.v.orders[order["clientId"]]["timeInForce"], "FOK")
        self.assertFalse(sim.db.execute("SELECT * FROM monitor_chase_plans").fetchall())

    def test_signal_posts_gtc_owned_by_monitor_and_real_fill_closes_at_campaign_exit(self):
        self.authorize()
        sim = self.sim
        sim.add_signal()
        with patch("execution.monitor_chase.time.sleep"):
            state = sim.cycle()
        self.assertIsNone(state["error"])
        order, = state["orders"]
        self.assertEqual((order["origin"], order["side"], order["timeInForce"]), ("monitor", "buy", "GTC"))
        self.assertEqual(D(order["limitPrice"]), D("99.8"))
        self.assertEqual(sim.v.orders[order["clientId"]]["timeInForce"], "GTC")
        self.assertEqual(state["manualTickets"], [])
        sim.v.fill(order["clientId"], D(order["quantity"]), "filled")
        opened = sim.cycle()
        self.assertEqual([(p["origin"], p["quantity"]) for p in opened["positions"]], [("monitor", order["quantity"])])
        sim.t = order["exitDueMs"]
        sim.beat()
        sim.cycle()
        symbol, side, qty, price, _, reduce_only = sim.v.calls[-1]
        self.assertEqual((symbol, side, qty, price, reduce_only), ("BTC-USDT", "sell", D(order["quantity"]), None, True))

    def test_too_late_for_passive_lifecycle_refuses_initial_order_without_creating_a_plan(self):
        self.authorize()
        sim = self.sim
        sim.add_signal(side="short")
        bar = 100 * fixtures.BAR
        with sim.src:
            sim.src.execute("""UPDATE live_signal_events SET payload=json_set(payload,
                '$.entry_window_seconds',30,'$.valid_until_ms',?)""", (bar + 30_001,))
        sim.t = bar + 29_500
        sim.beat()
        state = sim.cycle()
        self.assertFalse(sim.v.calls)
        self.assertFalse(state["orders"])
        self.assertFalse(sim.db.execute("SELECT 1 FROM monitor_chase_legs").fetchone())
        self.assertEqual(len(state["activity"]), 1)

    def test_pending_long_window_survives_restart_and_cannot_chase_past_the_strategy_exit(self):
        self.authorize()
        sim = self.sim
        sim.add_signal()
        bar = 100 * fixtures.BAR
        due = bar + 16 * fixtures.BAR
        sim.t = bar + fixtures.BAR + 50_000  # After the next close and outside the fast-poll interval.
        sim.beat()
        with sim.src:
            sim.src.execute("""UPDATE live_signal_events SET payload=json_set(payload,
                '$.entry_window_seconds',86400,'$.available_at_ms',?,'$.valid_until_ms',?)""",
                            (sim.t - 1, bar + 86_400_001))
        with patch("execution.monitor_chase.first_follow_up"):
            state = sim.cycle()
        self.assertIsNone(state["error"])
        self.assertEqual(state["orders"][0]["exitDueMs"], due)
        self.assertEqual(sim.db.execute("SELECT expires FROM monitor_chase_plans").fetchone()[0], due)
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        sim.t += 60_000
        sim.beat()
        with patch("execution.engine.backfill_archived") as archive, patch("execution.monitor_chase.advance"):
            state = sim.cycle()
            self.assertIsNone(state["error"])
            archive.assert_called_once()
        sim.t = due - 1000
        sim.beat()
        state = sim.cycle()
        self.assertIsNone(state["error"])
        self.assertEqual([o["status"] for o in state["orders"]], ["cancelled"])
        self.assertEqual(len(sim.v.calls), 1)

    def test_recovery_checks_native_uid_before_attempting_cancellation(self):
        self.authorize()
        sim = self.sim
        sim.add_signal()
        with patch("execution.monitor_chase.first_follow_up"):
            sim.cycle()
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        sim.t += 60_000
        snap = sim.v.account([])
        with patch.object(sim.v, "account", return_value={**snap, "accountId": "another-account"}):
            state = sim.cycle()
        self.assertIn("different account", state["error"])
        self.assertFalse(sim.v.cancellations)
        self.assertEqual(len(sim.v.calls), 1)
        sim.cycle()
        self.assertEqual(len(sim.v.cancellations), 1)

    def test_confirmed_cancel_keeps_funds_for_its_replacement(self):
        self.authorize()
        sim = self.sim
        sim.add_signal()
        with patch("execution.monitor_chase.first_follow_up"):
            sim.cycle()
        account = engine.account_for(sim.db, "desk")
        root, reserve = sim.db.execute("SELECT client_id,reserved FROM orders").fetchone()
        sim.v.cancel("BTC-USDT", root)
        engine.reconcile_orders(sim.db, "desk", sim.v)
        sim.db.execute("UPDATE monitor_chase_plans SET state='replacing',cancel_ack=1 WHERE root=?", (root,))
        snap = sim.v.account([])
        self.assertEqual(exposure(sim.db, "desk", snap)["monitor"], D(reserve))
        other = bucket_room(sim.db, account, snap, "monitor")
        own = bucket_room(sim.db, account, snap, "monitor", exclude_chase_root=root)
        self.assertEqual(own - other, D(reserve))
        sim.db.execute("UPDATE monitor_chase_plans SET state='done' WHERE root=?", (root,))
        self.assertEqual(exposure(sim.db, "desk", snap)["monitor"], 0)

    def test_only_a_confirmed_cancellation_refreshes_the_accounts_open_orders(self):
        self.authorize()
        sim = self.sim
        sim.add_signal()
        with patch("execution.monitor_chase.first_follow_up"):
            sim.cycle()
        with patch.object(sim.v, "account", wraps=sim.v.account) as reads:
            self.assertIsNone(sim.cycle()["error"])
            self.assertEqual(reads.call_count, 1)
            sim.t += 60_000
            sim.beat()
            reads.reset_mock()
            state = sim.cycle()
            self.assertIsNone(state["error"])
            self.assertEqual(reads.call_count, 2)
            self.assertEqual(state["orders"][0]["status"], "cancelled")

    def test_gtc_with_hidden_client_lookup_recovers_and_cancels_by_native_id(self):
        self.authorize()
        sim = self.sim
        sim.add_signal()
        with patch("execution.monitor_chase.first_follow_up"):
            order, = sim.cycle()["orders"]
        client = order["clientId"]
        native = sim.v.orders[client]
        # Simulate restarting with a lost POST acknowledgement. BingX lists the
        # exact client ID in openOrders but individual client-ID GET returns 109421.
        sim.db.execute("UPDATE orders SET status='unknown',venue_id=NULL WHERE client_id=?", (client,))
        with (patch.object(sim.v, "order", return_value=None),
              patch.object(sim.v, "order_by_id", create=True, return_value=native) as lookup,
              patch.object(sim.v, "cancel_by_id", create=True, side_effect=lambda *_: sim.v.cancel("BTC-USDT", client)) as cancel):
            account = engine.account_for(sim.db, "desk")
            engine.reconcile(sim.db, account, sim.v, lambda: sim.t)
            lookup.assert_called_once_with("BTC-USDT", native["orderId"])
            self.assertEqual(tuple(sim.db.execute("SELECT status,venue_id FROM orders").fetchone()),
                             ("open", native["orderId"]))
            sim.t += 60_000
            sim.beat()
            state = sim.cycle()
            cancel.assert_called_once_with("BTC-USDT", native["orderId"])
            self.assertIsNone(state["error"])
            self.assertEqual([(r["status"], D(r["filledQty"])) for r in state["orders"]], [("cancelled", D(0))])
            self.assertEqual(len(sim.v.calls), 1)
            self.assertFalse(state["positions"])

    def test_deadline_watcher_cancels_between_snapshot_and_order_reconciliation(self):
        from execution import monitor_chase
        self.authorize()
        sim = self.sim
        sim.add_signal()
        with patch("execution.monitor_chase.first_follow_up"):
            sim.cycle()
        account = engine.account_for(sim.db, "desk")
        read_fills = sim.v.fills
        def after_snapshot(*args):
            sim.t += 60_000
            monitor_chase.cancel_expiring(sim.db, account, sim.v, lambda: sim.t)
            return read_fills(*args)
        with (patch.object(sim.v, "account", wraps=sim.v.account) as reads,
              patch.object(sim.v, "fills", side_effect=after_snapshot)):
            snap = engine.reconcile(sim.db, account, sim.v, lambda: sim.t)
        self.assertEqual(len(sim.v.cancellations), 1)
        self.assertEqual(reads.call_count, 2)
        self.assertFalse(snap["openOrders"])

    def test_first_follow_up_reconciles_private_events_from_post_and_cancel_in_same_cycle(self):
        from execution.bingx_diagnostics import STREAM_CHANGED
        self.authorize()
        sim = self.sim
        sim.add_signal()
        version, confirmed = 1, None
        placements, snapshots = [], []
        place, cancel, account = sim.v.place, sim.v.cancel, sim.v.account

        def on_place(*args, **kwargs):
            nonlocal version
            self.assertEqual(confirmed, version)
            placements.append(sim.t)
            version += 1
            return place(*args, **kwargs)

        def on_cancel(*args):
            nonlocal version
            version += 1
            return cancel(*args)

        def on_confirm(token):
            nonlocal confirmed
            if token == version:
                confirmed = token
                return True
            return False

        def on_account(symbols):
            snapshots.append(version)
            sim.t += 1600
            return account(symbols)

        with (patch.object(sim.v, "account", side_effect=on_account),
              patch.object(sim.v, "place", side_effect=on_place),
              patch.object(sim.v, "cancel", side_effect=on_cancel),
              patch.object(sim.v, "checkpoint", side_effect=lambda timeout=0: version),
              patch.object(sim.v, "current", side_effect=lambda token: token == version == confirmed),
              patch.object(sim.v, "confirm", side_effect=on_confirm),
              patch.object(sim.v, "reconciliation_reason", return_value=STREAM_CHANGED),
              patch("execution.monitor_chase.time.sleep", side_effect=lambda s: setattr(sim, "t", sim.t + round(s * 1000)))):
            sim.cycle()
        self.assertEqual(len(placements), 2)
        # Wait one depth interval, then do one full reconciliation of all updates
        # before sending the replacement with its own current checkpoint.
        self.assertEqual(placements[1] - placements[0], 1050 + 1600)
        self.assertNotIn(2, snapshots)
        self.assertIn(3, snapshots)

    def test_disconnect_after_first_post_preserves_working_order_until_expiry(self):
        from execution.bingx_diagnostics import STREAM_DISCONNECTED
        self.authorize()
        sim = self.sim
        sim.add_signal()
        with (patch.object(sim.v, "current", side_effect=lambda token: not sim.v.calls),
              patch.object(sim.v, "reconciliation_reason", return_value=STREAM_DISCONNECTED),
              patch("execution.monitor_chase.time.sleep", side_effect=lambda s: setattr(sim, "t", sim.t + round(s * 1000)))):
            sim.cycle()
        self.assertEqual(len(sim.v.calls), 1)
        self.assertEqual(sim.v.cancellations, [])
        plan = sim.db.execute("SELECT state,reason FROM monitor_chase_plans").fetchone()
        self.assertEqual(tuple(plan), ("following", STREAM_DISCONNECTED))

    def test_partial_fill_between_ack_and_first_cancel_never_creates_replacement(self):
        from execution.bingx_diagnostics import STREAM_CHANGED
        self.authorize()
        sim = self.sim
        sim.add_signal()
        def during_book_interval(seconds):
            sim.t += round(seconds * 1000)
            sim.v.fill(sim.v.calls[0][4], D(".01"), "partial")
        with (patch.object(sim.v, "current", side_effect=lambda token: not sim.v.calls),
              patch.object(sim.v, "reconciliation_reason", return_value=STREAM_CHANGED),
              patch("execution.monitor_chase.time.sleep", side_effect=during_book_interval)):
            sim.cycle()
        self.assertEqual(len(sim.v.calls), 1)
        first = sim.v.calls[0][4]
        self.assertEqual(sim.v.cancellations, [("BTC-USDT", first)])
        self.assertEqual(sim.v.orders[first]["filledQty"], D(".01"))
        state = sim.cycle()
        self.assertEqual(len(sim.v.calls), 1)
        self.assertEqual(len(state["positions"]), 1)
        self.assertEqual(D(state["positions"][0]["quantity"]), D(".01"))

    def test_stale_first_chase_book_cannot_price_a_replacement_after_ack(self):
        from execution.bingx_diagnostics import STREAM_CHANGED
        self.authorize()
        sim = self.sim
        sim.add_signal()
        get_book = sim.v.book
        def book(symbol):
            values = get_book(symbol)
            if sim.v.calls:
                values["time"] = sim.t - 60_000
            return values
        with (patch.object(sim.v, "book", side_effect=book),
              patch.object(sim.v, "current", side_effect=lambda token: not sim.v.calls),
              patch.object(sim.v, "reconciliation_reason", return_value=STREAM_CHANGED),
              patch("execution.monitor_chase.time.sleep", side_effect=lambda s: setattr(sim, "t", sim.t + round(s * 1000)))):
            sim.cycle()
        self.assertEqual(len(sim.v.calls), 1)
        self.assertEqual(len(sim.v.cancellations), 1)
        plan = sim.db.execute("SELECT state,reason FROM monitor_chase_plans").fetchone()
        self.assertEqual(plan["state"], "stopping")
        self.assertIn("quote outside age limits", plan["reason"])

    def test_late_signal_does_not_repost_when_network_read_consumes_remaining_window(self):
        self.authorize()
        sim = self.sim
        sim.add_signal()
        bar = 100 * fixtures.BAR
        with sim.src:
            sim.src.execute("""UPDATE live_signal_events SET payload=json_set(payload,
                '$.entry_window_seconds',30,'$.valid_until_ms',?)""", (bar + 30_001,))
        sim.t = bar + 25_442
        sim.beat()
        read = sim.v.account
        def delayed_after_cancel(symbols):
            if sim.v.cancellations:
                sim.t += 2_000
            return read(symbols)
        with (patch.object(sim.v, "account", side_effect=delayed_after_cancel),
              patch("execution.monitor_chase.time.sleep",
                    side_effect=lambda s: setattr(sim, "t", sim.t + round(s * 1000)))):
            state = sim.cycle()
        self.assertIsNone(state["error"])
        self.assertEqual(len(sim.v.calls), 1)
        self.assertEqual(len(sim.v.cancellations), 1)
        self.assertEqual(sim.v.orders[sim.v.calls[0][4]]["status"], "cancelled")

    def test_partial_repriced_short_retains_monitor_origin_and_scheduled_exit_after_disarm(self):
        self.authorize()
        sim = self.sim
        sim.add_signal(side="short")
        def advance_time(seconds):
            sim.t += round(seconds * 1000)
        with patch("execution.monitor_chase.time.sleep", side_effect=advance_time):
            state = sim.cycle()
        # The matching engine can confirm cancellation on the same poll or the next one.
        for _ in range(3):
            if len(sim.v.calls) == 2:
                break
            sim.t += 2_000
            state = sim.cycle()
        self.assertIsNone(state["error"])
        self.assertEqual(len(sim.v.calls), 2)
        initial, replacement = sim.v.calls
        self.assertEqual(initial[1], "sell")
        self.assertEqual(replacement[1], "sell")
        self.assertGreater(initial[3], replacement[3])
        self.assertEqual(replacement[3], D("100.05"))
        self.assertEqual({o["timeInForce"] for o in state["orders"]}, {"GTC"})
        sim.v.fill(replacement[4], D(".1"), "partial")
        sim.t += 2_000
        sim.cycle()
        self.campaign.issue("disarm")
        sim.t += 2_000
        draining = sim.cycle()
        self.assertEqual(draining["mode"], "draining")
        self.assertEqual([(p["origin"], p["side"], D(p["quantity"])) for p in draining["positions"]],
                         [("monitor", "short", D(".1"))])
        self.assertEqual(sim.v.orders[replacement[4]]["status"], "cancelled")
        sim.t = draining["orders"][0]["exitDueMs"]
        sim.cycle()
        last = sim.v.calls[-1]
        self.assertEqual((last[1], last[2], last[3], last[5]), ("buy", D(".1"), None, True))
        self.assertEqual(sim.db.execute("SELECT parent FROM orders WHERE client_id=?", (last[4],)).fetchone()[0],
                         initial[4])

