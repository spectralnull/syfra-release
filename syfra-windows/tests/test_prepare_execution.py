import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import prepare_execution as prep


class PrepareExecutionTest(unittest.TestCase):
    def test_prepares_tracked_python_and_never_reads_working_tree_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            checkout = folder / "source"
            subprocess.run(["git", "init", "-q", str(checkout)], check=True)
            for package in prep.PACKAGES:
                (checkout / package).mkdir()
                (checkout / package / "__init__.py").touch()
            model = checkout / "execution/model.py"
            model.write_bytes(b"VALUE = 1\n")
            config = checkout / "execution/accounts.json"
            config.write_text("fixture", encoding="ascii")
            subprocess.run(["git", "add", "."], cwd=checkout, check=True)
            subprocess.run(["git", "-c", "user.email=build@example.invalid", "-c", "user.name=Build",
                            "commit", "-qm", "fixture"], cwd=checkout, check=True)
            rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=checkout, text=True).strip()
            model.write_bytes(b"VALUE = 5\n")
            overlay = subprocess.check_output(["git", "diff", "--", "execution/model.py"], cwd=checkout)
            patches = folder / "patches"
            patches.mkdir()
            manifest = {"baseRevision": rev, "patchSha256": hashlib.sha256(overlay).hexdigest(),
                        "outputsSha256": {"execution/model.py": hashlib.sha256(model.read_bytes()).hexdigest()}}
            (patches / "execution.patch").write_bytes(overlay.replace(b"\n", b"\r\n"))
            (patches / "execution.json").write_text(json.dumps(manifest), encoding="utf-8")
            model.write_bytes(b"unpublished source\n")
            (checkout / "execution/untracked.py").write_bytes(b"private")
            out = folder / "prepared"
            with patch.object(prep, "PATCHES", patches):
                prep.prepare(checkout, out)
                self.assertEqual((out / "execution/model.py").read_bytes(), b"VALUE = 5\n")
                self.assertFalse((out / "execution/untracked.py").exists())
                self.assertFalse((out / "execution/accounts.json").exists())
                self.assertEqual(model.read_bytes(), b"unpublished source\n")
                with self.assertRaisesRegex(ValueError, "novo diretório"):
                    prep.prepare(checkout, out)
                (patches / "execution.patch").write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "Hash"):
                    prep.prepare(checkout, folder / "bad")
                self.assertFalse((folder / "bad").exists())
