"""Check the native release against the effective Git worktrees without extracting it."""
import hashlib
import json
from pathlib import Path
import re
import stat
import subprocess
import zipfile

from .sources import QI, QI_SCRIPTS, ROOT, WORKER, digest, safe, unique

RUNTIME_NOTICES = {
    "quantinsight": {"LICENSE", "NOTICE.md", "LICENSES/MPL-2.0.txt"},
    "zustmme": {"LICENSE", "NOTICE.md"},
}
REQUIRED = {
    "LICENSE", "THIRD_PARTY_NOTICES.md", "runtime/syfra/LICENSE",
    *(f"runtime/{project}/{path}" for project, files in RUNTIME_NOTICES.items() for path in files),
    "runtime/quantinsight/src/quantinsight/indicators/market_structure_shift/engine.py",
    "runtime/syfra/research/stock_reference.json", "runtime/syfra/research/sweep_validation/ticks.json",
    "bundle/dist/index.html", "bundle/server.mjs", "runtime/node/node.exe", "runtime/node/LICENSE",
    "runtime/syfra/research/service.py", "runtime/syfra/execution/strategy_health.py",
    "runtime/syfra/execution/notifications.py", "runtime/syfra/execution/notification_events.py",
    "runtime/syfra/execution/roi_protection.py", "runtime/syfra/research/roi_terms.py",
    "runtime/zustmme/exit_policy.py", "runtime/syfra/execution/system_context.py",
    "runtime/syfra/execution/health_service.py", "runtime/syfra/execution/observe.py",
    "runtime/syfra/execution/shadow_portfolio.py", "runtime/syfra/diagnostics/collect.py",
    "runtime/syfra/research/destination.py", "runtime/syfra/research/replay_history.py", "runtime/zustmme/destination_replay.py",
    "runtime/zustmme/factory/execution_replay.py", "runtime/zustmme/factory/campaign.py", "runtime/zustmme/monitor/paper.py",
    "runtime/quantinsight/src/quantinsight/structure_flow/bybit_factory.py",
    *("runtime/quantinsight/" + name for name in QI_SCRIPTS),
    "deployment/service/supervisor.py", "deployment/service/Service.cs", "deployment/requirements.lock",
    "deployment/windows/deploy.ps1", "engine/windows_locks.py", "engine/probe.py", "release.json",
}
NODE = "14c768f33959dd5678c37be4d8c31784f6821dedd3b7fe49831858d6d1345623"
CONTRACT_TESTS = {"execution/tests/test_" + name + ".py" for name in (
    "strategy_health", "shadow_portfolio", "replay", "engine", "venues", "sweep_bracket",
    "net_paper", "entry_window", "bybit_manual_chase", "bingx_sweep_transport", "observe", "capital", "notifications",
    "account_monitors", "bybit_monitor_market", "allocation", "bingx_monitor_protection", "bingx_sweep_flow", "monitor_methods",
    "roi_protection", "bingx_recovery",
)}
ADAPTED = {
    "syfra": {"research/" + name + ".py" for name in (
        "controller", "backtest_leverage", "leverage_worker", "account_runtime", "power", "official_motor", "service", "interpreter",
        "agent_settings", "databank_factory", "alg_contract", "alg_factory", "legacy_campaigns"
    )} | {"diagnostics/collect.py", "execution/health_capture.py", "execution/bingx_permissions.py",
          "execution/health_service.py", "execution/observe.py", "execution/system_context.py",
          "execution/catalog.py", "execution/venues.py", "execution/factory_start.py", "execution/service_scope.py"},
    "zustmme": {"ops/cpu_list.py", "ops/control.py", "ops/control_state.py", "factory/market.py",
                "factory/campaign.py", "monitor/paper.py"},
}


def expected_members(key, inputs):
    for name, checksum in inputs.items():
        if key == "syfraWindows":
            if name.startswith(("engine/", "deployment/service/", "deployment/windows/")) or name in (
                    "LICENSE", "release.json", "deployment/requirements.lock"):
                yield name, checksum
        elif key == "syfra" and name == "THIRD_PARTY_NOTICES.md":
            yield name, checksum
        elif key != "syfra" or name == "LICENSE" or name.startswith(("research/", "execution/", "diagnostics/", "validation/")):
            yield "runtime/" + key + "/" + name, None if name in ADAPTED.get(key, ()) else checksum


def verify_source(root, key, source):
    def git(*args):
        return subprocess.check_output(["git", "--no-optional-locks", "-C", root, *args],
                                       timeout=20, stderr=subprocess.DEVNULL).decode()

    names = git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
    current = {n for n in names if product_input(key, n) and (root / n).exists()}
    inputs = source["inputs"]
    if (not inputs or current != inputs.keys() or digest(inputs) != source["contentSha256"]
            or git("rev-parse", "HEAD").strip() != source["revision"] or git("ls-files", "--unmerged")):
        raise ValueError("Identidade de fonte incorreta")
    for name, sha in inputs.items():
        item = root / name
        if (item.resolve() != item or not item.is_file() or hashlib.sha256(item.read_bytes()).hexdigest() != sha):
            raise ValueError("Fonte alterada. Gere outro ZIP Windows")


def valid_name(name):
    return bool(re.fullmatch(r'[a-zA-Z0-9_ @+./-]+', name) and safe(name)
                and all(p and not p.endswith((".", " ")) and not re.match(
                    r"(con|nul|aux|prn|com[0-9]|lpt[0-9])(\.|$)", p, re.I) for p in name.split("/"))
                and not re.search(r"(^|/)(accounts\.json|configs\.md|node_modules|__pycache__|venv)(/|$)"
                                  r"|\.(db|sqlite.*|pem|pfx|env|key|token|whl)$", name, re.I))


def inspect_archive(path):
    roots = {"syfra": ROOT, "zustmme": WORKER, "quantinsight": QI, "syfraWindows": ROOT.parent / "syfra-windows"}
    with zipfile.ZipFile(path) as archive:
        items = archive.infolist()
        if (len(items) > 8000 or sum(i.file_size for i in items) > 384 << 20
                or len({i.filename.casefold() for i in items}) != len(items)
                or any(not valid_name(i.filename) or stat.S_ISLNK(i.external_attr >> 16) for i in items)
                or archive.getinfo("manifest.json").file_size > 2 << 20):
            raise ValueError("Inventário Windows inválido")
        manifest = json.loads(archive.read("manifest.json"), object_pairs_hook=unique)
        files = manifest["files"]
        if (manifest["product"] != "syfra-windows" or manifest["platform"] != "win-x64"
                or set(manifest["sources"]) != roots.keys() or not REQUIRED <= files.keys()
                or set(archive.namelist()) != {*files, "manifest.json"} or "manifest.json" in files
                or files["runtime/node/node.exe"] != NODE
                or manifest["backendSha256"] != digest({k: v for k, v in files.items() if not k.startswith("bundle/dist/")})):
            raise ValueError("Pacote Windows incompleto ou incompatível")
        for name, expected in files.items():
            with archive.open(name) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    raise ValueError("Bytes divergentes no ZIP Windows")
        allowed = {"bundle/server.mjs", "runtime/node/node.exe", "runtime/node/LICENSE", "runtime/zustmme/ops/state_io.py"}
        for key, source in manifest["sources"].items():
            verify_source(roots[key], key, source)
            for name, checksum in expected_members(key, source["inputs"]):
                if name not in files or checksum and files[name] != checksum:
                    raise ValueError("Arquivo de produto ausente ou divergente")
                allowed.add(name)
        if any(not n.startswith("bundle/dist/") or Path(n).suffix.lower() not in
               {".html", ".js", ".css", ".svg", ".ttf", ".woff2", ".png"} and Path(n).name != "LICENSE"
               for n in files.keys() - allowed):
            raise ValueError("Arquivo sem origem no pacote Windows")
        return manifest


def product_input(key, name):
    """One allowlist for build and independent verification. No checkout globbing of state."""
    if not valid_name(name):
        return False
    if name in RUNTIME_NOTICES.get(key, ()):
        return True
    p = Path(name)
    top = p.parts[0]
    code = p.suffix == ".py" and "tests" not in p.parts and not p.name.startswith("test_")
    if key == "syfra":
        return (name in CONTRACT_TESTS or name in {"package.json", "package-lock.json", "index.html", "tsconfig.json", "vite.config.ts",
                         "LICENSE", "THIRD_PARTY_NOTICES.md", "research/stock_reference.json", "research/sweep_validation/ticks.json",
                         "docs/exemplos/paper-bybit-v6a-cripto-acoes-2000-usdt.txt",
                         "execution/requirements.txt", "validation/schema.json", "validation/registry.json"}
                or (top == "src" and p.suffix in {".ts", ".tsx", ".css"})
                or (top == "public" and (p.suffix in {".png", ".ttf", ".svg", ".woff2"} or p.name == "LICENSE"))
                or (code and top in {"execution", "research", "diagnostics", "validation"}))
    if key == "zustmme":
        return code and (len(p.parts) == 1 or top in {"ops", "monitor", "factory"}) or name == "ops/requirements-occ.txt"
    if key == "quantinsight":
        return name == "pyproject.toml" or name in QI_SCRIPTS or name.startswith("src/quantinsight/") and code
    return key == "syfraWindows" and (
        name in {"LICENSE", "release.json", "deployment/BingxAccount.tsx", "tools/windows_node.py", "tools/patches/factory-native.patch", "tools/patches/monitor-native-io.patch",
                 "engine/fixtures/linux-reference.json", "engine/fixtures/bybit_xrpusdt_kline_20261127.json.gz"}
        or (top == "deployment" and p.suffix in {".ps1", ".cs", ".py", ".mjs", ".sh", ".in", ".lock"})
        or (top == "engine" and p.name in {"probe.py", "replay.py", "paper_campaign.py", "monitor_control.py",
                                          "qualify_campaign.py", "windows_locks.py", "windows_private.py", "windows_job.py"}))
