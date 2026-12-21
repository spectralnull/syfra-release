"""Build on Linux or macOS without loading environment files, accounts, wheels or operator data."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

if __package__:
    from .adapt import adapt
else:
    from adapt import adapt

HERE = Path(__file__).resolve().parents[1]
ENGINE = json.loads((HERE / "engine.json").read_bytes())
NOTICES = {
    "syfra": {"LICENSE", "THIRD_PARTY_NOTICES.md"},
    "quantinsight-lite": {"LICENSE", "NOTICE.md", "LICENSES/MPL-2.0.txt"},
    "zustmme": {"LICENSE", "NOTICE.md"},
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def command(repo, *args):
    return subprocess.check_output(args, cwd=repo).decode().strip()


def selected(project, path):
    name = str(path)
    if any(part.startswith(".") or part in {"tests","__pycache__","node_modules","fixtures"} for part in path.parts):
        return False
    if path.name.startswith("test_") or ".test." in path.name:
        return False
    if name in NOTICES.get(project, ()):
        return True
    if project == "syfra":
        return ((path.parts[0] in ("execution", "research", "diagnostics") and path.suffix == ".py") or
                name in {"research/stock_reference.json", "research/start_worker.sh", "research/sweep_validation/ticks.json"})
    if project == "zustmme":
        return name == "ops/start-worker.sh" or (path.suffix == ".py" and
            (len(path.parts) == 1 and name != "dashboard.py" or path.parts[0] in {"ops", "monitor", "factory"}))
    return (name in {"pyproject.toml", "scripts/occ_ema_example.py", "scripts/bybit_algomaker_history.py"}
            or name.startswith("src/quantinsight/") and path.suffix == ".py")


def frontend(p):
    if any(part.startswith(".") for part in p.parts):
        return False
    if str(p) in ("index.html", "package.json", "package-lock.json", "tsconfig.json"):
        return True
    if str(p) == "docs/exemplos/paper-bybit-v6a-cripto-acoes-2000-usdt.txt":
        return True
    if p.parts[0] == "public":
        return p.suffix in (".ttf", ".png", ".svg", ".woff2", ".webp") or str(p) == "public/fonts/LICENSE"
    return p.parts[0] == "src" and p.suffix in (".css", ".ts", ".tsx") and ".test." not in p.name


def snapshot(repo, name, out, ui):
    inputs = {}
    head = command(repo, "git", "rev-parse", "HEAD")
    if command(repo, "git", "ls-files", "--unmerged"):
        raise ValueError(f"Conflito de fontes em {name}")
    tracked = set(command(repo, "git", "ls-files", "-z").split("\0"))
    deleted = set(command(repo, "git", "ls-files", "--deleted", "-z").split("\0"))
    # Each project's required notices travel with its sources, even before commit.
    entries = (tracked - deleted - {""}) | NOTICES[name]
    for entry in sorted(entries):
        path = Path(entry)
        web = name == "syfra" and frontend(path)
        if not web and not selected(name, path):
            continue
        src = repo / path
        if src.is_symlink() or src.resolve() != src or not src.is_file():
            raise ValueError(f"Arquivo ausente ou symlink em {name}/{entry}")
        dest = ui / path if web else out / name / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = src.read_bytes()
        dest.write_bytes(data)
        inputs[entry] = digest(data)
    return {"commit":head, "inputs":inputs}


def archive(target, items):
    with ZipFile(target, "w", compression=ZIP_DEFLATED) as z:
        for name, data in sorted(items.items()):
            rec = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            rec.create_system = 3
            rec.external_attr = (0o100755 if name.endswith((".command",".sh")) else 0o100644) << 16
            z.writestr(rec, data, compress_type=ZIP_DEFLATED, compresslevel=9)


def build(syfra):
    sources = {name: (syfra.parent/name).resolve() for name in ("zustmme", "quantinsight-lite")}
    sources["syfra"] = syfra
    with tempfile.TemporaryDirectory() as temp:
        dest = Path(temp).resolve()
        out, ui = dest / "runtime", dest / "ui"
        manifest = {name: snapshot(repo, name, out, ui) for name, repo in sources.items()}
        qi = out / "quantinsight-lite"
        if b'__edition__ = "lite"' not in (qi/"src/quantinsight/__init__.py").read_bytes():
            raise ValueError("QuantInsight Lite ausente")
        expected = json.loads((ui/"package-lock.json").read_bytes())["packages"]
        for pkg in ("vite","esbuild","react","react-dom","react-icons","@vitejs/plugin-react"):
            actual = json.loads((syfra/"node_modules"/pkg/"package.json").read_bytes())
            if expected["node_modules/"+pkg]["version"] != actual["version"]:
                raise ValueError(f"Atualize {pkg} com npm ci no syfra")
        # esbuild emits source labels relative to the working directory. Give both adapters stable names.
        (dest/"app").mkdir()
        for module in ("session.mjs","server.mjs"):
            shutil.copyfile(HERE/"app"/module, dest/"app"/module)
        (ui/"node_modules").symlink_to(syfra/"node_modules", target_is_directory=True)
        env = {"PATH":os.environ["PATH"], "HOME":str(dest), "LANG":"en_US.UTF-8", "NODE_ENV":"production"}
        subprocess.run(["node", HERE/"tools/web.mjs", ui, out], cwd=ui, env=env, check=True)
        if b"/proc/self/net/tcp" in (out/"server.mjs").read_bytes():
            raise ValueError("O servidor ainda usa autenticação de Linux.")
        for p in (HERE/"syfra_mac").glob("*.py"):
            (out/"syfra_mac").mkdir(exist_ok=True)
            shutil.copyfile(p, out/"syfra_mac"/p.name)
        shutil.copyfile(HERE/"LICENSE", out/"syfra_mac/LICENSE")
        adapt(out, ENGINE["version"])
        files = {str(p.relative_to(out)):p.read_bytes() for p in out.rglob("*") if p.is_file()}
        for name, data in files.items():
            if any(prefix in data for prefix in (bytes(str(dest), "utf-8"),bytes(str(HERE), "utf-8"),bytes(str(syfra), "utf-8"))):
                raise ValueError(f"Caminho de build no pacote: {name}")
        evidence = {"format":1, "engine":ENGINE, "sources":manifest, "node":command(ui,"node","--version"),
                    "files":{name:digest(data) for name,data in files.items()}}
        files["manifest.json"] = json.dumps(evidence, sort_keys=True, ensure_ascii=False).encode()
        archive(dest/"runtime.zip",files)
        data = (dest/"runtime.zip").read_bytes()
        (HERE/"runtime.zip").write_bytes(data)
        (HERE/"runtime.sha256").write_text(digest(data)+"  runtime.zip\n")
        print(f"{len(files)} arquivos, SHA-256 {digest(data)}")
        print(" · ".join(k+" "+v["commit"][:12] for k,v in manifest.items()))


def distribute():
    out = HERE / "dist"
    out.mkdir(exist_ok=True)
    names = ("Instalar.command","Conectar Codex.command","README.md","LICENSE","engine.json","runtime.zip",
             "runtime.sha256","tools/install.py","app/Syfra.swift","requirements-arm64.txt","requirements-x86_64.txt")
    items = {"syfra-mac/"+name:(HERE/name).read_bytes() for name in names}
    with ZipFile(HERE/"runtime.zip") as runtime:
        items["syfra-mac/THIRD_PARTY_NOTICES.md"] = runtime.read("syfra/THIRD_PARTY_NOTICES.md")
    version = digest(b"".join(items.values()))[:12]
    target = out / f"Syfra-mac-{version}.zip"
    archive(target, items)
    sha = digest(target.read_bytes())
    target.with_suffix(".sha256").write_text(sha+"  "+target.name+"\n")
    print(target.name,sha)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--syfra", type=Path, default=HERE.parent/"syfra")
    parser.add_argument("--release", action="store_true")
    args = parser.parse_args()
    build(args.syfra.resolve())
    if args.release:
        distribute()
