from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from validation.core import plan
from validation.experiment import Unsupported
from validation.intelligence import investigate, ranks, spearman
from validation.native_lab import functional
from validation.runner import HISTORY
from validation.selection_checks import adapt, permitted, protocol, reconciliation, rows
from validation.sources import registry
from validation.sweep_archive import Inconsistent
from validation.tests.test_core import example, info, specs, tasks


def fixture():
    cards, labels = [], {}
    for w in (1, 2, 3):
        for i in range(10):
            name = f"r{i}"
            card = dict(strategy=name, window=w, start=10*w-10, available=10*w, end=10*w+10,
                        contract=str(i), exit="external", approved=i < 3, exposure=2, budget=10,
                        terms="common", trainingTrades=i, metrics=dict(pf=i, expectancy=i, drawdown=10-i))
            net = (i-5)*(1 if w < 3 else -1)
            labels[w, name] = dict(start=10*w, end=10*w+10, known=10*w+10, gross=net+1,
                                   fees=1, funding=0, net=net, closed=net, mark=0, trades=1, opened=0)
            cards.append(card)
    return cards, labels


class Intelligence(unittest.TestCase):
    def setUp(self):
        self.change = example("intelligence")
        self.p = dict(self.change["protocol"], draws=100)
        self.cards, self.labels = fixture()

    def run_study(self, **kwargs):
        return investigate(self.cards, self.labels, self.p, **kwargs)

    def test_tied_ranks_empty_constant_and_inverse(self):
        self.assertEqual(ranks([4, 0, 1, 1]), [3, 0, 1.5, 1.5])
        self.assertEqual(spearman([1, 2, 2, 4], [3, 2, 2, 1]), -1)
        self.assertIsNone(spearman([], []))
        self.assertIsNone(spearman([0, 0], [1, 2]))

    def test_coverage_orientation_redundancy_and_deterioration(self):
        result = self.run_study()
        m = result["metrics"]
        self.assertEqual(m["drawdown"]["windows"], m["pf"]["windows"])
        self.assertTrue(m["pf"]["deteriorated"])
        self.assertEqual(m["pf"]["windows"][0]["quantiles"][-1]["hitRate"], 1)
        self.assertTrue(any(item["redundant"] and "pf" in item["pair"] for item in result["correlations"]))
        self.assertEqual(m["calmar"]["count"], 0)
        self.assertIsNone(m["calmar"]["windows"][0]["netRho"])
        self.assertEqual(result["policies"]["calmar"], result["policies"]["factory"])
        self.assertEqual(result["recommended"], [])
        self.assertEqual(result["decisions"], 51)
        self.assertEqual(result["control"]["slots"], 9)
        self.assertAlmostEqual(result["control"]["hitRate"], 13/30)
        self.assertEqual(result["policies"]["pf"]["hitRate"], 2/3)
        tail = result["policies"]["pf"]["netTail"]
        self.assertAlmostEqual(tail["adjusted"], min(1, 34*tail["upper"]))
        self.assertEqual(result, investigate(self.cards[::-1], self.labels, self.p))

    def test_future_net_cannot_change_prior_choices_or_its_own_ranking(self):
        original = self.run_study()
        self.labels[2, "r9"].update(gross=-999, net=-1000, closed=-1000)
        changed = self.run_study()
        self.assertEqual(original["walk"][:2], changed["walk"][:2])
        self.assertNotEqual(original["policies"]["pf"], changed["policies"]["pf"])
        self.assertEqual(changed["walk"][2]["trainWindows"], [1, 2])
        self.assertEqual(changed["walk"][0]["chosen"], "combo-50")
        self.labels[2, "r9"].update(known=31)
        self.assertEqual(self.run_study()["walk"][2]["trainWindows"], [1])

    def test_walk_forward_really_chooses_on_mature_labels(self):
        # In the top 60% r4 can be admitted, in the top 50% it cannot.
        self.cards[4]["metrics"]["drawdown"] = 0
        self.labels[1, "r4"].update(gross=3, net=2, closed=2)
        self.labels[1, "r7"].update(gross=0, net=-1, closed=-1)
        study = self.run_study()
        choice = study["walk"][1]
        self.assertEqual(choice["chosen"], "combo-60")
        self.assertEqual(choice["decisions"]["walk"], choice["decisions"]["combo-60"])

    def test_slots_and_costs_are_paired_even_with_missing_metrics(self):
        decisions = []
        self.cards[0]["metrics"]["pf"] = None
        self.cards[1]["exposure"] = self.cards[9]["exposure"] = 3
        result = self.run_study(write=decisions.append)
        self.assertEqual({s["selected"] for s in result["policies"].values()}, {9})
        for row in decisions:
            self.assertEqual(len(row["ids"]), row["slots"])
            if row["stratum"][0] == 1 and row["stratum"][3] == 2 and row["policy"] == "pf":
                self.assertIn("r0", row["ids"])
        self.labels[1, "r1"]["fees"] = 0
        with self.assertRaises(Inconsistent):
            self.run_study()

    def test_missing_labels_duplicate_units_overlap_and_empty_campaign(self):
        value = self.labels.pop((1, "r0"))
        with self.assertRaises(Unsupported):
            self.run_study()
        self.labels[1, "r0"] = value
        with self.assertRaises(Inconsistent):
            investigate(self.cards+self.cards[:1], self.labels, self.p)
        for card in self.cards:
            card["approved"] = False
        with self.assertRaises(Unsupported):
            self.run_study()
        for card in self.cards[:10]:
            card["end"] += 1
        with self.assertRaises(Inconsistent):
            self.run_study()

    def test_exploration_cannot_be_promoted_or_search_budget_hidden(self):
        protocol(self.change)
        for name, v in (("phase", "confirmation"), ("comparisons", 2), ("draws", 0), ("explored", False)):
            with self.assertRaises(Unsupported):
                protocol(dict(self.change, protocol=dict(self.change["protocol"], **{name:v})))
            with self.assertRaises((Unsupported, Inconsistent)):
                investigate(self.cards, self.labels, dict(self.p, **{name:v}))

    def test_regression_rejected_without_finite_pf(self):
        panel = []
        for card in self.cards:
            w, i = card["window"], card["strategy"]
            panel.append(dict(card, eligible=True, gains="1", losses="1", drawdown="1",
                              result=self.labels[w, i], trainingTrades=1))
        panel[4].update(trainingTrades=0, losses="")
        panel[5].update(losses="")
        result = reconciliation(panel)
        self.assertEqual([result[k] for k in ("rejected", "noClosed", "noLoss", "finiteRejected")], [21,1,1,19])
        with self.assertRaises(Inconsistent):
            adapt(self.cards, panel)

    def test_pinned_artifacts_registry_and_offline_boundary(self):
        self.assertFalse(permitted(HISTORY / "training" / "accounts.json"))
        self.assertFalse(permitted(HISTORY / "artifacts" / "arbitrary.jsonl.gz"))
        self.assertTrue(permitted(HISTORY / "training" / ("c"*64 + ".json")))
        with TemporaryDirectory() as tmp, patch("validation.selection_checks.HISTORY", Path(tmp)):
            key = "c"*64
            with self.assertRaises(Unsupported):
                list(rows(key))
            (Path(tmp) / "artifacts").mkdir()
            (Path(tmp) / "artifacts" / (key + ".jsonl.gz")).write_bytes(b"tampered")
            with self.assertRaises(Inconsistent):
                list(rows(key))
        reg = registry()
        doc = tasks(plan(self.change, reg, info(reg), specs()))
        self.assertIn("selection-intelligence", doc["selection-effect"]["after"])
        native = tasks(plan(example("native-lab"), reg, info(reg), specs()))
        self.assertEqual(set(native), {"motor-functional"})

    def test_native_rejects_non_synthetic_or_non_disposable_working_directory(self):
        with patch("validation.native_lab.HISTORY", Path("/unrelated")):
            with self.assertRaises(Inconsistent):
                functional(example("native-lab"), {})

    def test_labels_cannot_precede_close_or_invent_other_rows(self):
        self.labels[1, "r0"]["known"] = 19
        with self.assertRaises(Inconsistent):
            self.run_study()
        self.labels[1, "r0"]["known"] = 20
        self.labels[1, "extra"] = self.labels[1, "r0"]
        with self.assertRaises(Inconsistent):
            self.run_study()
