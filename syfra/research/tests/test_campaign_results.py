import json
import tempfile
import unittest
from pathlib import Path

from research.campaign_results import export_results
from research.journal import ResearchError


class ExportResultsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archive = self.root / "campaigns" / "camp-1" / "factory.json"
        self.archive.parent.mkdir(parents=True)
        self.report = {"campaign_id": "camp-1", "status": "completed", "candidates_tested": 6, "approved": [
            {"strategy_id": "ETHUSDT:sweep", "symbol": "ETHUSDT", "profit_factor": "1.45", "trades": 4},
        ]}

    def test_archived_campaign_exports_its_own_results_while_another_runs(self):
        self.report["sweep_comparison"] = {"legacy": True}
        (self.root / "factory.json").write_text(json.dumps(dict(self.report, campaign_id="current")))
        self.archive.write_text(json.dumps(self.report))
        results = export_results(self.root, "camp-1")
        self.assertNotIn("sweepComparison", results)
        self.assertEqual(json.loads(self.archive.read_text()), self.report)
        self.assertEqual(results["candidatesTested"], 6)
        self.assertEqual(results["approvedStrategies"][0]["netProfitFactor"], "1.45")
        self.assertEqual(results["approvedStrategies"][0]["strategyId"], "ETHUSDT:sweep")
        self.assertIsNone(export_results(self.root, "missing"))

    def test_current_report_with_zero_approvals_precedes_previous_archive(self):
        self.archive.write_text(json.dumps(self.report))
        (self.root / "factory.json").write_text(json.dumps(dict(self.report, status="running", approved=[])))
        results = export_results(self.root, "camp-1")
        self.assertEqual((results["status"], results["approvedStrategies"]), ("running", []))

    def test_refuses_to_attach_another_campaign_approval(self):
        self.report["approved"][0]["campaign_id"] = "other"
        self.archive.write_text(json.dumps(self.report))
        with self.assertRaises(ResearchError):
            export_results(self.root, "camp-1")
