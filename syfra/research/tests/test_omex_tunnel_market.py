from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from research.omex_data import OmexDataError
from research.omex_reactions import BAR_MS, STRUCTURE_MS, Candle
from research.omex_tunnel_market import CANDLES_PATH, FUNDING_PATH, derive_structures, read_market, structure_candles


B = BAR_MS
S = STRUCTURE_MS
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def clock(ms):
    return EPOCH + timedelta(milliseconds=ms)


def native_candle(opened, value=100, *, minutes=15, delay=1000):
    return Candle(opened, opened + minutes * 60_000 + delay, D(value), D(value + 1), D(value - 1),
                  D(value), f"candle-{minutes}-{opened}", minutes=minutes)


def milliseconds(value):
    return (datetime.fromisoformat(value) - EPOCH) // timedelta(milliseconds=1)


def market_row(bar, *, has_receipt=True):
    return {"openTime": clock(bar.open_ms).isoformat(), "closeTime": clock(bar.end_ms - 1).isoformat(),
            "isClosed": True,
            "receivedAt": ((clock(bar.available_at_ms) + timedelta(microseconds=1)).isoformat() if has_receipt else None),
            **{name: str(getattr(bar, name)) for name in ("open", "high", "low", "close")}}


def funding_row(effective, *, available=None):
    return {"eventTime": clock(effective).isoformat(), "eventTimeMs": effective, "fundingRate": "0.00025",
            "settled": True, "receivedAt": clock(effective + 23_456).isoformat(), "availableAt": available,
            "sourceEndpoint": "GET /v5/market/funding/history"}


class FixtureOpener:
    def __init__(self, candles, funding, errors=None, *, venue="bybit"):
        self.candles = candles
        self.funding = funding
        self.errors = errors or {}
        self.venue = venue
        self.calls = []

    def open(self, url, *, timeout):
        parsed = urlsplit(url)
        query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
        start, end = (milliseconds(query[key]) for key in ("startTime", "endTime"))
        limit = int(query["limit"])
        assert parsed.netloc == "127.0.0.1:18501" and query["symbol"] == "BTCUSDT"
        assert query["venue"] == "bybit" and query["product"] == "perpetuals"
        frame = query.get("timeframe")
        self.calls.append((parsed.path, frame, start, end, limit))
        error = self.errors.get(frame or parsed.path)
        if error:
            raise HTTPError(url, error, "fixture", {}, io.BytesIO())
        payload = {"instrument": {"venue": self.venue, "product": "perpetuals", "symbol": "BTCUSDT"}}
        if parsed.path == CANDLES_PATH:
            assert query["closedOnly"] == "true"
            rows = [row for row in self.candles.get(frame, ()) if start <= milliseconds(row["openTime"]) < end]
            payload.update(timeframe=frame, candles=rows, count=len(rows))
        else:
            assert parsed.path == FUNDING_PATH
            all_rows = [row for row in self.funding if start <= row["eventTimeMs"] <= end]
            rows = all_rows[-limit:]
            incomplete = len(all_rows) > limit
            payload.update(perspective="reconciled", asKnownSupported=False, fundingRates=rows, count=len(rows),
                           coverage={"stopReason": "limit" if incomplete else "range_complete", "incompleteRange": incomplete})
        return io.BytesIO(json.dumps(payload).encode())


class OmexTunnelMarketTest(unittest.TestCase):
    def test_aligned_closed_http_pages_preserve_receipts_and_separate_reconciled_funding(self):
        first = native_candle(8 * S, delay=123_456)
        second = native_candle(8 * S + B)
        native = native_candle(8 * S, minutes=120)
        opener = FixtureOpener({"15m": [market_row(first), market_row(second, has_receipt=False)], "2h": [market_row(native)]},
                              [funding_row(8 * S - B)])
        with (patch("research.omex_tunnel_market.tunnel_opener", return_value=opener),
              patch("research.omex_tunnel_market.time.time_ns", return_value=100 * S * 1_000_000),
              patch("research.omex_tunnel_market.CANDLE_PAGE_LIMIT", 2)):
            result = read_market("http://127.0.0.1:18501/health/ready", "BTCUSDT", 8 * S, 9 * S)

        pages = [call for call in opener.calls if call[1] == "15m"]
        self.assertEqual(pages, [(CANDLES_PATH, "15m", 8 * S + offset * B, 8 * S + (offset + 2) * B, 2)
                                 for offset in range(0, 8, 2)])
        self.assertEqual(opener.calls[-2], (CANDLES_PATH, "2h", 8 * S, 9 * S, 1))
        self.assertEqual(opener.calls[-1], (FUNDING_PATH, None, 8 * S - 4 * S, 9 * S - 1, 1000))
        observed = [row for row in result.candles if row.minutes == 15]
        self.assertEqual([bar.available_at_ms for bar in observed], [first.available_at_ms + 1, 100 * S])
        self.assertEqual(result.candle_receipts, {first.open_ms: first.available_at_ms + 1, second.open_ms: None})
        self.assertEqual(result.candle_perspective, "reconciled")
        self.assertEqual([row.available_at_ms for row in result.candles if row.minutes == 120], [native.available_at_ms + 1])
        self.assertEqual((result.structures, result.funding, result.quotes, result.position_flow), ((), (), (), ()))
        funding, = result.reconciled_funding
        self.assertEqual(funding.value, D("0.00025"))
        self.assertEqual(funding.received_at_ms, 8 * S - B + 23_456)
        self.assertIsNone(funding.available_at_ms)

    def test_funding_inclusive_pages_resume_only_before_earliest_returned_settlement(self):
        events = [8 * S - B, 8 * S, 8 * S + B, 8 * S + 2 * B]
        opener = FixtureOpener({}, [funding_row(event) for event in events])
        with (patch("research.omex_tunnel_market.tunnel_opener", return_value=opener),
              patch("research.omex_tunnel_market.FUNDING_PAGE_LIMIT", 2)):
            result = read_market("http://127.0.0.1:18501", "BTCUSDT", 8 * S, 9 * S)
        funding_calls = [call for call in opener.calls if call[0] == FUNDING_PATH]
        self.assertEqual([call[3] for call in funding_calls], [9 * S - 1, events[2] - 1])
        self.assertEqual([point.effective_ms for point in result.reconciled_funding], events)
        self.assertEqual([page["stopReason"] for page in result.coverage["fundingHistoryCoverage"]], ["limit", "range_complete"])

    def test_route_errors_and_foreign_product_never_fall_back_outside_the_tunnel(self):
        opener = FixtureOpener({}, [], {"15m": 422})
        with patch("research.omex_tunnel_market.tunnel_opener", return_value=opener):
            with self.assertRaisesRegex(OmexDataError, "candles 15m.*422"):
                read_market("http://127.0.0.1:18501", "BTCUSDT", 8 * S, 9 * S)
        self.assertEqual(len(opener.calls), 1)

        opener = FixtureOpener({}, [], venue="binance")
        with patch("research.omex_tunnel_market.tunnel_opener", return_value=opener):
            with self.assertRaisesRegex(OmexDataError, "contrato histórico"):
                read_market("http://127.0.0.1:18501", "BTCUSDT", 8 * S, 9 * S)
            with self.assertRaises(OmexDataError):
                read_market("https://external.example", "BTCUSDT", 8 * S, 9 * S)
        self.assertEqual(len(opener.calls), 1)

    def test_missing_optional_route_keeps_valid_candles_and_reports_failure(self):
        parts = [market_row(native_candle(8 * S + i * B)) for i in range(8)]
        opener = FixtureOpener({"15m": parts}, [], {"2h": 422, FUNDING_PATH: 404})
        with patch("research.omex_tunnel_market.tunnel_opener", return_value=opener):
            result = read_market("http://127.0.0.1:18501", "BTCUSDT", 8 * S, 9 * S)
        self.assertEqual(len(result.candles), 8)
        self.assertEqual(len(structure_candles(result.candles)), 1)
        self.assertIn("422", result.coverage["routeErrors"]["candles2h"])
        self.assertIn("404", result.coverage["routeErrors"]["funding"])
        self.assertFalse(result.reconciled_funding)

    def test_funding_with_invented_available_timestamp_is_never_admitted(self):
        opener = FixtureOpener({}, [funding_row(8 * S, available=clock(8 * S).isoformat())])
        with patch("research.omex_tunnel_market.tunnel_opener", return_value=opener):
            result = read_market("http://127.0.0.1:18501", "BTCUSDT", 8 * S, 9 * S)
        self.assertFalse(result.funding or result.reconciled_funding)
        self.assertIn("contrato histórico", result.coverage["routeErrors"]["funding"])

    def test_2h_aggregation_requires_all_eight_bars_and_preserves_latest_receipt(self):
        parts = [native_candle(S + bar * B, 100 + bar) for bar in range(8)]
        parts[1] = replace(parts[1], available_at_ms=2 * S + 1500)
        aggregate, = structure_candles(reversed(parts))
        self.assertEqual((aggregate.open_ms, aggregate.end_ms, aggregate.available_at_ms), (S, 2 * S, 2 * S + 1500))
        self.assertEqual((aggregate.open, aggregate.high, aggregate.low, aggregate.close), (100, 108, 99, 107))
        self.assertFalse(structure_candles(parts[:-1]))
        native = native_candle(S, minutes=120, delay=500)
        self.assertEqual(structure_candles([*parts, native]), (native,))
        self.assertEqual(structure_candles([*parts, replace(native, available_at_ms=2 * S + 2500)]), (aggregate,))

    def test_confirmed_pivot_requires_right_bars_and_resets_after_missing_history(self):
        values = (100, 101, 103, 101, 100, 97, 100, 101, 106)
        bars = [native_candle(i * S, value, minutes=120) for i, value in enumerate(values)]
        bars[2] = replace(bars[2], available_at_ms=9 * S + 2000)
        bars.append(native_candle(10 * S, 107, minutes=120))
        result = derive_structures(bars)
        self.assertIsNone(result[3].high_pivot)
        self.assertEqual(result[4].high_pivot, D(104))
        self.assertIsNone(result[6].low_pivot)
        self.assertEqual(result[7].low_pivot, D(96))
        self.assertEqual(result[7].direction, "UNKNOWN")
        self.assertEqual(result[8].direction, "BULLISH")
        self.assertEqual(result[8].available_at_ms, bars[2].available_at_ms)
        self.assertTrue(result[8].high_pivot_id and result[8].low_pivot_id)
        self.assertFalse(result[9].valid)
        self.assertIsNone(result[9].high_pivot)


if __name__ == "__main__":
    unittest.main()
