import unittest
from decimal import Decimal as D
from types import SimpleNamespace

from candidates import sweep_strategy
from market import STEP
from paper_replay import advance_order, simulate_paper
from prepare_research import prepare
from research_profile import DEFAULT_PROFILE, campaign_id, normalize_profile
from sweep_bracket import EXIT_MODE

POLICY = dict(entryMode="market", exitMode="market", positionSizing="margin_per_slot", leverage=10, maxSpreadBps=15)
SPEC = SimpleNamespace(tick_size=D(".01"), quantity_step=D(".001"), minimum_quantity=D(".001"), minimum_notional=D(5))


def replay(mode="market", exit_mode="market", reward=3, window=120, *, minutes=None, rising=True, **policy):
    bars = [(100, 102, 98, 100), (100, 145 if rising else 102, 99, 100), (100, 101, 98, 99)]
    prices = {i*STEP: (D(o), D(c)) for i, (o,h,l,c) in enumerate(bars)}
    extrema = {i*STEP: (D(h), D(l)) for i, (o,h,l,c) in enumerate(bars)}
    profile = dict(DEFAULT_PROFILE, paperExecution=dict(POLICY, entryMode=mode, exitMode=exit_mode, **policy),
                   exitMode=EXIT_MODE, riskRewardMultiple=reward, maxPositions=20, entryWindowSeconds=window)
    return simulate_paper((prices, prices, {}, 1000*STEP), extrema, {0:1}, SPEC, 0, 3*STEP,
                          profile=profile, hold=None, minutes=minutes)


class PaperReplay(unittest.TestCase):
    def test_gap_beyond_wick_declines_entry_without_fees_or_incomplete_oos(self):
        prices = {i*STEP:(D(100 if not i else 90),D(100 if not i else 90)) for i in range(3)}
        bounds = {i*STEP:(D(101 if not i else 91),D(98 if not i else 89)) for i in range(3)}
        profile = dict(DEFAULT_PROFILE, paperExecution=POLICY, exitMode=EXIT_MODE, maxPositions=20)
        result = simulate_paper((prices,prices,{},1000*STEP), bounds, {0:1}, SPEC, 0, 3*STEP,
                                profile=profile, hold=None)
        self.assertEqual((result["ledger_complete"], result["trade_ledger"], result["position_at_last_mark"]),
                         (True, [], None))
        self.assertEqual(D(result["final_equity"]), D(profile["initialCapitalUsdt"]))

    def test_native_profile_and_identity_include_the_requested_reward(self):
        ids, hashes = set(), set()
        for r, suffix in ((3,"3r"),(6,"6r"),(10,"10r"),(20,"20r"),(1.5,"1p5r")):
            profile = dict(DEFAULT_PROFILE, paperExecution=POLICY, exitMode=EXIT_MODE, riskRewardMultiple=r)
            self.assertEqual(normalize_profile(profile)["riskRewardMultiple"], r)
            prepared = prepare(profile)
            ids.add(campaign_id("a"*64, profile))
            hashes.add(prepared["model"]["modelsHash"])
            self.assertEqual(sweep_strategy("BTCUSDT", None, 250, r).name, "BTCUSDT:wick_sweep_"+suffix)
        self.assertEqual((len(ids),len(hashes)), (5,5))
        for extra in (dict(riskRewardMultiple=6), dict(paperExecution=dict(POLICY, exitMode="IOC")),
                      dict(paperExecution=POLICY, exitMode=EXIT_MODE, riskRewardMultiple=False)):
            with self.assertRaises(ValueError):
                normalize_profile(dict(DEFAULT_PROFILE, **extra))

    def test_stop_modes_survive_prepare_and_invalid_method_is_rejected(self):
        ids = set()
        for mode in ("market", "limit_gtc", "chase_once", "chase_continuous"):
            profile = dict(DEFAULT_PROFILE, exitMode=EXIT_MODE, riskRewardMultiple=6, paperExecution=dict(POLICY, stopMode=mode))
            self.assertEqual(prepare(profile)["profile"]["paperExecution"]["stopMode"], mode)
            ids.add(campaign_id("a"*64, profile))
        self.assertEqual(len(ids), 4)
        with self.assertRaises(ValueError):
            normalize_profile(dict(DEFAULT_PROFILE, exitMode=EXIT_MODE, paperExecution=dict(POLICY, stopMode="IOC")))

    def test_market_profit_is_based_on_actual_simulated_fill_and_slot_margin(self):
        for reward in (3,6,10,20):
            trade, = replay(reward=reward)["trade_ledger"]
            entry, stop, target = map(D, (trade["entry"],trade["stop"],trade["target"]))
            self.assertEqual((stop, target), (D(98), entry + reward*(entry-stop)))
            self.assertEqual(trade["exit_reason"], "take_profit")
            nominal = D(trade["signed_quantity"]) * entry
            self.assertTrue(490 < nominal <= 500)
            self.assertLessEqual(nominal / 10 + D(trade["entry_fee"]), 50)
        self.assertFalse(replay(maxSpreadBps=1)["trade_ledger"])

    def test_limit_and_chase_only_fill_at_or_through_the_opposite_quote_after_posting(self):
        for mode, expected in (("limit_gtc", 99), ("chase_once", 109), ("chase_continuous", 119)):
            order = {"mode":mode, "direction":1}
            for stamp, last in enumerate((100,110,120)):
                self.assertIsNone(advance_order(order, stamp, D(last), D(1)))
            self.assertEqual(order["limit"], D(expected))
            self.assertIsNone(advance_order(order, 3, D(expected), D(1)))
            # Commit a later marketable print at the most recently confirmed limit.
            limit = order["limit"]
            self.assertEqual(advance_order(order, 4, limit - 1, D(1)), limit)

    def test_close_after_deadline_cannot_fill_passive_entry(self):
        minute = {ts: (D(100), D(102), D(90), D(100)) for ts in range(0, STEP*3, 60_000)}
        minute[STEP + 120_000] = (D(100),D(100),D(90),D(90))
        result = replay(mode="limit_gtc", minutes=minute)
        self.assertTrue(result["ledger_complete"])
        self.assertFalse(result["trade_ledger"])
        self.assertIsNone(result["position_at_last_mark"])
        result = replay(mode="limit_gtc", minutes=minute, window=180)
        self.assertEqual(result["trades"], 1)
        trade, = result["trade_ledger"]
        self.assertEqual(trade["exit_reason"], "stop_loss")

    def test_take_profit_limit_is_protected_by_stop_and_cannot_double_close(self):
        minute = {ts:(D(100),D(100),D(100),D(100)) for ts in range(0, STEP*3, 60_000)}
        # First take-profit touch posts a passive order. There is no later fill at the target.
        minute[STEP+60_000] = (D(100),D(110),D(99),D(100))
        minute[STEP+120_000] = (D(100),D(101),D(95),D(96))
        for mode in ("limit_gtc","chase_once","chase_continuous"):
            trade, = replay(exit_mode=mode, minutes=minute)["trade_ledger"]
            self.assertEqual(trade["exit_reason"], "stop_loss")

    def test_passive_stop_supersedes_working_target_then_stays_armed_until_a_later_fill(self):
        minute = {ts:(D(100),)*4 for ts in range(0, STEP*3, 60_000)}
        minute[STEP+60_000] = (D(100),D(110),D(99),D(100))
        # Gap through the stop. The sell order joins the ask at 96.01. LAST falls
        # further, so there is no executable bid even though the stop triggered.
        for ts in range(STEP+120_000, STEP*3, 60_000):
            minute[ts] = (D(96),)*4
        for mode in ("limit_gtc","chase_once","chase_continuous"):
            pending = replay(exit_mode="limit_gtc", stopMode=mode, minutes=minute)
            self.assertEqual((pending["trades"], pending["open_position_at_oos_end"]), (0, True))
            active = pending["position_at_last_mark"]["pending_exit"]
            self.assertEqual((active["reason"], active["mode"], D(active["limit"])), ("stop_loss", mode, D("96.01")))

        minute[STEP+180_000] = (D(95),D(95),D(94),D(94))
        minute[STEP+240_000] = (D(110),)*4
        for mode, price in (("limit_gtc","96.01"),("chase_once","95.01"),("chase_continuous","94.01")):
            trade, = replay(exit_mode="limit_gtc", stopMode=mode, minutes=minute)["trade_ledger"]
            self.assertEqual((trade["exit_reason"], trade["exit_ms"], trade["exit_order_mode"], D(trade["exit"])),
                             ("stop_loss", STEP+240_000, mode, D(price)))
        default, = replay(exit_mode="limit_gtc", minutes=minute)["trade_ledger"]
        explicit, = replay(exit_mode="limit_gtc", stopMode="market", minutes=minute)["trade_ledger"]
        self.assertEqual((default["exit_reason"], default["exit_ms"], default), ("stop_loss",STEP+120_000,explicit))
