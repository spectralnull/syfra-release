"""Unpack a versioned release. Only its own installer writes the app bundle."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from zipfile import ZipFile

HERE = Path(__file__).resolve().parents[1]
BASE = Path.home() / "Library/Application Support/Syfra"
BUNDLE = Path.home() / "Applications/Syfra.app"
ID = "com.spectralnull.syfra"
ENGINE = json.loads((HERE/"engine.json").read_bytes())


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(*args, **options):
    return subprocess.run(list(map(str, args)), check=True, **options)


def check_wheel(path):
    if sha(path.read_bytes()) != ENGINE["sha256"]:
        raise ValueError("O hash SHA-256 do arquivo do AlgoMaker diverge do catálogo.")
    with ZipFile(path) as package:
        binaries = [p for p in package.namelist() if p.endswith((".so", ".dylib"))]
        if not binaries:
            raise ValueError("Faltam os módulos nativos do motor.")
        for name in binaries:
            data = package.read(name)
            magic, n = struct.unpack_from(">II", data)
            if magic != 0xcafebabe or n != 2 or {struct.unpack_from(">I",data,8+20*i)[0] for i in range(n)} != {0x1000007,0x100000c}:
                raise ValueError("O motor não corresponde ao wheel universal2.")
        return len(binaries)


def unpack(out):
    z = HERE / "runtime.zip"
    if sha(z.read_bytes()) != (HERE/"runtime.sha256").read_text().split()[0]:
        raise ValueError("O SHA-256 do runtime mudou. Baixe o kit íntegro.")
    with ZipFile(z) as package:
        doc = json.loads(package.read("manifest.json"))
        entries = doc["files"]
        if (doc["format"] != 1 or doc["engine"] != ENGINE or
                set(package.namelist()) != set(entries) | {"manifest.json"} or
                len({s.casefold() for s in package.namelist()}) != len(entries)+1):
            raise ValueError("Manifesto incompatível.")
        for name, digest in entries.items():
            path = PurePosixPath(name)
            if (path.is_absolute() or ".." in path.parts or str(path) != name or
                    path.parts[0] not in ("syfra","zustmme","web","server.mjs","quantinsight-lite","syfra_mac")):
                raise ValueError("Caminho inválido no pacote.")
            data = package.read(name)
            if sha(data) != digest:
                raise ValueError("Arquivo divergente no runtime.")
            target = out / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as f:
                f.write(data)
            if name in ("syfra/research/start_worker.sh","zustmme/ops/start-worker.sh"):
                target.chmod(0o700)
        (out / "manifest.json").write_bytes(package.read("manifest.json"))
    return doc


def version(arch):
    inputs = ("runtime.zip", "engine.json", "tools/install.py", "app/Syfra.swift", "requirements-"+arch+".txt")
    return sha(b"".join((HERE/f).read_bytes() for f in inputs))[:16]


def preflight():
    if sys.platform != "darwin" or os.getuid() == 0 or int(platform.mac_ver()[0].split(".")[0]) < 13:
        raise ValueError("Instale como usuário no macOS 13 ou superior.")
    if sys.version_info[:2] != (3,11):
        raise ValueError("O AlgoMaker requer Python 3.11.")
    arch = platform.machine()
    translated = subprocess.run(["/usr/sbin/sysctl","-in","sysctl.proc_translated"], capture_output=True)
    node = shutil.which("node")
    if not node or arch not in ("arm64", "x86_64") or translated.stdout.strip() == b"1":
        raise ValueError("Use Node e Python nativos da arquitetura deste Mac.")
    info = run(node, "-p", "JSON.stringify([process.versions.node,process.arch])", capture_output=True)
    node_version, target = json.loads(info.stdout)
    if tuple(map(int, node_version.split("."))) < (22,12,0) or target != {"arm64":"arm64","x86_64":"x64"}[arch]:
        raise ValueError("Use Node.js nativo 22.12 ou superior.")
    return arch, node


def dependencies(release, arch, cache):
    python = release / "venv/bin/python3"
    run(sys.executable, "-I", "-m", "venv", release/"venv")
    wheel = cache / ENGINE["wheel"]
    if not wheel.exists():
        tmp = wheel.with_suffix(".download")
        run("/usr/bin/curl","--fail","--silent","--show-error","--location","--retry","2",
            "--proto","=https","--proto-redir","=https","--output",tmp,ENGINE["url"])
        check_wheel(tmp)
        os.replace(tmp, wheel)
    check_wheel(wheel)
    pip = [python,"-I","-m","pip","--isolated","--disable-pip-version-check"]
    run(*pip,"install","--only-binary=:all:","--require-hashes","-r",HERE/("requirements-"+arch+".txt"))
    run(*pip,"install","--no-index","--no-deps",wheel)
    run(*pip,"check")
    run(python, "-E","-s","-B","-m","syfra_mac.check",cwd=release/"runtime")
    return python


def bundle(app, arch, ident, source):
    contents = app / "Contents"
    exe = contents / "MacOS/Syfra"
    res = contents / "Resources"
    exe.parent.mkdir(parents=True)
    res.mkdir()
    props = dict(CFBundleExecutable="Syfra",CFBundleName="Syfra",CFBundleIdentifier=ID,CFBundlePackageType="APPL",
                 CFBundleShortVersionString="0.1.0",CFBundleVersion="1",CFBundleIconFile="Syfra.icns",
                 LSMinimumSystemVersion="13.0",NSHighResolutionCapable=True,SyfraRelease=ident,
                 NSAppTransportSecurity={"NSAllowsLocalNetworking":True},
                 NSHumanReadableCopyright="Syfra · SpectralNull")
    (contents/"Info.plist").write_bytes(plistlib.dumps(props))
    run("/usr/bin/xcrun","swiftc","-swift-version","5","-O","-target",arch+"-apple-macosx13.0",
        "-framework","WebKit","-framework","AppKit",HERE/"app/Syfra.swift","-o",exe)
    with tempfile.TemporaryDirectory() as tmp:
        icons = Path(tmp)/"Syfra.iconset"
        icons.mkdir()
        for size in (16,32,128,256,512):
            for scale, suffix in ((1,""),(2,"@2x")):
                run("/usr/bin/sips","-z",size*scale,size*scale,source,"--out",
                    icons/f"icon_{size}x{size}{suffix}.png", stdout=subprocess.DEVNULL)
        run("/usr/bin/iconutil","-c","icns",icons,"-o",res/"Syfra.icns")
    run("/usr/bin/codesign","--force","--sign","-",app)
    run("/usr/bin/codesign","--verify","--strict",app)


def old_release():
    if BUNDLE.is_symlink():
        raise ValueError("O caminho do aplicativo é um link simbólico.")
    if BUNDLE.exists():
        doc = plistlib.loads((BUNDLE/"Contents/Info.plist").read_bytes())
        value = doc.get("SyfraRelease","")
        if doc.get("CFBundleIdentifier") != ID or not re.fullmatch("[0-9a-f]{16}", value):
            raise ValueError("Outro aplicativo usa o nome Syfra.app.")
        return BASE / "releases" / value
    return None


def switch(old, candidate):
    if old:
        # Stop only the panel and unloaded jobs after an explicit power-off in the old installation.
        backup = old/"Syfra.app"
        if backup.exists():
            raise ValueError("Já há uma cópia anterior nesta versão. Confira a instalação.")
        run(old/"venv/bin/python3","-E","-s","-B","-m","syfra_mac.upgrade",cwd=old/"runtime")
        BUNDLE.rename(backup)
    try:
        candidate.rename(BUNDLE)
    except OSError:
        if old:
            backup.rename(BUNDLE)
        raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify",action="store_true",help="Conferir o pacote sem instalar")
    parser.add_argument("--wheel",type=Path,help="Conferir uma cópia local do wheel junto com --verify")
    parser.add_argument("--no-open",action="store_true")
    parser.add_argument("--restore",metavar="ID", help="Restaurar uma versão instalada e já verificada")
    args = parser.parse_args()
    if args.verify:
        with tempfile.TemporaryDirectory() as tmp:
            doc = unpack(Path(tmp))
            print("Runtime íntegro",len(doc["files"]), "arquivos, AlgoMaker",doc["engine"]["version"])
            if args.wheel:
                print("Módulos universal2 verificados",check_wheel(args.wheel))
        return
    os.umask(0o077)
    arch,node = preflight()
    ident = version(arch)
    for path in (BASE, BASE/"releases",BASE/"cache",BASE/"state",BASE/"config",BASE/"logs",BASE/"bin",BASE/"agents"):
        path.mkdir(exist_ok=True,parents=True,mode=0o700)
        if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
            raise ValueError(f"Confira o dono e a permissão 700 de {path}")
    with (BASE/"install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        old = old_release()
        release = BASE/"releases"/ident
        if args.restore:
            if not re.fullmatch("[0-9a-f]{16}",args.restore):
                raise ValueError("Identificador inválido.")
            target = BASE/"releases"/args.restore
            previous = target/"Syfra.app"
            if (not old or old == target or not previous.is_dir() or previous.is_symlink()
                    or json.loads((target/"install.json").read_bytes())["arch"] != arch):
                raise ValueError("Versão anterior indisponível.")
            run("/usr/bin/codesign","--verify","--strict",previous)
            if plistlib.loads((previous/"Contents/Info.plist").read_bytes()).get("SyfraRelease") != args.restore:
                raise ValueError("Aplicativo e versão divergentes.")
            switch(old,previous)
        elif old != release:
            if release.exists():
                raise ValueError("Já existe uma instalação desta revisão. Use a restauração descrita no README.")
            release.mkdir()
            try:
                unpack(release/"runtime")
                (release/"install.json").write_text(json.dumps({"node":node,"arch":arch}))
                dependencies(release,arch,BASE/"cache")
                BUNDLE.parent.mkdir(parents=True,exist_ok=True)
                with tempfile.TemporaryDirectory(dir=BUNDLE.parent) as dest:
                    candidate = Path(dest)/"Syfra.app"
                    bundle(candidate,arch,ident,release/"runtime/web/Silver serpent emblem on transparent background.png")
                    switch(old,candidate)
            except BaseException:
                if not BUNDLE.exists() or old_release() != release:
                    shutil.rmtree(release)
                raise
        live = BASE/"state/live"
        live.mkdir(parents=True,exist_ok=True, mode=0o700)
        if live.is_symlink() or live.stat().st_uid != os.getuid() or live.stat().st_mode & 0o077:
            raise ValueError("O diretório de execução deve ser privado.")
        if not (live/"control.token").exists():
            import secrets
            with (live/"control.token").open("x") as f:
                f.write(secrets.token_urlsafe(48)+"\n")
    print("Syfra instalado em",BUNDLE)
    if not args.no_open:
        run("/usr/bin/open",BUNDLE)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Instalação interrompida. {error}")
