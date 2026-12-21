import fcntl
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from functools import partial
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from execution.catalog import (
    MAX_AGE_MS,
    REFRESH_MS,
    RETRY_MS,
    build_snapshot,
    catalog_status,
    lookup_pair,
    main,
    plain_pair,
    refresh_catalog,
)
from execution.venue_http import VenueError

NOW = 1_800_000_000_000


def bybit(base, **overrides):
    return {
        "symbol": base + "USDT",
        "baseCoin": base,
        "status": "Trading",
        "settleCoin": "USDT",
        "quoteCoin": "USDT",
        "contractType": "LinearPerpetual",
        "symbolType": "",
        "isPreListing": False,
        "launchTime": "100",
        "deliveryTime": "0",
        "priceFilter": {"tickSize": "0.01"},
        "lotSizeFilter": {"qtyStep": "1", "minOrderQty": "1", "minNotionalValue": "5"},
        **overrides,
    }


def bingx(base, **overrides):
    return {
        "asset": base,
        "symbol": base + "-USDT",
        "contractId": base + "ID",
        "status": 1,
        "currency": "USDT",
        "apiStateOpen": "true",
        "apiStateClose": "true",
        "launchTime": 200,
        "offTime": 0,
        "size": "0.01",
        "quantityPrecision": 3,
        "pricePrecision": 2,
        "tradeMinQuantity": "0.01",
        "tradeMinUSDT": "2",
        **overrides,
    }


class CatalogData(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.at = NOW
        self.calls = []
        self.page1 = [bybit("LINK"), bybit("SHIB")]
        self.page2 = [bybit("ADA", symbolId=21)]
        self.dest = [bingx("LINK"), bingx("ADA"), bingx("1000SHIB")]
        self.broken_cursor = False

    def transport(self, method, host, path, headers, body):
        self.calls.append((method, host, path))
        self.assertEqual((method, headers, body), ("GET", {}, None))
        if host == "api.bybit.com":
            q = parse_qs(urlsplit(path).query)
            self.assertEqual(q["category"], ["linear"])
            first = not q.get("cursor")
            if not first:
                self.assertEqual(q["cursor"], ["page/2 + ?"])
            return {
                "retCode": 0,
                "result": {
                    "category": "linear",
                    "list": self.page1 if first else self.page2,
                    "nextPageCursor": "page/2 + ?" if first or self.broken_cursor else "",
                },
            }
        self.assertIn(host, ("open-api.bingx.com", "open-api-vst.bingx.com"))
        self.assertEqual(path, "/openApi/swap/v2/quote/contracts")
        return {"code": 0, "data": self.dest}

    def update(self, env="mainnet", force=False):
        return refresh_catalog(self.root, env, force=force, transport=self.transport, clock=lambda: self.at)

    def test_refresh_pagination_pair_identity_scheduling_and_expiry(self):
        initial = self.update()
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(
            (initial["bybitCount"], initial["bingxCount"], initial["intersectionCount"]), (3, 3, 2)
        )
        self.assertEqual(initial["symbols"], ["ADAUSDT", "LINKUSDT"])
        self.assertEqual(initial["expiresAtMs"], self.at + MAX_AGE_MS)
        pair = lookup_pair(self.root, "mainnet", "ADAUSDT", self.at)
        self.assertEqual(
            (pair["sourceListing"], pair["contractId"], pair["symbol"]), ([21, 100], "ADAID", "ADA-USDT")
        )
        self.assertEqual(pair["version"], "pair-v1:ADAUSDT:100:ADAID:200")
        self.assertEqual(self.update(), initial)
        self.assertEqual(len(self.calls), 3)
        self.at += REFRESH_MS
        self.broken_cursor = True
        failed = self.update()
        self.assertEqual(failed["updatedAtMs"], NOW)
        self.assertEqual(failed["status"], "ready")
        self.assertIn("page", failed["lastError"])
        self.assertEqual(failed["nextRefreshMs"], self.at + RETRY_MS)
        self.assertEqual(self.update(), failed)
        self.assertEqual(len(self.calls), 5)
        self.at = NOW + MAX_AGE_MS
        self.assertEqual(catalog_status(self.root, "mainnet", self.at)["status"], "stale")
        with self.assertRaisesRegex(VenueError, "stale"):
            lookup_pair(self.root, "mainnet", "ADAUSDT", self.at)
        self.dest = [bingx("ADA", contractId="new-ada", launchTime=NOW)]
        self.broken_cursor = False
        self.assertEqual(self.update()["symbols"], ["ADAUSDT"])
        self.assertEqual(lookup_pair(self.root, "mainnet", "ADAUSDT", self.at)["contractId"], "new-ada")
        with self.assertRaisesRegex(VenueError, "No exact"):
            lookup_pair(self.root, "mainnet", "LINKUSDT", self.at)

    def test_classification_ambiguous_lots_and_native_units(self):
        src = [
            bybit("OK"),
            bybit("STOCK", symbolType="stock"),
            bybit("F", marketRegion="US"),
            bybit("G", isPreListing=True),
            bybit("USDC", settleCoin="USDC"),
            bybit("DUP"),
            bybit("SHIP"),
            bybit("1000PEPE"),
            bybit("1INCH"),
            bybit("NO"),
            bybit("EX"),
            bybit("ALIAS"),
            bybit("NEW", launchTime=str(NOW + 1)),
            bybit("WRONG"),
            bybit("ZERO"),
            bybit("OTHER"),
        ]
        dest = [
            bingx("OK"),
            bingx("F"),
            bingx("STOCK"),
            bingx("G"),
            bingx("USDC"),
            bingx("DUP"),
            bingx("DUP", contractId="dup2"),
            bingx("1000SHIP"),
            bingx("1000PEPE"),
            bingx("1INCH"),
            bingx("NO", apiStateOpen="false"),
            bingx("EX", offTime=NOW),
            bingx("ALIAS", displayName="OTHER-USDT"),
            bingx("NEW"),
            bingx("WRONG", asset="XXX"),
            bingx("ZERO", size=0),
            bingx("OTHER", currency="USDC"),
        ]
        snap = build_snapshot(src, dest, NOW)
        self.assertEqual(sorted(snap["listings"]), ["1INCHUSDT", "OKUSDT"])
        self.assertIn("Ambiguous", snap["excluded"]["DUPUSDT"])
        self.assertIn("multiplier", snap["excluded"]["1000PEPEUSDT"])
        self.assertIn("No exact", snap["excluded"]["SHIPUSDT"])
        self.assertIn("rules", snap["excluded"]["ZEROUSDT"])
        self.assertIn("disabled", snap["excluded"]["NOUSDT"])
        self.assertEqual(sum(snap["commonExclusions"].values()), snap["intersectionCount"] - 2)
        self.assertFalse(plain_pair("SHIBUSDT", "1000SHIB-USDT"))
        self.assertTrue(plain_pair("ADAUSDT", "ADA-USDT"))

    def test_scheduled_delisting_is_honored_before_next_refresh(self):
        self.dest[0]["offTime"] = NOW + 100
        self.update()
        self.at += 100
        with self.assertRaisesRegex(VenueError, "scheduled end"):
            lookup_pair(self.root, "mainnet", "LINKUSDT", self.at)
        result = catalog_status(self.root, "mainnet", self.at)
        self.assertEqual(result["symbols"], ["ADAUSDT"])
        self.assertEqual(result["commonExclusions"]["Listing reached its scheduled end."], 1)

    def test_environment_isolation_and_concurrent_refresh(self):
        self.assertFalse(self.root.joinpath("catalog").exists())
        self.assertEqual(catalog_status(self.root, "mainnet")["status"], "unavailable")
        self.assertFalse(self.root.joinpath("catalog").exists())
        self.update()
        lock = self.root / "catalog" / "bingx-mainnet.lock"
        with lock.open("a") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.dest = [bingx("LINK", contractId="vst-id")]
            self.assertEqual(self.update(force=True)["symbols"], ["ADAUSDT", "LINKUSDT"])
            self.assertEqual(len(self.calls), 3)
            self.update("vst")
        self.assertEqual(self.calls[-1][1], "open-api-vst.bingx.com")
        self.assertEqual(lookup_pair(self.root, "vst", "LINKUSDT", self.at)["contractId"], "vst-id")
        self.assertEqual(lookup_pair(self.root, "mainnet", "LINKUSDT", self.at)["contractId"], "LINKID")

    def test_public_timer_cli_follows_each_environments_own_deadline(self):
        def upstream(method, host, path, headers, body):
            reply = self.transport(method, host, path, headers, body)
            if host == "open-api.bingx.com" and self.at == NOW:
                return {"code": 12345}
            return reply

        refresh = partial(refresh_catalog, transport=upstream, clock=lambda: self.at)
        argv = ["--state-dir", str(self.root), "sync-due"]
        with patch("execution.catalog.refresh_catalog", refresh), redirect_stdout(StringIO()) as output:
            self.assertEqual(main(argv), 1)
            self.assertEqual(len(self.calls), 6)
            self.assertIn("BingX vst: ready, 2 pairs", output.getvalue())
            self.assertNotIn("ADAUSDT", output.getvalue())
            self.at += 1
            self.assertEqual(main(argv), 1)
            self.assertEqual(len(self.calls), 6)
            self.at = NOW + RETRY_MS
            self.assertEqual(main(argv), 0)
            self.assertEqual(len(self.calls), 9)
            self.at = NOW + REFRESH_MS
            self.assertEqual(main(argv), 0)
            self.assertEqual(len(self.calls), 12)
            self.assertEqual(self.calls[-1][1], "open-api-vst.bingx.com")
        self.assertEqual([p.name for p in self.root.iterdir()], ["catalog"])

    def test_invalid_persistence_never_hides_accounts_or_authorizes_a_pair(self):
        self.update()
        file = self.root / "catalog" / "bingx-mainnet.json"
        original = file.read_text()
        mutations = ["{", "[]"]
        for field, val in (
            ("bybitCount", "3"),
            ("excluded", {"ADAUSDT": []}),
            ("nextRefreshMs", 100),
            ("environment", "vst"),
            ("listings", {"ADAUSDT": 17}),
        ):
            state = json.loads(original)
            state[field] = val
            mutations.append(json.dumps(state))
        changed = json.loads(original)
        changed["listings"]["ADAUSDT"]["symbol"] = "LINK-USDT"
        mutations.append(json.dumps(changed))
        for raw in mutations:
            with self.subTest(raw=raw[:20]):
                file.write_text(raw)
                s = catalog_status(self.root, "mainnet", self.at)
                self.assertEqual(s["status"], "unavailable")
                self.assertTrue(s["lastError"])
                with self.assertRaises(VenueError):
                    lookup_pair(self.root, "mainnet", "ADAUSDT", self.at)
        self.assertEqual(self.update()["status"], "ready")
