import hashlib
import io
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import standalone


def sample_core():
    data = bytearray(1024)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 128)
    struct.pack_into("<4sHH", data, 128, b"PE\0\0", 0x8664, 1)
    struct.pack_into("<H", data, 148, 240)
    struct.pack_into("<II", data, 128 + 24 + 240 + 16, 512, 512)
    return bytes(data)


def release(core, extra=None, replacement=None):
    files = {"syfra.exe": core, "runtime/node/node.exe": b"portable-runtime" * 16384,
             "bundle/dist/index.html": b"terminal", "terminal/desktop-terminal.mjs": b"node",
             "bundle/bridges.mjs": b"bridge"}
    files.update(extra or {})
    manifest = "".join(hashlib.sha256(data).hexdigest() + "  " + name + "\n"
                       for name, data in files.items())
    files.update(replacement or {})
    out = io.BytesIO()
    with ZipFile(out, "w", ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        archive.writestr("MANIFEST.sha256", manifest)
    return out.getvalue()


class PortablePackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.extractor = os.environ.get("SYFRA_PORTABLE_PROBE")
        if os.name == "nt" and not cls.extractor:
            # Windows Server includes the .NET Framework compiler alongside WinForms.
            proof = tempfile.TemporaryDirectory()
            cls.addClassCleanup(proof.cleanup)
            cls.extractor = str(Path(proof.name) / "PortablePackageProbe.exe")
            compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
            subprocess.run([compiler, "/nologo", "/target:exe", "/platform:x64", "/codepage:65001",
                            "/r:System.IO.Compression.dll", "/out:" + cls.extractor,
                            ROOT / "desktop/PortablePackage.cs", ROOT / "tests/PortablePackageProbe.cs"], check=True)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.core = self.root / "core.exe"
        self.core.write_bytes(sample_core())
        self.payload = self.root / "release.zip"
        self.payload.write_bytes(release(self.core.read_bytes()))
        self.exe = self.root / "syfra.exe"
        standalone.pack(self.core, self.payload, self.exe)
        self.cache = self.root / "cache"

    def test_repack_is_deterministic_and_never_recursive(self):
        initial = self.exe.read_bytes()
        standalone.pack(self.exe, self.payload, self.exe)
        self.assertEqual(initial, self.exe.read_bytes())
        self.assertEqual(standalone.core_bytes(self.exe), self.core.read_bytes())
        self.payload.write_bytes(release(self.exe.read_bytes()))
        with self.assertRaises(ValueError):
            standalone.pack(self.exe, self.payload, self.exe)
        self.assertEqual(initial, self.exe.read_bytes())

    def test_corruption_and_truncation(self):
        initial = bytearray(self.exe.read_bytes())
        initial[1100] ^= 1
        for invalid in [initial, initial[:-2]]:
            self.exe.write_bytes(invalid)
            with self.assertRaises(ValueError):
                standalone.core_bytes(self.exe)

    def probe_args(self, executable=None):
        path = self.extractor
        if not path:
            self.skipTest("set SYFRA_PORTABLE_PROBE to a compiled PortablePackageProbe")
        program = ["dotnet", path] if path.endswith(".dll") else [path]
        return [*program, str(executable or self.exe), str(self.cache)]

    def probe(self, executable=None, accepted=True):
        result = subprocess.run(self.probe_args(executable), capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode == 0, accepted, result.stderr)
        return result.stdout.strip()

    def test_extractor_concurrency_content_address_and_corrupt_cache(self):
        self.assertEqual(self.probe(self.core), "core")
        commands = [subprocess.Popen(self.probe_args(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True) for _ in range(3)]
        digest = hashlib.sha256(self.payload.read_bytes()).hexdigest()
        expected = self.cache / digest
        for item in commands:
            out, err = item.communicate(timeout=60)
            self.assertEqual(item.returncode, 0, err)
            self.assertEqual(Path(out.strip()), expected)
        self.assertEqual([d for d in self.cache.iterdir() if d.is_dir()], [expected])
        runtime = expected / "runtime/node/node.exe"
        contents = runtime.read_bytes()
        runtime.write_bytes(b"broken")
        self.assertEqual(Path(self.probe()), expected)
        self.assertEqual(runtime.read_bytes(), contents)
        injection = expected / "unexpected.dll"
        injection.write_bytes(b"stale")
        self.assertEqual(Path(self.probe()), expected)
        self.assertFalse(injection.exists())
        self.assertEqual(self.probe(expected / "syfra.exe"), "core")

    def test_extractor_rejects_invalid_payload_before_launch(self):
        self.probe_args()
        initial = bytearray(self.exe.read_bytes())
        initial[-standalone.TRAILER.size - 1] ^= 1
        self.exe.write_bytes(initial)
        self.probe(accepted=False)
        core = self.core.read_bytes()
        for data in [release(core, extra={"../outside": b"escaped"}),
                     release(core, extra={"runtime/CON.txt": b"device"}),
                     release(core, replacement={"runtime/node/node.exe": b"tampered"}),
                     release(core[:-1] + b"X")]:
            self.exe.write_bytes(core + data + standalone.TRAILER.pack(hashlib.sha256(data).digest(),
                                                                       len(data), standalone.MAGIC))
            self.probe(accepted=False)
        self.assertFalse((self.cache / "outside").exists())
        self.assertFalse(self.cache.exists() and any(item.is_dir() for item in self.cache.iterdir()))

    def test_extractor_rejects_redirected_cache(self):
        self.probe_args()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        try:
            self.cache.symlink_to(elsewhere, target_is_directory=True)
        except OSError:
            self.skipTest("creating directory symlinks requires local permissions")
        self.probe(accepted=False)
        self.assertEqual(list(elsewhere.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
