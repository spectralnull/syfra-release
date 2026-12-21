"""Public BingX fixtures, a local strategy compiler and an isolated Paper wallet."""
from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
import gzip
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit

from execution import signal_tape, stock_orders, system_market
from research import entry_terms, stock_bingx, stock_catalog as catalogs, stock_native, stock_universe as stocks
from research.tests.test_stock_universe import PAPER, console

DATA = Path(__file__).with_name("fixtures")
AMD = "NCSKAMD2USD-USDT"
XAU = "NCCOGOLD2USD-USDT"
WTI = "NCCO1OILWTI2USD-USDT"
STEP = 900_000
ALL = "Perpétuos TradFi. Fonte BingX. Destino Paper BingX."
THREE = ALL + " Símbolos AMDUSDT, XAUUSDT, CLUSDT."


def snapshot():
    return json.loads(gzip.decompress((DATA / "bingx_tradfi.json.gz").read_bytes()))


def provider(symbol, pages, at):
    from quantinsight.data.providers.bingx_rest import BingXNormalizedProvider

    class Recorded(BingXNormalizedProvider):
        def _get(self, url, params):
            address = urlsplit(url)
            assert (address.scheme, address.netloc, params["symbol"]) == ("https", "open-api.bingx.com", symbol)
            name = address.path.split("/")[-1]
            data = pages[name]["payload"]
            if name in ("klines", "markPriceKlines"):
                assert params["interval"] == "15m" and params["timeZone"] == "0"
            return data

    return Recorded(clock=lambda: datetime.fromtimestamp(at/1000, UTC))


def historical_archive(universe, markets):
    plan = json.loads((DATA / "stock_native_plan.json").read_bytes())
    archive = dict(schema=1, bingx={})
    for symbol in universe["symbols"]:
        item = universe["instruments"][symbol]
        series = markets[symbol]
        raw = dict(symbol=symbol, listingId=item["listingId"], from_ms=plan["startMs"], to_ms=plan["endMs"])
        paths = dict(last="v3/quote/klines", mark="v1/market/markPriceKlines",
                     funding="v2/quote/fundingRate", quote="v2/quote/premiumIndex")
        for key, path in paths.items():
            page = series[path.split("/")[-1]]
            url = f"https://open-api.bingx.com/openApi/swap/{path}?symbol={symbol}"
            if key in ("last","mark"):
                url += "&interval=15m&timeZone=0&limit=500"
            raw[key] = dict(url=url, data=page["payload"]["data"], received_at_ms=page["receivedAtMs"])
        archive["bingx"][symbol] = raw
    return archive, plan


class NativeBingX(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        fixture = snapshot()
        self.obs, self.markets = fixture["observation"], fixture["markets"]
        self.at = self.obs["atMs"]
        self.catalog = catalogs.publish(self.root, self.obs, asset=catalogs.TRADFI)

    def resolve(self, text=THREE):
        choice, = stocks.intent([text])
        return stocks.resolve(self.root, choice, PAPER, self.at)

    def test_all_bingx_and_strict_individual_stocks(self):
        broad = self.resolve("Todos os perpétuos da BingX. Paper BingX.")
        self.assertEqual(broad["symbols"], sorted(self.catalog["listings"]))
        self.assertEqual(broad["classCounts"], dict(stock=465, etf=163, stock_unclassified=58,
                                                   commodity=27, index=10, forex=44))
        self.assertEqual(len(broad["symbols"]), sum(broad["classCounts"].values()))
        self.assertEqual(broad["counts"]["mapped"], 767)
        self.assertIsNone(broad["counts"]["executable"])
        self.assertIn("BTC-USDT", broad["exclusions"])
        self.assertNotIn("XAUT-USDT", broad["symbols"])
        stocks.verify(self.root, broad, PAPER, self.at)
        with self.assertRaises(ValueError):
            catalogs.load(self.root, "bingx", "mainnet", pin=broad["sourcePin"])
        for keyword, kind in (("ações", "stock"), ("ETFs", "etf"), ("índices", "index"),
                              ("commodities", "commodity"), ("forex", "forex")):
            selection = self.resolve("Perpétuos de " + keyword + " da BingX. Paper BingX.")
            expected = [symbol for symbol, i in broad["instruments"].items() if i["marketClass"] == kind]
            self.assertEqual(selection["symbols"], sorted(expected))
        stock = self.resolve("Perpétuos de ações da BingX. AMDUSDT, ANTUSDT, NVDAUSDT, SPYUSDT, XAUUSDT, CLUSDT.")
        self.assertEqual(stock["symbols"], sorted([AMD, "NCSKANTHROPIC2USD-USDT", "NCSKNVDA2USD-USDT"]))
        self.assertEqual(stock["exclusions"]["NCSKSPY2USD-USDT"], "not_individual_stock:etf")
        self.assertEqual(stock["exclusions"][XAU], "not_stock:nonCryptoCommodity")
        self.assertEqual({e["kind"] for e in stock["instruments"]["NCSKANTHROPIC2USD-USDT"]["events"]},
                         {"rename", "split"})
        self.assertTrue(stock["instruments"][AMD]["underlyingId"].startswith("native:bingx:"))
        self.assertTrue(any(i["session"]["state"] == "closed" for i in broad["instruments"].values()))

    def test_bingx_console_list_and_all(self):
        for request in (THREE, ALL + " Todos os elegíveis da fonte."):
            with TemporaryDirectory() as path:
                root = Path(path)
                catalogs.publish(root, self.obs)
                reply = console(root, "/pesquisa " + request, self.at)
                self.assertEqual(reply["status"], "clarification", reply["message"][:600])
                profile = reply["profile"]
                self.assertEqual((profile["symbolUniverse"], profile["venue"]), (catalogs.TRADFI,"bingx_linear"))
                u = profile["stockUniverse"]
                if request == THREE:
                    self.assertEqual(u["aliases"], {"AMDUSDT":AMD,"XAUUSDT":XAU,"CLUSDT":WTI})
                    self.assertEqual(u["symbols"], sorted(self.markets))
                else:
                    self.assertEqual(len(u["symbols"]), len(self.catalog["listings"]))
                packet = dict(profile=profile, paperWalletId=PAPER["accountId"])
                compact = stocks.compact(root, packet)
                self.assertLess(len(catalogs.wire(compact)), 32768)
                with patch.object(stocks, "now_ms", return_value=self.at):
                    self.assertEqual(stocks.expand(root, compact), packet)
                self.assertFalse(entry_terms.requests_live_execution(["fonte bingx. paper bingx."], profile=profile))
                for explicit in ("execute live", "conta bingx", "ordens reais"):
                    self.assertTrue(entry_terms.requests_live_execution([explicit], profile=profile))

    def test_alias_ambiguity_change_and_unavailable_evidence(self):
        for ambiguous in (ALL+" Perpétuos de ações.", ALL+" Símbolos 1000USDT."):
            with self.assertRaises(stocks.TargetIssue):
                stocks.intent([ambiguous])
        original = self.resolve()
        self.assertEqual(self.resolve(THREE + " " + AMD)["symbols"], sorted(self.markets))
        self.assertEqual(self.resolve(ALL + " BTCUSDT.")["symbols"], [])
        u = deepcopy(original)
        u["aliases"]["XAUUSDT"] = WTI
        u.pop("revision")
        u["revision"] = catalogs.digest(u)
        with self.assertRaises(ValueError):
            stocks.verify(self.root, u, PAPER, self.at)
        self.obs["atMs"] = self.at = self.at + 1
        next(row for row in self.obs["rows"] if row["symbol"] == WTI)["displayName"] = "GOLD(XAU)-USDT"
        next(row for row in self.obs["rows"] if row["symbol"] == AMD)["contractId"] = "999999"
        catalogs.publish(self.root, self.obs)
        self.assertEqual(self.resolve(ALL+" XAUUSDT.")["exclusions"]["XAUUSDT"], "ambiguous_native_alias")
        self.assertFalse(self.resolve("Perpétuos de ações da BingX. AMDUSDT.")["symbols"])
        with self.assertRaises(ValueError):
            stocks.verify(self.root, original, PAPER, self.at)

    def test_automatic_public_refresh_and_elapsed_sessions(self):
        with TemporaryDirectory() as path, patch.object(catalogs, "capture", return_value=self.obs) as public:
            root = Path(path)
            catalogs.refresh_native(self.root, self.at + catalogs.TTL, bootstrap=True)
            catalogs.refresh_native(root, self.at)
            public.assert_not_called()
            catalogs.refresh_native(root, self.at, bootstrap=True)
            catalogs.refresh_native(root, self.at + STEP)
            public.assert_called_once_with("bingx")
            a, pin = catalogs.load(root, "bingx", "mainnet", asset=catalogs.TRADFI)
            at = self.at + 86400000
            updated = dict(deepcopy(self.obs), atMs=at)
            schedule = next(s for s in updated["schedules"] if s["symbol"] == AMD)
            start = schedule["sessions"][0]["startTime"]
            schedule["sessions"][0]["startTime"] += 86400000
            schedule["updateTime"] = start + 86400000
            native = next(r for r in updated["rows"] if r["symbol"] == AMD)
            native["tradeMinQuantity"] = "0.00800"
            public.return_value = updated
            catalogs.refresh_native(root, at)
            current, _ = catalogs.load(root, "bingx", "mainnet", asset=catalogs.TRADFI, at=at)
            item = current["listings"][AMD]
            self.assertNotEqual(a["revision"], current["revision"])
            self.assertTrue(stocks.compatible_revision(a["listings"][AMD],item))
            self.assertFalse(stocks.compatible_revision(a["listings"][AMD],dict(item, nativeSize="1")))
            self.assertEqual(item["calendar"]["archivedUntilMs"], start+86400000)
            self.assertEqual(catalogs.engine().session_at(item,start+STEP)["state"], "open")
            self.assertEqual(catalogs.load(root, "bingx","mainnet",asset=catalogs.TRADFI,pin=pin)[0], a)
            public.side_effect = ValueError("throttled")
            with self.assertRaisesRegex(ValueError, "preservada"):
                catalogs.refresh_native(root, at+catalogs.TTL)
            catalogs.refresh_native(root, at+catalogs.TTL+1)
            self.assertEqual(public.call_count, 3)
            self.assertEqual(catalogs.load(root,"bingx","mainnet",asset=catalogs.TRADFI)[0],current)

    def test_real_bingx_last_mark_funding_and_depth(self):
        start, end = 1797523200000, 1797563700000
        u = self.resolve()
        for symbol, series in self.markets.items():
            listing = u["instruments"][symbol]
            kw = dict(provider=provider(symbol, series, self.at), clock=lambda: self.at)
            data = stock_bingx.capture(listing, start, end, **kw)
            self.assertEqual(data["symbol"], symbol)
            self.assertEqual([r[0] for r in data["last"]], list(range(start,end,STEP)))
            self.assertEqual([r[0] for r in data["mark"]], list(range(start,end,STEP)))
            self.assertEqual(data["fundingIntervalMs"], (8 if symbol == AMD else 4)*3_600_000)
            rates = stock_bingx.funding(listing, start, end-1, **kw)
            self.assertEqual([r["fundingRateTimestamp"] for r in rates],
                             list(range(start,end,data["fundingIntervalMs"])))
            confirmed = catalogs.engine(catalogs.TRADFI).coverage(
                listing, [r[0] for r in data["last"]], start, end, STEP, as_of_ms=self.at)
            self.assertEqual(confirmed["validBars"], 45)
            self.assertFalse(confirmed["gapOpenMs"])
            self.assertTrue(all("mark" in row for row in rates))
            ticker = series["ticker"]["payload"]
            with self.assertRaisesRegex(ValueError, "vencida"):
                stock_bingx.quote(listing, transport=lambda *_: ticker, **kw)
            # The real depth was captured separately. Simulate a simultaneous ticker receipt.
            at = series["depth"]["receivedAtMs"]
            synchronized = dict(ticker, data=dict(ticker["data"], closeTime=at))
            quote = stock_bingx.quote(listing, provider=provider(symbol,series,at),
                                      transport=lambda *_: synchronized, clock=lambda:at)
            self.assertEqual(quote["bid"], series["depth"]["payload"]["data"]["bids"][0][0])
            self.assertEqual(quote["listingId"], listing["listingId"])
            with self.assertRaisesRegex(ValueError, "inválida"):
                stock_bingx.capture(listing, start, end + STEP, **kw)
            invalid = deepcopy(series)
            invalid["premiumIndex"]["payload"]["data"]["symbol"] = "BTC-USDT"
            with self.assertRaisesRegex(ValueError, "unexpected BingX"):
                stock_bingx.capture(listing, start, end, provider=provider(symbol,invalid,self.at),
                                    clock=lambda: self.at)

    def test_bingx_three_public_native_studies(self):
        u = self.resolve()
        archive, plan = historical_archive(u, self.markets)
        result, = stock_native.studies([u], archive, plan, self.at)
        self.assertEqual(result["source"], "bingx")
        for row in result["records"].values():
            self.assertEqual(row["status"], "evaluated", row.get("reason"))
            self.assertEqual(row["coverage"]["validBars"], 32)
            self.assertEqual(row["coverage"]["warmupBars"], 16)
            self.assertEqual(row["execution"], "source_simulated_without_depth")
        self.assertEqual(result["authorization"], "none")

    def test_bingx_three_simulated_transports_use_native_units(self):
        from execution.stock_replay import Replay
        from execution.tests.test_stock_orders import evidence
        from execution.store import ExecutionError
        choice, = stocks.intent([THREE])
        bar = (self.at//STEP + 1)*STEP
        at = bar+100
        for mode in ("paper", "live_simulated"):
            for symbol, pages in self.markets.items():
                account = ("sim-" + symbol).lower()
                target = dict(venue="paper" if mode == "paper" else "bingx", accountId=account)
                universe = stocks.resolve(self.root, choice, target, self.at)
                route = stocks.route(universe, symbol)
                listing = route["instrument"]
                spec = dict(stockRoute=route, symbol=symbol, campaign_id="bingx-test",
                            strategy_id=symbol+":test", entry_window_seconds=30, hold_bars=8)
                signal = dict(stockRoute=route, side="long", bar_end=bar, entry_receipt_id="test",
                              receipts={"long":dict(outcome="PASS", available_at=bar+1,
                                                    valid_until=bar+30001, id="test/"+symbol)})
                scope, policy, snapshot = evidence(spec,at)
                # Simulated decision clock, with the recorded level prices and native quantities.
                depth = pages["depth"]["payload"]["data"]
                book = dict(exchange="bingx", environment="mainnet", listingId=listing["listingId"], symbol=symbol,
                            time=at,receivedAt=at,bids=depth["bids"],asks=depth["asks"])
                with closing(Replay(self.root, scope, mode=mode)) as exchange:
                    with self.assertRaises(ExecutionError):
                        exchange.enter(spec,signal,dict(book, exchange="bybit"),book,policy,snapshot,at)
                    receipt = exchange.enter(spec,signal,book,book,policy,snapshot,at)
                    self.assertEqual((receipt["status"], receipt["symbol"]), ("filled",symbol))
                    self.assertEqual(receipt["authorization"], "none")
                    self.assertEqual(receipt["stockRoute"], route)
                    with self.assertRaises(ExecutionError):
                        exchange.enter(spec,signal,book,book,policy,snapshot,at)

    def test_bingx_system_uses_only_selected_book(self):
        universe = self.resolve()
        folder = self.root / "monitor"
        reports = folder / "stock_perpetuals"
        reports.mkdir(parents=True)
        wallet = PAPER["accountId"]
        snapshot = dict(mode="paper", wallet_id=wallet, venue="BingX Linear", stockUniverse=universe)
        (folder/"portfolio.json").write_bytes(catalogs.wire(snapshot))
        rev = universe["revision"]
        dbfile = reports / (sha256(rev.encode()).hexdigest()+".sqlite3")
        start = 1797552000000
        with closing(sqlite3.connect(dbfile)) as db, db:
            db.execute("CREATE TABLE observed_bars(symbol,opened,payload,received)")
            db.execute("INSERT INTO observed_bars VALUES(?,?,?,?)",
                       (AMD, start, json.dumps([start,1,2,1,2]), start+STEP))
        q = dict(scope="paper",view="bars",wallet=wallet,stockRevision=rev,source="bingx",symbol=AMD,
                 at=self.at,since=start,end=start+2*STEP,minutes=15,replay=True)
        with patch.object(system_market, "public") as public:
            self.assertEqual(system_market.market(self.root,q)["bars"],[[start,1,2,1,2]])
            public.assert_not_called()
            for bad in ({"source":"bybit"}, {"wallet":"another"}, {"stockRevision":"0"*64}, {"symbol":"AMDUSDT"}):
                with self.assertRaises(ValueError):
                    system_market.market(self.root,dict(q,**bad))
            public.return_value = [dict(time=start+STEP, open=2, high=4, low=2, close=3)]
            self.assertEqual(len(system_market.market(self.root,dict(q,replay=False))["bars"]),2)
            self.assertEqual(public.call_args.args[:2], ("bingx","mainnet"))
        projected = signal_tape.project("test",(1,AMD,start,"entry",json.dumps({
            "reference_price":"493.17","stockRoute":stocks.route(universe,AMD)}),"[]"))
        self.assertEqual(str(projected["referencePrice"]), "493.17")
        route = projected["stockRoute"]
        self.assertEqual(stock_orders.stored_route(stock_orders.mapping_version(route)), route)
