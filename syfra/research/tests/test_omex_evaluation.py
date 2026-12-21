from dataclasses import replace
from decimal import Decimal as D
import unittest
from unittest.mock import patch

from research.omex_evaluation import execution_outcome, historical_inputs, mark_outcome
from research.omex_history import HistoryCut, OmexHistoryError, SpreadCut
from research.omex_reactions import Admission, Quote, Zone, evaluate_reactions
from research.tests.test_omex_reactions import B, S, candle, frame, with_prefix


class OmexEvaluationTest(unittest.TestCase):
    def test_history_reports_route_failure_beside_completed_cuts(self):
        observed = SpreadCut(B, "valid", None, True, D("100"), D("100.01"), D("1"),
                             B - 500, B - 450, B - 400, B + 50, "first-day")
        error = OmexHistoryError("spread", "A API retornou HTTP 429.", http_status=429)
        error.partial = (HistoryCut("BTCUSDT", B, observed, None), HistoryCut("ETHUSDT", S, observed, None))
        with patch("research.omex_history.read_cutoffs", side_effect=[error, ()]) as read:
            spread, flows, errors = historical_inputs("http://127.0.0.1:18501", "BTCUSDT", {B, S})
        self.assertEqual(spread, {B: observed})
        self.assertEqual(flows, {})
        self.assertIn("429", errors["spread"])
        self.assertEqual([call.kwargs for call in read.call_args_list],
                         [{"include_spread": True, "include_flow": False}, {"include_spread": False, "include_flow": True}])

    def test_historical_reference_joins_fifteen_minute_closes_on_the_authorizing_clock(self):
        reaction = candle(S + B, 102, 104, 99, 102)
        zone = Zone("zone", "binance", D(100), D(101), reaction.open_ms - 50, reaction.end_ms)
        frames = [frame(S, 100), frame(2 * S, 105)]
        candidates = evaluate_reactions(with_prefix(reaction), [zone], frames, max_age_bars=16).candidates
        confirmation, = [candidate for candidate in candidates if candidate.timing == "pivot_break_2h"]
        auth = confirmation.authorized_at_ms
        horizon = auth + 8 * B
        close_at_cutoff = replace(candle(auth - B, 100, 102, 99, 100), evidence_id="exact-cut")
        close_at_horizon = replace(candle(horizon - B, 101, 103, 99, 101), evidence_id="forward-mark")
        observed = Quote(auth + 5000, auth + 5000, D(102), D(103), "actual-post-close")
        row = Admission(confirmation, observed, D(10), None, None, "eligible")

        mark = mark_outcome(row, {auth: close_at_cutoff, horizon: close_at_horizon}, horizon + B)
        self.assertEqual(mark["authorizationClose"], D(100))
        self.assertEqual(mark["authorizationMarkEvidence"], "exact-cut")
        self.assertEqual(mark["directionalReturnBps"], D(100))
        self.assertEqual(execution_outcome(row, mark)["entry"], D(103))

        without_cutoff_close = mark_outcome(row, {horizon: close_at_horizon}, horizon + B)
        self.assertNotIn("directionalReturnBps", without_cutoff_close)
        self.assertEqual(execution_outcome(row, without_cutoff_close)["netReturnBps"],
                         execution_outcome(row, mark)["netReturnBps"])
        self.assertIsNone(mark_outcome(row, {auth: close_at_cutoff, horizon: close_at_horizon}, horizon + 500))


if __name__ == "__main__":
    unittest.main()
