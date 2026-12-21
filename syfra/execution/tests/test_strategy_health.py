"""Frozen deterministic contracts. No real credentials, account, feeds or services."""

import hmac
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from execution import strategy_health as h

AT = 100000000
SPEC = dict(
    symbol="XUSDT",
    strategy_id="x",
    campaign_id="c",
    net_losses_usdt="2",
    net_gains_usdt="4",
    trades=22,
    rule_version="combination/v1",
    strategy_def={"entry": "novel"},
)
SCOPE = (h.paper_scope("a"), "c")
B = dict(SPEC, strategy_id="b", strategy_def={"other": 2})


def command(db, key, rev, now, action="configure", destination="paper", **fields):
    data = dict(
        scope=key[0],
        campaign=key[1],
        revision=rev,
        destination=destination,
        action=action,
        operator="fixture",
        expires=now + 1000,
        **fields,
    )
    secret = "dummy-fixture-only" * 3
    sig = hmac.digest(secret.encode(), h.encode(data).encode(), "sha256").hex()
    with patch.dict(os.environ, {"SYFRA_HEALTH_" + destination.upper() + "_KEY": secret}):
        h.control(db, data, sig, now, destination=destination)


def trade(i, pnl, strategy="x"):
    return dict(
        id=str(i), campaign="c", strategy=strategy, closed=AT + i, net=pnl, symbol="XUSDT", fee=0, funding=0
    )


class Health(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "fixture.sqlite"
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(self.db.close)

    def sample(self, rows=(), at=AT + 99, key=SCOPE, specs=(SPEC, B), **fields):
        h.checkpoint(
            self.db,
            key,
            at,
            specs,
            {},
            rows,
            dict(dict(equity=100, flows=0, reconciled=at, gross=0), **fields),
        )
        return h.report(self.db, key[0], at)

    def test_legacy_observe_warming_unavailable_and_inclusive_limits(self):
        self.assertIsNone(h.admission(self.db, SCOPE, "x", AT, AT))
        self.assertEqual(self.sample()["items"][1]["state"], "Warming up")
        command(self.db, SCOPE, 1, AT, policy=dict(loss=5))
        for val, expected in (("-4.9999", False), ("-5", True), ("-5.0001", True), ("4", True)):
            r = self.sample([trade(1, val)])["items"][1]
            self.assertEqual(r["proposed"], expected)
            self.assertFalse(r["blocked"])
            self.assertIsNone(h.admission(self.db, SCOPE, "x", AT, AT + 100))
        self.assertIsNone(self.sample([trade(1, None)])["items"][1]["full"]["net"])

    def test_open_first_loss_restart_scope_and_variant_isolation(self):
        command(self.db, SCOPE, 1, AT, policy=dict(loss=2, mode="paper"))
        active = dict(trade(1, None), closed=None, open="-1.9", booked="-0.1")
        self.sample([active, active])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertTrue(h.admission(db, SCOPE, "x", AT, AT + 100))
            self.assertFalse(h.admission(db, SCOPE, "b", AT, AT + 100))
            self.assertFalse(h.admission(db, (h.paper_scope("b"), "c"), "x", AT, AT + 100))
        with self.assertRaises(ValueError):
            command(self.db, SCOPE, 1, AT, policy=dict(mode="observe"))
        self.assertEqual(self.sample([trade(1, "3")])["items"][1]["state"], "Suspended")

    def test_persistence_whatif_and_idempotent_reconciliation(self):
        command(self.db, SCOPE, 1, AT, policy=dict(mode="paper", window=3, minTrades=2))
        trades = [trade(1, "3"), trade(2, "-1")]
        self.assertEqual(self.sample(trades)["items"][1]["state"], "Healthy")
        trades.append(trade(3, "-4"))
        first = self.sample(trades)
        self.assertEqual(first["items"][1]["state"], "Watchlist")
        self.assertEqual(first["items"][1]["withoutBest"], -5)
        self.assertEqual(self.sample(trades + trades)["items"], first["items"])
        self.assertEqual(self.sample(trades + [trade(4, "-5")])["items"][1]["state"], "Suspended")

    def test_persistence_matches_incremental_on_every_batch_partition(self):
        # A profitable tail must not erase a breach inside an otherwise healthy batch.
        rows = [trade(i, pnl) for i, pnl in enumerate((3, -1, -4, -5, 12, 9), 1)]
        for mode in ("observe", "paper"):
            for mask in range(1 << (len(rows) - 1)):
                key = h.paper_scope(f"{mode}-{mask}"), "c"
                command(self.db, key, 1, AT, policy=dict(mode=mode, window=3, minTrades=2))
                for end in range(1, len(rows) + 1):
                    if end < len(rows) and not mask & (1 << (end - 1)):
                        continue
                    with self.subTest(mode=mode, mask=mask, end=end):
                        # Identical duplicates and reversed source order are intentional.
                        batch = rows[:end][::-1] + rows[:end]
                        member = self.sample(batch, at=AT + end, key=key, specs=[SPEC])["items"][0]
                        state = ["Warming up", "Healthy", "Watchlist", "Suspended", "Suspended", "Suspended"]
                        self.assertEqual(member["state"], state[end - 1])
                        self.assertEqual(member["strikes"], [0, 0, 1, 2, 0, 0][end - 1])
                        self.assertEqual(member["proposed"], end >= 4)
                        self.assertEqual(member["causes"], ["minPF"] if end >= 4 else [])
                        self.assertEqual(
                            bool(h.admission(self.db, key, "x", AT + 10, AT + 10)),
                            mode == "paper" and end >= 4,
                        )

    def test_batch_breach_after_restart_is_not_backdated_or_recounted(self):
        command(self.db, SCOPE, 1, AT, policy=dict(mode="paper", window=3, minTrades=2))
        rows = [trade(i, pnl) for i, pnl in enumerate((3, -1, -4, -5, 12), 1)]
        self.sample(rows[:2], at=AT + 2)
        self.db.close()
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(self.db.close)
        self.sample(rows, at=AT + 100)
        report = self.sample(rows, at=AT + 100 + h.DEFAULT["cadenceMs"])
        member = report["items"][1]
        self.assertEqual((member["state"], member["since"], member["strikes"]), ("Suspended", AT + 100, 0))
        transitions = [e for e in report["events"] if e.get("state") == "Suspended"]
        self.assertEqual(len(transitions), 1)
        self.assertEqual(transitions[0]["time"], AT + 100)
        self.assertEqual(transitions[0]["reasons"], ["minPF"])
        self.assertEqual(transitions[0]["persistenceHit"]["closed"], AT + 4)
        self.assertEqual(transitions[0]["persistenceHit"]["reasons"], ["minPF"])

    def test_persistence_replays_good_resets_ties_and_late_costs(self):
        command(self.db, SCOPE, 1, AT, policy=dict(mode="paper", window=2, minTrades=2, maxCost=2))
        rows = [dict(trade(i, 1), closed=AT + 1, fee=fee) for i, fee in enumerate((1, 1, 0, 2), 1)]
        self.assertEqual(self.sample(rows[:2])["items"][1]["strikes"], 1)
        member = self.sample(rows[::-1])["items"][1]
        self.assertEqual((member["strikes"], member["blocked"]), (1, False))
        # Same last ID, corrected fee on an earlier close. The following windows now breach.
        rows[2]["fee"] = 1
        member = self.sample(rows)["items"][1]
        self.assertEqual((member["strikes"], member["causes"]), (3, ["maxCost"]))
        self.assertTrue(member["blocked"])
        rows[2]["fee"] = 0
        self.assertTrue(self.sample(rows)["items"][1]["blocked"])

    def test_incomplete_close_and_backfill_preserve_distinct_observations(self):
        command(self.db, SCOPE, 1, AT, policy=dict(window=3, minTrades=2))
        rows = [trade(i, pnl) for i, pnl in enumerate((3, -1, None, -5), 1)]
        for _ in range(2):
            self.assertEqual(self.sample(rows)["items"][1]["strikes"], 0)
        rows[2]["net"] = -4
        self.assertEqual(self.sample(rows)["items"][1]["state"], "Suspended")
        late = h.paper_scope("late"), "c"
        command(self.db, late, 1, AT, policy=dict(window=3, minTrades=2))
        self.assertEqual(self.sample(rows[:2] + rows[3:], key=late)["items"][1]["strikes"], 1)
        self.assertEqual(self.sample(rows, key=late)["items"][1]["state"], "Suspended")

    def test_default_policy_uses_closes_30_and_31_once_even_in_cold_replay(self):
        rows = [trade(i, -1) for i in range(1, 32)]
        for n, state, strikes in ((29, "Warming up", 0), (30, "Watchlist", 1), (31, "Suspended", 2)):
            for key in (SCOPE, (h.paper_scope(str(n)), "c")):
                x = self.sample(rows[:n], key=key)["items"][1]
                self.assertEqual((x["state"], x["strikes"], x["blocked"]), (state, strikes, False))
        self.assertEqual(x["persistenceHit"]["ordinal"], 31)

    def test_revised_thresholds_do_not_turn_old_observations_into_new_votes(self):
        rows = [trade(i, -1) for i in range(1, 7)]
        self.sample(rows[:4], at=AT + 4)
        policy = dict(window=2, minTrades=2, persistence=2)
        command(self.db, SCOPE, 1, AT + 4, policy=policy)
        self.assertEqual(self.sample(rows[:4], at=AT + 4)["items"][1]["strikes"], 0)
        self.assertEqual(self.sample(rows[:5], at=AT + 5)["items"][1]["strikes"], 1)
        # An unrelated control revision must neither reset nor duplicate the pending vote.
        command(self.db, SCOPE, 2, AT + 5, policy=dict(policy, gross=500))
        self.assertEqual(self.sample(rows[:5], at=AT + 5)["items"][1]["strikes"], 1)
        self.assertEqual(self.sample(rows, at=AT + 6)["items"][1]["state"], "Suspended")

    def test_rolling_votes_match_individual_decimal_windows(self):
        rows = [
            dict(trade(i, v), fee=f)
            for i, (v, f) in enumerate(
                [
                    ("0.3", "0.01"),
                    ("-0.1", "0.02"),
                    ("-0.2", "0.03"),
                    (None, "0.02"),
                    ("-0.1", "0.03"),
                    ("-0.1", "0.03"),
                    ("-0.1", "0.04"),
                    ("0.4", None),
                ]
                * 3,
                1,
            )
        ]
        for size in (2, 3, 6, 30):
            p = h.validate(
                dict(version=1, window=size, minTrades=2, maxStreak=2, maxCost=0.06, minExpectancy=0)
            )
            for first, start in ((0, 0), (0, 9), (3, 14)):
                actual = [
                    (i, h.statistical_reasons(sample, p))
                    for i, sample in h._stat_windows(rows, first, start, p)
                ]
                expected = []
                for i in range(start, len(rows)):
                    sample = h.measures(rows[max(first, i + 1 - size) : i + 1])
                    if sample["count"] == sample["known"] and sample["count"] >= p["minTrades"]:
                        expected.append((i, h.statistical_reasons(sample, p)))
                self.assertEqual(actual, expected)

    def test_paper_rebuilds_legacy_cache_and_reuses_corrected_result(self):
        self.db.execute("CREATE TABLE trades(value TEXT)")
        command(self.db, SCOPE, 1, AT, policy=dict(window=3, minTrades=2))
        for i, pnl in enumerate((3, -1, -4, -5), 1):
            row = dict(
                SPEC,
                opened_ms=i,
                closed_at=f"1970-01-01T00:00:0{i}Z",
                fees_usdt=0,
                net_before_funding=pnl,
                funding_usdt=0,
            )
            self.db.execute("INSERT INTO trades VALUES(?)", (json.dumps(row),))

        def checkpoint(t):
            h.paper_checkpoint(self.db, "a", t, [SPEC], {}, "c", dict(positions={}, funding=[]), 100)
            return h.report(self.db, SCOPE[0], t)["items"][0]

        checkpoint(AT)
        legacy = h.digest([[4, [], [SPEC], {}], 1])
        self.db.execute("UPDATE health_cache SET stamp=?", (legacy,))
        self.db.execute(
            "UPDATE health_wallet SET body=json_set(body,'$.cursor',?)", (h.digest([legacy, h.digest([])]),)
        )
        self.db.execute("""UPDATE health_state SET body=json_set(
            json_remove(body,'$.persistenceHit','$.votesAfter','$.statRules'),
            '$.state','Watchlist','$.cursor','legacy','$.strikes',1,'$.proposed',0)""")
        corrected = checkpoint(AT + 1)
        self.assertEqual((corrected["state"], corrected["strikes"]), ("Suspended", 2))
        with patch.object(h, "performance", side_effect=AssertionError("Repeated replay")):
            self.assertEqual(checkpoint(AT + 2), corrected)

    def test_flow_adjustment_campaign_wallet_utc_and_delay(self):
        command(self.db, SCOPE, 1, AT, policy=dict(mode="paper", dailyLoss=5, campaignLoss=6, walletDD=6))
        self.sample()
        self.assertEqual(self.sample(equity=94, flows=-6)["risk"]["walletDD"], 0)
        self.assertEqual(self.sample(equity=114, flows=14)["risk"]["walletDD"], 0)
        result = self.sample([trade(1, -3), trade(2, -3, "b")], equity=108, flows=14)
        self.assertEqual(set(result["risk"]["reasons"]), {"walletDD", "dailyLoss", "campaignLoss"})
        self.assertTrue(all(r["blocked"] for r in result["items"]))
        after = self.sample(at=2 * h.DAY)
        self.assertEqual(after["risk"]["dailyLoss"], 0)
        self.assertTrue(after["items"][0]["blocked"])
        self.assertTrue(h.admission(self.db, SCOPE, "x", 2 * h.DAY, 3 * h.DAY))
        with self.assertRaises(ValueError):
            self.sample()

    def test_missing_flows_stale_data_and_changed_model(self):
        command(self.db, SCOPE, 1, AT, policy=dict(mode="paper", walletDD=6))
        r = self.sample(flows=None)
        self.assertIsNone(r["risk"]["walletDD"])
        self.assertTrue(r["items"][0]["blocked"])
        r = self.sample([trade(1, 1)], specs=[dict(SPEC, strategy_def="other")])
        self.assertTrue(r["items"][1]["ambiguous"])
        self.assertIsNone(r["items"][1]["result"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM health_reference").fetchone()[0], 3)

    def test_shadow_no_orders_and_review_deduplication(self):
        command(self.db, SCOPE, 1, AT, policy=dict(loss=1, mode="paper"))
        x = self.sample([trade(1, -2)])["items"][1]
        for _ in range(2):
            h.admission(
                self.db,
                SCOPE,
                "x",
                AT + 100,
                AT + 100,
                signal=dict(side="long", price=10, due=AT + 200, quantity=2, slipBps=0, feeBps=0),
            )
        h.mark_shadow(self.db, SCOPE, "XUSDT", AT + 200, 12)
        report = h.report(self.db, SCOPE[0], AT + 200)
        self.assertEqual(len(report["signals"]), 1)
        self.assertEqual(report["signals"][0]["netBeforeFunding"], 4)
        for revision in (2, 3):
            command(
                self.db,
                SCOPE,
                revision,
                AT + 300,
                "revalidate",
                strategy="x",
                identity=x["id"],
                start=AT + 400,
                end=AT + 500,
                priority=1,
                budget=2,
            )
        self.assertEqual(self.db.execute("SELECT count(*) FROM health_job").fetchone()[0], 1)
        self.assertTrue(h.admission(self.db, SCOPE, "x", AT + 300, AT + 300))
        with self.assertRaises(ValueError):
            command(self.db, SCOPE, 4, AT + 300, "resume", strategy="x", identity=x["id"])
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='orders'").fetchone())

    def test_signed_scope_and_mode(self):
        with self.assertRaises(PermissionError):
            command(self.db, SCOPE, 1, AT, policy=dict(mode="live"))
        with self.assertRaises(ValueError):
            command(self.db, SCOPE, 1, AT, policy=dict(extra=True))
        with self.assertRaises(PermissionError):
            h.control(
                self.db,
                dict(scope=SCOPE[0], campaign="c", destination="paper", operator="bad", expires=AT),
                "",
                AT,
                destination="paper",
            )

    def simulated_live(self):
        from execution.tests.test_engine import EngineTest

        sim = EngineTest()
        sim.setUp()
        self.addCleanup(sim.doCleanups)
        sim.connect_arm()
        f = json.loads(sim.factory.read_text())
        f["approved"] = [
            dict(SPEC, campaign_id="first", symbol="BTCUSDT", strategy_id="BTCUSDT:t" + v, outcome="PASS")
            for v in ("8", "16")
        ]
        sim.factory.write_text(json.dumps(f))
        a = sim.db.execute("SELECT * FROM accounts WHERE id='desk'").fetchone()
        key = h.live_scope(a), "first"
        sim.cycle()
        row = h.report(sim.db, key[0], sim.t)["items"][0]
        self.assertEqual(row["strategy"], "BTCUSDT:t16")
        command(sim.db, key, 1, sim.t, destination="live", policy=dict(mode="live"))
        return sim, key, row

    def test_bingx_simulated_monitor_cannot_dispatch_or_redirect_blocked_winner(self):
        sim, key, row = self.simulated_live()
        command(
            sim.db, key, 2, sim.t, "pause", destination="live", strategy=row["strategy"], identity=row["id"]
        )
        sim.add_signal()
        result = sim.cycle()
        self.assertIn("Health v2", result["activity"][0]["reason"])
        self.assertFalse(sim.v.calls)
        self.assertFalse(result["orders"])

    def test_late_partial_under_suspension_preserves_t16_exit_and_single_attribution(self):
        from execution.tests.test_engine import BAR, D

        sim, key, row = self.simulated_live()
        sim.add_signal(side="short")
        order = sim.cycle()["orders"][0]
        self.assertEqual(order["exitDueMs"], 116 * BAR)
        command(
            sim.db, key, 2, sim.t, "pause", destination="live", strategy=row["strategy"], identity=row["id"]
        )
        sim.v.fill(order["clientId"], D(".4"), "cancelled")
        sim.cycle()
        self.assertTrue(h.report(sim.db, key[0], sim.t)["items"][0]["blocked"])
        sim.t = 116 * BAR
        sim.beat()
        sim.cycle()
        _, side, qty, _, closing, reduce = sim.v.calls[-1]
        self.assertEqual((side, qty, reduce), ("buy", D(".4"), True))
        sim.v.fill(closing, qty, "filled")
        for _ in range(2):
            sim.cycle()
            current = h.report(sim.db, key[0], sim.t)
            self.assertEqual(
                [(m["strategy"], m["full"]["count"]) for m in current["items"]],
                [("BTCUSDT:t16", 1), ("BTCUSDT:t8", 0)],
            )
            self.assertTrue(current["items"][0]["blocked"])
        self.assertEqual(len(sim.v.calls), 2)

    def test_external_partial_closes_under_suspension_are_one_trade_after_restart(self):
        from execution.store import open_ledger
        from execution.tests.test_engine import D

        sim, key, row = self.simulated_live()
        sim.add_signal(side="short")
        order = sim.cycle()["orders"][0]
        qty = D(order["quantity"])
        sim.v.fill(order["clientId"], qty, "filled")
        sim.cycle()
        command(
            sim.db, key, 2, sim.t, "pause", destination="live", strategy=row["strategy"], identity=row["id"]
        )
        for i in range(2):
            sim.t += 1000
            sim.v.executions.append(
                dict(
                    sim.v.executions[0],
                    id="outside-" + str(i),
                    orderId="external",
                    qty=qty / 2,
                    side="buy",
                    time=sim.t,
                )
            )
            if i:
                sim.v.positions.clear()
            else:
                sim.v.positions[0]["quantity"] = qty / 2
            self.assertIsNone(sim.cycle()["error"])
            self.assertEqual(h.report(sim.db, key[0], sim.t)["items"][0]["full"]["count"], i)
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        self.addCleanup(sim.db.close)
        sim.cycle()
        members = h.report(sim.db, key[0], sim.t)["items"]
        self.assertEqual([m["full"]["count"] for m in members], [1, 0])
        self.assertTrue(members[0]["blocked"])
        self.assertEqual(len(sim.v.calls), 1)

    def test_bybit_attached_protection_survives_suspension_and_native_close(self):
        from execution.tests.test_sweep_bracket import SweepTests

        case = SweepTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        sim = case.sim
        factory = json.loads(sim.factory.read_text())
        factory["approved"] = [
            dict(SPEC, campaign_id="first", symbol="BTCUSDT", strategy_id="BTCUSDT:t8", outcome="PASS")
        ]
        sim.factory.write_text(json.dumps(factory))
        qty = case.open()
        sim.v.fill(case.client, qty, "filled")
        sim.cycle()
        key = h.live_scope(sim.db.execute("SELECT * FROM accounts WHERE id='desk'").fetchone()), "first"
        row = h.report(sim.db, key[0], sim.t)["items"][0]
        protected = sim.v.stop, sim.v.target
        self.assertEqual(protected[0], "99")
        self.assertNotEqual(protected[1], "0")
        command(sim.db, key, 1, sim.t, destination="live", policy=dict(mode="live"))
        command(
            sim.db, key, 2, sim.t, "pause", destination="live", strategy=row["strategy"], identity=row["id"]
        )
        self.assertIsNone(sim.cycle()["error"])
        self.assertTrue(h.report(sim.db, key[0], sim.t)["items"][0]["blocked"])
        self.assertEqual((sim.v.stop, sim.v.target), protected)
        self.assertFalse(sim.v.cancellations)
        sim.t += 300
        case.native_exit(qty, "StopLoss")
        self.assertFalse(sim.cycle()["positions"])
        self.assertEqual(len(sim.v.calls), 1)

    def test_crash_at_dispatch_does_not_replay_reserved_entry(self):
        from execution.store import open_ledger

        sim, key, row = self.simulated_live()
        sim.add_signal()
        with patch("execution.engine.dispatch", side_effect=SystemExit), self.assertRaises(SystemExit):
            sim.cycle()
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        self.addCleanup(sim.db.close)
        command(
            sim.db, key, 2, sim.t, "pause", destination="live", strategy=row["strategy"], identity=row["id"]
        )
        for _ in range(2):
            sim.cycle()
        self.assertFalse(sim.v.calls)
        self.assertEqual(sim.db.execute("SELECT count(*) FROM orders").fetchone()[0], 1)
        self.assertTrue(h.admission(sim.db, key, row["strategy"], sim.t, sim.t))

    def test_forward_recovery_requires_manual_approval_and_an_unconsumed_signal(self):
        command(
            self.db,
            SCOPE,
            1,
            AT,
            policy=dict(mode="paper", minTrades=2, window=3, waitMs=2, recoveryTrades=2),
        )
        trades = [trade(1, 1), trade(2, -3)]
        x = self.sample(trades)["items"][1]
        args = dict(identity=x["id"], strategy="x")
        command(self.db, SCOPE, 2, AT + 100, "pause", **args)
        command(
            self.db,
            SCOPE,
            3,
            AT + 101,
            "revalidate",
            **args,
            start=AT + 102,
            end=AT + 300,
            priority=2,
            budget=3,
        )
        self.sample(trades, at=AT + 102)
        for i, delta in enumerate([3, -1]):
            bar = AT + 110 + 20 * i
            self.assertTrue(
                h.admission(self.db, SCOPE, "x", bar, bar, signal=dict(receipt=str(i), side="long"))
            )
            sim = dict(
                identity=x["id"],
                symbol="XUSDT",
                receipt=h.digest(str(i)),
                side="long",
                quantity=1,
                entry=10,
                exit=10 + delta,
                entryAt=bar + 1,
                exitAt=bar + 8,
                evidence="fixture",
                fee=0,
                funding=0,
            )
            for _ in range(2):
                h.settle_simulation(self.db, SCOPE, "x", bar, sim, bar + 10)
        result = self.sample(trades, at=AT + 301)["items"][1]
        self.assertEqual(result["statistical"], ["minPF"])
        self.assertTrue(result["returnReady"])
        self.assertTrue(result["blocked"])
        command(self.db, SCOPE, 4, AT + 302, "resume", **args)
        resumed = self.sample(trades, at=AT + 303)
        self.assertEqual(resumed["risk"]["campaignResult"], -2)
        self.assertEqual(resumed["items"][1]["recent"]["count"], 0)
        self.assertTrue(h.admission(self.db, SCOPE, "x", AT + 302, AT + 304))
        self.assertIsNone(h.admission(self.db, SCOPE, "x", AT + 303, AT + 304))
        fresh = self.sample(trades + [trade(305, -1), trade(306, -2)], at=AT + 307)["items"][1]
        self.assertEqual((fresh["state"], fresh["strikes"]), ("Watchlist", 1))
        self.assertIsNone(fresh["persistenceHit"])

    def test_concurrent_policy_writes_have_one_winner(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        self.sample()
        barrier = Barrier(2)

        def update():
            with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
                barrier.wait()
                try:
                    command(db, SCOPE, 1, AT + 101, policy=dict(mode="paper", loss=4))
                    return True
                except (ValueError, sqlite3.OperationalError):
                    return False

        with (
            patch.dict(os.environ, {"SYFRA_HEALTH_PAPER_KEY": "dummy-fixture-only" * 3}),
            ThreadPoolExecutor(2) as pool,
        ):
            self.assertEqual(sum(pool.map(lambda _: update(), range(2))), 1)
        self.assertEqual(h.policy(self.db, SCOPE)["version"], 1)

    def test_two_workers_do_not_dispatch_or_duplicate_a_suspended_signal(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from execution.store import open_ledger
        from execution.tests.test_engine import CFG, cycle_account

        sim, key, row = self.simulated_live()
        command(
            sim.db, key, 2, sim.t, "pause", destination="live", strategy=row["strategy"], identity=row["id"]
        )
        sim.add_signal()
        ready = Barrier(2, timeout=5)

        def process():
            with closing(open_ledger(sim.root / "live")) as db:
                ready.wait()
                cycle_account(db, CFG, sim.path, sim.factory, sim.adapter, lambda: sim.t)

        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: process(), range(2)))
        sim.cycle()
        self.assertFalse(sim.v.calls)
        self.assertEqual(sim.db.execute("SELECT count(*) FROM decisions").fetchone()[0], 1)
        signals = h.report(sim.db, key[0], sim.t)["signals"]
        self.assertEqual(len(signals), 1)
        self.assertTrue(signals[0]["applied"])

    def test_cached_open_marks_never_erase_closed_losses_or_duplicate_funding(self):
        self.db.execute("CREATE TABLE trades(value TEXT)")
        closed = dict(
            SPEC,
            opened_ms=1,
            closed_at="1970-01-01T00:00:04Z",
            net_before_funding="-1",
            fees_usdt="1",
            funding_usdt="0.25",
        )
        self.db.execute("INSERT INTO trades VALUES(?)", (json.dumps(closed),))
        active = dict(
            SPEC,
            opened_ms=6000,
            side="short",
            price="100",
            mark_price="102",
            quantity="2",
            mark_at_ms=AT,
            entry_fee=".1",
            funding_posted="0",
        )
        st = dict(funding=[], positions={"XUSDT": active})

        def step(t):
            h.paper_checkpoint(self.db, "a", t, [SPEC], {}, "c", st, 100)
            return h.report(self.db, SCOPE[0], t)["items"][0]

        self.assertEqual(step(AT)["result"], -4.85)
        active.update(mark_price="98", mark_at_ms=AT + 1)
        with patch.object(h, "performance", side_effect=AssertionError("Unnecessary history replay")):
            self.assertEqual(step(AT + 1)["result"], 3.15)
        st["funding"] = [dict(symbol="XUSDT", opened_ms=1)]
        self.assertIsNone(step(AT + 2)["result"])
        st["funding"] = []
        self.db.execute("UPDATE trades SET value=?", (json.dumps(dict(closed, funding_usdt="0.5")),))
        self.assertEqual(step(AT + 3)["result"], 3.4)

    def test_refresh_and_admission_preserve_reversal_transaction_boundaries(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE trades(value TEXT)")
            command(db, SCOPE, 1, AT, policy=dict(mode="paper"))
            state = dict(positions={}, funding=[])
            for at in (AT, AT + 1):
                h.paper_checkpoint(db, "a", at, [SPEC], {}, "c", state, 100)
                self.assertFalse(db.in_transaction)
            x = h.report(db, SCOPE[0], AT + 1)["items"][0]
            command(db, SCOPE, 2, AT + 1, "pause", identity=x["id"], strategy="x")
            signal = dict(bar_end=AT + 2, side="long")
            self.assertTrue(h.paper_veto(db, "a", SPEC, signal, AT + 2, "reserve"))
            self.assertFalse(db.in_transaction)
            db.execute("BEGIN IMMEDIATE")
            self.assertTrue(h.paper_veto(db, "a", SPEC, signal, AT + 2, "select"))
            self.assertTrue(db.in_transaction)
            db.rollback()
            self.assertEqual(h.report(db, SCOPE[0], AT + 2)["signals"], [])

    def test_fixed_fill_observation_is_prospective_and_variant_specific(self):
        s = dict(strategy="x", receipt=h.digest("r"), symbol="XUSDT", proposed=True, applied=False, time=AT)
        status = dict(risk=dict(campaign="c"), signals=[s])
        t = dict(trade(1, -10), origin="monitor", opened=AT)
        receipts = {"1": "r"}
        h.observe_effect(
            status, [dict(t, strategy="b"), dict(t, opened=AT - 1), dict(t, origin="manual")], receipts
        )
        self.assertNotIn("observedNet", s)
        h.observe_effect(status, [t], receipts)
        self.assertEqual(s["observedNet"], -10)
        s.update(side="short", sourcePrice=100)
        actual = dict(t, entry=99, side="short", opened=AT + 80)
        h.observe_effect(status, [actual], receipts)
        self.assertEqual((actual["entryGapBps"], s["fillDelay"]), (100, 80))
        duplicate = dict(actual)
        del duplicate["entryGapBps"]
        h.observe_effect(status, [duplicate, duplicate], receipts)
        self.assertNotIn("entryGapBps", duplicate)
