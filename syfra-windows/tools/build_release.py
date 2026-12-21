"""Build an offline terminal package from the pinned common Syfra sources."""
import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

from prepare_execution import prepare as prepare_execution
from prepare_monitor import prepare as prepare_monitor
import standalone
from windows_node import EXECUTABLE_SHA256, FILES as NODE_FILES, prepare_node


ROOT = Path(__file__).resolve().parents[1]
INFO = json.loads((ROOT / "preview.json").read_text(encoding="utf-8"))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def run(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def check_source(source):
    if INFO["windowsNodeExecutableSha256"] != EXECUTABLE_SHA256:
        raise ValueError("The desktop runtime pin differs from the Windows distribution")
    if run("node", "--version") != "v" + INFO["nodeVersion"]:
        raise ValueError(f"Expected Node {INFO['nodeVersion']} on the build host")
    if digest((source / "package-lock.json").read_bytes().replace(b"\r\n", b"\n")) != INFO["syfraPackageLockSha256"]:
        raise ValueError("Common dependency lock differs from release.json")


def frontend_snapshot(source, destination, patch):
    """Materialize the exact frontend from git objects, independent of the operator's working tree."""
    names = ["src", "public", "index.html", "package.json", "package-lock.json", "tsconfig.json"]
    data = subprocess.check_output(["git", "-C", str(source), "archive", "--format=zip",
                                    INFO["syfraRevision"], "--", *names])
    with zipfile.ZipFile(BytesIO(data)) as archive:
        archive.extractall(destination)
    if digest((destination / "package-lock.json").read_bytes()) != INFO["syfraPackageLockSha256"]:
        raise ValueError("Pinned common source has an unexpected dependency lock")
    if digest(patch.read_bytes().replace(b"\r\n", b"\n")) != INFO["terminalPatchSha256"]:
        raise ValueError("Unexpected common frontend patch")
    # A separate Git directory keeps apply anchored here even when the snapshot
    # lives under the common checkout to resolve its installed node_modules.
    run("git", "init", "--quiet", cwd=destination)
    subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=error", "-"],
                   input=patch.read_bytes().replace(b"\r\n", b"\n"), cwd=destination, check=True)


def package(bundle, runtime, target):
    # Copy only the reviewed runtime inventory; never walk a developer's home or state tree.
    inventory = (ROOT / "tools/runtime-files.txt").read_text(encoding="utf-8").splitlines()
    files = {key: ROOT / key for key in inventory}
    files["release.json"] = ROOT / "preview.json"
    assets = (bundle / "dist").rglob("*")
    files.update({"bundle/" + p.relative_to(bundle).as_posix(): p for p in assets if p.is_file()})
    for name in ("index.html", "monitor.js", "monitor.css"):
        files["bundle/monitor/" + name] = bundle / "monitor" / name
    for path in runtime.rglob("*.py"):
        files["runtime/" + path.relative_to(runtime).as_posix()] = path
    for name in NODE_FILES:
        files["runtime/node/" + name] = runtime / "node" / name
    files["bundle/bridges.mjs"] = bundle / "bridges.mjs"
    if "bundle/dist/index.html" not in files:
        raise ValueError("Missing terminal entry point")
    manifest = []
    with zipfile.ZipFile(target, "w") as archive:
        def entry_for(name):
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            return entry
        for name, path in sorted(files.items()):
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Missing or linked package file: {name}")
            if name == "syfra.exe":
                # The repository may contain the self-extracting distribution. Keep only its
                # verified launcher in the ZIP so repeated releases cannot nest older packages.
                core = standalone.core_bytes(path)
                archive.writestr(entry_for(name), core)
                manifest.append(f"{digest(core)}  {name}\n")
                continue
            checksum = hashlib.sha256()
            with path.open("rb") as source, archive.open(entry_for(name), "w") as dest:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    dest.write(chunk)
                    checksum.update(chunk)
            manifest.append(f"{checksum.hexdigest()}  {name}\n")
        archive.writestr(entry_for("MANIFEST.sha256"), "".join(manifest).encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--syfra-source", type=Path, default=ROOT.parent / "syfra")
    parser.add_argument("--zustmme-source", type=Path, default=None)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "artifacts")
    parser.add_argument("--node-archive", type=Path,
                        help="Use the official Windows x64 Node.zip from disk for an offline build")
    parser.add_argument("--standalone-output", type=Path,
                        help="Also write a self-contained desktop launcher to this path")
    args = parser.parse_args()
    source = args.syfra_source.resolve(strict=True)
    check_source(source)
    subprocess.run([sys.executable, "-B", str(ROOT / "tools/build_desktop.py"), "--check"], check=True)
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    name = f"syfra-windows-{INFO['version']}.zip"
    with tempfile.TemporaryDirectory(dir=out) as work:
        tmp = Path(work)
        bundle = tmp / "bundle"
        runtime = tmp / "runtime"
        prepare_node(runtime / "node", INFO["nodeVersion"], args.node_archive)
        with tempfile.TemporaryDirectory(prefix=".syfra-windows-src-", dir=source) as scratch:
            common = Path(scratch)
            frontend_snapshot(source, common, ROOT / "tools/patches/terminal.patch")
            subprocess.run(["node", str(ROOT / "terminal/build.mjs"), "--source", str(common),
                            "--out", str(bundle)], check=True)
        archive = tmp / name
        prepare_execution(source, runtime / "syfra")
        prepare_monitor(args.zustmme_source or source.parent / "zustmme", runtime / "zustmme")
        package(bundle, runtime, archive)
        with archive.open("rb") as stream:
            sha = hashlib.file_digest(stream, "sha256").hexdigest()
        sums = tmp / (name + ".sha256")
        sums.write_bytes(f"{sha}  {name}\n".encode("ascii"))
        archive.replace(out / name)
        sums.replace(out / sums.name)
    if args.standalone_output:
        standalone.pack(ROOT / "syfra.exe", out / name, args.standalone_output.resolve())
    print(f"{out / name}\nSHA-256 {sha}")


if __name__ == "__main__":
    main()
