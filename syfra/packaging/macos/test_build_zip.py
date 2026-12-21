"""Regression checks for the distributable, without the private development checkouts."""
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import zipfile

import build_zip as b


class PackageChecks(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name) / "release.zip"
        self.entries = {name: b"sample" for name in b.REQUIRED if name != b.MANIFEST}
        self.entries[b.WHEEL_MEMBER] = b"synthetic vendor wheel"
        self.enterContext(patch.object(b, "WHEEL_SHA", b.digest(self.entries[b.WHEEL_MEMBER])))

    def archive(self, *, update=None, alias=None, mode=None):
        data = {**self.entries, **(update or {})}
        data.setdefault(b.MANIFEST, b.sums(data))
        with zipfile.ZipFile(self.output, "w") as archive:
            for name, value in data.items():
                info = zipfile.ZipInfo(b.KIT + (alias if name == "LEIA-ME.md" and alias is not None else name))
                info.create_system = 3
                expected = stat.S_IFREG | b.mode_for(name)
                info.external_attr = (mode if name == "LEIA-ME.md" and mode else expected) << 16
                archive.writestr(info, value, compress_type=zipfile.ZIP_DEFLATED)

    def test_allowlist_excludes_operator_data(self):
        for name in ("payload/syfra/configs.md", "payload/syfra/execution/accounts.json",
                     "payload/zustmme/.state/factory.json", "payload/syfra/.env",
                     "payload/syfra/src/fixtures/local.ts", "payload/syfra/node_modules/react/index.js",
                     "payload/syfra/dist/assets/built.js.map", "payload/quantinsight/tests/candles.csv"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                b.validate_name(name)

    def test_integrity_and_mode(self):
        self.archive()
        self.assertEqual(b.verify(self.output), len(b.REQUIRED))
        for changes in ({"update": {b.MANIFEST: b"changed"}},
                        {"mode": stat.S_IFLNK | 0o644}, {"mode": stat.S_IFREG | 0o777},
                        {"update": {b.WHEEL_MEMBER: b"unknown wheel"}},
                        {"update": {"guest-install.sh": b"SYFRA_PRIVATE_CANARY"}},
                        {"alias": "../private"}, {"alias": "/outside"},
                        {"alias": "payload/syfra/../../outside"}, {"alias": "outside\\file"}):
            with self.subTest(changes=tuple(changes)), self.assertRaises(ValueError):
                self.archive(**changes)
                b.verify(self.output)

    def test_reproducible_atomic_build(self):
        with patch.object(b, "files", return_value=self.entries.copy()):
            b.build(self.output, None, None, None, None)
        original = self.output.read_bytes()
        with patch.object(b, "files", return_value=dict(reversed(list(self.entries.items())))):
            b.build(self.output, None, None, None, None)
        self.assertEqual(self.output.read_bytes(), original)
        with patch.object(b, "files", return_value={**self.entries, "payload/syfra/configs.md": b"private"}):
            with self.assertRaises(ValueError):
                b.build(self.output, None, None, None, None)
        self.assertEqual(self.output.read_bytes(), original)

    def test_valid_old_payload_is_not_current_source(self):
        self.archive()
        self.assertEqual(b.compare(self.output, self.entries), {})
        changed = "payload/zustmme/factory/campaign.py"
        report = b.compare(self.output, {**self.entries, changed: b"next worker"})
        self.assertEqual(report, {changed: {"expected": b.digest(b"next worker"), "packaged": b.digest(b"sample")}})

    def test_linked_sources_rejected(self):
        directory = self.output.parent
        (directory / "source").write_text("local source")
        (directory / "link").symlink_to("source")
        with self.assertRaises(ValueError):
            b.read_source(directory, "link")

    def test_configured_quantinsight_source_and_explicit_override(self):
        self.output.touch()
        for args, expected in (([], "lite"), (["--quantinsight", "full"], "full")):
            with patch.dict("os.environ", QUANTINSIGHT_ROOT="lite"), \
                    patch("sys.argv", ["kit", "--output", str(self.output), *args]), \
                    patch.object(b, "build") as build, patch("builtins.print"):
                b.main()
                self.assertEqual(build.call_args.args[3], Path(expected))


if __name__ == "__main__":
    unittest.main()
