"""Run only in the common offline motor sandbox, with the actual sibling Monitor."""

from copy import deepcopy
from datetime import date
import sys
import unittest
from validation.sources import WORKER
from execution.tests.test_strategy_health import command
from execution import strategy_health as h


class NativeComparison(unittest.TestCase):
    def test_pure_checkpoint_contract(self):
        from mm_engine import vigia_checkpoint as native
        from mm_engine.rpc.handlers import build_default_handlers

        handlers = build_default_handlers()
        for name in ("status", "pause_member", "resume_member", "retire_member", "risk_status"):
            self.assertIn("exec." + name, handlers)
        today = date(2026, 12, 14)
        base = dict(
            id="fixture",
            trades_real=30,
            adherence_pct=50,
            dd_pct=4,
            valido_ate="2027-01-01",
            travas=dict(dd_p95_pct=5, aderencia_min_pct=50, min_trades_julgar=30),
        )
        for change, expected in [
            ({}, "ok"),
            (dict(dd_pct=5), "pausar"),
            (dict(adherence_pct=49), "reminerar"),
            (dict(adherence_pct=49, trades_real=29), "ok"),
            (dict(valido_ate="2026-01-01"), "revalidar"),
        ]:
            item = dict(base, **change)
            before = deepcopy(item)
            verdict = native.veredito_do_setup(item, hoje=today)
            self.assertEqual(verdict["veredito"], expected)
            self.assertEqual(native.checkpoint_do_run({"strategies": [item]}, hoje=today), [verdict])
            self.assertEqual(before, item)
        missing = native.veredito_do_setup({}, hoje=today)
        self.assertTrue(missing["notas"])
        self.assertEqual(missing["veredito"], "ok")
        row = h.evaluate(
            {},
            dict(h.performance([], 100, h.DEFAULT), result=0, positions=0),
            {},
            dict(reasons=[]),
            h.DEFAULT,
            100,
        )
        self.assertEqual(row["state"], "Warming up")

    def test_paper_monitor_keeps_other_contract_and_expiry(self):
        sys.path.insert(0, str(WORKER / "monitor"))
        self.addCleanup(sys.path.pop, 0)
        from test_shared_entries import SharedEntriesTest, spec, END, CAMPAIGN, market

        sim = SharedEntriesTest()
        sim.setUp()
        self.addCleanup(sim.doCleanups)
        key = h.paper_scope(None), CAMPAIGN
        group = [spec(), spec(hold=16), spec("ETHUSDT")]
        now = END + 800
        command(sim.db, key, 1, now, policy=dict(mode="paper", loss=10))
        status = sim.cycle(group, now)
        self.assertFalse(status["errors"])
        row = next(
            m for m in h.report(sim.db, key[0], now)["items"] if m["strategy"] == group[1]["strategy_id"]
        )
        command(sim.db, key, 2, now, "pause", identity=row["id"], strategy=row["strategy"])
        first = sim.cycle(group, now + market.STEP)
        self.assertFalse(first["errors"])
        self.assertEqual([p["symbol"] for p in first["positions"]], ["ETHUSDT"])
        eth = next(m for m in h.report(sim.db, key[0], now + market.STEP)["items"] if m["symbol"] == "ETHUSDT")
        command(sim.db, key, 3, now + market.STEP, "pause", identity=eth["id"], strategy=eth["strategy"])
        later = sim.cycle(group, now + market.STEP * 2)
        self.assertEqual(later["positions"][0]["exit_ms"], first["positions"][0]["exit_ms"])
