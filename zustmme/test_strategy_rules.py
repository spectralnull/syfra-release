from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace
import unittest

from quantinsight.structure_flow.common import Candle, book_for
from quantinsight.structure_flow.sweep import SweepConfig, SweepDetector
from quantinsight.structure_flow.zones import Zone, ZoneFrame
from strategy_rules import STEP, evaluate_pair, _ranked_zones, required_source


class Tape:
    sweep_minutes = 15

    def __init__(self, book, opening, sweep):
        self.book, self.opening, self.sweep = book, opening, sweep

    def cutoff(self, t, **kwargs):
        return SimpleNamespace(digest=str(t))

    def zone_source_at(self, t, cut):
        if self.opening and self.opening.available_at_ms <= t:
            return {"effective_ms": self.opening.effective_ms, "revision": self.opening.revision,
                    "source_type": self.opening.source_type, "price_basis": self.opening.price_basis,
                    "status": self.opening.status, "valid_until_ms": self.opening.valid_until_ms,
                    "snapshot_id": self.opening.snapshot_id}

    def zone_version(self, stamp, revision):
        return self.opening

    def latest(self, lane, end, cut):
        assert lane == "sweep"
        return self.sweep


class TestPolicy(unittest.TestCase):
    end = 19 * STEP

    def zone(self, book, side, step=STEP):
        low, high = (97, 98) if side == "long" else (103, 104)
        return Zone(book, "LAST", side, 1, D(low), D(high), D(low+high)/2, "pivot", "proxy",
                    "pivot_low" if side == "long" else "pivot_high", "fixture", None, None, None,
                    "price_proxy", None, 0, 0, 0, 0, 32*step, "fixture", "pivot-config", "config", "pivot")

    def native_sweep(self, symbol, side, minutes=15):
        step = minutes * 60_000
        book = book_for("bybit", symbol)
        zones = (self.zone(book, "long", step), self.zone(book, "short", step))
        frames = ZoneFrame(book, "LAST", 0, 0, 0, "pivot_frame", zones,
                           valid_until_ms=32*step, source_type="pivot")
        detector = SweepDetector(book, minutes, SweepConfig(D(".1")), price_basis="LAST")
        for i in range(19):
            high, low, close = 101, 99, 100
            if i == 18:
                if side in ("long", "both"):
                    low = 96
                if side in ("short", "both"):
                    high = 105
            candle = Candle(book, minutes, "LAST", i*step, (i+1)*step, D(100), D(high), D(low), D(close),
                            (i+1)*step, (i+1)*step, str(i))
            sweep = detector.push(candle, frames)
        tape = Tape(book, frames, sweep)
        tape.sweep_minutes = minutes
        return tape

    def assess(self, tape, delay=0):
        return evaluate_pair(tape, end_ms=self.end, decision_ms=self.end+delay, close=100, perspective="as_known")

    def test_two_hour_closed_wicks_give_directional_receipts_and_honor_close_deadline(self):
        end = 19 * 120 * 60_000
        for side, other in (("long", "short"), ("short", "long")):
            tape = self.native_sweep("BTCUSDT", side, 120)
            def at(close, decision):
                return evaluate_pair(tape, end_ms=close, decision_ms=decision, close=100,
                                     perspective="as_known", entry_window_seconds=120)
            pair = at(end, end + 120_000)
            self.assertEqual((pair[side].outcome, pair[other].outcome), ("PASS", "FAIL"))
            self.assertEqual(at(end, end + 120_001)[side].outcome, "UNAVAILABLE")
            with self.assertRaises(ValueError):
                at(end - STEP, end - STEP)

    def test_btc_eth_and_alts_share_the_same_confirmed_pivot_source(self):
        self.assertEqual(required_source("XRPUSDT"), "pivot_proxy")
        for symbol, side, opposite in (("BTCUSDT", "long", "short"), ("ETHUSDT", "short", "long")):
            with self.subTest(symbol=symbol):
                tape = self.native_sweep(symbol, side)
                pair = self.assess(tape)
                self.assertEqual((pair[side].outcome, pair[opposite].outcome), ("PASS", "FAIL"))
                self.assertEqual(pair[side].features["zone_source"], "pivot_proxy")
                self.assertEqual(pair[side].features["price_basis"], "LAST")
                self.assertIn(tape.opening.evidence_id, pair[side].evidence_ids)

    def test_pivot_confluence_then_distance_and_no_future_zones(self):
        book = book_for("bybit", "BTCUSDT")
        first = self.zone(book, "long")
        far = replace(first, cluster_id="far", lower=D(91), upper=D(93), center=D(92))
        neighbor = replace(far, cluster_id="overlap", lower=D(90), upper=D(92), center=D(91))
        future = replace(first, cluster_id="future", available_at_ms=self.end-STEP+1)
        frame = ZoneFrame(book, "LAST", 0, self.end, self.end, "fixture", (first, far, neighbor, future),
                          source_type="pivot", valid_until_ms=32*STEP)
        result = _ranked_zones(frame, D(100), "long", self.end-STEP, self.end)
        self.assertEqual(set(result), {"far"})
        self.assertEqual(result["far"]["overlapping_pivots"], 2)

    def test_partial_sweep_preserves_native_intrabar_reason(self):
        tape = self.native_sweep("BTCUSDT", "long")
        features = {**tape.sweep.features, "source_status": "VALID", "search_status": "PARTIAL"}
        tape.sweep = replace(tape.sweep, status="PARTIAL", reasons=("intrabar_zone_change",), features=features)
        for decision in self.assess(tape).values():
            self.assertEqual((decision.outcome, decision.reasons), ("UNAVAILABLE", ("intrabar_zone_change",)))
            self.assertEqual(decision.features["sweep_frame"]["status"], "PARTIAL")
            self.assertEqual(decision.features["sweep_frame"]["source_status"], "VALID")
            self.assertEqual(decision.features["zone_source"], "pivot_proxy")

    def test_unobserved_frame_is_distinguished_from_invalid_native_data(self):
        tape = self.native_sweep("BTCUSDT", "long")
        original = tape.sweep
        tape.sweep = replace(original, available_at_ms=self.end+1)
        late = self.assess(tape)["long"]
        self.assertEqual(late.reasons, ("sweep_frame_published_late",))
        self.assertNotIn("sweep_frame", late.features)
        tape.sweep = None
        self.assertEqual(self.assess(tape)["long"].reasons, ("sweep_frame_missing",))

    def test_double_sweep_does_not_choose_a_side(self):
        pair = self.assess(self.native_sweep("BTCUSDT", "both"))
        for decision in pair.values():
            self.assertEqual(decision.outcome, "FAIL")
            self.assertEqual(decision.reasons, ("opposing_wick_rejections",))

    def test_inclusive_configured_deadline(self):
        tape = self.native_sweep("BTCUSDT", "long")
        for latency, expected in ((14999, "PASS"), (15000, "PASS"), (15001, "UNAVAILABLE")):
            with self.subTest(latency=latency):
                decision = evaluate_pair(tape, end_ms=self.end, decision_ms=self.end+latency,
                                         close=100, perspective="as_known", entry_window_seconds=15)["long"]
                self.assertEqual(decision.outcome, expected)
                self.assertEqual(decision.valid_until_ms, self.end + 15001)

    def test_explicit_long_window_is_measured_from_bar_close(self):
        tape = self.native_sweep("BTCUSDT", "long")
        for seconds in (120, 3600):
            for delay, expected in ((1, "PASS"), (seconds * 1000, "PASS"), (seconds * 1000 + 1, "UNAVAILABLE")):
                with self.subTest(seconds=seconds, delay=delay):
                    decision = evaluate_pair(tape, end_ms=self.end, decision_ms=self.end + delay, close=100,
                                             perspective="as_known", entry_window_seconds=seconds)["long"]
                    self.assertEqual(decision.outcome, expected)
                    self.assertEqual(decision.valid_until_ms, self.end + seconds * 1000 + 1)
        self.assertEqual(self.assess(tape, 1)["long"].valid_until_ms, self.end + 1 + 60_000)

    def test_late_decision_and_missing_opening_evidence(self):
        tape = self.native_sweep("BTCUSDT", "long")
        self.assertEqual(self.assess(tape, 30000)["long"].outcome, "PASS")
        self.assertIn("decision_deadline_missed", self.assess(tape, 30001)["long"].reasons)
        tape.opening = replace(tape.opening, available_at_ms=self.end-STEP+1)
        decision = self.assess(tape)["long"]
        self.assertEqual(decision.outcome, "UNAVAILABLE")
        self.assertEqual(decision.features["zone_source"], "unavailable")
        self.assertIn("opening_pivot_zones_unavailable", decision.reasons)


if __name__ == "__main__":
    unittest.main()
