import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from validation import sources
from validation.core import plan
from validation.runner import execute, records
from validation.tests.test_core import example, info, specs


class Integration(unittest.TestCase):
    def test_schema_examples_registry_and_reports(self):
        try:
            from jsonschema import Draft202012Validator
        except ImportError:
            self.skipTest("jsonschema optional")
        schema = sources.read_json(sources.ROOT / "validation/schema.json")
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        components = sources.registry()
        doc = dict(schema=1, components=components, checks=[s.describe() for s in specs()])
        validator.validate(json.loads(sources.canonical(doc)))
        for file in (sources.ROOT / "validation/examples").glob("*.json"):
            change = sources.read_json(file)
            validator.validate(change)
            result = plan(change, components, info(components), specs())
            validator.validate(json.loads(sources.canonical(result)))
            if file.stem == "unknown":
                with TemporaryDirectory() as d:
                    _, report = execute(result, change, [], 100, folder=Path(d))
                    validator.validate(json.loads(sources.canonical(report)))

    def test_isolated_report_is_reproducible_and_sanitized(self):
        change = example("selection")
        components = sources.registry()
        doc = plan(change, components, info(components), specs())
        doc["tasks"] = [t for t in doc["tasks"] if t["check"] in ("selection", "net")]
        with TemporaryDirectory() as d:
            reports = [execute(doc, change, [], t, folder=Path(d))[1] for t in (100, 101)]
            self.assertEqual([row["status"] for row in reports[0]["results"]], ["pass", "pass"])
            self.assertEqual(len(list(records(Path(d)))), 2)
            self.assertEqual(reports[0]["resultHash"], reports[1]["resultHash"])
            self.assertEqual(reports[0]["verdict"]["authorization"], "none")

    def test_external_update_without_syfra_git_diff_propagates(self):
        components = sources.registry()
        current = info(components)
        old = dict(current["sources"], runtime="older-worker")
        sources.compare_installation(current, "reference", {"plan": {"sources": old}})
        doc = plan(dict(schema=1, kind="development", base={}, candidate={}), components, current, specs())
        self.assertEqual(doc["referenceReport"], "reference")
        self.assertEqual(set(doc["impact"]), {"runtime", "research", "campaign", "execution", "strategy-monitor",
                                               "notifications", "stock-perpetuals"})
        self.assertIn("stock-perpetuals", {t["check"] for t in doc["tasks"] if t["action"] == "run"})
        self.assertIn("position-notifications", {t["check"] for t in doc["tasks"] if t["action"] == "run"})
        self.assertIn("runtime", doc["quantitativeGaps"])

    def test_do_not_publish_under_a_changed_version(self):
        components = sources.registry()
        change = example("unknown")
        doc = plan(change, components, info(components), specs())
        with TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                execute(doc, change, [], 100, folder=Path(d), unchanged=lambda: False)
            self.assertFalse(list(records(Path(d))))

    def test_inventory_in_public_monorepo_uses_project_relative_git_paths(self):
        components = sources.registry()
        with TemporaryDirectory() as folder:
            parent = Path(folder).resolve()
            (parent / ".git").mkdir()
            (parent / "VERSION").write_text("0.1.0-rc.1")
            root = parent / "syfra"
            root.mkdir()
            names = b"docs/README.md\0execution/accounts.json\0"
            with patch.object(sources, "ROOT", root), patch.object(sources, "git", return_value=names) as git:
                docs = root / "docs"
                docs.mkdir()
                index = docs / "README.md"
                index.write_text("one")
                before = sources.inventory(components)["sources"]
                git.assert_called_once_with("ls-files", "-z", "--cached", "--others", "--exclude-standard")
                index.write_text("two")
                after = sources.inventory(components)["sources"]
                self.assertNotEqual(before["documentation"], after["documentation"])

    def test_git_imports_untracked_files_deletions_and_private_exclusion(self):
        files = ["src/new.ts", "execution/accounts.json", "research/validation.py", "execution/engine.py", "misc.file"]
        def git(*args):
            if args[0] == "ls-files":
                return "\0".join(files).encode()
            if args[0] == "ls-tree":
                return b"100644 blob old\tbin/syfra\0"
            return b"head"
        components = sources.registry()
        with TemporaryDirectory() as d, patch.object(sources, "git", git), patch.object(sources, "ROOT", Path(d)):
            root = Path(d)
            for name in files:
                (root / name).parent.mkdir(exist_ok=True)
                (root / name).write_text("")
            (root / "execution/engine.py").write_text("from research.validation import check_profile")
            inv = sources.inventory(components, "HEAD")
            self.assertIn(("ranking", "research"), inv["imports"])
            self.assertTrue(inv["issues"])
            self.assertIsNone(inv["files"]["bin/syfra"]["candidate"])
            self.assertNotIn("execution/accounts.json", inv["files"])
            self.assertIn("misc.file", inv["files"])
