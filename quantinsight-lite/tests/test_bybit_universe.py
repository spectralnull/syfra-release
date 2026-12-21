"""Offline tests. The gzip is a real two-page response; the other rows are synthetic."""
from dataclasses import replace
from decimal import Decimal
import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from quantinsight.data.providers.normalized_rest import BybitNormalizedProvider
from quantinsight.market_data.bybit_universe import (
    BybitUniverseSnapshot, UniverseUnavailable, bybit_universe_at, capture_bybit_universe, load_bybit_universe,
)
from quantinsight.trade_flow import market_instrument


T = 1_790_000_000_000
FIXTURE = Path(__file__).parent / "fixtures/structure_flow/bybit_crypto_universe_20261127.json.gz"


def row(base, **changes):
    return {"symbol": base + "USDT", "baseCoin": base, "quoteCoin": "USDT", "settleCoin": "USDT",
            "symbolType": "", "contractType": "LinearPerpetual", "status": "Trading", "isPreListing": False,
            "launchTime": str(T - 24 * 3600_000), "deliveryTime": "0", "priceFilter": {"tickSize": "0.00005"},
            "lotSizeFilter": {"minOrderQty": "10", "qtyStep": "5", "minNotionalValue": "5"}, **changes}


def page(rows, *, cursor="", time=T):
    return {"retCode": 0, "result": {"category": "linear", "list": rows, "nextPageCursor": cursor}, "time": time}


def capture(pages, *, time=T, page_size=500):
    session = Mock()
    session.get.side_effect = [Mock(json=lambda p=p: p, headers={}) for p in pages]
    ticks = iter(time + i for i in range(len(pages) + 3))
    snapshot = capture_bybit_universe(BybitNormalizedProvider(session=session), clock_ms=lambda: next(ticks),
                                      page_size=page_size)
    return snapshot, [c.kwargs["params"] for c in session.get.call_args_list]


class BybitUniverseTests(unittest.TestCase):
    def test_complete_pagination_does_not_guess_crypto_from_suffix(self):
        pages = [page([row("1000PEPE", symbolType="innovation"), row("STOCK", symbolType="stock")], cursor="id%3D9"),
                 page([row("龍"), row("CASH", symbolType="forex")], cursor="id%3D11"),
                 page([row("ALT", symbol="ALTUSDC", quoteCoin="USDC", settleCoin="USDC")])]
        snap, calls = capture(pages, page_size=2)
        self.assertEqual(calls, [{"category": "linear", "limit": 2},
                                 {"category": "linear", "limit": 2, "cursor": "id=9"},
                                 {"category": "linear", "limit": 2, "cursor": "id=11"}])
        self.assertEqual(snap.symbols, ("1000PEPEUSDT", "龍USDT"))
        self.assertEqual(snap.outside_crypto_bases, ("ALT",))
        self.assertEqual(snap.available_at_ms, T + 5)
        self.assertEqual(snap.members[0].tick_size, Decimal("0.00005"))
        self.assertEqual(snap.members[0].base_asset, "1000PEPE")
        self.assertEqual(snap.members[0].minimum_quantity, 10)
        self.assertEqual(snap.members[0].quantity_step, 5)
        self.assertEqual(snap.summary()["excluded"], {"tradfi_forex": 1, "tradfi_stock": 1, "usdc_perpetual": 1})
        with snap.activate(T + 5, max_age_ms=6):
            book = market_instrument("bybit", "linear", "1000PEPE")
            self.assertEqual((book.symbol, book.base_asset), ("1000PEPEUSDT", "1000PEPE"))
            with self.assertRaises(ValueError):
                market_instrument("bybit", "linear", "BTC")
        with self.assertRaises(ValueError):
            market_instrument("bybit", "linear", "1000PEPE")

    def test_native_filters_are_explicit_and_fail_closed(self):
        rows = [row("BTC"), row("GOLD", symbolType="commodity"), row("FUND", symbolType="ETF"),
                row("EQUITY", underlyingTicker="ABC"), row("Z", symbolType="novel"), row("NOCLASS"),
                row("PRE", isPreListing=True), row("AUCT", preListingInfo={}), row("LATER", status="PendingOpen"),
                row("F", contractType="LinearFutures"), row("P", priceFilter={"tickSize": "NaN"}),
                row("LAUNCH", launchTime=str(T + 1)), row("USD", symbol="MISLEADINGUSDT"),
                row("LIVE", deliveryTime=str(T + 100)), row("ENDS", deliveryTime=str(T + 3))]
        rows[5].pop("symbolType")
        snap, _ = capture([page(rows)])
        self.assertEqual(snap.symbols, ("BTCUSDT", "LIVEUSDT"))
        self.assertEqual(snap.exclusions["ENDSUSDT"], "past_delivery_time")
        self.assertEqual(snap.exclusions["NOCLASSUSDT"], "unclassified_symbol_type")
        self.assertEqual(snap.exclusions["PUSDT"], "incomplete_instrument_metadata")
        self.assertEqual(snap.summary()["raw_contracts"], len(rows))
        self.assertEqual(tuple(x.symbol for x in snap.members_at(T + 100, max_age_ms=100)), ("BTCUSDT",))
        with self.assertRaisesRegex(UniverseUnavailable, "past_delivery_time"):
            snap.contract_at("LIVEUSDT", decision_at_ms=T + 100, max_age_ms=100)
        with self.assertRaisesRegex(ValueError, "identity"):
            replace(snap.members[0], settlement_asset="USDC")
        member = snap.members[0]
        member.check_native(rows[0], observed_at_ms=T)
        with self.assertRaisesRegex(UniverseUnavailable, "metadata_changed"):
            member.check_native({**rows[0], "launchTime": str(T - 1)}, observed_at_ms=T)
        with self.assertRaisesRegex(UniverseUnavailable, "not_trading"):
            member.check_native({**rows[0], "status": "Closed"}, observed_at_ms=T)

    def test_as_known_listing_removal_delivery_and_staleness(self):
        a, _ = capture([page([row("A"), row("B")])])
        b, _ = capture([page([row("B"), row("C")], time=T + 20)], time=T + 20)
        c, _ = capture([page([row("D")], time=T + 40)], time=T + 40)
        snaps = (b, a, c)
        with self.assertRaisesRegex(UniverseUnavailable, "no_universe"):
            bybit_universe_at(snaps, decision_at_ms=T + 2, max_age_ms=100)
        for cut, expected in [(T + 3, a), (T + 22, a), (T + 23, b), (T + 43, c)]:
            selected = bybit_universe_at(snaps, decision_at_ms=cut, max_age_ms=100)
            self.assertEqual(selected.snapshot_id, expected.snapshot_id)
        for cut, reason in [(T + 2, "not_yet_available"), (T + 11, "universe_stale")]:
            with self.assertRaisesRegex(UniverseUnavailable, reason):
                a.members_at(cut, max_age_ms=10)
        with self.assertRaisesRegex(UniverseUnavailable, "not_in_observed"):
            b.contract_at("AUSDT", decision_at_ms=b.available_at_ms, max_age_ms=100)
        conflict, _ = capture([page([row("X")])])
        with self.assertRaisesRegex(UniverseUnavailable, "ambiguous"):
            bybit_universe_at([a, conflict], decision_at_ms=T + 3, max_age_ms=100)
        self.assertEqual(bybit_universe_at([a, conflict, b], decision_at_ms=T + 30, max_age_ms=100), b)

    def test_paging_failures_never_publish_a_partial_catalog(self):
        fixtures = [
            [page([])], [page([row("A")], cursor="k"), page([row("A")])],
            [page([row("A")], cursor="k"), page([row("B")], cursor="k")],
            [page([row("A")], time=T + 10)], [page([], cursor="k"), page([row("A")])],
        ]
        for pages in fixtures:
            with self.subTest(pages=pages), self.assertRaises((RuntimeError, ValueError)):
                capture(pages)
        bad = page([row("WRONG")])
        del bad["result"]["nextPageCursor"]
        with self.assertRaises(ValueError):
            capture([bad])
        interrupted = Mock()
        interrupted.instrument_pages.return_value = [("", page([row("A")], cursor="missing"))]
        with self.assertRaisesRegex(ValueError, "unfinished"):
            capture_bybit_universe(interrupted, clock_ms=lambda: T)

    def test_roundtrip_identity_is_immutable_and_tampering_is_rejected(self):
        snap, _ = capture([page([row("BTC")])])
        wire = snap.to_dict()
        self.assertEqual(BybitUniverseSnapshot.from_dict(wire), snap)
        wire["pages"][0]["response"]["result"]["list"][0]["priceFilter"]["tickSize"] = "0.0123"
        self.assertEqual(snap.members[0].tick_size, Decimal("0.00005"))
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            BybitUniverseSnapshot.from_dict(wire)
        with self.assertRaisesRegex(ValueError, "unsupported"):
            BybitUniverseSnapshot.from_dict({**wire, "category": "inverse"})

    def test_archived_live_catalog_matches_published_denominators(self):
        snap = load_bybit_universe(FIXTURE)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.json"
            with gzip.open(FIXTURE, "rt", encoding="utf-8") as handle:
                path.write_text(handle.read(), encoding="utf-8")
            self.assertEqual(load_bybit_universe(path), snap)
        self.assertEqual(snap.snapshot_id, "c4715b481654823edacd8e2e077d64140fe4a4bdeebb9bc8baba723b8207fc57")
        stats = snap.summary()
        self.assertEqual((stats["pages"], stats["raw_contracts"], len(snap.members)), (2, 947, 514))
        self.assertEqual(stats["excluded"], {"dated_linear_future": 40, "tradfi_commodity": 4,
                                            "tradfi_etf": 66, "tradfi_forex": 4,
                                            "tradfi_stock": 251, "usdc_perpetual": 68})
        self.assertEqual(snap.outside_crypto_bases, ())
        self.assertIn("XRPUSDT", snap.symbols)
        self.assertIn("1000PEPEUSDT", snap.symbols)
