import unittest
from validation.windows_archive import product_input, valid_name


class WindowsArchive(unittest.TestCase):
    def test_source_licensing(self):
        from validation.windows_archive import REQUIRED, expected_members
        for project, name in (("quantinsight", "LICENSE"), ("zustmme", "LICENSE"),
                              ("quantinsight", "NOTICE.md"), ("quantinsight", "LICENSES/MPL-2.0.txt"),
                              ("quantinsight", "src/quantinsight/indicators/market_structure_shift/engine.py"),
                              ("zustmme", "NOTICE.md")):
            dest = f"runtime/{project}/{name}"
            self.assertTrue(product_input(project, name))
            self.assertIn(dest, REQUIRED)
            self.assertEqual(dict(expected_members(project, {name: "hash"})), {dest: "hash"})
        for project, name in (("zustmme", "LICENSES/MPL-2.0.txt"), ("quantinsight", "LICENSES/private.txt"),
                              ("syfraWindows", "deployment/evidence/operation.json"),
                              ("syfraWindows", ".state/targets.json"), ("syfraWindows", "deployment/targets.example.json")):
            self.assertFalse(product_input(project, name))

    def test_notices_references_and_editor_example(self):
        from validation.windows_archive import REQUIRED, expected_members
        files = {"LICENSE": "runtime/syfra/LICENSE", "THIRD_PARTY_NOTICES.md": "THIRD_PARTY_NOTICES.md",
                 "research/stock_reference.json": "runtime/syfra/research/stock_reference.json",
                 "research/sweep_validation/ticks.json": "runtime/syfra/research/sweep_validation/ticks.json"}
        for name, target in files.items():
            self.assertTrue(product_input("syfra", name))
            self.assertIn(target, REQUIRED)
            self.assertEqual(dict(expected_members("syfra", {name: "sha"})), {target: "sha"})
        self.assertTrue(product_input("syfraWindows", "LICENSE"))
        self.assertEqual(dict(expected_members("syfraWindows", {"LICENSE": "sha"})), {"LICENSE": "sha"})
        example = "docs/exemplos/paper-bybit-v6a-cripto-acoes-2000-usdt.txt"
        self.assertTrue(product_input("syfra", example))
        self.assertEqual(list(expected_members("syfra", {example: "sha"})), [])
        for private in ("docs/exemplos/conta.txt", "research/private.json", "research/sweep_validation/user.json"):
            self.assertFalse(product_input("syfra", private))

    def test_quantinsight_worker_scripts_only(self):
        from validation.windows_archive import REQUIRED
        for name in ("scripts/occ_ema_example.py", "scripts/bybit_algomaker_history.py"):
            self.assertTrue(product_input("quantinsight", name))
            self.assertIn("runtime/quantinsight/" + name, REQUIRED)
        for name in ("scripts/other.py", "scripts/occ_ema_example.py.bak", "tests/test_bybit.py"):
            self.assertFalse(product_input("quantinsight", name))

    def test_private_files_and_ambiguous_windows_names(self):
        for name in ("execution/accounts.json", "configs.md", "../x", "src/CON.ts", "C:/a", "x\\y", "x.", ".env",
                     "monitor/paper.sqlite3-wal", "src/a:stream", "src//x", "runtime/syfra/execution/accounts.json"):
            self.assertFalse(valid_name(name), name)

    def test_inventory(self):
        for key, name in (("syfra","research/service.py"), ("syfra","execution/tests/test_strategy_health.py"), ("syfra","src/account/bybit.ts"),
                          ("zustmme","ops/control.py"), ("quantinsight","src/quantinsight/market_data/__init__.py"),
                          ("syfraWindows","deployment/windows/deploy.ps1"), ("syfraWindows","engine/windows_private.py"),
                          ("syfra","execution/tests/test_capital.py")):
            self.assertTrue(product_input(key, name), name)
        for name in ("public/secrets.json","execution/accounts.json","src/key.env","src/.aws/auth.ts",
                     "public/export.csv","research/tests/test_a.py","node_modules/example.ts"):
            self.assertFalse(product_input("syfra",name), name)

    def test_exact_inventory_including_untracked_code(self):
        import hashlib
        from pathlib import Path
        import tempfile
        from unittest.mock import patch
        from validation.windows_archive import verify_source, digest, expected_members

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo/"research").mkdir()
            name = "research/new.py"
            (repo/name).write_text("pass")
            inputs = {name: hashlib.sha256(b"pass").hexdigest()}
            source = dict(revision="abc", inputs=inputs, contentSha256=digest(inputs))
            with patch("validation.windows_archive.subprocess.check_output",
                       side_effect=[name.encode(), b"abc", b""]):
                verify_source(repo, "syfra", source)
            (repo/"research/newer.py").write_text("pass")
            with patch("validation.windows_archive.subprocess.check_output",
                       return_value=(name+"\0research/newer.py\0").encode()):
                with self.assertRaises(ValueError):
                    verify_source(repo, "syfra", source)
            self.assertEqual(dict(expected_members("syfra", inputs)), {"runtime/syfra/"+name: inputs[name]})
