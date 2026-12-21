"""Prepare a reviewed release in a disposable clone. No push, deployment or account access."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from sources import PROJECTS, collect, git, scan, sha

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ("syfra-mac/runtime.zip", "syfra-mac/runtime.sha256")
LINUX = ("syfra", "quantinsight-lite", "zustmme", "VERSION", "LICENSE", "THIRD_PARTY_NOTICES.md")


def version(text):
    number = r"(?:0|[1-9][0-9]{0,6})"
    if not re.fullmatch(rf"{number}\.{number}\.{number}(?:-(?:alpha|beta|rc)\.{number})?", text):
        raise ValueError("Use uma versão como 0.1.0 ou 0.1.0-rc.1")
    return text


def run(cwd, *args, **opts):
    print("→", cwd.name, *args, flush=True)
    subprocess.run(args, cwd=cwd, check=True, **opts)


def head(root):
    return git(root, "rev-parse", "HEAD").decode().strip()


def clean(root):
    if git(root, "status", "--porcelain", "-z", "--untracked-files=normal"):
        raise ValueError("Preserve as alterações locais no monorepo antes de gerar uma versão.")
    return head(root)


def tracked(root):
    return sorted(set(git(root, "ls-files", "-z").decode().split("\0")) - {""})


def inspect(root, deny):
    names = tracked(root)
    if len(names) != len({k.casefold() for k in names}):
        raise ValueError("Nomes em conflito")
    for name in names:
        p = root/name
        if p.resolve() != p or not p.is_file() or (name.endswith(".zip") and name != RUNTIME[0]):
            raise ValueError(f"Entrada inválida: {name}")
        scan(name, p.read_bytes(), deny)
    for proj in PROJECTS:
        if (root/proj/"LICENSE").read_bytes() != (root/"LICENSE").read_bytes():
            raise ValueError(f"Licença divergente em {proj}")
    print(f"{len(names)} arquivos públicos conferidos", flush=True)
    return names


def checkpoint(root, message):
    if git(root, "diff", "--cached", "--name-only"):
        git(root, "-c", "user.name=SPECTRALNULL", "-c", "user.email=spectralnull@users.noreply.github.com",
            "commit", "-qm", message)


def replace_sources(root, items, release, deny):
    # This function only touches a new temporary clone of the public repository.
    managed = {n for n in tracked(root) if n.split("/")[0] in PROJECTS and n not in RUNTIME}
    wanted = {n for n in items if n.split("/")[0] in PROJECTS}
    if (managed == wanted and (root/"VERSION").read_text().strip() == release
            and all((root/k).is_file() for k in RUNTIME)
            and all((root/k).read_bytes() == data and (root/k).stat().st_mode & 0o755 == mode
                    for k, (data, mode) in items.items())):
        return False
    for repo in PROJECTS:
        if (root/repo).exists():
            shutil.rmtree(root/repo)
    for name, (data, mode) in items.items():
        target = root/name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(mode)
    (root/"VERSION").write_text(release + "\n")
    git(root, "add", "-A", "--", *PROJECTS, "VERSION", "LICENSE", "THIRD_PARTY_NOTICES.md")
    exported = {n for n in tracked(root) if n.split("/")[0] in PROJECTS}
    if exported != wanted:
        raise ValueError("O índice difere da seleção. Confira as exclusões de Git.")
    notes = root/"CHANGELOG.md"
    text = notes.read_text()
    if not any(line.startswith(f"## {release} ") or line == f"## {release}" for line in text.splitlines()):
        title, _, rest = text.partition("\n")
        count = len(git(root, "diff", "--cached", "--name-only", "-z", "--", *PROJECTS).split(b"\0")) - 1
        notes.write_text(f"{title}\n\n## {release}\n\nA preparação atualizou {count} arquivos dos componentes. "
                         f"Confira o manifesto desta versão e as validações de plataforma.\n{rest}")
        git(root, "add", "--", "CHANGELOG.md")
    inspect(root, deny)
    checkpoint(root, f"Sincroniza os fontes públicos do Syfra {release}")
    return True


def inputs_match(root, manifest):
    for project, source in manifest["sources"].items():
        if project not in PROJECTS:
            raise ValueError("Componente inesperado")
        for name, expected in source["inputs"].items():
            path = root/project/name
            if not path.resolve().is_relative_to(root/project) or sha(path.read_bytes()) != expected:
                raise ValueError(f"Fonte divergente: {project}/{name}")


def macos(root, release, sync, deny):
    mac = root/"syfra-mac"
    python = os.environ.get("SYFRA_MAC_PYTHON") or shutil.which("python3.11") or sys.executable
    run(mac, python, "-B", "tools/build.py", "--release")
    for name in RUNTIME:
        scan(name, (root/name).read_bytes(), deny)
    with ZipFile(root/RUNTIME[0]) as z:
        manifest = json.loads(z.read("manifest.json"))
        inputs_match(root, manifest)
    run(mac, python, "-B", "tools/install.py", "--verify")
    run(mac, python, "-B", "tests/contracts.py")
    run(mac, python, "-B", "tests/smoke.py")
    kit, = (mac/"dist").glob("*.zip")
    if sync:
        git(root, "add", "--", *RUNTIME)
        checkpoint(root, f"Empacota o runtime nativo do Mac para {release}")
    else:
        # The manifest in the rebuilt kit records the current Git commit.
        git(root, "restore", "--worktree", "--", *RUNTIME)
        with ZipFile(root/RUNTIME[0]) as z:
            saved = json.loads(z.read("manifest.json"))
        inputs_match(root, saved)
        if saved["files"] != manifest["files"]:
            raise ValueError("O runtime versionado está desatualizado. Revise os fontes e a versão do Node.")
    return kit, manifest


def windows(root):
    win = root/"syfra-windows"
    run(win, "./deployment/build-windows.sh")
    run(win, sys.executable, "-B", "deployment/release.py", "verify")
    out = win/"artifacts/syfra-windows"/json.loads((win/"release.json").read_bytes())["version"]
    sha256, name = (out/"SHA256SUMS").read_text().split()
    kit = out/name
    if sha(kit.read_bytes()) != sha256:
        raise ValueError("O ZIP Windows mudou depois do teste")
    with ZipFile(kit) as z:
        m = json.loads(z.read("manifest.json"))
    return kit, m


def source_zip(root, names, dest, prefix):
    with ZipFile(dest, "x", ZIP_DEFLATED) as z:
        for name in names:
            p = root/name
            info = ZipInfo(prefix + "/" + name)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | (0o755 if p.stat().st_mode & 0o111 else 0o644)) << 16
            z.writestr(info, p.read_bytes(), compress_type=ZIP_DEFLATED)
    with ZipFile(dest) as z:
        for name in names:
            if z.read(prefix + "/" + name) != (root/name).read_bytes():
                raise ValueError(f"Arquivo divergente: {name}")


def prepare(root, out, release, sync, deny):
    syfra = root/"syfra"
    os.environ.update(QUANTINSIGHT_ROOT=str(root/"quantinsight-lite"),
                      PYTHONPATH=str(root/"quantinsight-lite/src"),
                      SYFRA_STRATEGY_RUNTIME_DIR=str(root/"zustmme"),
                      PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    run(syfra, "npm", "ci", "--no-audit", "--no-fund", "--prefer-offline")
    run(syfra, "npm", "run", "validate", "--", "plan", "--base", "HEAD")
    run(syfra, "npm", "run", "build")
    run(syfra, "npm", "test")
    mac, m = macos(root, release, sync, deny)
    revision = clean(root)
    win, w = windows(root)
    for project, data in m["sources"].items():
        a = data["inputs"]
        b = w["sources"]["quantinsight" if project == "quantinsight-lite" else project]["inputs"]
        common = a.keys() & b.keys()
        if not common or any(a[k] != b[k] for k in common):
            raise ValueError(f"Fontes incompatíveis em {project}")
        print(project, len(common), "insumos comuns verificados")
    run(root, sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests")
    names = inspect(root, deny)
    if clean(root) != revision:
        raise ValueError("Revisão alterada durante o build")
    out.mkdir()
    stem = "syfra-" + release
    linux = [k for k in names if k.split("/")[0] in LINUX]
    source_zip(root, names, out/f"syfra-sources-{release}.zip", stem)
    source_zip(root, linux, out/f"syfra-linux-{release}.zip", stem)
    for kit, platform in ((mac, "macos"), (win, "windows-x64")):
        target = out/f"syfra-{platform}-{release}.zip"
        shutil.copyfile(kit, target)
        scan(target.name, target.read_bytes(), deny)
    # The shared validator dispatches Windows checks by file name and verifies
    # the archive against this exact checkout. Check the exported copy too.
    evidence = json.loads(subprocess.check_output(
        [sys.executable, "-B", "-m", "validation", "run", "--base", "HEAD", "--fresh",
         "--json", "--archive", out/f"syfra-windows-x64-{release}.zip"], cwd=syfra))
    if evidence["verdict"]["technical"] != "pass" or not any(
            r["check"] == "distribution" and r["status"] == "pass" for r in evidence["results"]):
        raise ValueError("A cópia Windows não passou na validação de distribuição")
    with ZipFile(mac) as kit:
        mac_hash = sha(kit.read("syfra-mac/runtime.zip"))
    record = dict(schema=1, version=release, commit=revision, files=len(names),
                  windowsReleaseId=w["releaseId"], windowsVersion=w["version"],
                  macRuntimeSha256=mac_hash,
                  macEngine=m["engine"]["version"], windowsEngine=w["runtime"]["algomaker"],
                  validation="Linux, simulated services", nativeInstallation="pending", authorization="none",
                  windowsVerification=evidence["resultHash"],
                  packages={p.name:sha(p.read_bytes()) for p in sorted(out.glob("*.zip"))})
    (out/"release.json").write_text(json.dumps(record, indent=2, sort_keys=True)+"\n")
    lines = [f"{sha(p.read_bytes())}  {p.name}\n" for p in sorted(out.iterdir())]
    (out/"SHA256SUMS").write_text("".join(lines))
    run(out, "sha256sum", "-c", "SHA256SUMS")
    return revision, w["releaseId"]


def main():
    parser = argparse.ArgumentParser(description="Prepara o Syfra localmente, sem push nem deploy.")
    parser.add_argument("--version", help="versão do conjunto, por exemplo 0.1.0-rc.1")
    parser.add_argument("--sync-from", type=Path, help="pasta que contém as cinco origens privadas")
    parser.add_argument("--check", action="store_true", help="confere os arquivos sem preparar a versão")
    args = parser.parse_args()
    current = version((ROOT/"VERSION").read_text().strip())
    release = version(args.version or current)
    workspace = args.sync_from.resolve() if args.sync_from else None
    if not workspace and current != release:
        raise ValueError("Confira VERSION antes de recompilar o monorepo")
    deny = ()
    if path := os.environ.get("SYFRA_RELEASE_DENY_FILE"):
        deny = tuple(x.lower() for x in Path(path).read_bytes().splitlines() if x.strip())
    items = collect(workspace, deny) if workspace else None
    if args.check:
        if items:
            print(len(items), "arquivos selecionados, incluindo avisos e licença da raiz.")
        else:
            inspect(ROOT, deny)
        return
    old = clean(ROOT)
    dest = ROOT/"dist"/("v" + release)
    dest.mkdir(parents=True, exist_ok=True)
    with (TemporaryDirectory(prefix="syfra-build-") as workspace_dir,
          TemporaryDirectory(dir=dest, prefix=".preparacao-") as tmp):
        stage, out = Path(workspace_dir)/"repo", Path(tmp)/"packages"
        run(ROOT, "git", "clone", "-q", "--no-hardlinks", "--single-branch", "--no-tags", ROOT, stage)
        changed = False
        if items:
            changed = replace_sources(stage, items, release, deny)
            if "SYFRA_NODE_ARCHIVE" not in os.environ:
                node = runpy.run_path(str(stage/"syfra-windows/tools/windows_node.py"))
                cache = workspace/"syfra-windows/artifacts/cache"/node["ARCHIVE_SHA256"]
                if cache.is_file():
                    os.environ["SYFRA_NODE_ARCHIVE"] = str(cache)
        revision, rid = prepare(stage, out, release, changed, deny)
        if items and collect(workspace, deny) != items:
            raise ValueError("Origem modificada. Repita a preparação com os fontes estáveis.")
        if clean(ROOT) != old or (dest/rid).exists():
            raise ValueError("Destino modificado durante o build")
        if items and revision != old:
            git(ROOT, "fetch", "--no-tags", str(stage), "HEAD")
            git(ROOT, "merge", "--ff-only", revision)
        out.rename(dest/rid)
        print("Pacotes em", dest/rid, "\nCommit local", revision)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Preparação interrompida. {exc}")
