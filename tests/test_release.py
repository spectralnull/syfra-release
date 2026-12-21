"""Local regression tests. No access to the operator's worktrees or account state."""
import gzip
import io
import json
from pathlib import Path
import re
import stat
import sys
import tempfile
import unittest
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from release import inputs_match, source_zip, version
from sources import EXCLUDED, PROJECTS, REMOTE, collect, git, public_link, scan, sha


class Safety(unittest.TestCase):
    def test_versions_are_safe_path_components(self):
        for item in ("0.1.0", "1.0.0-rc.3", "2.1.0-beta.1"):
            self.assertEqual(version(item), item)
        for item in ("v1.0", "../dev", "1.0.0/../", "0.1.0\n", "0.1.0-rc.01"):
            with self.assertRaises(ValueError):
                version(item)

    def test_private_paths_and_unsafe_members(self):
        for name in ("/abs", "../out", "a/../b", "a\\b", ".git/config", "x/.env.local",
                     "configs.md", "execution/accounts.json", "x/targets.json", "x/database.sqlite3-wal",
                     "deployment/evidence/example.json", "x/.state/state", "a/key.pem", "id_ed25519"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                scan(name, b"")
        scan("syfra/execution/accounts.example.json", b"[]")

    def test_secret_samples_do_not_reappear_in_errors(self):
        for data in (b"sk-" + b"x" * 42, b"-----BEGIN " + b"OPENSSH PRIVATE KEY-----",
                     b"https://server:secret" + b"@example.invalid",
                     b"api_key=" + b'"' + b"a" * 36 + b'"',
                     b"https://discord.com/api/webhooks/" + b"1" * 18 + b"/" + b"a" * 62,
                     ("x=" + "ghp_" + "b" * 40).encode("utf-16")):
            with self.assertRaises(ValueError) as exc:
                scan("example.py", data)
            self.assertNotIn(data.decode(errors="replace"), str(exc.exception))
        scan("example.tsx", b"SYFRA_RESEARCH_CODEX_API_KEY' : 'SYFRA_RESEARCH_CLAUDE_API_KEY'")
        scan("sample.py", b"https://agent:secret@example.com/mcp")

    def test_network_examples_and_private_markers(self):
        scan("example.py", b"127.0.0.1 192.0.2.55 203.0.113.12")
        for data in (b"10." + b"2.3.4", b"9." + b"9.9.9", b"PRIVATE-DEPLOYMENT"):
            with self.assertRaises(ValueError):
                scan("note.md", data, (b"private-deployment",))

    def test_nested_archives_and_compressed_fixtures(self):
        for name, mode, data in (("bundle/.state/state", stat.S_IFREG, b""),
                                 ("link", stat.S_IFLNK, b"other"),
                                 ("fixture.gz", stat.S_IFREG, gzip.compress(b"ghp_" + b"x"*36))):
            inner, outer = io.BytesIO(), io.BytesIO()
            with ZipFile(inner, "w") as z:
                info = ZipInfo(name)
                info.external_attr = (mode | 0o644) << 16
                z.writestr(info, data)
            with ZipFile(outer, "w") as z:
                z.writestr("runtime.zip", inner.getvalue())
            with self.assertRaises(ValueError):
                scan("mac.zip", outer.getvalue())

    def test_export_reads_tracked_worktree_and_skips_private_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp).resolve()
            for project in PROJECTS:
                repo = parent/project
                repo.mkdir()
                git(repo, "init", "-q")
                (repo/"LICENSE").write_text("MIT")
                (repo/"README.md").write_text("before")
            for path in ("syfra/THIRD_PARTY_NOTICES.md", "syfra/bin/syfra",
                         "syfra-windows/deployment/build-windows.sh", "syfra-mac/Instalar.command",
                         "quantinsight-lite/NOTICE.md", "quantinsight-lite/LICENSES/MPL-2.0.txt",
                         "quantinsight-lite/src/quantinsight/indicators/market_structure_shift/engine.py",
                         "zustmme/NOTICE.md", "syfra/configs.md", "syfra/execution/accounts.json"):
                file = parent/path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("private-sample" if path in EXCLUDED else "fixture")
            for project in PROJECTS:
                git(parent/project, "add", "-f", ".")
            repo = parent/"syfra"
            (repo/"README.md").write_text("after")
            (parent/"zustmme/README.md").unlink()
            files = collect(parent, (b"private-sample",))
            self.assertFalse(EXCLUDED.intersection(files))
            self.assertNotIn("zustmme/README.md", files)
            self.assertEqual(files["syfra/README.md"][0], b"after")
            (repo/"new.py").write_text("review")
            with self.assertRaises(ValueError):
                collect(parent)
            (repo/"new.py").unlink()
            (repo/"README.md").unlink()
            (repo/"README.md").symlink_to(repo/"configs.md")
            with self.assertRaises(ValueError):
                collect(parent)

    def test_versioned_source_must_match_manifest(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            (base/"syfra").mkdir()
            target = base/"syfra/example.py"
            target.write_bytes(b"one")
            manifest = {"sources": {"syfra": {"inputs": {"example.py": sha(b"one")}}}}
            inputs_match(base, manifest)
            target.write_bytes(b"two")
            with self.assertRaises(ValueError):
                inputs_match(base, manifest)

    def test_archive_exec_bits_and_selected_inputs(self):
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            tool = directory/"example"
            tool.write_bytes(b"sample")
            tool.chmod(0o755)
            source_zip(directory, ["example"], directory/"pack.zip", "syfra")
            with ZipFile(directory/"pack.zip") as z:
                self.assertEqual(z.namelist(), ["syfra/example"])
                self.assertTrue(z.getinfo("syfra/example").external_attr >> 16 & 0o111)

    def test_public_links(self):
        base = "https://github.com/spectralnull/"
        old = base + "syfra-mac/blob/main/AGENTS.md"
        new = base + "syfra-release/blob/main/syfra-mac/AGENTS.md"
        self.assertEqual(REMOTE.sub(public_link, old), new)
        self.assertEqual(REMOTE.sub(public_link, new), new)


class Distribution(unittest.TestCase):
    def test_notices_and_executable_files(self):
        for repo in PROJECTS:
            self.assertEqual((ROOT/repo/"LICENSE").read_bytes(), (ROOT/"LICENSE").read_bytes())
        self.assertEqual((ROOT/"THIRD_PARTY_NOTICES.md").read_bytes(), (ROOT/"syfra/THIRD_PARTY_NOTICES.md").read_bytes())
        for name in ("syfra/bin/syfra", "syfra-mac/Instalar.command", "scripts/publish-release.sh",
                     "syfra-windows/deployment/build-windows.sh", "syfra/scripts/publish-release.sh"):
            self.assertTrue((ROOT/name).stat().st_mode & 0o111, name)
        self.assertFalse(any((ROOT/k).is_file() for k in EXCLUDED if "runtime." not in k))

    def test_mac_runtime_and_sources_match(self):
        folder = ROOT/"syfra-mac"
        self.assertEqual(sha((folder/"runtime.zip").read_bytes()), (folder/"runtime.sha256").read_text().split()[0])
        with ZipFile(folder/"runtime.zip") as kit:
            manifest = json.loads(kit.read("manifest.json"))
            inputs_match(ROOT, manifest)
            self.assertEqual(set(manifest["sources"]), {"syfra", "zustmme", "quantinsight-lite"})
            for k in ("zustmme/NOTICE.md", "quantinsight-lite/LICENSES/MPL-2.0.txt", "quantinsight-lite/NOTICE.md",
                      "quantinsight-lite/src/quantinsight/indicators/market_structure_shift/engine.py"):
                self.assertEqual(kit.read(k), (ROOT/k).read_bytes())

    def test_documentation_points_at_public_files(self):
        for file in [ROOT/"README.md", ROOT/"AGENTS.md", *(ROOT/"docs").glob("*.md")]:
            for link in re.findall(r"\]\(([^)\s]+)\)", file.read_text()):
                if "://" not in link:
                    path = (file.parent/link.split("#")[0]).resolve()
                    self.assertTrue(path.is_relative_to(ROOT) and path.exists(), link)
        for name in ("syfra", "syfra-windows", "syfra-mac"):
            self.assertIsNone(REMOTE.search((ROOT/name/"README.md").read_text()))
