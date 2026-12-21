import io
import json
import os
import unittest
from dataclasses import replace
from datetime import datetime
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from research.omex_evaluation import evaluate_study
from research.omex_reactions import BAR_MS, STRUCTURE_MS
from research.omex_study import DEFAULTS, study_period, timestamp
from research.omex_tunnel_market import ReconciledFunding
from research.tests.test_omex_study import TUNNEL_URL, fixture


def epoch(value):
    return int(datetime.fromisoformat(value).timestamp() * 1000)


class HistoryFixture:
    def __init__(self, wide_cut, limit_cut, uncovered_cuts=()):
        self.wide_cut = wide_cut
        self.limit_cut = limit_cut
        self.uncovered_cuts = uncovered_cuts
        self.paths = set()

    def open(self, request, timeout):
        url = urlsplit(request.full_url if hasattr(request, "full_url") else request)
        assert url.hostname == "127.0.0.1" and url.port == 18501
        self.paths.add(url.path)
        query = parse_qs(url.query)
        assert query["asset"][0] in ("BTC", "BTCUSDT")
        start, end = (epoch(query[key][0]) for key in ("start", "end"))
        clocks = list(range(start, end, BAR_MS))
        assert 1 <= len(clocks) <= 96
        payload = {"symbol": "BTCUSDT", "interval_minutes": 15, "quote_asset": "USDT",
                   "start": timestamp(start), "end": timestamp(end)}
        if url.path.endswith("/bybit-spread/history"):
            cuts = [self.spread(cut) for cut in clocks]
            valid = sum(row["status"] == "valid" for row in cuts)
            payload.update(schema_version="bybit_spread_history.v1", venue="bybit", product="linear_perpetual",
                           max_quote_age_ms=5000, spread_limit_bps="15", cuts=cuts,
                           coverage={"requested": len(clocks), "valid": valid, "unavailable": len(clocks) - valid})
        else:
            assert url.path.endswith("/position-flow/history")
            payload.update(schema_version="position_flow.v1", base_asset="BTC", perspective="reconciled",
                           as_known_supported=False, retrieved_at=timestamp(end + BAR_MS),
                           cuts=[self.flow(cut) for cut in clocks], coverage={
                               "requested_cuts": len(clocks), "available_cuts": len(clocks),
                               "partial_cuts": 0, "unavailable_cuts": 0})
        return io.BytesIO(json.dumps(payload).encode())

    def spread(self, cutoff):
        if cutoff in self.uncovered_cuts:
            return {"cutoff": timestamp(cutoff), "status": "unavailable", "reason": "cut_not_captured",
                    **{field: None for field in ("within_15bps", "bid", "ask", "spread_bps", "event_at", "published_at",
                                                "observed_at", "recorded_at")}}
        bid, ask, spread, passes = ("99.90", "100.10", "20", False) if cutoff == self.wide_cut else (
            ("99.925", "100.075", "15", True) if cutoff == self.limit_cut else ("99.99", "100.01", "2", True))
        return {"cutoff": timestamp(cutoff), "status": "valid", "reason": None,
                "bid": bid, "ask": ask, "spread_bps": spread, "within_15bps": passes,
                "event_at": timestamp(cutoff - 1800), "published_at": timestamp(cutoff - 1700),
                "observed_at": timestamp(cutoff - 1400), "recorded_at": timestamp(cutoff + 100)}

    @staticmethod
    def flow(cutoff):
        metrics = {"imbalance_pct": 2}
        return {"cutoff": timestamp(cutoff), "effective_cutoff": timestamp(cutoff), "available_at": None,
                "status": "available", "coverage": {"valid": 2, "expected": 2}, "current": metrics,
                "sources": [{"venue": venue, "status": "valid", "reason": None, "instrument": "BTCUSDT",
                             "complete_bars": 4, "expected_bars": 4,
                             "effective_cutoff": timestamp(cutoff), "current": metrics} for venue in ("binance", "bybit")]}


class OmexHistoryStudyTest(unittest.TestCase):
    def test_joined_cutoff_evidence_is_independent_of_post_authorization_execution(self):
        training, oos, end = study_period("2026-12-11", 30)
        too_wide = oos + STRUCTURE_MS + 2 * BAR_MS
        inclusive = oos + STRUCTURE_MS + 3 * BAR_MS
        history = HistoryFixture(too_wide, inclusive, (oos + 2 * STRUCTURE_MS,))
        market, clusters = fixture(training, oos)
        market = replace(market, position_flow=tuple(row for row in market.position_flow if row.effective_ms != inclusive))
        with (patch.dict(os.environ, {"SYFRA_OMEX_URL": TUNNEL_URL}),
              patch("research.omex_tunnel_market.read_market", return_value=market),
              patch("research.omex_tunnel_clusters.cluster_symbols", return_value=("BTCUSDT",)),
              patch("research.omex_tunnel_clusters.read_clusters", return_value=clusters),
              patch("research.omex_data.build_opener", return_value=history)):
            report = evaluate_study(DEFAULTS, training, oos, end)

        self.assertEqual(history.paths, {
            "/v1/terminal/derivatives/bybit-spread/history", "/v1/terminal/derivatives/position-flow/history",
        })
        operations = {row["authorizedAtMs"]: row for row in report["operations"] if row["timing"] == "reaction_15m"}
        high = operations[too_wide]
        self.assertEqual(high["spreadStatus"], "eligible")
        self.assertEqual(high["cutoffSpreadStatus"], "spread_exceeds_limit")
        self.assertIsNotNone(high["outcome"])
        self.assertIsNone(high["reference"])
        exact = operations[inclusive]
        self.assertEqual(exact["spreadStatus"], "missing_bbo")
        self.assertEqual(exact["cutoffSpreadStatus"], "eligible")
        self.assertEqual(exact["cutoffSpread"]["spread_bps"], "15")
        self.assertFalse(exact["cutoffPositionFlow"]["as_known_supported"])
        self.assertIsNone(exact["cutoffPositionFlow"]["available_at_ms"])
        self.assertIsNone(exact["outcome"])
        self.assertIsNone(exact["positionFlow"])
        self.assertIsNotNone(exact["reference"])
        confirmation = [row for row in report["operations"] if row["authorizedAtMs"] == oos + 2 * STRUCTURE_MS]
        self.assertEqual(len(confirmation), 2)
        self.assertTrue(all(row["cutoffSpreadStatus"] == "missing_bbo" and
                            row["reference"]["authorizationClose"] == "108" for row in confirmation))
        self.assertEqual(report["summary"]["positionFlowPerspective"], "mixed")
        self.assertEqual(report["summary"]["cutoffSpreadCoverage"], {"observed": 2, "unverified": 1})
        self.assertIn("funding_and_reconciled_position_flow",
                      {item["filters"] for item in report["referenceComparisons"]["groups"]})

    def test_rest_market_history_scores_references_without_claiming_admission(self):
        training, oos, end = study_period("2026-12-11", 30)
        received = end + BAR_MS
        market, clusters = fixture(training, oos)
        logical_structures = tuple(replace(frame, available_at_ms=frame.end_ms) for frame in market.structures)
        market = replace(
            market, candle_perspective="reconciled",
            candles=tuple(replace(candle, available_at_ms=received) for candle in market.candles),
            candle_receipts={candle.open_ms: received for candle in market.candles},
            structures=(), funding=(),
            reconciled_funding=tuple(ReconciledFunding(effective_ms=rate.effective_ms, received_at_ms=received,
                                                       value=rate.value, evidence_id="rest-test")
                                     for rate in market.funding),
        )
        history = HistoryFixture(None, oos + STRUCTURE_MS + 2 * BAR_MS)

        def derive(candles):
            self.assertTrue(all(candle.available_at_ms == candle.end_ms for candle in candles))
            return logical_structures

        with (patch.dict(os.environ, {"SYFRA_OMEX_URL": TUNNEL_URL}),
              patch("research.omex_tunnel_market.read_market", return_value=market),
              patch("research.omex_tunnel_market.derive_structures", side_effect=derive),
              patch("research.omex_tunnel_clusters.cluster_symbols", return_value=("BTCUSDT",)),
              patch("research.omex_tunnel_clusters.read_clusters", return_value=clusters),
              patch("research.omex_data.build_opener", return_value=history)):
            report = evaluate_study(DEFAULTS, training, oos, end)

        self.assertEqual(report["summary"]["marketHistoryPerspective"], "reconciled")
        self.assertEqual(report["summary"]["cohortStatus"], "insufficient")
        op = next(row for row in report["operations"] if row["split"] == "oos")
        self.assertEqual(op["marketClocks"]["reactionReceivedAtMs"], received)
        self.assertFalse(op["marketClocks"]["availabilityAtDecisionVerified"])
        self.assertIsNone(op["frozenStructure"]["available_at_ms"])
        self.assertIsNone(op["settledFundingHistory"]["available_at_ms"])
        self.assertIsNone(op["funding"])
        self.assertIsNone(op["outcome"])
        self.assertIsNotNone(op["reference"])
        self.assertTrue(all(row["oosMeanBps"] is None for row in report["variants"]))
        refs = {group["filters"]: group for group in report["referenceComparisons"]["groups"]}
        for group in ("reconciled_funding", "funding_and_reconciled_position_flow"):
            self.assertTrue(any(row["oosMeanBps"] is not None for row in refs[group]["variants"]))


if __name__ == "__main__":
    unittest.main()
