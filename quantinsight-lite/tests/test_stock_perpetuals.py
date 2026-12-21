"""Offline v1 contract and clocks on the same public samples in both editions."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import gzip
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock

from quantinsight.data.providers.bingx_rest import BingXNormalizedProvider
from quantinsight.data.providers.normalized_rest import BybitNormalizedProvider
from quantinsight.market_data.bybit_universe import (
    BybitUniverseSnapshot, UniverseUnavailable, bybit_universe_at, capture_bybit_universe,
)
from quantinsight.market_data.models import Exchange, ExchangeProduct
from quantinsight.market_data.stock_perpetuals import (
    build_catalog, capture_bingx_catalog, catalog_at, coverage, select_universe, session_at, timed_exit,
)
from quantinsight.structure_flow.bybit_factory_history_plan import historical_research_input
from quantinsight.structure_flow.common import book_for, read_book
from quantinsight.trade_flow import market_instrument


FIXTURES = Path(__file__).parent / "fixtures"
DATA = json.loads((FIXTURES / "stock_perpetuals.json").read_text())
T = DATA["atMs"]
STEP = 900_000
DAY = 86_400_000
ANT, NVDA = "ANTUSDT", "NVDAUSDT"
TARGET, NVIDIA = "NCSKANTHROPIC2USD-USDT", "NCSKNVDA2USD-USDT"


def stock(exchange="bybit", sample=DATA, **changes):
    return build_catalog(exchange, sample[exchange], sample["reviews"], sample["atMs"],
                         schedules=sample["schedules"], events=sample["events"], **changes)


def raw(name):
    return json.loads(gzip.decompress((FIXTURES / "structure_flow" / (name + "_20261218.json.gz")).read_bytes()))


def find(rows, symbol):
    return next(row for row in rows if row["symbol"] == symbol)


def instant(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


def public_capture():
    response = raw("bybit_linear")
    provider = BybitNormalizedProvider()
    provider._get = Mock(return_value=response)
    moments = iter((response["time"], T-2, T-1, T))
    return capture_bybit_universe(provider, clock_ms=lambda: next(moments), page_size=1000)


class Stocks(TestCase):
    def test_real_capture_and_unmodified_crypto_default(self):
        legacy = public_capture()
        self.assertEqual(legacy.exclusions[ANT], "tradfi_stock")
        self.assertEqual(legacy.exclusions["SPYUSDT"], "tradfi_etf")
        self.assertIn("BTCUSDT", legacy.symbols)
        ledger = legacy.stock_catalog(DATA["reviews"], events=DATA["events"])
        # These are capture denominators, not production thresholds.
        self.assertEqual((ledger["listedCount"], ledger["stockCount"]), (950, 257))
        self.assertEqual(ledger["stockCount"], sum(r["symbolType"] == "stock"
                                                  for r in raw("bybit_linear")["result"]["list"]))
        for symbol in ("AMZUUSDT", "YINNUSDT", "AVGOUSDT"):
            self.assertIn("ambiguous", ledger["excluded"][symbol])
        snapshot = BybitUniverseSnapshot.from_dict(ledger)
        self.assertEqual(snapshot.snapshot_id, ledger["revision"])
        self.assertEqual(snapshot.to_dict(), ledger)
        self.assertFalse(set(snapshot.symbols) & set(legacy.symbols))
        self.assertEqual([ledger["listings"][s]["listingId"] for s in (ANT, "ANTAUSDT", NVDA)],
                         ["2755", "3005", "2626"])
        self.assertNotEqual(ledger["listings"][ANT]["underlyingId"], ledger["listings"]["ANTAUSDT"]["underlyingId"])
        for symbol in ("BTCUSDT", "SPYUSDT", "XAUUSDT"):
            self.assertIn(symbol, ledger["excluded"])
        args = dict(decision_at_ms=T, max_age_ms=DAY)
        snapshots = legacy, snapshot
        self.assertIs(bybit_universe_at(snapshots, **args), legacy)
        self.assertIs(bybit_universe_at(snapshots, asset_class="stock_perpetuals", **args), snapshot)
        plans = dict(start_ms=T-2, end_ms=T+1)
        crypto = historical_research_input(snapshots, **plans)
        self.assertEqual(crypto, historical_research_input([legacy], **plans))
        stocks = historical_research_input(snapshots, asset_class="stock_perpetuals", **plans)
        self.assertEqual({job["data"]["symbol"] for job in stocks["jobs"]}, set(snapshot.symbols))
        with snapshot.activate(**args):
            key = book_for("bybit", ANT).book
            self.assertIn(ledger["listings"][ANT]["revision"].upper(), key)
            self.assertEqual(read_book(key), market_instrument("bybit", "linear", "ANT"))
            with self.assertRaises(ValueError):
                read_book("bybit:linear:ANTUSDT")
        with self.assertRaises(ValueError):
            read_book(key)
        # A stock and a delisted crypto using the same letters cannot deserialize one another.
        old = dict(find(DATA["bybit"], ANT), symbolType="", marketRegion="", underlyingTicker="", symbolId=12)
        modified = legacy.to_dict()
        result = modified["pages"][0]["response"]["result"]
        result["list"] = [old]
        provider = BybitNormalizedProvider()
        provider._get = Mock(return_value=modified["pages"][0]["response"])
        homogeneous = capture_bybit_universe(provider, clock_ms=lambda: T)
        with homogeneous.activate(**args):
            self.assertEqual(read_book("bybit:linear:ANTUSDT").symbol, ANT)
            with self.assertRaises(ValueError):
                read_book(key)

    def test_etf_prelisting_expiry_and_ambiguity(self):
        row = find(DATA["bybit"], NVDA)
        for change in (dict(symbolType="ETF"), dict(symbolType="xstocks"), dict(symbolType="index"),
                       dict(symbolType="mstocks"), dict(symbolType="commodity"),
                       dict(fullName="Direxion Daily NVDA Bull 2X ETF"), dict(underlyingTicker=""),
                       dict(marketRegion=""), dict(status="PreLaunch"), dict(isPreListing=True),
                       dict(preListingInfo={}), dict(deliveryTime=T+DAY), dict(contractType="LinearFutures"),
                       dict(contractType="Option"), dict(settleCoin="USDC"), dict(category="spot"),
                       dict(symbolId=0), dict(launchTime=T+1)):
            with self.subTest(change=change):
                catalog = build_catalog("bybit", [dict(row, **change)], DATA["reviews"], T)
                self.assertFalse(catalog["listings"])
                self.assertIn(NVDA, catalog["excluded"])
        self.assertEqual(build_catalog("bybit", [row, row], [], T)["excluded"][NVDA], "ambiguous_listing_identity")
        native = build_catalog("bybit", [row], [], T)["listings"][NVDA]
        self.assertFalse(native["reviewed"])
        self.assertEqual(native["regularFromMs"], T)
        self.assertIsNone(native["shareClass"])

    def test_native_bingx_records_keep_closed_and_separate_api_permissions(self):
        rows, schedule = raw("bingx_contracts")["data"], raw("bingx_schedule")["data"]
        provider = BingXNormalizedProvider(clock=lambda: instant(T))
        provider._get = Mock(side_effect=[{"code": 0, "data": r} for r in (rows, schedule)])
        observed = capture_bingx_catalog(provider, DATA["reviews"], events=DATA["events"])
        self.assertEqual((observed["listedCount"], observed["stockCount"]), (1365, 686))
        self.assertIn(NVIDIA, observed["listings"])
        self.assertEqual(observed["listings"][TARGET]["displayName"], "ANTUS(ANTHROPIC)-USDT")
        self.assertEqual(observed["listings"][TARGET]["listingId"], "102766")
        self.assertEqual(observed["listings"][NVIDIA]["listingId"], "101963")
        self.assertEqual(observed["listings"][NVIDIA]["qtyStep"], "0.001")
        self.assertIn("etf", observed["excluded"]["NCSKSPY2USD-USDT"])
        self.assertFalse(build_catalog("bingx", rows, [], T, schedules=schedule)["listings"])
        closed = next(r for r in rows if r["symbol"] == "NCSKRACE2USD-USDT")
        self.assertEqual((closed["status"], find(schedule, closed["symbol"])["marketStatus"]), (25, "close"))
        simulated = dict(find(DATA["reviews"], NVIDIA), listingId=closed["contractId"], symbol=closed["symbol"],
                         displayName=closed["displayName"], nativeSize=closed["size"], underlyingTicker="RACE",
                         issuer="Ferrari", underlyingId="example:RACE")
        item = build_catalog("bingx", [dict(closed, apiStateOpen="false")], [simulated], T,
                             schedules=schedule)["listings"][closed["symbol"]]
        self.assertEqual(item["session"]["state"], "closed")
        self.assertGreater(item["session"]["nextOpenMs"], T)
        self.assertTrue(item["canClose"])
        self.assertFalse(item["canOpen"])
        self.assertFalse(item["apiStateOpen"])
        current = find(DATA["bingx"], NVIDIA)
        for change in (dict(size="0.01"), dict(status=25), dict(displayName="NEW"),
                       dict(symbol="NVDA-USDT"), dict(contractId="44")):
            selection = build_catalog("bingx", [dict(current, **change)], DATA["reviews"], T, schedules=schedule)
            self.assertEqual(selection["listings"], {})
        self.assertFalse(build_catalog("bingx", [current], DATA["reviews"], T)["listings"])

    def test_universe_selection_separate_origins_and_units(self):
        source, destination = stock(), stock("bingx")
        result = select_universe(source, destination, T)
        self.assertEqual(set(result["listings"]), {ANT, "ANTAUSDT", NVDA})
        self.assertEqual(set(result["unmapped"]), {"ANTAUSDT"})
        self.assertEqual(result["mappings"][ANT]["symbol"], TARGET)
        self.assertEqual(result["mappings"][NVDA]["symbol"], NVIDIA)
        self.assertEqual(set(select_universe(source, destination, T, intersection=True)["listings"]), {ANT, NVDA})
        self.assertFalse(select_universe(source, None, T, symbols=[])["listings"])
        selection = select_universe(source, None, T, symbols=["SPYUSDT", ANT, ANT, "NO"])
        self.assertEqual(list(selection["listings"]), [ANT])
        self.assertEqual(set(selection["excluded"]), {"SPYUSDT", "NO"})
        self.assertEqual(set(select_universe(destination, None, T)["listings"]),
                         {TARGET, NVIDIA, "NCSKAAPL2USD-USDT"})
        for change, reason in [(dict(unitsPerContract="0.1"), "incompatible_units_or_price_factor"),
                               (dict(priceFactor="10"), "incompatible_units_or_price_factor"),
                               (dict(shareClass="B"), "share_identity_mismatch"),
                               (dict(validUntilMs=T), "missing_destination_listing")]:
            data = deepcopy(DATA)
            find(data["reviews"], TARGET).update(change)
            view = select_universe(source, stock("bingx", data), T)
            self.assertEqual(view["unmapped"][ANT], reason)
            self.assertIn(NVDA, view["mappings"])
        data = deepcopy(DATA)
        extra = dict(find(data["bingx"], TARGET), symbol="SECOND-USDT", asset="SECOND", contractId="92")
        data["bingx"].append(extra)
        data["reviews"].append(dict(find(data["reviews"], TARGET), symbol=extra["symbol"], listingId="92"))
        data["schedules"].append(dict(find(data["schedules"], TARGET), symbol=extra["symbol"]))
        result = select_universe(source, stock("bingx", data), T)
        self.assertEqual(result["unmapped"][ANT], "ambiguous_destination")

    def test_listing_revalidation_and_no_future_or_stale_reuse(self):
        catalog = stock()
        snapshot = BybitUniverseSnapshot.from_dict(catalog)
        item = snapshot.contract_at(ANT, decision_at_ms=T, max_age_ms=0)
        row = find(DATA["bybit"], ANT)
        item.check_native(row, observed_at_ms=T)
        for changed in (dict(symbolId=123), dict(fullName="Other"), dict(underlyingTicker="ANTA"),
                        dict(symbolType=""), dict(priceFilter={"tickSize": "0.1"})):
            with self.assertRaises(UniverseUnavailable):
                item.check_native(dict(row, **changed), observed_at_ms=T)
        self.assertIn(ANT, build_catalog("bybit", [dict(row, symbolId=123)], DATA["reviews"], T)["excluded"])
        with self.assertRaisesRegex(UniverseUnavailable, "stale"):
            select_universe(catalog, None, T+1, max_age_ms=0)
        with self.assertRaisesRegex(UniverseUnavailable, "available"):
            select_universe(catalog, None, T-1)
        future = stock(sample=dict(DATA, atMs=T+1))
        self.assertIs(catalog_at([catalog, future], T), catalog)
        with self.assertRaisesRegex(UniverseUnavailable, "ambiguous"):
            catalog_at([catalog, stock(sample=dict(DATA, reviews=[]))], T)
        result = select_universe(future, stock("bingx"), T+1, max_age_ms=0)
        self.assertTrue(result["listings"])
        self.assertFalse(result["mappings"])
        self.assertIn("stale", result["unmapped"][NVDA])
        modified = snapshot.to_dict()
        modified["listings"][ANT]["listingId"] = "88"
        with self.assertRaisesRegex(UniverseUnavailable, "hash"):
            BybitUniverseSnapshot.from_dict(modified)
        with self.assertRaisesRegex(ValueError, "Bybit"):
            BybitUniverseSnapshot.from_dict(stock("bingx"))

    def test_corporate_action_receipts_and_regular_history(self):
        bybit, bingx = stock()["listings"][ANT], stock("bingx")["listings"][TARGET]
        self.assertEqual(bybit["regularFromMs"], 1795109400000)
        self.assertEqual(bybit["events"][0]["effectiveAtMs"], 1794808800000)
        self.assertEqual(bingx["events"][0]["effectiveAtMs"], 1794904200000)
        self.assertNotEqual(bybit["regularFromMs"], bingx["regularFromMs"])
        since = bybit["regularFromMs"]
        bars = list(range(since-2*STEP, since+2*STEP, STEP))
        c = coverage(bybit, bars, since+2*STEP-180*DAY, since+2*STEP, STEP, warmup=1)
        self.assertEqual((c["daysRequested"], c["status"], c["expectedBars"]), (180, "insufficient_sample", 2))
        self.assertEqual(c["validOpenMs"], bars[2:])
        self.assertEqual(c["warmupBars"], 1)
        self.assertEqual(c["usableBars"], 1)

    def test_gaps_availability_and_scheduled_breaks(self):
        item = stock()["listings"][NVDA]
        start = T // STEP * STEP
        grid = [start + n*STEP for n in range(9)]
        calendar = item["calendar"]
        calendar["windows"] = [dict(startMs=grid[1], endMs=grid[3], state="maintenance", publishedAtMs=start),
                               dict(startMs=grid[4], endMs=grid[5], state="auction", publishedAtMs=grid[6])]
        self.assertEqual(session_at(item, grid[2])["nextOpenMs"], grid[3])
        self.assertEqual(session_at(item, grid[4])["state"], "open")
        bars = [grid[0], grid[1], grid[3], grid[4], grid[6], dict(openMs=grid[7], availableAtMs=grid[8]+1)]
        c = coverage(item, bars, start, grid[8], STEP)
        self.assertEqual(c["sessions"], 2)
        self.assertEqual(c["expectedBars"], 6)
        self.assertEqual(c["gapOpenMs"], [grid[5], grid[7]])
        self.assertEqual(c["segments"], [[grid[0], grid[3], grid[4]], [grid[6]]])
        self.assertEqual(c["status"], "gap")
        for bad in (dict(symbol=ANT), dict(exchange="bingx"), dict(listingId=5), dict(priceType="MARK"),
                    dict(closed=False), dict(availableAtMs=start), dict(closeMs=grid[2])):
            self.assertEqual(coverage(item, [dict(openMs=start, **bad)], start, grid[1], STEP)["validBars"], 0)
        self.assertEqual(coverage(item, [], grid[1], grid[3], STEP)["status"], "closed")
        conflicting = [dict(openMs=start, revision=1), dict(openMs=start, revision=2)]
        self.assertEqual(coverage(item, conflicting, start, grid[1], STEP)["gapOpenMs"], [start])
        unbounded = stock("bingx")["listings"][NVIDIA]
        self.assertEqual(coverage(unbounded, [], start-5*DAY, start-4*DAY, STEP)["status"], "unknown_session")

    def test_corporate_boundary_segments_and_known_at_decision(self):
        item = stock()["listings"][NVDA]
        start = T // STEP * STEP
        bars = [start + i*STEP for i in range(6)]
        for kind in ("split", "reverse_split", "unit", "rename", "dividend"):
            action = dict(kind=kind, effectiveAtMs=bars[2], publishedAtMs=bars[1], continuity=False)
            item["events"] = [action]
            c = coverage(item, bars, start, bars[-1]+STEP, STEP, warmup=1)
            self.assertEqual(c["segments"], [bars[:2], bars[2:]])
            self.assertEqual(c["warmupBars"], 2)
            action.update(treatment="venue_adjusted", continuity=True)
            self.assertEqual(coverage(item, bars, start, bars[-1]+STEP, STEP)["segments"], [bars])
        before = coverage(item, bars, start, bars[2], STEP)
        item["events"].append(dict(kind="split", publishedAtMs=bars[3], effectiveAtMs=bars[4]))
        self.assertEqual(before, coverage(item, bars, start, bars[2], STEP))

    def test_t8_t16_pending_exit_and_first_allowed_destination_price(self):
        item = stock()["listings"][NVDA]
        destination = stock("bingx")["listings"][NVIDIA]
        start = T // STEP * STEP
        grid = [start+i*STEP for i in range(23)]
        item["calendar"]["windows"] = [dict(startMs=grid[2], endMs=grid[4], state="suspended")]
        tradable = grid[:2] + grid[4:]
        for hold in (8, 16):
            due = grid[hold+2]
            destination["calendar"] = dict(mode="continuous", publishedAtMs=start, windows=[
                dict(startMs=due, endMs=due+STEP, state="closed")])
            prices = [dict(atMs=due, price=90), dict(atMs=due+STEP, price=100, listingId=44),
                      dict(atMs=due+STEP+2, price="100.5")]
            args = (item, destination, tradable, start, hold, prices)
            self.assertEqual(timed_exit(*args, as_of_ms=due-1)["state"], "holding")
            pending = timed_exit(*args, as_of_ms=due)
            self.assertEqual((pending["state"], pending["dueMs"]), ("pending", due))
            eligible = timed_exit(*args, as_of_ms=due+STEP+2)
            self.assertEqual((eligible["state"], eligible["executableAtMs"]), ("ready", due+STEP+2))
            self.assertEqual(timed_exit(item, destination, tradable[1:], start, hold, prices,
                                        as_of_ms=due+STEP+2)["state"], "unverified")

    def test_native_bingx_ohlcv_funding_and_mark(self):
        sample = json.loads((FIXTURES / "stock_bingx_series.json").read_text())
        provider = BingXNormalizedProvider(clock=lambda: instant(sample["atMs"]))
        provider._get = Mock(side_effect=[{"code": 0, "data": sample[k]} for k in ("last", "mark", "funding")])
        market = dict(exchange=Exchange.BINGX, product=ExchangeProduct.PERPETUALS, symbol=sample["symbol"])
        last = provider.get_ohlcv(**market, interval="15m")
        mark = provider.get_mark_ohlcv(**market, interval="15m")
        funding = provider.get_funding_rate(**market, start_time=instant(sample["atMs"]-DAY),
                                           end_time=instant(sample["atMs"]))
        self.assertEqual([r.closed for r in mark], [True, True, True, False])
        self.assertEqual([r.open_time for r in mark], [r.open_time for r in last])
        self.assertNotEqual([r.close for r in mark], [r.close for r in last])
        self.assertEqual(mark[-1].source_metadata.metadata["price_basis"], "MARK")
        self.assertEqual(funding[-1].funding_rate, Decimal("0.000255"))
        self.assertTrue(all(r.settled for r in funding))
        self.assertEqual([call.args[1]["symbol"] for call in provider._get.call_args_list], [NVIDIA]*3)
        self.assertIn("markPriceKlines", provider._get.call_args_list[1].args[0])
        provider._get = Mock(return_value={"code": 0, "data": [dict(sample["mark"][-1], closeTime=T)]})
        with self.assertRaisesRegex(ValueError, "close time"):
            provider.get_mark_ohlcv(**market, interval="15m")
