"""Only an intact, pinned Windows runtime and its license can enter the release ZIP."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import windows_node as node


class WindowsNodeTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.archive = self.root / "fixture.zip"
        self.exe = b"fake PE executable for test only"
        self.license = b"license and bundled third-party notices\r\n"
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr(node.TOP + "/node.exe", self.exe)
            z.writestr(node.TOP + "/LICENSE", self.license)
            z.writestr(node.TOP + "/npm.cmd", b"do not ship")
        self.archive_sha = hashlib.sha256(self.archive.read_bytes()).hexdigest()

    def test_extracts_exact_executable_and_license_only(self):
        output = self.root / "runtime" / "node"
        with patch.object(node, "ARCHIVE_SHA256", self.archive_sha), \
             patch.object(node, "EXECUTABLE_SHA256", hashlib.sha256(self.exe).hexdigest()), \
             patch.object(node, "urlopen", side_effect=AssertionError("offline build must not fetch")):
            node.prepare_node(output, node.VERSION, self.archive)
        self.assertEqual({path.name for path in output.iterdir()}, set(node.FILES))
        self.assertEqual((output / "node.exe").read_bytes(), self.exe)
        self.assertEqual((output / "LICENSE").read_bytes(), self.license)

    def test_different_archive_fails_before_unpacking(self):
        output = self.root / "node"
        with self.assertRaisesRegex(ValueError, "ZIP"):
            node.prepare_node(output, node.VERSION, self.archive)
        self.assertFalse(output.exists())

    def test_refuses_unreviewed_version_or_different_executable(self):
        with patch.object(node, "urlopen", side_effect=AssertionError("unreviewed version")):
            with self.assertRaisesRegex(ValueError, "distribution"):
                node.prepare_node(self.root / "node", "0.0.0")
        with patch.object(node, "ARCHIVE_SHA256", self.archive_sha):
            with self.assertRaisesRegex(ValueError, r"node\.exe"):
                node.prepare_node(self.root / "node", node.VERSION, self.archive)
