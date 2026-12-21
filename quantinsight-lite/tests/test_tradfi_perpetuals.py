"""Offline full catalog, real LAST/MARK publications and synthetic native sweep replay."""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from quantinsight.market_data import stock_perpetuals as stock, tradfi_perpetuals as tradfi
from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot, UniverseUnavailable
from quantinsight.structure_flow.common import Candle, book_for, canonical_hash, read_book
from quantinsight.structure_flow.feeds import candle_from_ohlcv
from quantinsight.structure_flow.journal import StructureJournal
from quantinsight.structure_flow.mss import MSSConfig
from quantinsight.structure_flow.sweep import SweepConfig, SweepDetector
from quantinsight.structure_flow.zones import PivotClusterSource
from quantinsight.trade_flow import market_instrument

FIXTURES = Path(__file__).parent / "fixtures"
DATA = json.loads((FIXTURES / "stock_perpetuals.json").read_text())
SERIES = json.loads((FIXTURES / "stock_bingx_series.json").read_text())
T, STEP = DATA["atMs"], 900_000
NVDA = SERIES["symbol"]
AMD, GOLD, WTI = "NCSKAMD2USD-USDT", "NCCOGOLD2USD-USDT", "NCCO1OILWTI2USD-USDT"


def raw(name):
    path = FIXTURES / "structure_flow" / (name + "_20261218.json.gz")
    return json.loads(gzip.decompress(path.read_bytes()))


def sample(venue, module=tradfi, *, reviews=DATA["reviews"]):
    return module.build_catalog(venue, DATA[venue], reviews, T, schedules=DATA["schedules"], events=DATA["events"])


def find(rows, symbol):
    return next(r for r in rows if r["symbol"] == symbol)


def snapshot(venue="bingx", module=tradfi):
    return tradfi.PerpetualSnapshot.from_dict(sample(venue, module))


def normalize(rows, basis="LAST"):
    return tradfi.normalize_bingx_kline_rows(NVDA, rows, requested_at_ms=SERIES["atMs"]-1,
                                              received_at_ms=SERIES["atMs"], price_basis=basis)


class NativeMarkets(TestCase):
    def test_full_captured_catalog_and_native_books(self):
        bybit = raw("bybit_linear")["result"]["list"]
        bingx = raw("bingx_contracts")["data"]
        schedules = raw("bingx_schedule")["data"]
        plans = (
            ("bybit", bybit, 339, dict(commodity=8, etf=72, forex=4, stock=254, stock_unclassified=1),
             {"AMDSTOCKUSDT": 2653, "XAUUSDT": 2589, "CLUSDT": 2596}),
            ("bingx", bingx, 767, dict(commodity=27, forex=44, index=10, stock_unclassified=686),
             {AMD: 102497, GOLD: 101773, WTI: 102399}),
        )
        for venue, rows, expected, classes, ids in plans:
            with self.subTest(venue=venue):
                result = tradfi.build_catalog(venue, rows, [], T, schedules=schedules)
                self.assertEqual(result["listedCount"], len(rows))
                self.assertEqual(result["tradfiCount"], expected)
                self.assertEqual(result["classCounts"], classes)
                self.assertEqual(result["assetClass"], "tradfi_perpetuals")
                self.assertEqual(len(result["listings"]), expected)
                self.assertFalse(set(result["listings"]).intersection({"BTC-USDT", "XAUT-USDT", "BTCUSDT", "PAXG-USDT"}))
                self.assertEqual(set(tradfi.select_universe(result, None, T, symbols=ids)["listings"]), set(ids))
                with self.assertRaises(UniverseUnavailable):
                    stock.select_universe(result, None, T)
                with self.assertRaises(ValueError):
                    BybitUniverseSnapshot.from_dict(result)
                scope = tradfi.PerpetualSnapshot.from_dict(result)
                self.assertEqual(scope.snapshot_id, result["revision"])
                self.assertEqual(scope.summary()["admitted_contracts"], expected)
                with scope.activate(T, max_age_ms=100):
                    for symbol in scope.symbols:
                        item = result["listings"][symbol]
                        self.assertEqual(item["regularFromMs"], item["launchTimeMs"])
                        self.assertEqual(item["unitsPerContract"], "1")
                        self.assertTrue(item["underlyingId"].startswith("native:" + venue + ":"))
                        book = book_for(venue, symbol)
                        self.assertEqual(book, market_instrument(venue, "linear", item["baseAsset"]))
                        self.assertEqual(book, read_book(book.book))
                        self.assertIn(item["revision"], book.book)
                    for symbol, listing_id in ids.items():
                        contract = scope.contract_at(symbol, decision_at_ms=T, max_age_ms=100)
                        self.assertEqual(contract.symbol_id, listing_id)
                        self.assertEqual(contract.book_key, book_for(venue, symbol).book)
                        extra = {"schedule": find(schedules, symbol)} if venue == "bingx" else {}
                        row = find(rows, symbol)
                        contract.check_native(row, observed_at_ms=T, **extra)
                        for update in (dict(launchTime="1"), dict(displayName="relisted"), dict(isPreListing=True)):
                            with self.assertRaises(UniverseUnavailable):
                                contract.check_native(dict(row, **update), observed_at_ms=T, **extra)
                with self.assertRaises(ValueError):
                    read_book(book.book)
                if venue == "bingx":
                    status = list(result["listings"].values())
                    self.assertEqual(sum(r["tradingStatus"] == "25" for r in status), 389)
                    self.assertTrue(all(not r["canOpen"] for r in status if r["tradingStatus"] == "25"))
                    self.assertTrue(any(not r["apiStateOpen"] for r in status))
                    self.assertEqual(result["listings"][AMD]["nativeSize"], "0.00001")

    def test_offline_catalog_rejects_unsupported_or_misidentified_contracts(self):
        rows = raw("bingx_contracts")["data"]
        row = find(rows, AMD)
        schedule = find(raw("bingx_schedule")["data"], AMD)
        def admit(value=row, schedule_rows=(schedule,)):
            return tradfi.build_catalog("bingx", [value], [], T, schedules=schedule_rows)["listings"]
        self.assertFalse(admit(schedule_rows=[]))
        for symbol in ("BTC-USDT", "XAUT-USDT"):
            self.assertFalse(admit(find(rows, symbol), [dict(schedule, symbol=symbol)]))
        for update in (dict(contractType="nonCryptoCommodity"), dict(contractType="unknown"),
                       dict(contractId=45), dict(updateTime=T+1)):
            self.assertFalse(admit(schedule_rows=[dict(schedule, **update)]))
        self.assertFalse(admit(schedule_rows=[schedule, schedule]))
        for update in (dict(offTime=T+10), dict(status=25), dict(status=9), dict(isPreListing=True),
                       dict(launchTime=T+1), dict(preListingInfo={}), dict(contractType="Option"),
                       dict(deliveryTime=T+1), dict(currency="USDC")):
            self.assertFalse(admit(dict(row, **update)))
        for update in (dict(symbolType="xstocks"), dict(isPreListing=True), dict(launchTime=T+1),
                       dict(deliveryTime=T+1), dict(contractType="InversePerpetual")):
            bad = dict(find(DATA["bybit"], "XAUUSDT"), **update)
            self.assertFalse(tradfi.build_catalog("bybit", [bad], [], T)["listings"])

    def test_independent_stock_classification_and_no_conversions_with_local_ids(self):
        src, dst = sample("bybit"), sample("bingx")
        self.assertEqual(dst["listings"][NVDA]["marketClass"], "stock")
        self.assertEqual(dst["listings"]["NCSKSPY2USD-USDT"]["marketClass"], "etf")
        self.assertEqual(sample("bingx", reviews=[])["listings"][NVDA]["marketClass"], "stock_unclassified")
        self.assertNotIn("NCSKSPY2USD-USDT", sample("bingx", stock)["listings"])
        chosen = tradfi.select_universe(src, dst, T, intersection=True)
        self.assertEqual(set(chosen["mappings"]), {"ANTUSDT", "NVDAUSDT"})
        self.assertEqual(chosen["mappings"]["NVDAUSDT"]["symbol"], NVDA)
        self.assertFalse(tradfi.select_universe(src, sample("bingx", reviews=[]), T)["mappings"])
        local = [dict(r, underlyingId="native:bingx:NVDA") if r["symbol"] in ("NVDAUSDT", NVDA)
                 else r for r in DATA["reviews"]]
        for module in (tradfi, stock):
            left, right = (sample(name, module, reviews=local) for name in ("bybit", "bingx"))
            self.assertEqual(module.select_universe(left, right, T)["unmapped"]["NVDAUSDT"],
                             "unreviewed_equivalence")
            self.assertIn(NVDA, module.select_universe(right, right, T)["mappings"])

    def test_aged_future_and_replaced_books_cannot_reopen_tapes(self):
        raw_catalog = sample("bingx")
        self.assertIs(tradfi.catalog_at([raw_catalog], T), raw_catalog)
        scope = tradfi.PerpetualSnapshot.from_dict(raw_catalog)
        with self.assertRaises(UniverseUnavailable):
            scope.activate(T-1, max_age_ms=10)
        with self.assertRaises(UniverseUnavailable):
            scope.activate(T+11, max_age_ms=10)
        with scope.activate(T, max_age_ms=10):
            book = book_for("bingx", NVDA)
            with self.assertRaises(ValueError):
                SweepDetector(book, 15, SweepConfig(Decimal(".001")))
            with snapshot(module=stock).activate(T, max_age_ms=10):
                self.assertNotEqual(book_for("bingx", NVDA), book)
                with self.assertRaises(ValueError):
                    read_book(book.book)
            with snapshot("bybit", stock).activate(T, max_age_ms=10):
                self.assertIn("bybit:linear:STOCK", book_for("bybit", "NVDAUSDT").book)
                with self.assertRaises(ValueError):
                    book_for("bingx", NVDA)
            self.assertEqual(read_book(book.book), book)
        replacement = dict(find(DATA["bingx"], NVDA), contractId="123456")
        new = tradfi.build_catalog("bingx", [replacement], [], T, schedules=DATA["schedules"])
        with tradfi.PerpetualSnapshot.from_dict(new).activate(T, max_age_ms=10):
            self.assertNotEqual(book_for("bingx", NVDA), book)
            with self.assertRaises(ValueError):
                read_book(book.book)
        raw_catalog["listings"][NVDA]["tickSize"] = "12"
        with self.assertRaises(UniverseUnavailable):
            tradfi.PerpetualSnapshot.from_dict(raw_catalog)

    def test_native_last_mark_utc_clocks_and_origin(self):
        t = SERIES["atMs"]
        def observed(row, basis="LAST"):
            return candle_from_ohlcv(row, available_at_ms=t, clock_kind="observed", price_basis=basis)
        last, mark = normalize(SERIES["last"]), normalize(SERIES["mark"], "MARK")
        self.assertFalse(last[-1].closed)
        self.assertTrue(last[-2].closed)
        self.assertEqual(last[-2].source_metadata.metadata["response_time_ms"], t)
        self.assertIsNone(last[-2].quote_volume)
        with self.assertRaises(ValueError):
            observed(last[-2])
        with snapshot().activate(T, max_age_ms=10):
            a, b = observed(last[-2]), observed(mark[-2], "MARK")
            self.assertEqual(a.book, b.book)
            self.assertEqual((a.book.venue, a.book.symbol), ("bingx", NVDA))
            self.assertEqual((a.close, b.close), (Decimal("134.72"), Decimal("134.72")))
            self.assertNotEqual(a.evidence_id, b.evidence_id)
            self.assertEqual(Candle.from_dict(a.to_dict()), a)
            for bad in (last[-1], mark[-2], replace(last[-2], symbol="NCSKAAPL2USD-USDT")):
                with self.assertRaises(ValueError):
                    observed(bad)
        duplicate = SERIES["last"][1]
        for rows in ([duplicate, duplicate], [dict(duplicate, time=t+STEP)],
                     [dict(duplicate, symbol="BTC-USDT")], SERIES["mark"]):
            with self.assertRaises(ValueError):
                normalize(rows)
        with self.assertRaises(ValueError):
            normalize([dict(SERIES["mark"][1], closeTime=t)], "MARK")

    def test_incremental_pivot_sweep_and_journal_restart_use_the_native_book(self):
        # Synthetic price pattern and latency exercise deterministic event identity only.
        start = (T//STEP + 1)*STEP
        with snapshot().activate(T, max_age_ms=10), TemporaryDirectory() as folder:
            book = book_for("bingx", NVDA)
            cfg = SweepConfig(Decimal(".01"), atr_period=1, known_at_ms=T)
            det = SweepDetector(book, 15, cfg)
            zones = PivotClusterSource(book, 15, "LAST", swing_length=1)
            def journal():
                return StructureJournal(Path(folder)/"tape.db", book, sweep_config=cfg,
                                        mss_config=MSSConfig(cfg.tick_size), known_at_ms=T,
                                        history_kind="simulated")
            with journal() as tape:
                for i, (high, close) in enumerate(((96, 95), (102, 100), (96, 95), (103, 99))):
                    at = start+(i+1)*STEP
                    row, = tradfi.normalize_bingx_kline_rows(
                        NVDA, [[at-STEP, "95", str(high), "94", str(close), "124", None]],
                        requested_at_ms=at, received_at_ms=at)
                    candle = candle_from_ohlcv(row, available_at_ms=at, clock_kind="simulated")
                    reference = det.push(candle, zones.latest)
                    receipt = tape.publish(candle, published_at_ms=at)
                    self.assertEqual(reference, tape.latest("sweep", at, receipt))
                    receipt = tape.publish(zones.push(candle), published_at_ms=at)
                    restarted = PivotClusterSource(book, 15, "LAST", swing_length=1)
                    restarted.restore(deepcopy(zones.checkpoint()))
                    zones = restarted
                confirmed, = [e for e in reference.events if e.kind == "SWEEP_CONFIRMED"]
                self.assertEqual(confirmed.book, book)
                self.assertEqual(confirmed.available_at_ms, start+4*STEP)
                self.assertEqual(tape.publish(candle, published_at_ms=at), receipt)
            with journal() as reopened:
                self.assertEqual(reopened.receipt, receipt)
                self.assertEqual(reopened.latest("sweep", at, receipt), reference)

    def test_amd_gold_and_wti_last_mark_funding_and_clock_coverage(self):
        capture = raw("bingx_tradfi")
        at = capture["atMs"]
        end = capture["requestFloorMs"]
        catalog = tradfi.build_catalog("bingx", capture["contracts"], [], at, schedules=capture["schedules"])
        self.assertEqual(canonical_hash(tradfi.select_universe(catalog, None, at)),
                         "bb5934d59c2b31c3aafddb36bf83be786a96e1b28b9938bba80c2f7225b8d949")
        prior = tradfi.build_catalog("bingx", raw("bingx_contracts")["data"], [], T,
                                     schedules=raw("bingx_schedule")["data"])
        changed = [s for s, r in prior["listings"].items()
                   if r["minQty"] != catalog["listings"][s]["minQty"]]
        self.assertEqual(len(changed), 252)
        self.assertIn(WTI, changed)
        self.assertNotEqual(prior["listings"][WTI]["revision"], catalog["listings"][WTI]["revision"])
        self.assertEqual(prior["listings"][WTI]["underlyingId"], catalog["listings"][WTI]["underlyingId"])
        with tradfi.PerpetualSnapshot.from_dict(catalog).activate(at, max_age_ms=100):
            for symbol, expected_rates in ((AMD, 19), (GOLD, 37), (WTI, 37)):
                wire = capture["series"][symbol]
                self.assertEqual({r["symbol"] for r in wire["fundingRate"]}, {symbol})
                self.assertEqual(len(wire["fundingRate"]), expected_rates)
                self.assertTrue(all(r["fundingTime"] <= at for r in wire["fundingRate"]))
                self.assertLessEqual(wire["depth"]["T"], at)
                self.assertLess(Decimal(wire["depth"]["bids"][0][0]), Decimal(wire["depth"]["asks"][0][0]))
                times = {}
                for key, basis in (("klines", "LAST"), ("markPriceKlines", "MARK")):
                    rows = tradfi.normalize_bingx_kline_rows(symbol, wire[key], requested_at_ms=end,
                                                             received_at_ms=at, price_basis=basis)
                    bars = [candle_from_ohlcv(r, available_at_ms=at, price_basis=basis) for r in rows]
                    self.assertEqual(len(bars), 500)
                    self.assertTrue(all(b.book.symbol == symbol and b.clock_kind == "reconciled" for b in bars))
                    self.assertFalse(bars[-1].closed)
                    times[basis] = [b.start_ms for b in bars if b.closed]
                    self.assertEqual(len(times[basis]), 499)
                self.assertEqual(times["LAST"], times["MARK"])
                opens = times["LAST"]
                report = tradfi.coverage(catalog["listings"][symbol], opens, opens[0], end, STEP,
                                         warmup=41, as_of_ms=at)
                self.assertEqual(report["status"], "unknown_session")
                self.assertEqual((report["validBars"], report["usableBars"], len(report["unknownOpenMs"])),
                                 (45, 4, 454))
                self.assertFalse(report["gapOpenMs"])

    def test_historical_windows_are_bounded_and_have_independent_publication_clocks(self):
        row = find(DATA["bingx"], NVDA)
        original = find(DATA["schedules"], NVDA)
        start = original["sessions"][0]["startTime"]
        current = dict(original, updateTime=start)
        early = dict(startTime=start-5*STEP, endTime=start-3*STEP, type="REGULAR", publishedAtMs=start-4*STEP)
        pause = dict(startTime=start-3*STEP, endTime=start-2*STEP, type="NO_TRADING", publishedAtMs=start-6*STEP)
        late = dict(startTime=start-STEP, endTime=start, type="EXTENDED", publishedAtMs=start-2*STEP)
        for module in (tradfi, stock):
            def build(schedule):
                return module.build_catalog("bingx", [row], DATA["reviews"], T, schedules=[schedule])

            baseline = build(current)
            self.assertEqual(build(dict(current, archivedSessions=[])), baseline)
            history = build(dict(current, archivedSessions=[late, early, pause]))
            before, item = baseline["listings"][NVDA], history["listings"][NVDA]
            self.assertNotEqual(history["revision"], baseline["revision"])
            self.assertEqual(item["revision"], before["revision"])
            self.assertEqual(item["session"], before["session"])
            self.assertEqual(item["calendar"]["statusAtMs"], T)
            self.assertEqual(module.session_at(before, start-STEP)["state"], "unknown")
            states = [module.session_at(item, start+i*STEP)["state"] for i in range(-5, 1)]
            self.assertEqual(states, ["unknown", "open", "closed", "unknown", "open", "open"])
            times = list(range(start-5*STEP, start+STEP, STEP))
            report = module.coverage(item, times, times[0], start+STEP, STEP)
            self.assertEqual(report["validOpenMs"], [times[i] for i in (1, 4, 5)])
            self.assertEqual(report["unknownOpenMs"], [times[0], times[3]])
            self.assertNotIn(times[2], report["gapOpenMs"])
            # No inferred continuity between two observations within a single candle.
            gap = [dict(late, endTime=start-300000), dict(late, startTime=start-100000)]
            partial = build(dict(current, archivedSessions=gap))["listings"][NVDA]
            self.assertEqual(module.coverage(partial, [start-STEP], start-STEP, start, STEP)["unknownOpenMs"],
                             [start-STEP])
            for bad in ([early, early], [dict(late, endTime=start+1)], [dict(late, publishedAtMs=T+1)],
                        [dict(early, endTime=early["startTime"])], [dict(late, publishedAtMs=0)]):
                self.assertEqual(build(dict(current, archivedSessions=bad))["excluded"][NVDA],
                                 "invalid_session_archive")
            self.assertFalse(build(dict(current, sessions=[], archivedSessions=[early]))["listings"])
