"""Read only public source files and explicitly supplied, sanitized snapshots."""
import ast
from fnmatch import fnmatchcase
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
WORKER = Path(os.environ.get("SYFRA_STRATEGY_RUNTIME_DIR", ROOT.parent / "zustmme")).resolve()
QI = Path(os.getenv("QUANTINSIGHT_ROOT") or ROOT.parent / "quantinsight-lite").resolve()
QI_SCRIPTS = ("scripts/occ_ema_example.py", "scripts/bybit_algomaker_history.py")
QI_WORKER_TESTS = ("test_mss_signal", "test_sma_crossover", "test_strategy_rules",
                   "test_derivative_inputs", "test_heatmap_inputs")
QI_FIXTURES = ("bybit_crypto_universe_20261127", "bybit_ethusdt_flow_20261126", "bybit_btcusdt_v5_20261127")
EXTRA = Path(os.environ.get("QI_EXTRA_PACKAGES", ROOT.parents[1] / "OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages")).resolve()
PRIVATE = {"configs.md", "execution/accounts.json", "control.token", "execution.env"}
SECRET = re.compile(r"password|credential|secret|token|api.?key|license.?key|authorization|private.?key|webhook", re.I)
ID = re.compile(r"[a-z][a-z0-9_.-]{0,63}")


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


def unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Chave duplicada no JSON")
    return result


def read_json(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_000_000:
        raise ValueError("Entrada ausente, vinculada ou grande demais")
    obj = json.loads(path.read_bytes(), object_pairs_hook=unique)
    canonical(obj)
    return obj


def registry():
    doc = read_json(ROOT / "validation/registry.json")
    if doc["schema"] != 1:
        raise ValueError("Registro incompatível")
    return doc["components"]


def safe(path):
    return (path not in PRIVATE and not any(p.startswith(".") and p != ".gitignore" for p in path.split("/"))
            and not path.endswith((".pem", ".key", ".env", ".sqlite3", ".token", ".crt"))
            and not re.search(r"(^|/)(accounts(?!\.example)|credentials|auth|secrets?).*\.json$", path, re.I))


def owner(path, components):
    return next((name for name, c in components.items()
                 if any(fnmatchcase(path, pattern) for pattern in c["paths"])), None)


def git(*args):
    return subprocess.check_output(["git", "--no-optional-locks", "-C", str(ROOT), *args],
                                   timeout=15, stderr=subprocess.DEVNULL)


def references(path, data):
    if "/tests/" in path or ".test." in path or path.startswith("validation/"):
        return
    folder = posixpath.dirname(path)
    if path.endswith(".py"):
        try:
            tree = ast.parse(data)
        except SyntaxError:
            return
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                prefix = folder + "/" if node.level else ""
                module = (node.module or "").replace(".", "/")
                if module:
                    yield prefix + module + ".py"
                for alias in node.names:
                    yield prefix + posixpath.join(module, alias.name) + ".py"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    yield alias.name.replace(".", "/") + ".py"
    elif path.endswith((".ts", ".tsx")):
        for spec in re.findall(rb"""(?:from|import)\s*['"](\.[^'"]+)['"]""", data):
            name = posixpath.normpath(folder + "/" + spec.decode())
            for suffix in ("", ".ts", ".tsx", "/index.ts"):
                yield name + suffix


def installed():
    from research.databank import motor_python

    executable = Path(motor_python())
    packages = executable.parent.parent / "lib"
    engines = sorted(packages.glob("python*/site-packages/mm_engine-*.dist-info"))
    from .motor import MODULES, api_module
    modules = MODULES.keys()
    status = {}
    for mod in modules:
        present = any((d.parent / "mm_engine" / api_module(mod)).is_dir() for d in engines)
        status[mod] = {"present": present, "binding": {"backtest":"run_backtest_rpc(id)",
                       "whatif":"whatif_run_rpc(strategy_id, remove_pct)"}.get(mod),
                       "available": None if present else False, "reason": "licença, acesso e perfil não verificados" if present
                       else "módulo não localizado"}
    archive = ROOT / ".state/validacao-v6/report/checksums.csv"
    checksum = (hashlib.sha256(archive.read_bytes()).hexdigest() if archive.resolve() == archive and
                archive.is_file() and archive.stat().st_size <= 1_000_000 else None)
    return {"python": sys.version.split()[0], "motorPython": executable.is_file(), "sweepArchive": checksum,
            "motorVersions": [p.name[10:-10] for p in engines], "modules": status,
            "workerProfile": (WORKER / "research_profile.py").is_file(),
            "workerLedger": (WORKER / "factory/ledger.py").is_file(),
            "quantinsight": (QI / "src/quantinsight/structure_flow/bybit_factory.py").is_file(),
            "vitest": (ROOT / "node_modules/vitest/vitest.mjs").is_file()}


def inventory(components, base=None):
    """Git blob identities for real worktree bytes, including untracked source and mode changes."""
    previous, current, links, withheld = {}, {}, set(), []
    revision = None
    if base:
        revision = git("rev-parse", "--verify", "--end-of-options", base + "^{commit}").decode().strip()
        for row in git("ls-tree", "-rz", revision).split(b"\0"):
            if row:
                meta, path = row.split(b"\t", 1)
                mode, _, oid = meta.decode().split()
                previous[os.fsdecode(path)] = mode + ":" + oid
    # In the public distribution each project is a directory of the same Git tree.
    monorepo = (ROOT.parent / ".git").exists() and (ROOT.parent / "VERSION").is_file()
    if base or (ROOT / ".git").exists() or monorepo:
        names = set(map(os.fsdecode, git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split(b"\0")))
    else:
        names = {p.relative_to(ROOT).as_posix() for p in ROOT.iterdir() if p.is_file()}
        for directory in ("src", "research", "execution", "validation", "diagnostics", "packaging", "bin"):
            names.update(p.relative_to(ROOT).as_posix() for p in (ROOT / directory).rglob("*")
                         if p.is_file() and "__pycache__" not in p.parts)
    for path in sorted((names | previous.keys()) - {""}):
        file = ROOT / path
        if not safe(path):
            previous.pop(path, None)
            withheld.append(path)
            continue
        src = owner(path, components)
        if not src or file.resolve() != file or not file.is_file():
            if file.is_symlink() or (not src and path in names):
                current[path] = "unclassified"
            continue
        data = file.read_bytes()
        mode = "100755" if file.stat().st_mode & 0o100 else "100644"
        header = f"blob {len(data)}\0".encode()
        current[path] = mode + ":" + hashlib.sha1(header + data).hexdigest()
        for ref in references(path, data):
            target = owner(ref, components) if ref in names else None
            if target:
                links.add((path, ref))
    sources = {key: {} for key in components}
    issues = ["classificar arquivo privado sem ler conteúdo: " + p for p in withheld if base and p not in PRIVATE]
    for name, value in current.items():
        key = owner(name, components)
        if key:
            sources[key][name] = value
    for folder, label, patterns in (
        (WORKER, "@worker/", ["*.py", "factory/*.py", "monitor/*.py", "ops/*.py", "ops/start-worker.sh", "ops/requirements-occ.txt"]),
        (QI, "@qi/", ["src/quantinsight/**/*.py", *QI_SCRIPTS, "pyproject.toml"]),
    ):
        for pattern in patterns:
            for file in sorted(folder.glob(pattern)):
                if file.resolve() == file and file.is_file() and not file.name.startswith("test_"):
                    name = label + file.relative_to(folder).as_posix()
                    sources[owner(name, components)][name] = hashlib.sha256(file.read_bytes()).hexdigest()
    # A changed fixture invalidates test evidence without changing the identity of the runtime.
    for folder, label, names in (
        (WORKER, "@worker/", [name + ".py" for name in QI_WORKER_TESTS]),
        (QI, "@qi/", ["tests/fixtures/stock_perpetuals.json",
                      *(f"tests/fixtures/structure_flow/{name}.json.gz" for name in QI_FIXTURES)]),
    ):
        for name in names:
            file = folder / name
            if file.resolve() == file and file.is_file():
                sources["validation"][label + name] = hashlib.sha256(file.read_bytes()).hexdigest()
    files = {}
    if base:
        for name in sorted(previous.keys() | current.keys()):
            if previous.get(name) == current.get(name):
                continue
            files[name] = {"base": previous.get(name), "candidate": current.get(name),
                           "component": owner(name, components)}
            if not files[name]["component"] or current.get(name) == "unclassified":
                issues.append("registrar ou revisar arquivo: " + name)
            elif (name not in previous and name not in components[files[name]["component"]]["paths"]
                  and name.startswith(("src/", "execution/", "research/", "diagnostics/"))):
                issues.append("confirmar componente de arquivo novo: " + name)
    # Follow real imports at file granularity. Collapsing whole Python packages first
    # would create spurious cycles (e.g. a view consuming a single canvas component).
    reached = set(files)
    while True:
        more = {a for a, b in links if b in reached} - reached
        if not more:
            break
        reached.update(more)
    groups = {(owner(a, components), owner(b, components)) for a, b in links
              if a in reached and b in reached and owner(a, components) != owner(b, components)}
    for group, members in sources.items():
        while True:
            indirect = {b for a, b in links if a in members} - members.keys()
            if not indirect:
                break
            members.update({b: current.get(b) for b in indirect})
    installation = installed()
    sources["runtime"]["worker-environment"] = digest(installation["motorVersions"])
    sources["databank"]["motor"] = digest([installation["motorVersions"], installation["modules"]])
    for package in ("vitest", "vite", "react", "react-dom", "typescript"):
        file = ROOT / "node_modules" / package / "package.json"
        if file.resolve() == file and file.is_file():
            sources["frontend"]["installed/" + package] = digest(read_json(file))
    framework = digest({path: v for path, v in current.items()
                        if path.startswith("validation/") and path.count("/") == 1 and path.endswith(".py")})
    return {"framework": framework, "revision": revision, "files": files, "withheld": withheld, "issues": issues,
            "sources": {k: digest(v) for k, v in sources.items()}, "imports": sorted(groups), "installed": installation}


def compare_installation(info, key, previous):
    """Compare measured source identities, including sibling runtime changes outside Git."""
    info["referenceReport"] = key
    baseline = previous["plan"]["sources"]
    for name in sorted(baseline.keys() | info["sources"].keys()):
        left, right = baseline.get(name), info["sources"].get(name)
        if left != right:
            if right is None:
                info["issues"].append("componente removido do registro: " + name)
            else:
                info["files"]["@installed/" + name] = dict(component=name, base=left, candidate=right)
