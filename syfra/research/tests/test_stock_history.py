"""Reconciled, sanitized market data. Simulation assumptions are explicit in each result."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import gzip
import json

from research import stock_catalog as catalogs, stock_replay as replay
from research.tests.test_stock_universe import EXAMPLE, console, sample
from research.tests.test_stock_worker import setup_factory

DATA = Path(__file__).with_name("fixtures") / "stock_history.json.gz"


def history():
    return json.loads(gzip.decompress(DATA.read_bytes()))


def historical_sweep(root):
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
    campaign = setup_factory()
    import market
    fixture = sample()
    source = catalogs.import_sample(root,fixture)["bybit"]
    result = console(root, EXAMPLE, fixture["atMs"])
    requested = result["profile"]
    profile = campaign.campaign_profile(BybitUniverseSnapshot.from_dict(source), requested)
    folder = root / "campaigns" / profile["campaign_id"]
    market.save(folder / "catalog.json.gz", source)
    results = {}
    for symbol, raw in history()["bybit"].items():
        market.save(folder / "public_data" / (symbol+".json.gz"), raw)
        # The archive contains 15m bars only. Exercise the native explicit 15m fallback.
        def no_minutes(endpoint, **params):
            assert endpoint == "kline" and params["interval"] == "1"
            from research.tests.test_stock_worker import page
            return page(endpoint, **params)
        with patch("market.page", side_effect=no_minutes):
            row = replay.run(root, symbol, profile, folder)
        metrics = ("hold_bars","outcome","trades","profit_factor","net_funding_usdt","fees_usdt",
                   "final_equity","max_drawdown_pct","ledger_complete","reasons","roi_statistics")
        results[symbol] = dict(coverage=row["stockCoverage"], status=row["status"], reason=row.get("reason"),
                               strategies=[{k:s.get(k) for k in metrics if k in s} for s in row["strategies"]])
        if row["status"] == "evaluated":
            trace = market.load(folder / "evidence" / (symbol + ".json.gz"))
            passed = [d for d in trace["decisions"] if d["v6a"]]
            results[symbol].update(signals=len(passed), decisionHash=catalogs.digest(trace["decisions"]),
                                   clock=trace.get("availability", "simulated_close_reconciled"),
                                   ledgerHash=catalogs.digest(trace["accounting"]))
    return results


class StockHistory(TestCase):
    def test_sweep_180_days(self):
        with TemporaryDirectory() as tmp, patch("socket.socket.connect", side_effect=AssertionError("offline")):
            results = historical_sweep(Path(tmp))
        ant, nvda = results["ANTUSDT"], results["NVDAUSDT"]
        self.assertEqual(ant["coverage"]["status"], "insufficient_sample", ant)
        self.assertEqual((ant["coverage"]["validBars"],ant["coverage"]["warmupBars"]), (2714,0))
        self.assertEqual(ant["strategies"], [])
        self.assertEqual(nvda["status"],"evaluated",nvda)
        self.assertEqual((nvda["coverage"]["validBars"],nvda["coverage"]["warmupBars"]), (17280,384))
        self.assertEqual({s["hold_bars"] for s in nvda["strategies"]}, {8,16})
        self.assertTrue(all(s["ledger_complete"] for s in nvda["strategies"]))
        print(json.dumps(results, sort_keys=True))

    def test_independent_native_studies(self):
        from research import stock_native, stock_universe
        from research.tests.test_stock_universe import PAPER
        with TemporaryDirectory() as tmp, patch("socket.socket.connect", side_effect=AssertionError("offline")):
            root = Path(tmp)
            fixture = sample()
            at = 1797561000000
            catalogs.import_sample(root,fixture)
            choices = stock_universe.intent(["Perpétuos de ações. Fontes Bybit e BingX. Paper BingX."])
            universes = [stock_universe.resolve(root,c,PAPER,at) for c in choices]
            plan = json.loads(DATA.with_name("stock_native_plan.json").read_bytes())
            data = history()
            result = stock_native.studies(universes,data,plan,at)
            self.assertEqual([x["source"] for x in result],["bybit","bingx"])
            self.assertNotEqual(result[0]["studyId"],result[1]["studyId"])
            self.assertEqual(result[1]["records"]["NCSKAAPL2USD-USDT"]["status"],"stock_missing_history")
            for report,key in zip(result,["NVDAUSDT","NCSKNVDA2USD-USDT"]):
                row = report["records"][key]
                self.assertEqual(row["status"],"evaluated",row.get("reason",row.get("coverage")))
                self.assertEqual(row["coverage"]["validBars"],32)
                self.assertEqual(row["coverage"]["warmupBars"],16)
                self.assertEqual(row["stockRoute"]["source"],report["source"])
                self.assertEqual(row["ledger"]["equity"][0],"200")
                print(report["source"],key,row["signalCount"],row["ledger"]["trades"],
                      row["ledger"]["final_equity"],catalogs.digest(row["signals"]))
            selected = [stock_universe.resolve(root,c,dict(venue="paper",accountId=None),at) for c in choices]
            reference = stock_native.register(root, selected, data, plan, at)
            with patch.object(stock_native, "request_registered", stock_native.run_registered):
                record = console(root, "/pesquisa Perpétuos de ações. Estudo nativo offline " + reference, at)
                self.assertEqual(record["status"],"studied",record["message"])
                self.assertEqual(record["authorization"],"none")
                self.assertIn("NCSKNVDA2USD-USDT · 32 barras", record["message"])
                self.assertIn("NVDAUSDT · 32 barras", record["message"])
                self.assertNotIn("receipt",record)
            last = data["bingx"][key]["last"]["data"]
            last[-1]["close"] = "0"
            replayed = stock_native.studies([universes[1]],data,plan,at)
            self.assertEqual(replayed[0]["records"][key]["signals"],result[1]["records"][key]["signals"])
            last.pop(9)
            missing = stock_native.studies([universes[1]],data,plan,at)
            self.assertEqual(missing[0]["records"][key]["status"],"gap")
