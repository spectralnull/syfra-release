from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from validation.core import plan, same_inputs
from validation.experiment import Unsupported
from validation.history_checks import historical_effect, protocol
from validation.panels import factory_study, matched
from validation.runner import execute, publish_artifact
from validation.sources import registry
from validation.sweep_archive import ARCHIVE, Inconsistent, permitted, read
from validation.tests.test_core import example, info, specs, tasks


def pair(i, w, approved, net):
    return dict(window=w, contract=str(i), strategy=str(i), exit="any", eligible=True,
                approved=approved, available=10*w, trainingTrades=i, losses="1", gains=str(i),
                result=dict(net=net, gross=net+1, closed=net, mark=0, funding=0, fees=1, trades=1, opened=0))


class Historical(unittest.TestCase):
    def setUp(self):
        self.change = example("historical")
        self.p = self.change["protocol"]
        self.p["draws"] = 100
        self.ctx = {"subjects": ["factory-history"]}
        self.records = [pair(i, w, i > 1, i-1) for w in (1, 2, 3) for i in range(4)]

    def test_uniform_selection_uses_only_formation_and_keeps_zeroes(self):
        original = factory_study(self.records, self.p)
        self.assertEqual(original["primary"]["selected"], 6)
        self.assertEqual(original["primary"]["base"]["expectation"], .5)
        self.assertEqual(original["primary"]["difference"], 1)
        self.assertEqual(original["primary"]["concentration"]["count"], 4)
        self.assertEqual(original["primary"]["concentration"]["largestAbsoluteShare"], .5)
        self.assertEqual(original["rejected"]["count"], 6)
        self.assertIsNone(original["sensitivity"][0]["difference"])
        self.assertEqual(original, factory_study(self.records[::-1], self.p))
        changed = deepcopy(self.records)
        changed[-1]["result"]["net"] = -999
        other = factory_study(changed, self.p)
        for field in ("primary", "highPF"):
            self.assertEqual(original[field]["selectionHash"], other[field]["selectionHash"])
        self.assertEqual(original["primary"]["windows"][:2], other["primary"]["windows"][:2])
        self.assertNotEqual(original["primary"]["difference"], other["primary"]["difference"])

    def test_missing_or_duplicate_cannot_disappear(self):
        with self.assertRaises(ValueError):
            factory_study(self.records + self.records[:1], self.p)
        self.records[0]["result"] = {"missing": "gap"}
        with self.assertRaises(Unsupported):
            factory_study(self.records, self.p)

    def test_control_tail_counts_exact_decimal_ties(self):
        rows = [pair(i, 1, True, 0) for i in range(3)]
        for row, value in zip(rows, ("0.1", "0.2", "-0.3")):
            row["result"].update(net=value, closed=value)
        random = factory_study(rows, self.p)["primary"]["random"]
        self.assertEqual(random["range95"], [0.0, 0.0])
        self.assertEqual(random["upperTail"], 1.0)

    def test_control_generalizes_to_other_units_and_strata(self):
        for unit in ("contract", "period", "opportunity", "trade", "portfolio", "strategy"):
            signals = [dict(sample=r["window"], name=r["strategy"], group=r["contract"], unit=unit)
                       for r in self.records]
            results = {((r["window"],), r["strategy"]): r["result"] for r in self.records}
            result = matched(signals, results, strata=["sample"], key="name", cluster="group",
                             choose=lambda cohort: [cohort[0]["name"]], seed=1, draws=100, comparisons=1)
            self.assertEqual(result["selected"], 3)
            self.assertEqual(result["difference"], -1.5)

    def test_protocol_cannot_promote_explored_history(self):
        study = factory_study(self.records, self.p)
        prior = dict(study=study, panel="abc", artifacts={})
        result = historical_effect(self.change, dict(self.ctx, prior={"historical-replay": prior}))
        self.assertEqual(result["outcome"], "insufficient")
        for key, val in (("explored", False), ("phase", "confirmation"), ("comparisons", 1), ("draws", -10)):
            with self.assertRaises(Unsupported):
                protocol(dict(self.change, protocol=dict(self.p, **{key: val})), self.ctx)

    def test_historical_inputs_are_pinned_and_not_operational(self):
        self.assertTrue(permitted(ARCHIVE / "report/r1/forward.csv"))
        for path in ("../live/ledger.db", "audit/accounts.csv", "selection/r4/frozen.json", "market/../x"):
            self.assertFalse(permitted(ARCHIVE / path))
        with tempfile.TemporaryDirectory() as temp, patch("validation.sweep_archive.ARCHIVE", Path(temp)):
            file = Path(temp) / "report/checksums.csv"
            file.parent.mkdir()
            file.write_text("modified")
            with self.assertRaises(Inconsistent):
                read("report/checksums.csv", "0"*64)
            key = publish_artifact(Path(temp), file)
            self.assertTrue((Path(temp) / "artifacts" / (key + ".jsonl.gz")).is_file())

    def test_no_derived_verdict_after_unavailable_or_failed_replay(self):
        components = registry()
        env = info(components)
        missing = tasks(plan(self.change, components, env, specs()))
        for name in ("historical-replay", "historical-effect"):
            self.assertEqual(missing[name]["action"], "pending")
        env["installed"]["sweepArchive"] = "abc"
        doc = plan(self.change, components, env, specs())
        with tempfile.TemporaryDirectory() as temp, patch("validation.runner.invoke", return_value=dict(status="fail")) as fn:
            _, report = execute(doc, self.change, [], 100, folder=Path(temp))
            rows = {r["check"]:r for r in report["results"]}
            self.assertEqual(rows["historical-effect"]["status"], "pending")
            self.assertNotIn("historical-effect", [call.args[0]["check"] for call in fn.call_args_list])
            self.assertEqual(report["verdict"]["economic"], "insufficient")

    def test_snapshot_rejects_changed_dependencies_and_ignores_unrelated_ui(self):
        components = registry()
        env = info(components)
        env["installed"]["sweepArchive"] = "abc"
        def current():
            return plan(self.change, components, deepcopy(env), specs())
        original = current()
        env["sources"]["trading-ui"] = "unrelated"
        self.assertTrue(same_inputs(original, current()))
        for name in ("runtime", "experiments", "validation", "factory-history"):
            env["sources"][name] = "changed"
            self.assertFalse(same_inputs(original, current()))
            env["sources"][name] = "revision1"
        env["installed"]["sweepArchive"] = "another"
        self.assertFalse(same_inputs(original, current()))
