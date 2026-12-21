from decimal import Decimal
from io import BytesIO
import json
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
import unittest
from unittest.mock import Mock, patch

from research import omex_history as history


ORIGIN = "http://127.0.0.1:18501"
T0 = history._stamp("2026-12-11T00:00:00Z")
BAR = history.BAR_MS


def spread(cut, status="valid", *, over=False):
    return {
        "cutoff": history._utc(cut),
        "status": status,
        "reason": "cut_not_captured" if status != "valid" else None,
        "bid": None if status != "valid" else "19980" if over else "19985",
        "ask": None if status != "valid" else "20020" if over else "20015",
        "spread_bps": None if status != "valid" else "20" if over else "15",
        "within_15bps": None if status != "valid" else not over,
        "event_at": "2026-12-10T23:59:54.123Z" if cut == T0 and status == "valid" else
        history._utc(cut - 6_000) if status == "valid" else None,
        "published_at": history._utc(cut - 5_000) if status == "valid" else None,
        "observed_at": history._utc(cut - 1_000) if status == "valid" else None,
        "recorded_at": history._utc(cut + 1_000) if status == "valid" else None,
    }


def flow(cut, status="available"):
    def source(venue, valid):
        return {
            "venue": venue,
            "instrument": "BTCUSDT",
            "status": "valid" if valid else "incomplete",
            "reason": None if valid else "candle_missing",
            "complete_bars": 4 if valid else 3,
            "expected_bars": 4,
            "current": {"imbalance_pct": 1.25} if valid else None,
            "effective_cutoff": history._utc(cut) if valid else None,
        }

    return {
        "cutoff": history._utc(cut),
        "available_at": None,
        "effective_cutoff": history._utc(cut) if status == "available" else None,
        "coverage": {"valid": {"available": 2, "partial": 1, "unavailable": 0}[status], "expected": 2},
        "status": status,
        "current": {"imbalance_pct": -2.5} if status == "available" else None,
        "sources": [source("binance", status != "unavailable"), source("bybit", status == "available")],
    }


def document(dataset, start, stop, rows):
    result = {"symbol": "BTCUSDT", "quote_asset": "USDT", "interval_minutes": 15,
              "start": history._utc(start), "end": history._utc(stop), "cuts": rows}
    if dataset == "spread":
        valid = sum(row["status"] == "valid" for row in rows)
        result.update(schema_version="bybit_spread_history.v1", venue="bybit", product="linear_perpetual",
                      max_quote_age_ms=5_000, spread_limit_bps="15",
                      coverage={"requested": len(rows), "valid": valid, "unavailable": len(rows) - valid})
    else:
        result.update(schema_version="position_flow.v1", base_asset="BTC", perspective="reconciled",
                      as_known_supported=False, retrieved_at=history._utc(stop + BAR),
                      coverage={"requested_cuts": len(rows), **{
                          f"{status}_cuts": sum(row["status"] == status for row in rows)
                          for status in ("available", "partial", "unavailable")
                      }})
    return result


class OmexHistoryTest(unittest.TestCase):
    def setUp(self):
        self.opener = Mock()
        self.enterContext(patch.object(history, "tunnel_opener", return_value=self.opener))

    def response(self, *documents):
        self.opener.open.reset_mock()
        self.opener.open.side_effect = [
            item if isinstance(item, Exception) else BytesIO(json.dumps(item).encode())
            for item in documents
        ]

    def test_joins_on_asset_and_cut_preserving_nulls_and_separate_clocks(self):
        self.response(
            document("spread", T0, T0 + 3 * BAR, [
                spread(T0), spread(T0 + BAR, over=True), spread(T0 + 2 * BAR, "unavailable"),
            ]),
            document("flow", T0, T0 + 3 * BAR, [
                flow(T0, "partial"), flow(T0 + BAR), flow(T0 + 2 * BAR, "unavailable"),
            ]),
        )
        first, second, third = history.read_history(ORIGIN + "/health/ready", "BTCUSDT", T0, T0 + 3 * BAR)
        self.assertEqual([row.cutoff_ms for row in (first, second, third)], [T0, T0 + BAR, T0 + 2 * BAR])
        self.assertIs(first.spread.within_15bps, True)
        self.assertEqual(first.spread.spread_bps, Decimal("15"))
        self.assertLess(first.spread.event_ms, first.spread.published_at_ms)
        self.assertEqual(first.spread.published_at_ms, T0 - 5_000)
        self.assertEqual(first.spread.observed_at_ms, T0 - 1_000)
        self.assertEqual(first.spread.recorded_at_ms, T0 + 1_000)
        self.assertIs(second.spread.within_15bps, False)
        self.assertIsNone(third.spread.within_15bps)
        self.assertEqual(third.spread.reason, "cut_not_captured")
        self.assertIsNone(first.flow.value)
        self.assertEqual(first.flow.coverage, 1)
        self.assertEqual(first.flow.sources[1].reason, "candle_missing")
        self.assertEqual(second.flow.value, Decimal("-2.5"))
        self.assertEqual(second.flow.perspective, "reconciled")
        self.assertFalse(second.flow.as_known_supported)
        self.assertIsNone(second.flow.available_at_ms)
        self.assertGreater(second.flow.retrieved_at_ms, second.cutoff_ms)
        self.assertEqual(first.symbol, "BTCUSDT")

    def test_batches_only_target_utc_days_with_at_most_96_cuts(self):
        later = T0 + 3 * history.DAY_MS
        targets = [later + 5 * BAR, T0 + 95 * BAR, T0, T0]
        requests = []

        def reply(url, *, timeout):
            parsed = urlsplit(url)
            self.assertEqual(parsed.path, history.PATHS["spread"])
            params = parse_qs(parsed.query)
            self.assertEqual(params["asset"], ["BTC"])
            start, stop = (history._stamp(params[field][0]) for field in ("start", "end"))
            requests.append((start, stop))
            rows = [spread(cut, "unavailable") for cut in range(start, stop, BAR)]
            return BytesIO(json.dumps(document("spread", start, stop, rows)).encode())

        self.opener.open.side_effect = reply
        rows = history.read_cutoffs(ORIGIN, "BTCUSDT", targets, include_flow=False)
        self.assertEqual(requests, [(T0, T0 + history.DAY_MS), (later + 5 * BAR, later + 6 * BAR)])
        self.assertEqual([row.cutoff_ms for row in rows], sorted(set(targets)))
        self.assertTrue(all(row.flow is None for row in rows))

    def test_rejects_off_grid_cuts_or_non_loopback_inputs_before_requests(self):
        for origin, target in ((ORIGIN, T0 + 1), ("http://example.com", T0)):
            with self.subTest(origin=origin, target=target), self.assertRaises(history.OmexDataError):
                history.read_cutoffs(origin, "BTCUSDT", [target])
        self.opener.open.assert_not_called()

    def test_rejects_mismatched_range_asset_quote_threshold_and_causal_clock(self):
        for change in ("range", "asset", "threshold", "clock"):
            with self.subTest(change=change):
                row = spread(T0)
                doc = document("spread", T0, T0 + BAR, [row])
                if change == "range":
                    doc["cuts"][0]["cutoff"] = history._utc(T0 + BAR)
                elif change == "asset":
                    doc["symbol"] = "ETHUSDT"
                elif change == "threshold":
                    row["within_15bps"] = False
                else:
                    row["observed_at"] = history._utc(T0)
                self.response(doc)
                with self.assertRaises(history.OmexHistoryError) as caught:
                    history.read_cutoffs(ORIGIN, "BTCUSDT", [T0], include_flow=False)
                self.assertEqual(caught.exception.dataset, "spread")

    def test_rejects_reconciled_flow_with_fabricated_availability_or_wrong_source_cut(self):
        for change in ("as_known", "availability", "source"):
            with self.subTest(change=change):
                row = flow(T0)
                doc = document("flow", T0, T0 + BAR, [row])
                if change == "as_known":
                    doc["as_known_supported"] = True
                elif change == "availability":
                    row["available_at"] = history._utc(T0)
                else:
                    row["sources"][0]["effective_cutoff"] = history._utc(T0 - BAR)
                self.response(doc)
                with self.assertRaises(history.OmexHistoryError) as caught:
                    history.read_cutoffs(ORIGIN, "BTCUSDT", [T0], include_spread=False)
                self.assertEqual(caught.exception.dataset, "flow")

    def test_honors_retry_after_and_preserves_http_failure_channel(self):
        unavailable = HTTPError(ORIGIN, 429, "busy", {"Retry-After": "2"}, BytesIO())
        missing = HTTPError(ORIGIN, 404, "missing", {}, BytesIO())
        self.response(unavailable, missing)
        with patch.object(history.time, "sleep") as sleep, self.assertRaises(history.OmexHistoryError) as caught:
            history.read_cutoffs(ORIGIN, "BTCUSDT", [T0], include_spread=False)
        sleep.assert_called_once_with(2)
        self.assertEqual(caught.exception.dataset, "flow")
        self.assertEqual(caught.exception.http_status, 404)

    def test_preserves_successful_prior_days_and_current_spread_if_flow_fails(self):
        tomorrow = T0 + history.DAY_MS
        self.response(
            document("spread", T0, T0 + BAR, [spread(T0)]),
            document("flow", T0, T0 + BAR, [flow(T0)]),
            document("spread", tomorrow, tomorrow + BAR, [spread(tomorrow)]),
            HTTPError(ORIGIN, 503, "unavailable", {}, BytesIO()),
        )
        with self.assertRaises(history.OmexHistoryError) as caught:
            history.read_cutoffs(ORIGIN, "BTCUSDT", [T0, tomorrow, tomorrow + history.DAY_MS])
        first, second = caught.exception.partial
        self.assertEqual(first.cutoff_ms, T0)
        self.assertEqual(first.flow.value, Decimal("-2.5"))
        self.assertEqual(second.cutoff_ms, tomorrow)
        self.assertTrue(second.spread.within_15bps)
        self.assertIsNone(second.flow)
        self.assertEqual(self.opener.open.call_count, 4)


if __name__ == "__main__":
    unittest.main()
