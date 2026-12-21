from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from validation import checks  # noqa: F401
from validation.core import CHECKS, Check, plan, register, sanitize
from validation.runner import evidence, execute, records, verdicts
from validation.sources import ROOT, canonical, read_json, registry


def example(name):
    return read_json(ROOT / f"validation/examples/{name}.json")


def info(components):
    return dict(revision=None, files={}, withheld=[], imports=[], issues=[],
                sources={k: "revision1" for k in components},
                installed=dict(python="3", workerProfile=True, workerLedger=True,
                               quantinsight=True, motorPython=True, vitest=True))


def specs():
    return [s for s, _ in CHECKS.values()]


def tasks(doc):
    return {t["check"]: t for t in doc["tasks"] if t["action"] != "skip"}


class Planner(unittest.TestCase):
    def setUp(self):
        self.components = registry()
        self.inv = info(self.components)

    def doc(self, change, history=(), now=100):
        return plan(change, self.components, self.inv, specs(), history, now)

    def test_visual_only_and_reclassification_without_rename(self):
        change = example("visual")
        self.assertEqual(set(tasks(self.doc(change))), {"render", "integrity"})
        change["candidate"]["orbit"]["effects"] = ["destination", "risk"]
        self.assertTrue({"destination", "recovery", "render"} <= tasks(self.doc(change)).keys())
        change["declared"] = {"orbit": ["visual"]}
        self.assertIn("destination", tasks(self.doc(change)))

    def test_effective_profile_not_name_or_text(self):
        change = example("profile")
        left = change["base"]["research"]
        right = change["candidate"]["research"]
        right["request"] = left["request"]
        doc = self.doc(change)
        self.assertIn("screen", tasks(doc))
        self.assertIn("execution", doc["impact"])
        right["compiled"] = left["compiled"]
        right["request"] = "mesmo perfil em outras palavras"
        self.assertFalse(tasks(self.doc(change)))
        right["model"] = "new-model"
        self.assertIn("screen", tasks(self.doc(change)))
        right["apiKey"] = "do-not-save"
        self.assertNotIn(b"do-not-save", canonical(self.doc(sanitize(change))))
        self.assertNotIn(right["request"].encode(), canonical(doc))

    def test_request_alone_cannot_prove_equivalence(self):
        change = example("profile")
        for side in ("base", "candidate"):
            del change[side]["research"]["compiled"]
        self.assertTrue(self.doc(change)["issues"])
        text = sanitize({"request": "usar token=confidential e dados"})
        self.assertNotIn("confidential", text["request"])

    def test_discord_credentials_never_enter_snapshot_evidence(self):
        value = {"candidate": {"notifications": {"compiled": {"webhook": "private-hook"},
                 "request": "https://discord.com/api/webhooks/123/private-hook"}}}
        self.assertNotIn(b"private-hook", canonical(sanitize(value)))

    def test_removed_renamed_unknown_contract_version_and_cycle(self):
        change = example("visual")
        change["candidate"]["new-module"] = change["candidate"].pop("orbit")
        doc = self.doc(change)
        self.assertTrue(doc["issues"])
        self.assertIn("orbit", doc["impact"])
        self.inv["imports"] = [("console", "orbit"), ("orbit", "console")]
        self.assertIn("console", self.doc(change)["impact"])
        self.components["console"]["consumes"] = {"orbit": "canvas.v8"}
        self.assertTrue(self.doc(example("visual"))["issues"])
        change["schema"] = 2
        with self.assertRaises(ValueError):
            self.doc(change)

    def test_new_capability_and_indirect_dependents_by_contract(self):
        with patch.dict(CHECKS):
            @register(Check("lumen-test", 1, ("lumen",), (), (), 1, ("ok",)))
            def verify(change, context):
                return {"ok": True}

            for name in ("aqua", "terra"):
                self.components[name] = dict(provides="stream.v1", capabilities=["lumen"], effects=["technical"],
                                             consumes={"clock": "time.v1"})
            self.components["orbit"]["consumes"] = {"terra": "stream.v1"}
            doc = self.doc(example("clock"))
            self.assertEqual(set(tasks(doc)["lumen-test"]["subjects"]), {"aqua", "terra"})
            self.assertIn("orbit", doc["impact"])
            self.assertFalse(doc["issues"])
            self.assertTrue(CHECKS["lumen-test"][1]({}, {})["ok"])
            with self.assertRaises(ValueError):
                register(CHECKS["lumen-test"][0])(verify)

    def test_shared_clock_only_invalidates_consumers_and_expiry_is_not_extended(self):
        change = example("clock")
        for side in ("base", "candidate"):
            change[side].update(example("visual")[side])
        initial = tasks(self.doc(change))
        hist = [dict(t, status="pass", at=100, evidence="report") for t in initial.values() if "key" in t]
        self.assertEqual(tasks(self.doc(change, hist))["render"]["action"], "reuse")
        self.inv["sources"]["clock"] = "revision2"
        updated = tasks(self.doc(change, hist))
        for key in ("entry-clock", "as-known", "ledger-replay", "recovery", "position-notifications"):
            self.assertEqual(updated[key]["action"], "run")
        self.assertEqual(updated["render"]["action"], "reuse")
        self.assertIn("expirada", tasks(self.doc(change, hist, now=86500))["render"]["reason"])
        changed = [replace(s, version=2) if s.id == "render" else s for s in specs()]
        self.assertEqual(tasks(plan(change, self.components, self.inv, changed, hist, 101))["render"]["action"], "run")

    def test_unavailable_optional_provider_never_blocks_internal(self):
        self.inv["installed"]["motorPython"] = False
        self.assertEqual(tasks(self.doc(example("profile")))["screen"]["action"], "pending")
        self.assertEqual(tasks(self.doc(example("selection")))["selection"]["action"], "run")
        self.assertTrue(self.doc(example("unknown"))["issues"])

    def test_shared_rounding_code_requires_each_affected_decision_and_matching_pairs(self):
        self.components["decimal"] = dict(provides="number.v1", capabilities=[], effects=["technical"])
        self.inv["files"]["decimal.py"] = dict(component="decimal", base="a", candidate="b")
        for consumer in ("orbit", "ranking", "execution"):
            self.components[consumer].setdefault("consumes", {})["decimal"] = "number.v1"
        doc = self.doc(example("visual"))
        self.assertTrue({"render", "selection", "recovery", "accounting"} <= tasks(doc).keys())
        self.assertEqual(tasks(doc)["selection"]["action"], "pending")
        self.assertEqual(set(doc["quantitativeGaps"]), {"ranking", "execution", "stock-perpetuals"})
        self.assertEqual(tasks(doc)["stock-perpetuals"]["action"], "run")
        # A synthetic configuration pair still cannot verify two revisions of library code.
        doc = self.doc(example("selection"))
        self.assertEqual(tasks(doc)["selection"]["action"], "run")
        self.assertIn("ranking", doc["quantitativeGaps"])

    def test_multiple_economic_claims_do_not_inherit_the_first_outcome(self):
        results = [dict(axis="economic", status="pass", data=dict(outcome=v)) for v in ("benefit", "deterioration")]
        verdict = verdicts(self.doc(example("selection")), results)
        self.assertEqual(verdict["economic"], "insufficient")
        self.assertIn("separe", verdict["economicReason"])

    def test_unknown_effect_and_missing_contract_cannot_be_approved(self):
        change = example("visual")
        change["candidate"]["orbit"]["contract"] = "missing"
        change["declared"] = {"orbit": ["future-effect"]}
        self.assertEqual(len(self.doc(change)["issues"]), 2)
        change = example("unknown")
        with TemporaryDirectory() as d:
            _, report = execute(self.doc(change), change, [], 100, folder=Path(d))
            self.assertEqual(report["verdict"]["technical"], "pending")
            self.assertEqual(report["verdict"]["authorization"], "none")

    def test_history_replay_and_no_cache_after_failure_or_corruption(self):
        change = example("visual")
        with TemporaryDirectory() as d, patch("validation.runner.invoke") as run:
            folder = Path(d)
            run.return_value = dict(status="pass", data={})
            _, a = execute(self.doc(change), change, [], 100, folder=folder)
            hist = list(evidence(records(folder)))
            run.reset_mock()
            _, b = execute(self.doc(change, hist), change, hist, 101, folder=folder)
            run.assert_not_called()
            self.assertEqual(a["resultHash"], b["resultHash"])
            self.assertEqual([e["at"] for e in evidence(records(folder))], [100, 100])
            hist[0]["status"] = "fail"
            self.assertEqual(tasks(self.doc(change, hist))[hist[0]["check"]]["action"], "run")
            next(folder.glob("*.json")).write_text("{}")
            with self.assertRaises(ValueError):
                list(records(folder))
