from decimal import Decimal
from io import BytesIO
from itertools import count
import json
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from research import omex_tunnel_clusters as clusters
from research.omex_history import BAR_MS, DAY_MS, _stamp


ORIGIN = "http://127.0.0.1:18501"
T0 = _stamp("2026-12-10T20:00:00Z")


def surface(effective, available, name, levels, *, ids=None):
    expiry = effective + 2 * BAR_MS
    source = {
        "snapshot_id": name,
        "evidence_id": f"evidence-{name}",
        "effective_ms": effective,
        "received_at_ms": available,
        "available_at_ms": available,
        "valid_until_ms": expiry,
        "model_version": "estimated_liquidation_density.v2.5",
    }
    bands = [
        {
            "book": "binance:usd_m:BTCUSDT", "price_basis": "MARK", "cluster_id": ident,
            "cluster_version": 1, "source_type": "heatmap", "nature": "estimated", "source_side": "long",
            "lower": str(price), "center": str(price + Decimal("0.5")), "upper": str(price + 1),
            "snapshot_id": name, "available_at_ms": available, "valid_until_ms": expiry,
        }
        for ident, price in zip(ids or [name], levels)
    ]
    return source, bands


def result(start, stop, surfaces):
    last = stop - 1
    eligible = [item for item in surfaces if item[0]["available_at_ms"] <= last]
    source, bands = eligible[-1] if eligible else (None, [])
    status = "unavailable" if source is None else "stale" if last >= source["valid_until_ms"] else "valid"
    points = {start, last}
    points.update(source[key] for source, bands in surfaces for key in ("available_at_ms", "valid_until_ms")
                  if start <= source[key] <= last)

    def projection(name, point):
        side, edge = name.split("_")
        observed = [item for item in surfaces if item[0]["available_at_ms"] <= point]
        if not observed or observed[-1][0]["valid_until_ms"] <= point:
            return None
        return next((band[edge] for band in observed[-1][1] if band["source_side"] == side), None)

    return {
        "indicatorId": "liquidity_cluster",
        "instrument": {"venue": "binance", "product": "perpetuals", "symbol": "BTCUSDT"},
        "metadata": {
            "decision_ms": last, "status": status, "clock_kind": "observed", "price_basis": "MARK", "estimated": True,
            "available": status == "valid", "reasons": [] if status == "valid" else ["heatmap_not_yet_available"],
            "zones": bands if status == "valid" else [], "source": source,
        },
        "series": [
            {"id": name, "points": [{"time": clusters._utc(point), "value": projection(name, point)}
                                    for point in sorted(points)]}
            for name in sorted(clusters.LINES)
        ],
    }


class OmexTunnelClustersTest(unittest.TestCase):
    def setUp(self):
        self.opener = Mock()
        self.enterContext(patch.object(clusters, "tunnel_opener", return_value=self.opener))
        self.calls = []

    def history(self, reader):
        def respond(request, *, timeout):
            if isinstance(request, str):
                self.assertEqual(request, ORIGIN + clusters.CONFIG)
                return BytesIO(b'{"assets":["BTC","NEAR"],"squeeze_assets":["BTC","ETH","BTC","bad-symbol"]}')
            self.assertEqual(request.full_url, ORIGIN + clusters.CALCULATE)
            self.assertEqual(request.get_method(), "POST")
            params = json.loads(request.data)
            start, stop = (_stamp(params[field]) for field in ("startTime", "endTime"))
            self.assertLessEqual(stop - start, DAY_MS)
            self.calls.append((start, stop))
            return BytesIO(json.dumps(reader(start, stop)).encode())

        self.opener.open.side_effect = respond

    def test_discovers_every_publication_preserving_all_bands_and_original_clock(self):
        first, second = T0 + 3_100, T0 + BAR_MS + 3_900
        self.history(lambda start, stop: result(start, stop, [
            surface(T0, first, "one", [Decimal(100), Decimal(200)], ids=["keep", "retire"]),
            surface(T0 + BAR_MS, second, "two", [Decimal(101)], ids=["keep"]),
        ]))
        report = clusters.read_clusters(ORIGIN + "/health/ready", "BTCUSDT", T0, second + 10)
        self.assertFalse(report.errors)
        self.assertEqual(report.requests, 3)
        self.assertEqual([item.decision_ms for item in report.publications], [T0, first, second, second + 9])
        self.assertEqual([len(item.bands) for item in report.publications], [0, 2, 1, 1])
        self.assertEqual(report.publications[0].status, "empty_projection")
        self.assertEqual([zone.id for zone in report.zones], ["keep", "retire", "keep"])
        self.assertEqual([zone.valid_until_ms for zone in report.zones], [second, second, T0 + 3 * BAR_MS])
        self.assertEqual([zone.available_at_ms for zone in report.zones], [first, first, second])
        self.assertEqual(report.zones[1].venue, "binance")
        self.assertEqual(report.zones[1].evidence_id, "evidence-one:retire")
        self.assertEqual(report.zones[1].lower, Decimal(200))

    def test_same_immutable_vintage_stitches_native_ids_at_window_boundary(self):
        boundary = T0 + DAY_MS - BAR_MS
        first, second = boundary - BAR_MS + 5_123, boundary + 5_789

        def read(start, stop):
            ident = "initial-native-id" if start == T0 else "reanchored-native-id"
            return result(start, stop, [
                surface(boundary - BAR_MS, first, "one", [Decimal(100)], ids=[ident]),
                surface(boundary, second, "two", [Decimal(101)], ids=[ident]),
            ])

        self.history(read)
        report = clusters.read_clusters(ORIGIN, "BTCUSDT", T0, second + 2_000)
        self.assertFalse(report.errors)
        self.assertEqual([zone.id for zone in report.zones], ["initial-native-id"] * 2)
        self.assertEqual([zone.available_at_ms for zone in report.zones], [first, second])
        self.assertEqual(report.zones[0].valid_until_ms, second)
        self.assertIn((boundary - BAR_MS, boundary), self.calls)

    def test_failed_followup_does_not_use_the_previous_zone_beyond_verified_coverage(self):
        first, failure = T0 + 5_123, T0 + BAR_MS + 5_123

        def read(start, stop):
            if stop == failure + 1:
                raise HTTPError(ORIGIN, 503, "offline", {}, BytesIO())
            return result(start, stop, [
                surface(T0, first, "one", [Decimal(100)]),
                surface(T0 + BAR_MS, failure, "two", [Decimal(102)]),
            ])

        self.history(read)
        report = clusters.read_clusters(ORIGIN, "BTCUSDT", T0, failure + 200)
        self.assertIn("503", report.errors[0])
        self.assertEqual(len(report.zones), 1)
        self.assertEqual(report.zones[0].valid_until_ms, first + 1)

    def test_repeated_leading_zone_does_not_hide_changes_to_other_bands(self):
        first, second = T0 + 3_100, T0 + BAR_MS + 3_900
        self.history(lambda start, stop: result(start, stop, [
            surface(T0, first, "one", [Decimal(100), Decimal(200)], ids=["top", "other"]),
            surface(T0 + BAR_MS, second, "two", [Decimal(100), Decimal(201)], ids=["top", "other"]),
        ]))
        report = clusters.read_clusters(ORIGIN, "BTCUSDT", T0, second + 10)
        self.assertIn((T0, second + 1), self.calls)
        self.assertEqual([(zone.lower, zone.available_at_ms) for zone in report.zones if zone.id == "other"],
                         [(Decimal(200), first), (Decimal(201), second)])

    def test_empty_days_are_scanned_in_one_call_each_with_throttled_progress(self):
        self.history(lambda start, stop: result(start, stop, []))
        progress = Mock()
        end = T0 + 2 * clusters.WINDOW_MS + 10
        with patch.object(clusters, "monotonic", side_effect=count(step=3)):
            report = clusters.read_clusters(ORIGIN, "BTCUSDT", T0, end, progress=progress)
        self.assertEqual(report.requests, 3)
        self.assertFalse(report.zones or report.errors)
        ordered = [call.args for call in progress.call_args_list]
        self.assertEqual(ordered[0], (0, 3, 0))
        self.assertIn((1, 3, 2), ordered)
        self.assertEqual(ordered[-1], (3, 3, 3))
        self.assertEqual(report.publications[-1].decision_ms, end - 1)

    def test_rejects_nonloopback_and_publication_availability_after_the_decision(self):
        self.history(lambda start, stop: result(start, stop, []))
        with self.assertRaises(clusters.OmexDataError):
            clusters.read_clusters("http://example.com", "BTCUSDT", T0, T0 + 1)
        self.opener.open.assert_not_called()

        def invalid(start, stop):
            data = result(start, stop, [surface(T0, T0, "one", [Decimal(100)])])
            data["metadata"]["source"]["available_at_ms"] = stop
            return data

        self.history(invalid)
        with self.assertRaises(clusters.OmexDataError):
            clusters.read_clusters(ORIGIN, "BTCUSDT", T0, T0 + 1)

    def test_selects_configured_heatmap_symbols_only(self):
        self.history(lambda start, stop: result(start, stop, []))
        self.assertEqual(clusters.cluster_symbols(ORIGIN), ("BTCUSDT", "ETHUSDT"))

    def test_preserves_native_extended_precision_of_cluster_borders(self):
        price = "100." + "1234567890" * 7
        self.assertEqual(str(clusters._price(price)), price)


if __name__ == "__main__":
    unittest.main()
