import asyncio
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ENGINE = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE))
import probe
import replay


def wheel_fixture(folder, tag=probe.TAG):
    path = folder / f"mm_engine-{probe.VERSION}-{probe.TAG}.whl"
    with zipfile.ZipFile(path, "w") as dest:
        dest.writestr(f"{probe.DIST_INFO}/WHEEL", f"Wheel-Version: 1.0\nRoot-Is-Purelib: false\nTag: {tag}\n")
        dest.writestr(f"{probe.DIST_INFO}/METADATA", f"Name: mm-engine\nVersion: {probe.VERSION}\n")
        for module in probe.NATIVE_MODULES:
            dest.writestr(module.replace(".", "/") + ".pyd", b"structural fixture only")
    return path


class EngineProbeTest(unittest.TestCase):
    def test_wrong_platform_even_when_renamed_and_digest_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            path = wheel_fixture(Path(temp), tag="cp311-cp311-manylinux_2_35_x86_64")
            with self.assertRaisesRegex(ValueError, "Metadados"):
                probe.check_wheel(path, probe.digest(path))
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                probe.check_wheel(path, "f" * 64)
            linux = path.with_name(path.name.replace("win_amd64", "manylinux_2_35_x86_64"))
            path.rename(linux)
            with self.assertRaisesRegex(ValueError, "win_amd64"):
                probe.check_wheel(linux, probe.digest(linux))

    def test_223_requires_published_supplier_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            wheel = wheel_fixture(Path(tmp))
            renamed = wheel.with_name(wheel.name.replace("0.0.219", "0.0.223"))
            wheel.rename(renamed)
            with self.assertRaisesRegex(ValueError, "publicação oficial"):
                probe.check_wheel(renamed, probe.digest(renamed))

    def test_artifact_only_never_claims_a_native_run(self):
        with tempfile.TemporaryDirectory() as temp:
            path = wheel_fixture(Path(temp))
            result = subprocess.run([sys.executable, str(ENGINE / "probe.py"), "--wheel", str(path),
                                    "--sha256", probe.digest(path), "--check-wheel"], check=True, capture_output=True)
            report = json.loads(result.stdout)
            self.assertEqual((report["scope"], report["status"]), ("artifact", "passed"))
            self.assertNotIn("mcp", report)
            self.assertNotIn("replay", report)

    def test_failed_check_replaces_previous_report(self):
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / "acceptance.json"
            report.write_text('{"status":"passed"}', encoding="utf-8")
            result = subprocess.run([sys.executable, str(ENGINE / "probe.py"), "--wheel", "bad.whl", "--sha256",
                                    "0" * 64, "--report", str(report)], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(json.loads(report.read_text())["status"], "blocked")

    def test_offline_fixture_and_reference(self):
        self.assertEqual(hashlib.sha256(replay.HISTORY.read_bytes()).hexdigest(), replay.HISTORY_SHA256)
        ref = json.loads((replay.FIXTURES / "linux-reference.json").read_text())["result"]
        self.assertTrue(ref["signalsUtc"]["entry_long"])
        self.assertEqual(len(ref["trades"]), ref["metrics"]["total_trades"])
        with patch.object(replay, "evaluate", return_value={**ref, "trades": []}):
            with self.assertRaisesRegex(ValueError, "trades"):
                replay.verify()

    def test_replay_precision_keeps_counts_and_utc_exact(self):
        self.assertTrue(replay.same_observation({"mark": 0.7, "count": 3}, {"mark": 0.700000001, "count": 3}))
        self.assertFalse(replay.same_observation({"count": 3}, {"count": 3.000000001}))
        self.assertFalse(replay.same_observation([0.7], [0.7002]))
        self.assertFalse(replay.same_observation(["12:30"], ["12:31"]))

    def test_mcp_requires_affirmative_tool_result(self):
        fake = """
import sys,json
for line in sys.stdin:
    msg=json.loads(line)
    if 'id' not in msg:
        continue
    result={'initialize':{'serverInfo':{'name':'test'}},
            'tools/list':{'tools':[{'name':'capacidades'}]},
            'tools/call':{'content':[{'type':'text','text':json.dumps({'ok':sys.argv[1]=='yes'})}]}}[msg['method']]
    print(json.dumps({'jsonrpc':'2.0','id':msg['id'],'result':result}),flush=True)
"""
        args = [sys.executable, "-c", fake]
        self.assertEqual(asyncio.run(probe.mcp_read_capabilities([*args, "yes"]))["server"], "test")
        with self.assertRaisesRegex(ValueError, "não confirmou"):
            asyncio.run(probe.mcp_read_capabilities([*args, "no"]))


if __name__ == "__main__":
    unittest.main()
