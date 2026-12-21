import unittest
from contextlib import ExitStack, nullcontext
from decimal import Decimal as D
from unittest.mock import patch

from execution import engine, monitor_chase, monitor_methods
from execution.store import open_ledger
from execution.tests import test_engine, test_bingx_sweep_flow, test_sweep_bracket
from execution.tests.test_bybit_monitor_market import MarketVenue
from execution.worker import poll_account


def method(mode, *, seconds=15, attempts=2):
    leg = {"mode": mode}
    if mode in monitor_methods.CHASE:
        leg["expirySeconds"] = seconds
    if mode == "chase_continuous":
        leg["maxAttempts"] = attempts
    return leg


class MonitorMethodsTests(unittest.TestCase):
    def setup_sim(self, context, venue, entry, exit_leg):
        if venue == "bybit":
            context.enter_context(patch.dict(test_engine.CFG, venue="bybit", environment="mainnet"))
        sim = test_engine.EngineTest()
        sim.setUp()
        context.callback(sim.doCleanups)
        if venue == "bybit":
            sim.v = MarketVenue(lambda: sim.t)
        native_place = sim.v.place
        def place(symbol, side, qty, price, client, reduce_only, **kwargs):
            ack = native_place(symbol, side, qty, price, client, reduce_only, **kwargs)
            sim.v.orders[client].update(reduceOnly=reduce_only, orderType="LIMIT" if price is not None else "MARKET")
            return ack
        sim.v.place = place
        sim.connect_arm()
        sim.db.execute("INSERT INTO research_subscriptions VALUES('desk','req','first',1)")
        methods = {"entry": entry, "exit": exit_leg}
        for module in (engine, monitor_chase):
            context.enter_context(patch.object(module, "bound_selection", side_effect=lambda *_a, **_k: nullcontext(methods)))
        context.enter_context(patch("execution.monitor_chase.time.sleep",
                                    side_effect=lambda s: setattr(sim, "t", sim.t + round(s * 1000))))
        return sim, methods

    def test_each_venue_dispatches_the_selected_entry_and_exit(self):
        for venue in ("bybit", "bingx"):
            for mode in sorted(monitor_methods.MODES):
                if mode == "fok" and venue != "bingx":
                    with self.assertRaises(engine.ExecutionError):
                        monitor_methods.validate({"entry": method(mode), "exit": method(mode)}, venue=venue)
                    continue
                with self.subTest(venue=venue, mode=mode), ExitStack() as ctx:
                    sim, current_methods = self.setup_sim(ctx, venue, method(mode), method(mode))
                    sim.add_signal()
                    view = sim.cycle()
                    self.assertTrue(sim.v.calls, (view["activity"], view["error"]))
                    entry = sim.v.calls[-1]
                    self.assertEqual(entry[3] is None, mode == "market")
                    expected_tif = "GTC" if mode in monitor_methods.RESTING else (mode.upper() if mode in ("ioc", "fok") else None)
                    self.assertEqual(sim.v.orders[entry[4]]["timeInForce"], expected_tif)
                    self.assertEqual(len(sim.v.calls), 2 if mode in monitor_methods.CHASE else 1)
                    sim.v.fill(entry[4], entry[2], "filled")
                    sim.cycle()
                    # The current controller selection can change after entry. Its lot retains its snapshot.
                    current_methods["exit"] = method("ioc" if mode == "market" else "market")
                    sim.t += 16 * test_engine.BAR
                    sim.beat()
                    view = sim.cycle()
                    order = sim.v.calls[-1]
                    self.assertTrue(order[-1], (view["error"], view["activity"]))
                    self.assertEqual(sim.v.orders[order[4]]["timeInForce"], expected_tif)
                    self.assertEqual(order[1:3], ("sell", entry[2]))

    def test_capped_exit_chase_resumes_and_expiry_never_reopens(self):
        for venue in ("bybit", "bingx"):
            with self.subTest(venue=venue), ExitStack() as ctx:
                sim, _ = self.setup_sim(ctx, venue, method("ioc"), method("chase_continuous", seconds=8, attempts=1))
                sim.add_signal()
                sim.cycle()
                initial = sim.v.calls[-1]
                sim.v.fill(initial[4], initial[2], "filled")
                sim.t += 16 * test_engine.BAR
                sim.beat()
                sim.cycle()
                old = sim.v.calls[-1]
                p1 = sim.db.execute("SELECT * FROM monitor_exit_plans").fetchone()
                self.assertEqual(p1["attempts"], 0)
                def book(symbol):
                    return {"bids": [[D("101"), D("50")]], "asks": [[D("101.1"), D("50")]],
                            "time": sim.t, "receivedAt": sim.t}
                residual = old[2] - D("0.001")
                sim.v.fill(old[4], D("0.001"), "partial")
                sim.v.book = book
                sim.t += 2300
                native_cancel = sim.v.cancel
                def lost_ack(symbol, client):
                    native_cancel(symbol, client)
                    raise TimeoutError("simulated cancel acknowledgement loss")
                with patch.object(sim.v, "cancel", side_effect=lost_ack):
                    sim.cycle()
                sim.db.close()
                sim.db = open_ledger(sim.root / "live")
                sim.cycle()  # native confirmation and replacement reduce-only
                new = sim.v.calls[-1]
                self.assertTrue(new[-1])
                self.assertNotEqual(new[4], old[4])
                self.assertEqual(new[2], residual)
                plan = sim.db.execute("SELECT * FROM monitor_exit_plans").fetchone()
                self.assertEqual(plan["attempts"], 1)
                self.assertGreater(plan["expires"], p1["expires"])
                sim.t = plan["expires"]
                monitor_methods.cancel_expired(sim.db, engine.account_for(sim.db, "desk"), sim.v, sim.t)
                sim.cycle()
                sim.cycle()
                self.assertEqual(sim.v.orders[new[4]]["status"], "cancelled")
                self.assertEqual(sim.v.calls[-1], new)
                self.assertEqual(sim.db.execute("SELECT state FROM monitor_exit_plans").fetchone()[0], "done")

    def test_short_exit_chase_window_starts_after_pricing_and_gets_priority(self):
        for venue in ("bybit", "bingx"):
            with self.subTest(venue=venue), ExitStack() as ctx:
                sim, _ = self.setup_sim(ctx, venue, method("ioc"), method("chase_once", seconds=1))
                sim.add_signal()
                sim.cycle()
                entry = sim.v.calls[-1]
                sim.v.fill(entry[4], entry[2], "filled")
                sim.t += 16 * test_engine.BAR
                sim.beat()
                instrument = sim.v.exit_instrument

                def delayed_instrument(symbol, mapping):
                    sim.t += 600
                    return instrument(symbol, mapping)

                with patch.object(sim.v, "exit_instrument", side_effect=delayed_instrument):
                    sim.cycle()
                plan = sim.db.execute("SELECT * FROM monitor_exit_plans").fetchone()
                self.assertEqual(plan["expires"], sim.t + 1000)
                with (patch("execution.worker.cycle_account"), patch("execution.worker.now_ms", side_effect=lambda: sim.t)):
                    args = (sim.root / "live", test_engine.CFG, sim.path, sim.factory, sim.adapter)
                    self.assertEqual(poll_account(*args), ("monitor_exit_chase", None))
                    sim.t = plan["expires"]
                    self.assertEqual(poll_account(*args), ("live", None))

    def test_chase_once_renews_only_for_a_reprice_and_never_beyond_signal(self):
        with ExitStack() as ctx:
            sim, _ = self.setup_sim(ctx, "bybit", method("chase_once", seconds=1), method("market"))
            sim.add_signal()
            start = sim.t
            sim.cycle()
            plan = sim.db.execute("SELECT * FROM monitor_chase_plans").fetchone()
            self.assertEqual(len(sim.v.calls), 2)
            self.assertEqual(plan["expires"], sim.t + 1000)
            self.assertGreater(plan["expires"], start + 1000)
            sim.t = plan["expires"]
            monitor_chase.cancel_expiring(sim.db, engine.account_for(sim.db, "desk"), sim.v, lambda: sim.t)
            self.assertEqual(sim.v.orders[plan["leaf"]]["status"], "cancelled")
            self.assertEqual(len(sim.v.calls), 2)

    def test_chase_replacement_keeps_native_stop_and_one_fill_priced_target(self):
        for venue, fixture in (("bybit", test_sweep_bracket.SweepTests), ("bingx", test_bingx_sweep_flow.BingXSweep)):
            with self.subTest(venue=venue), ExitStack() as ctx:
                case = fixture()
                case.setUp()
                ctx.callback(case.doCleanups)
                sim = case.sim if venue == "bybit" else case.s
                sim.db.execute("INSERT INTO research_subscriptions VALUES('desk','req','first',1)")
                methods = {"entry": method("chase_once"), "exit": method("limit_gtc")}
                for module in (engine, monitor_chase):
                    ctx.enter_context(patch.object(module, "bound_selection", side_effect=lambda *_a, **_k: nullcontext(methods)))
                ctx.enter_context(patch("execution.monitor_chase.time.sleep",
                                        side_effect=lambda sec: setattr(sim, "t", sim.t + round(sec * 1000))))
                view = case.signal()
                self.assertEqual(len(sim.v.calls), 2, (view["error"], view["activity"]))
                first, child = sim.v.calls
                sim.v.fill(child[4], child[2], "filled")
                view = sim.cycle()
                self.assertEqual(len(sim.v.calls), 3, (view["error"], view["activity"]))
                take_profit = sim.v.calls[-1]
                self.assertEqual((take_profit[1], take_profit[2], take_profit[3], take_profit[-1]),
                                 ("sell", child[2], D("103"), True))
                self.assertEqual(list(engine.attributed(sim.db, "desk")), [first[4]])
                if venue == "bingx":
                    self.assertEqual(sim.v.stop["clientId"], child[4])
                    self.assertEqual(sim.v.stop["status"], "open")
                else:
                    self.assertEqual(sim.v.stop, "99")

    def test_continuous_entry_replaces_only_exclusive_reconciled_residual(self):
        for venue in ("bybit", "bingx"):
            with self.subTest(venue=venue), ExitStack() as ctx:
                sim, _ = self.setup_sim(ctx, venue, method("chase_continuous", seconds=20), method("market"))
                # Allow a partial fill on the first resting leg before the first repricing tick.
                ctx.enter_context(patch("execution.monitor_chase.first_follow_up"))
                sim.add_signal()
                sim.cycle()
                first = sim.v.calls[0]
                partial = first[2] / 2
                sim.v.fill(first[4], partial, "partial")
                sim.t += 2400
                # Extra exchange exposure cannot be attributed to the campaign.
                sim.v.positions[0]["quantity"] += D(1)
                sim.cycle()
                self.assertEqual(len(sim.v.calls), 1)
                self.assertEqual(sim.v.orders[first[4]]["status"], "partial")
                sim.v.positions[0]["quantity"] -= D(1)
                for _ in range(3):
                    view = sim.cycle()
                self.assertEqual(len(sim.v.calls), 2, (view["activity"], view["error"]))
                child = sim.v.calls[1]
                self.assertEqual(sim.v.orders[first[4]]["status"], "cancelled")
                self.assertGreater(child[2], 0)
                self.assertLessEqual(child[2], first[2] - partial)
                self.assertEqual(sim.v.orders[child[4]]["timeInForce"], "GTC")
                self.assertFalse(child[-1])
                sim.v.fill(child[4], child[2], "filled")
                view = sim.cycle()
                lots = engine.attributed(sim.db, "desk")
                self.assertEqual(list(lots), [first[4]])
                self.assertEqual(lots[first[4]]["entry_qty"], partial + child[2])
                self.assertIsNone(view["error"])

    def test_partially_filled_gtc_remains_until_signal_deadline(self):
        with ExitStack() as ctx:
            sim, _ = self.setup_sim(ctx, "bingx", method("limit_gtc"), method("market"))
            sim.add_signal()
            sim.cycle()
            root = sim.v.calls[-1]
            sim.v.fill(root[4], D("0.001"), "partial")
            sim.cycle()
            sim.cycle()
            self.assertEqual(sim.v.orders[root[4]]["status"], "partial")
            plan = sim.db.execute("SELECT expires FROM monitor_chase_plans").fetchone()
            sim.t = plan["expires"]
            monitor_chase.cancel_expiring(sim.db, engine.account_for(sim.db, "desk"), sim.v, lambda: sim.t)
            self.assertEqual(sim.v.orders[root[4]]["status"], "cancelled")
            self.assertEqual(len(sim.v.calls), 1)

    def test_reject_invalid_contract_instead_of_default_execution(self):
        for bad in ({"mode": "ioc", "expirySeconds": 5}, {"mode": "chase_once"}, {"mode": "market", "maxAttempts": 1},
                    {"mode": "chase_continuous", "expirySeconds": 1, "maxAttempts": True}):
            with self.subTest(bad=bad), self.assertRaises(engine.ExecutionError):
                monitor_methods.validate({"entry": method("market"), "exit": bad})

    def test_custom_protection_validates_both_rules_for_bingx_only(self):
        protection = {"stop": {"mode": "atr", "multiple": 1.5}, "target": {"mode": "rr", "multiple": 3}}
        methods = {"entry": method("market"), "exit": method("chase_continuous"), "protection": protection}
        self.assertEqual(monitor_methods.validate(methods, venue="bingx"), methods)
        for venue in (None, "bybit", "paper"):
            with self.subTest(venue=venue), self.assertRaises(engine.ExecutionError):
                monitor_methods.validate(methods, venue=venue)
        for target in ({"mode": "roi", "multiple": 50}, {"mode": "atr", "multiple": 4}):
            relative_stop = {"stop": {"mode": "rr", "multiple": 2}, "target": target}
            config = {**methods, "protection": relative_stop}
            with self.subTest(target=target):
                self.assertEqual(monitor_methods.validate(config, venue="bingx"), config)
        for invalid in (
            {"stop": {"mode": "rr", "multiple": 3}},  # Both levels cannot depend on one another.
            {"stop": {"mode": "sweep", "multiple": 1}},
            {"target": {"mode": "roi", "multiple": -25}},
            {"target": {"mode": "atr", "multiple": True}},
            {"target": {"mode": "rr", "multiple": float("inf")}},
        ):
            with self.subTest(protection=invalid), self.assertRaises(engine.ExecutionError):
                monitor_methods.validate({**methods, "protection": {**protection, **invalid}}, venue="bingx")
