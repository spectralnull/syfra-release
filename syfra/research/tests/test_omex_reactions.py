from dataclasses import replace
from decimal import Decimal as D
import unittest

from research.omex_reactions import (
    BAR_MS, ENTRY_WINDOW_MS, FUNDING_MAX_AGE_MS, STRUCTURE_MS, Admission, Candle, Observation, Quote, Structure, Zone,
    compare_variants, evaluate_reactions, execution_evidence,
)


B = BAR_MS
S = STRUCTURE_MS


def candle(opened, op, high, low, close):
    return Candle(opened, opened + B + 1000, D(op), D(high), D(low), D(close))


def frame(end, close, high=103, low=97, available=None):
    return Structure(end, end + 500 if available is None else available, D(close), D(high), D(low),
                     "BULLISH", high_pivot_id=f"high-{end}", low_pivot_id=f"low-{end}")


def with_prefix(first, *later):
    return [candle(first.open_ms - B, 107, 109, 106, 108), first, *later]


class OmexReactionsTest(unittest.TestCase):
    def test_rejection_and_continuation_freeze_zone_and_structure_for_both_directions(self):
        zone = Zone("zone", "binance", D(100), D(101), S + B - 50, S + 3 * B, "v1")
        revision = replace(zone, lower=D(120), upper=D(121), evidence_id="v2", available_at_ms=S + 2 * B)
        for sign in (1, -1):
            with self.subTest(sign=sign):
                side = "long" if sign == 1 else "short"
                first = candle(S + B, 102, 104, 99, 102) if sign == 1 else candle(S + B, 99, 103, 98, 99)
                second = candle(S + 2 * B, 103, 105, 102, 104) if sign == 1 else candle(S + 2 * B, 99, 99, 96, 98)
                structures = [frame(S, 100), frame(2 * S, 100 + sign * 10, high=130, low=70)]
                analysis = evaluate_reactions(with_prefix(first, second), [revision, zone], structures, max_age_bars=14)
                self.assertEqual(analysis.coverage["touches"], 1)
                index = {(row.family, row.timing): row for row in analysis.candidates}
                self.assertEqual(len(index), 4)
                for row in index.values():
                    self.assertEqual((row.side, row.zone, row.pivot), (side, zone, D(103 if sign == 1 else 97)))
                    self.assertEqual(row.expires_at_ms - row.authorized_at_ms, ENTRY_WINDOW_MS)
                self.assertEqual(index["rejection", "reaction_15m"].authorized_at_ms, first.end_ms)
                self.assertEqual(index["continuation", "reaction_15m"].authorized_at_ms, second.end_ms)
                self.assertEqual(index["rejection", "pivot_break_2h"].authorized_at_ms, 2 * S)
                self.assertEqual(index["continuation", "pivot_break_2h"].authorized_at_ms, 2 * S)

    def test_mid_candle_publication_and_late_touch_pivot_are_not_known_at_touch(self):
        first = candle(S, 102, 104, 99, 102)
        second = candle(S + B, 103, 105, 99, 104)
        zone = Zone("zone", "binance", D(100), D(101), S + 20, S + 3 * B)
        of_late_zone = evaluate_reactions(with_prefix(first, second), [zone], [frame(S, 100, available=S)], max_age_bars=14)
        self.assertFalse(of_late_zone.candidates)
        self.assertEqual(of_late_zone.coverage["unobserved_first_touch"], 1)
        of_late_pivot = evaluate_reactions(with_prefix(first), [replace(zone, available_at_ms=S - 50)],
                                          [frame(S, 100)], max_age_bars=14)
        self.assertFalse(of_late_pivot.candidates)
        self.assertEqual(of_late_pivot.coverage["missing_touch_structure"], 1)

    def test_same_time_2h_is_context_but_not_post_reaction_confirmation(self):
        first = candle(2 * S - B, 102, 104, 99, 102)
        zone = Zone("zone", "binance", D(100), D(101), first.open_ms - 50, first.end_ms)
        frames = [frame(S, 100), frame(2 * S, 105), frame(3 * S, 106)]
        out = evaluate_reactions(with_prefix(first), [zone], frames, max_age_bars=17)
        self.assertEqual(len(out.candidates), 1)
        primary = out.candidates[0]
        self.assertEqual(primary.context.end_ms, 2 * S)
        self.assertEqual(primary.frozen_structure.end_ms, S)

    def test_a_candle_gap_never_counts_as_a_confirmed_touch_or_second_close(self):
        zone = Zone("zone", "binance", D(100), D(101), S + 2 * B - 10, S + 8 * B)
        before = candle(S + B, 104, 105, 102, 104)
        after = candle(S + 3 * B, 104, 105, 99, 104)
        out = evaluate_reactions([before, after], [zone], [frame(S, 100)], max_age_bars=8)
        self.assertFalse(out.candidates)
        self.assertEqual(out.coverage["missing_candles"], 1)

    def test_confirmation_cannot_skip_a_missing_two_hour_close(self):
        first = candle(S + B, 102, 104, 99, 102)
        zone = Zone("zone", "binance", D(100), D(101), first.open_ms - 50, first.end_ms)
        structures = [frame(S, 100), frame(3 * S, 100), frame(4 * S, 110)]
        out = evaluate_reactions(with_prefix(first), [zone], structures, max_age_bars=32)
        self.assertEqual([row.timing for row in out.candidates], ["reaction_15m"])
        self.assertEqual(out.coverage["missing_confirmation_context"], 1)

    def test_execution_pairs_use_observed_spread_within_authorizing_window(self):
        first = candle(S + B, 102, 104, 99, 102)
        zone = Zone("zone", "binance", D(100), D(101), first.open_ms - 50, first.end_ms)
        candidate, = evaluate_reactions(with_prefix(first), [zone], [frame(S, 100)], max_age_bars=8).candidates
        cut = candidate.authorized_at_ms
        funding = [Observation(cut - B, cut - B, D("-0.0001"), "funding")]
        flow = [Observation(cut - B, cut - B, D(5), "wrong-cut"), Observation(cut, cut + 6_000, D(2), "correct-cut")]
        quotes = [Quote(cut - 1, cut + 6_001, D(100), D("100.01")),
                  Quote(cut + 5_000, cut + 5_000, D(100), D("100.01")),
                  Quote(cut + 6_100, cut + 6_100, D(100), D("100.20"), "spread-too-wide"),
                  Quote(cut + 6_200, cut + 6_200, D(100), D("100.05"), "later-cheaper-quote")]
        row, = execution_evidence([candidate], quotes, funding, flow)
        self.assertEqual(row.quote.evidence_id, "spread-too-wide")
        self.assertEqual(row.position_flow.evidence_id, "correct-cut")
        self.assertEqual(row.status, "spread_exceeds_limit")
        row, = execution_evidence([candidate], [replace(quotes[-1], available_at_ms=candidate.expires_at_ms)], funding, flow)
        self.assertEqual(row.status, "missing_bbo")
        row, = execution_evidence([candidate], [quotes[-1]], funding, flow)
        self.assertTrue(row.paired)
        stale_funding = [Observation(cut - FUNDING_MAX_AGE_MS - 1, cut - 1, D("-0.0001"))]
        row, = execution_evidence([candidate], [quotes[-1]], stale_funding, flow)
        self.assertIsNone(row.funding)
        self.assertFalse(row.paired)

    def test_comparison_freezes_lifetime_and_thresholds_using_training_only(self):
        first = candle(S+B, 102, 104, 99, 102)
        zone = Zone("zone", "binance", D(100), D(101), first.open_ms - 50, first.end_ms)
        candidate, = evaluate_reactions(with_prefix(first), [zone], [frame(S, 100)], max_age_bars=8).candidates
        oos = 5 * S
        samples = []
        for opened, age, flow, venue in [(S+B, 1, 2, "train-good"), (2*S+B, 2, 1, "train-bad"),
                                         (oos+B, 1, 1, "oos-not-allowed"), (oos+2*B, 1, 2, "oos-good"),
                                         (oos+3*B, 1, 4, "oos-missing-funding")]:
            cut = opened + age * B
            event = replace(candidate, zone=replace(zone, id=venue), touch=replace(first, open_ms=opened),
                            authorized_at_ms=cut, available_at_ms=cut + 1000)
            funding = None if venue.endswith("missing-funding") else Observation(cut-B, cut-B, D("-0.001"))
            samples.append(Admission(event, Quote(cut+1000, cut+1000, D(100), D(101)), D(10),
                                     funding, Observation(cut, cut, D(flow)), "eligible"))

        def score(entries, start, end):
            self.assertTrue(all(start <= row.candidate.touch.open_ms < end for row in entries))
            if start == oos:
                self.assertTrue(all(row.candidate.zone.id.startswith("oos") for row in entries))
            return sum((D(-2) if row.candidate.zone.id in ("train-bad", "oos-not-allowed") else D(1)
                        for row in entries), D(0))

        report = compare_variants(samples, training_start_ms=S, oos_start_ms=oos, oos_end_ms=oos+S,
                                  max_age_grid=(1, 2), funding_grid=(D("0.0005"), D("0.002")),
                                  flow_grid=(D(2), D(1)), score=score)
        base, funding, flow, both = report[:4]
        self.assertEqual((base.max_age_bars, base.training_score, base.oos_score), (1, D(1), D(-1)))
        self.assertEqual(funding.funding_threshold, D("0.0005"))
        # Both thresholds tie in training; the smaller threshold is chosen before reading OOS.
        self.assertEqual((flow.flow_threshold, both.flow_threshold), (D(1), D(1)))
        self.assertEqual(len(both.entries), 2)

    def test_signal_cohort_compares_base_and_funding_without_requiring_flow_or_book(self):
        first = candle(S + B, 102, 104, 99, 102)
        zone = Zone("zone", "binance", D(100), D(101), first.open_ms - 50, first.end_ms)
        candidate, = evaluate_reactions(with_prefix(first), [zone], [frame(S, 100)], max_age_bars=8).candidates
        train = Admission(candidate, None, None, Observation(S, S, D("-0.001")), None, "missing_bbo")
        boundary = 5 * S
        later_candle = replace(first, open_ms=boundary + B, available_at_ms=boundary + 2 * B)
        later_candidate = replace(candidate, touch=later_candle, reaction=later_candle,
                                  authorized_at_ms=later_candle.end_ms, available_at_ms=later_candle.available_at_ms)
        test = replace(train, candidate=later_candidate, funding=Observation(boundary, boundary, D("-0.001")))
        omitted = replace(test, funding=None)
        report = compare_variants((train, test, omitted), training_start_ms=S, oos_start_ms=boundary,
                                  oos_end_ms=boundary + S, max_age_grid=(1, 2), funding_grid=(D("0.0005"),),
                                  flow_grid=(), score=lambda entries, start, end: D(len(entries)),
                                  variants=("base", "funding"), cohort=lambda row: row.status == "missing_bbo")
        self.assertEqual(len(report), 8)
        self.assertEqual([(row.variant, row.oos_score, row.entries) for row in report[:2]],
                         [("base", D(1), (test,)), ("funding", D(1), (test,))])


if __name__ == "__main__":
    unittest.main()
