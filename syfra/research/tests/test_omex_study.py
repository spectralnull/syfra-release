import fcntl
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from research import journal, omex_study
from research.omex_data import OmexDataError
from research.omex_reactions import BAR_MS, STRUCTURE_MS, Candle, Observation, Quote, Structure, Zone
from research.omex_tunnel_clusters import ClusterHistory
from research.omex_tunnel_market import MarketInputs
from research.service import interpret, read_request
from research.tests.test_service import manifest


TUNNEL_URL = "http://127.0.0.1:18501/health/ready"


def fixture(training, oos, *, quotes=True, position_flow=True):
    candles, structures, zones, book, funding, flows = [], [], [], [], [], []
    for index, start in enumerate((training, oos)):
        prefix = start + STRUCTURE_MS
        touch = prefix + BAR_MS
        for offset in range(18):
            mark = 108 if offset == 0 or offset >= 3 else 102 if offset == 1 else 104
            opened = prefix + offset * BAR_MS
            values = (Decimal(mark), Decimal(mark + 1), Decimal(99 if offset == 1 else mark - 1), Decimal(mark))
            candles.append(Candle(opened, opened + BAR_MS + 1000, *values, evidence_id=f"candle-{opened}"))
        for end, close in ((prefix, 100), (prefix + STRUCTURE_MS, 110)):
            structures.append(Structure(end, end + 500, Decimal(close), Decimal(103), Decimal(97), "BULLISH"))
        zones.append(Zone(f"cluster-{index}", "binance", Decimal(100), Decimal(101), touch - 50, touch + 2 * BAR_MS))
        funding.append(Observation(prefix, prefix, Decimal("-0.0001")))
        clocks = (touch + BAR_MS, touch + 2 * BAR_MS, prefix + STRUCTURE_MS)
        for clock in clocks:
            if position_flow:
                flows.append(Observation(clock, clock + 5_000, Decimal(2)))
            if quotes and (index == 0 or clock != clocks[1]):
                book.append(Quote(clock + 6_000, clock + 6_000, Decimal(104), Decimal("104.01")))
    market = MarketInputs("BTCUSDT", tuple(candles), tuple(structures), tuple(funding), "market-fixture", {},
                          quotes=tuple(book), position_flow=tuple(flows))
    clusters = ClusterHistory("BTCUSDT", tuple(zones), (), "clusters-fixture", (), 0)
    return market, clusters


class OmexStudyTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder = Path(work.name)
        self.root = self.folder / "state"
        self.command = {"requestId": str(uuid4()), "expectedRevision": 4,
                        "text": "Use clusters do heatmap OMEX e Position Flow. Compare rejeição e continuação com MSS."}

    def controller(self, action, payload=None):
        self.assertEqual(action, "capabilities", "O estudo histórico não deve chamar o controlador de ordens.")
        return 200, omex_study.study_manifest(manifest())

    @contextmanager
    def endpoint(self, schema, dispatch, explore, *, require_motor):
        profile = {"preset": omex_study.PRESET, "symbols": ["BTCUSDT"]}
        self.assertIn(omex_study.PRESET, schema["properties"]["preset"]["enum"])
        self.assertEqual(explore(profile=profile)["profile"]["intent"], "start_research")
        record = dispatch(profile, list(profile))
        self.assertEqual(record["status"], "interpreted")
        yield "fixture", "fixture"

    def run_request(self, version):
        with patch("research.service.endpoint", self.endpoint):
            return interpret(self.root, self.command["requestId"], version, self.controller,
                             model=lambda *args: {"outcome": "tool_called"})

    def evaluate_fixture(self, version, training, oos, **options):
        market, clusters = fixture(training, oos, **options)

        def read_clusters(*args, progress):
            progress(12, 62, 150)
            live = read_request(self.root, self.command["requestId"], self.controller)
            self.assertEqual(live["status"], "interpreted")
            self.assertEqual(live["message"], "BTCUSDT (1/1) · Clusters OMEX · 12/62 janelas concluídas · 150 consultas enviadas.")
            return clusters

        with (patch.dict(os.environ, {"SYFRA_OMEX_URL": TUNNEL_URL}),
              patch("research.omex_tunnel_market.read_market", return_value=market) as market_read,
              patch("research.omex_tunnel_clusters.read_clusters", side_effect=read_clusters) as cluster_read,
              patch("research.omex_history.read_cutoffs", return_value=())):
            result = self.run_request(version)
        market_read.assert_called_once()
        cluster_read.assert_called_once()
        self.assertEqual(cluster_read.call_args.args, market_read.call_args.args)
        return result

    def test_study_runs_in_request_journal_and_lists_unverified_spread(self):
        record = journal.submit(self.root, self.command)
        training, oos, _ = omex_study.study_period(record["periodEnd"], 30)
        record = self.evaluate_fixture(1, training, oos)
        self.assertEqual(record["status"], "accepted", record)
        self.assertEqual(record["target"], {"venue": "paper", "accountId": None})
        self.assertNotIn("paperExecution", record["profile"])
        summary = record["receipt"]["omexStudy"]
        self.assertEqual(summary["variants"], 16)
        self.assertEqual(summary["cohortStatus"], "partial")
        self.assertEqual(summary["coverage"], [{"symbol": "BTCUSDT", "eligible": 3, "spreadUnverified": 1}])
        report = omex_study.read_report(self.root, record["requestId"])
        unverified, = [row for row in report["operations"] if row["spreadStatus"] == "missing_bbo"]
        self.assertEqual((unverified["family"], unverified["timing"]), ("continuation", "reaction_15m"))
        self.assertEqual(unverified["zone"]["venue"], "binance")
        self.assertEqual(unverified["expiresAtMs"] - unverified["authorizedAtMs"], 120_000)
        self.assertTrue(any(variant["oosMeanBps"] for variant in report["variants"]))
        self.assertEqual(read_request(self.root, record["requestId"], self.controller), record)

    def test_reference_returns_separate_funding_comparison_when_bbo_and_flow_are_absent(self):
        record = journal.submit(self.root, self.command)
        training, oos, _ = omex_study.study_period(record["periodEnd"], 30)
        accepted = self.evaluate_fixture(1, training, oos, quotes=False, position_flow=False)
        summary = accepted["receipt"]["omexStudy"]
        self.assertEqual(summary["cohortStatus"], "insufficient")
        self.assertEqual(summary["coverage"], [{"symbol": "BTCUSDT", "eligible": 0, "spreadUnverified": 4}])
        self.assertEqual(summary["referenceVariants"], 8)
        report = omex_study.read_report(self.root, accepted["requestId"])
        self.assertTrue(all(row["outcome"] is None and row["spreadStatus"] == "missing_bbo"
                            for row in report["operations"]))
        self.assertTrue(all(row["oosMeanBps"] is None for row in report["variants"]))
        combined, funding, reconciled = report["referenceComparisons"]["groups"]
        self.assertTrue(all(row["oosMeanBps"] is None for row in combined["variants"]))
        self.assertTrue(all(row["oosMeanBps"] is not None for row in funding["variants"]))
        self.assertTrue(all(row["oosMeanBps"] is None for row in reconciled["variants"]))

    def test_missing_bybit_market_source_blocks_before_history_requests_and_supports_retry(self):
        record = journal.submit(self.root, self.command)
        with (patch.dict(os.environ, {"SYFRA_OMEX_URL": TUNNEL_URL}),
              patch("research.omex_tunnel_market.read_market", side_effect=OmexDataError("Candles Bybit pendentes.")),
              patch("research.omex_tunnel_clusters.read_clusters") as cluster_read):
            blocked = self.run_request(1)
        cluster_read.assert_not_called()
        self.assertEqual(blocked["status"], "blocked", blocked)
        self.assertIn("Candles Bybit pendentes", blocked["message"])
        self.assertNotIn("receipt", blocked)
        journal.submit(self.root, {**self.command, "version": 1})
        training, oos, _ = omex_study.study_period(record["periodEnd"], 30)
        accepted = self.evaluate_fixture(2, training, oos)
        self.assertEqual((accepted["version"], accepted["status"]), (2, "accepted"), accepted)

    def test_study_rejects_changing_the_authorization_window_or_enabling_paper_execution(self):
        for invalid in ({"entryWindowSeconds": 30}, {"paperExecution": {"entryMode": "market"}}):
            with self.assertRaises(journal.ResearchError):
                omex_study.normalize_profile({"preset": omex_study.PRESET, **invalid})

    def test_existing_worker_without_progress_has_active_status_then_reports_interruption(self):
        ident = self.command["requestId"]
        journal.submit(self.root, self.command)
        with journal.session(self.root) as db:
            db.execute("UPDATE requests SET status='interpreted',profile=? WHERE id=?",
                       (json.dumps(omex_study.DEFAULTS), ident))
        with (journal.folder(self.root) / (ident + ".lock")).open("a") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            active = read_request(self.root, ident, self.controller)
            self.assertEqual(active["status"], "interpreted")
            self.assertIn("Consultando o histórico do OMEX", active["message"])
        interrupted = read_request(self.root, ident, self.controller)
        self.assertEqual(interrupted["status"], "failed")
        self.assertIn("estudo histórico OMEX foi interrompido", interrupted["message"])


if __name__ == "__main__":
    unittest.main()
