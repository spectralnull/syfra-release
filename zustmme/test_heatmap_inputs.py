import gzip
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import quantinsight
from quantinsight.derivatives.bybit_liquidation import ENDPOINTS, CAPTURE_VERSION
from heatmap_inputs import STEP_MS as T, _observe, _unpack, history, history_mark, HistoryHeatmaps


def sample(start, stock):
    symbol = "BTCUSDT"
    meta = {"symbol": symbol, "baseCoin":"BTC", "quoteCoin":"USDT", "settleCoin":"USDT",
            "contractType":"LinearPerpetual", "status":"Trading", "priceFilter":{"tickSize":"0.1"},
            "leverageFilter":{"maxLeverage":"100"}, "lotSizeFilter":{"qtyStep":"0.001"},
            "symbolId":1,"launchTime":"1"}
    tier = {"symbol": symbol, "isLowestRisk":1,"id":1,"maintenanceMargin":"0.005",
            "riskLimitValue":"100000","mmDeduction":"","maxLeverage":"100"}
    end = start + T
    rows = {"instrument":[meta], "risk":[tier], "trade":[[str(start),"100","101","99","100","40","4000"]],
            "mark":[[str(start),"101","102","100","101"]],
            "oi":[{"timestamp":str(end),"openInterest":str(2*stock),"singleOpenInterest":str(stock)}]}
    pages = {}
    for key, endpoint in ENDPOINTS.items():
        query = {"category":"linear", "symbol":symbol}
        stamp = 999*T
        if key in ("trade","mark"):
            query.update(interval="15",start=start,end=end-1,limit=1)
            stamp = end+1
        elif key == "oi":
            query.update(intervalTime="15min",startTime=end,endTime=end,limit=1)
            stamp = end+1
        pages[key] = {"endpoint":endpoint.value,"params":query,"requested_at_ms":stamp,
                      "received_at_ms":stamp+1,"payload":{"retCode":0,"time":stamp,
                      "result":{"category":"linear","symbol":symbol,"list":rows[key]}}}
    return {"schema_version":CAPTURE_VERSION,"symbol":symbol,"start_ms":start,"end_ms":end,"pages":pages}


class HeatmapInputsTest(unittest.TestCase):
    def test_replay_obeys_publication_clock_ttl_and_book_even_after_restart(self):
        with TemporaryDirectory() as tmp:
            start = 1000*T
            view = HistoryHeatmaps(tmp, "BTCUSDT")
            self.addCleanup(view.close)
            self.assertIsNone(view.get(start))
            for k,stock in enumerate((100,110)):
                current = sample(start+k*T,stock)
                engine = Mock()
                engine.capture.return_value = current
                _observe(tmp, "BTCUSDT", engine=engine, clock=lambda:current["end_ms"]+15)
                if k:
                    engine.restore_metadata.assert_called_once()
            effective = start+2*T
            self.assertIsNone(history(tmp, "BTCUSDT",effective))
            frame = view.get(effective+T)
            self.assertEqual(frame.clock_kind, "observed")
            self.assertGreater(sum(z.strength_raw for z in frame.clusters),0)
            self.assertEqual(history(tmp, "BTCUSDT",effective+T), frame)
            self.assertIsNone(history(tmp, "BTCUSDT",effective+2*T))
            self.assertIsNone(history(tmp, "ETHUSDT",effective+T))
            self.assertIsNone(history(tmp, "XRPUSDT",effective+T))
            mark = history_mark(tmp, "BTCUSDT",start+T)
            self.assertEqual((mark.price_basis, mark.received_at_ms),("MARK",effective+2))
            with sqlite3.connect(Path(tmp)/"heatmaps/BTCUSDT.sqlite") as db:
                db.execute("UPDATE frames SET published_ms=? WHERE end_ms=?", (effective+T+1,effective))
            self.assertIsNone(view.get(effective+T))

    def test_metadata_renewal_keeps_original_tier_through_candle_then_switches(self):
        from quantinsight.derivatives.bybit_liquidation import BybitLiquidationIntelligence

        stamp = 1100*T
        seed = sample(stamp - T, 100)
        for key in ("instrument", "risk"):
            page = seed["pages"][key]
            page.update(requested_at_ms=stamp-49*T, received_at_ms=stamp-49*T+1)
            page["payload"]["time"] = stamp-49*T
        hits = []
        class Public:
            def _get(self, url, query):
                key = next(k for k,e in ENDPOINTS.items() if url.endswith(e.value.split()[1]))
                hits.append(key)
                body = current["pages"][key]["payload"]
                body["time"] = now
                return body
        with TemporaryDirectory() as tmp:
            target = Path(tmp)/"heatmaps/bootstrap"
            target.mkdir(parents=True)
            (target/"BTCUSDT.json").write_text(json.dumps(seed))
            reasons = []
            for index in range(4):
                now = stamp + index*T + 10
                current = sample(stamp + (index-1)*T, 100+index*10)
                current["pages"]["risk"]["payload"]["result"]["list"][0]["maintenanceMargin"] = "0.01"
                engine = BybitLiquidationIntelligence(client=Public(), clock_ms=lambda:now)
                _, reason = _observe(tmp, "BTCUSDT", engine=engine, clock=lambda:now)
                reasons.append(reason)
            self.assertNotIn("metadata_not_known_at_interval_open", reasons)
            self.assertEqual(hits.count("instrument"),1)
            self.assertEqual(hits.count("risk"),1)
            with sqlite3.connect(target.parent/"BTCUSDT.sqlite") as db:
                rows=db.execute("SELECT raw,frame FROM frames ORDER BY id").fetchall()
                self.assertEqual(db.execute("SELECT count(*) FROM metadata").fetchone()[0],2)
            used = [_unpack(r[0])["pages"]["risk"] for r in rows]
            self.assertEqual([p["payload"]["result"]["list"][0]["maintenanceMargin"] for p in used],
                             ["0.005","0.005","0.01","0.01"])
            self.assertTrue(all(p["received_at_ms"] <= stamp + (idx-1)*T for idx,p in enumerate(used)))
            self.assertEqual([_unpack(r[1])["status"] for r in rows],["warmup","valid","warmup","valid"])

    def test_same_symbol_relisted_cannot_use_old_metadata_before_new_publication(self):
        stamp = 1100*T
        seed = sample(stamp - T, 100)
        for key in ("instrument", "risk"):
            page = seed["pages"][key]
            page.update(requested_at_ms=stamp-49*T, received_at_ms=stamp-49*T+1)
            page["payload"]["time"] = stamp-49*T
        current = sample(stamp - T, 100)
        current["pages"]["instrument"]["payload"]["result"]["list"][0].update(symbolId=2, launchTime=str(stamp-T))
        for key in ("instrument", "risk"):
            page = current["pages"][key]
            page.update(requested_at_ms=stamp+2, received_at_ms=stamp+3)
            page["payload"]["time"] = stamp+2
        with TemporaryDirectory() as tmp:
            target = Path(tmp)/"heatmaps/bootstrap"
            target.mkdir(parents=True)
            (target/"BTCUSDT.json").write_text(json.dumps(seed))
            engine = Mock()
            engine.capture.return_value = current
            _,reason = _observe(tmp, "BTCUSDT",engine=engine,clock=lambda:stamp+10)
            self.assertEqual(reason, "metadata_not_known_at_interval_open")
            with sqlite3.connect(target.parent/"BTCUSDT.sqlite") as db:
                used = _unpack(db.execute("SELECT raw FROM frames").fetchone()[0])
            self.assertEqual(used["pages"]["instrument"]["payload"]["result"]["list"][0]["symbolId"],2)

    def test_public_capture_has_no_retroactive_heatmap(self):
        fixtures = Path(quantinsight.__file__).resolve().parents[2] / "tests/fixtures/structure_flow"
        with gzip.open(fixtures/"bybit_btcusdt_v5_20261127.json.gz", "rt") as raw:
            doc=json.load(raw)
        capture = doc.get("capture",doc)
        self.assertEqual(capture["symbol"],"BTCUSDT")
        stamped = max(p["received_at_ms"] for p in capture["pages"].values())+10
        with TemporaryDirectory() as tmp:
            engine = Mock()
            engine.capture.return_value = capture
            _,reason = _observe(tmp,"BTCUSDT",engine=engine,clock=lambda:stamped)
            self.assertEqual(reason,"metadata_not_known_at_interval_open")
            self.assertIsNone(history(tmp,"BTCUSDT",capture["end_ms"]+T))
            with sqlite3.connect(Path(tmp)/"heatmaps/BTCUSDT.sqlite") as db:
                raw,pub = db.execute("SELECT raw, published_ms FROM frames").fetchone()
            self.assertEqual(_unpack(raw),capture)
            self.assertEqual(pub,stamped)
