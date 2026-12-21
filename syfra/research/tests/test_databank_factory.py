import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from research import databank_factory as factory
from research.journal import ResearchError


def native_report(start=0, end=899999, first=0, last=600000, bars=3):
    return {"coverage": dict(req_start=start, req_end=end, first_ts=first, last_ts=last, bars=bars, partial=False),
            "metrics": dict(total_trades=2, profit_factor=1.83, max_drawdown_pct=-3.1),
            "stats": {"net_profit": 27.25}, "intrabar": {"pedido": "ohlc", "usado": "ohlc"}}


class DatabankFactoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.request = {"requestId": str(uuid4())}
        self.path = factory._snapshot(self.root, self.request["requestId"])

    def test_stable_test_id_never_spawns_second_test_and_reports_interrupted_worker(self):
        with patch.object(factory.subprocess, "Popen") as launch:
            state = factory.start_test(self.root, "bank-a", "stored-id", self.request)
            self.assertEqual(state["status"], "queued")
            for _ in range(2):
                result = factory.start_test(self.root, "bank-a", "stored-id", self.request)
                self.assertEqual(result["status"], "failed")
                self.assertIn("interrompido", result["error"])
            self.assertEqual(launch.call_count, 1)
            with self.assertRaisesRegex(ResearchError, "outro teste"):
                factory.start_test(self.root, "bank-b", "stored-id", self.request)

    def test_period_and_id_validated_before_launch(self):
        with patch.object(factory.subprocess, "Popen") as launch:
            for extra in ({"startMs": 1}, {"startMs": True, "endMs": 3}, {"endMs": 3, "startMs": 4},
                          {"requestId": "../x"}, {"strategy_def": "untrusted"}):
                with self.subTest(extra=extra), self.assertRaises(ResearchError):
                    factory.start_test(self.root, "bank", "rec", {**self.request, **extra})
            launch.assert_not_called()

    def test_original_member_ids_checked_individually_with_partial_data_and_failure(self):
        with patch.object(factory.subprocess, "Popen"):
            factory.start_test(self.root, "bank", "portfolio", self.request)
        members = [dict(id=str(i), name=f"Setup {i}", symbol="TESTUSDT", interval="5m", category="linear") for i in range(3)]
        called = []
        def evaluate(member, bank, period):
            called.append((member["id"], bank, period))
            if member["id"] == "2":
                raise ValueError("Dados indisponíveis para a estratégia.")
            report = native_report() if member["id"] == "0" else native_report(end=1799999)
            return factory._summary(member, report)
        factory._run(self.path, lambda bank, rid: (dict(name="Original"), members), evaluate)
        result = factory.read_test(self.root, self.request["requestId"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual((result["total"], result["processed"], result["passed"], result["partial"], result["failed"]),
                         (3, 3, 1, 1, 1))
        self.assertEqual(called, [(m["id"], "bank", {}) for m in members])
        self.assertEqual(result["results"][0]["metrics"]["netProfit"], 27.25)
        self.assertTrue(result["results"][1]["coverage"]["partial"])
        self.assertIn("Dados indisponíveis", result["results"][2]["error"])

    def test_precision_fallback_moved_period_gaps_and_unconfirmed_data(self):
        member = dict(interval="5m", category="linear")
        report = native_report()
        report["intrabar"] = {"pedido": "m1", "usado": "ohlc"}
        self.assertEqual(factory._summary(member, report)["status"], "partial")
        self.assertEqual(factory._summary(member, native_report(start=3600000, end=4499999))["status"], "partial")
        self.assertEqual(factory._summary(member, native_report(bars=2))["status"], "partial")
        with self.assertRaisesRegex(ValueError, "candles"):
            factory._summary(member, native_report(bars=0))

    def test_monitor_issues_follow_reference_in_entry_and_stored_exit_sizing(self):
        setup = dict(category="linear", interval="2h", strategy_def={
            "entry_long": {"kind": "ref", "id": "momentum"},
            "indicators": [{"id": "momentum", "code": "RSI"}, {"id": "unused", "code": "ZUSTMME_PIVOT_SWEEP_V5_LONG"}],
            "exit_long": {"kind": "ref", "id": "momentum"}, "risk": {"sizing": "fixed_lots"}})
        issues = " ".join(factory._monitor_issues(setup))
        for evidence in ("2h", "Liquidi", "saídas", "fixed_lots"):
            self.assertIn(evidence.lower(), issues.lower())
        setup["interval"] = "15m"
        setup["strategy_def"].update(entry_long={"kind": "ref", "id": "unused"}, exit_long=None, risk={"sizing": "fixed_quote"})
        self.assertEqual(factory._monitor_issues(setup), [])
        setup["strategy_def"] = {"name": "Masked", "_genoma_oculto": True, "risk": {"sizing": "fixed_quote"}}
        issues = factory._monitor_issues(setup)
        self.assertEqual(len(issues), 1)
        self.assertIn("restringe a leitura", issues[0])

    def test_by_id_keeps_native_risk_and_discards_result_if_operator_edited_member(self):
        rec = dict(id="original", symbol="TESTUSDT", interval="5m", category="linear",
                   strategy_def={"name": "Masked", "_genoma_oculto": True, "_edited_at": 1,
                                 "_run_cfg": {"precision": "m1", "destino": "bybit_api"}})
        snapshot = dict(id=rec["id"], name="Original", symbol=rec["symbol"], interval=rec["interval"], definitionHash=1)
        native = SimpleNamespace(record_in=lambda bank, ident: rec, definition_hash=lambda d: d["_edited_at"])
        def perform(params, _progress):
            self.assertEqual(params, dict(id="original", precision="m1", destino="bybit_api", autofetch=False,
                                          data=dict(symbol="TESTUSDT", interval="5m", category="linear", start=1, end=899999)))
            rec["strategy_def"]["_edited_at"] = 2
            return native_report()
        modules = {"research.databank_native": native, "mm_engine.backtest.api": SimpleNamespace(run_backtest_rpc=perform)}
        with patch.dict(sys.modules, modules):
            result = factory._evaluate(snapshot, "bank", dict(startMs=1, endMs=900000))
        self.assertEqual(result["status"], "failed")
        self.assertIn("mudou", result["error"])
        self.assertNotIn("metrics", result)
