#!/usr/bin/env python3
"""Build the Mac distribution from reviewed source trees; never copy a checkout wholesale."""
import argparse
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tempfile
import zipfile


KIT = "syfra-mac/"
MANIFEST = "SHA256SUMS"
ROOT_FILES = {
    "Abrir syfra.command", "Parar syfra.command", "LEIA-ME.md", "syfra.yaml",
    "guest-install.sh", "guest-start.sh", "guest-smoke.sh", "guest-gateway.mjs",
}
PROJECT = Path(__file__).resolve().parents[2]
WHEEL = "mm_engine-0.0.219-cp311-cp311-manylinux_2_35_x86_64.whl"
WHEEL_SHA = "f8e0519c2ba9680b9617b879ac5584c63b6a7a20580a229915ccf034520be603"
WHEEL_MEMBER = "payload/wheels/" + WHEEL
WHEEL_KIT = PROJECT.parents[1] / "ALGOMAKERS/artifacts/syfra-windows-2019"
DEPENDENCIES = ("react", "react-dom", "react-icons", "scheduler")
NOTICES = {f"licenses/{package}.txt" for package in (*DEPENDENCIES, "feather")}
SYFRA_STATIC = {
    "execution/roi_protection.py", "research/alg_roi.py", "research/destination.py", "research/replay_history.py", "research/roi_terms.py",
    "research/imported_campaigns.py", "research/imported_monitor.py",
    "src/execution/RoiTarget.tsx", "src/research/RoiExitFields.tsx",
    "research/alg_campaign.py", "research/alg_contract.py", "research/alg_factory.py", "research/alg_market.py",
    "research/alg_monitor.py", "research/alg_prompt.py", "research/alg_runtime.py", "execution/alg_consolidation.py",
    "src/research/DatabankPortfolio.tsx",
    "execution/strategy_health.py", "execution/observe.py", "execution/system_context.py", "execution/capital.py",
                "execution/health_capture.py", "execution/health_service.py", "execution/health_flows.py",
                "execution/shadow_study.py", "execution/health_projection.py", "execution/shadow_portfolio.py", "src/system/Health.tsx",
    "package.json", "package-lock.json", "tsconfig.json", "vite.config.ts", "index.html",
    "public/fonts/LICENSE", "public/fonts/FiraCode-Regular.ttf", "public/fonts/FiraCode-SemiBold.ttf",
    "public/Silver serpent emblem on transparent background.png",
    "public/Silver serpent syfra logo with transparent background.png", "public/syfra.svg",
    "research/whatif_terms.py", "src/research/WhatIfReport.tsx",
    "research/mining.py", "research/composition.py", "src/research/MiningReport.tsx", "src/research/miningServer.ts",
    "research/occ.py", "research/position_policy.py", "research/tests/test_occ_pipeline.py",
    "execution/requirements.txt", "research/tests/test_sma_pipeline.py",
}
WORKER_ADDITIONS = {
    "destination_replay.py", "exit_policy.py", "factory/execution_replay.py", "factory/roi_replay.py", "roi_compat.py",
    "factory/alg_replay.py", "monitor/alg_portfolio.py",
    "position_policy.py", "position_producers.py", "position_size.py", "monitor/test_position_policy.py",
    "parametric.py", "mining_compat.py", "factory/mining.py", "factory/occ_mining.py",
    "whatif.py", "whatif_compat.py", "composition_compat.py", "native_signal.py", "native_contract.py",
    "factory/native_research.py", "monitor/native_market.py",
    "occ_signal.py", "factory/occ_research.py", "factory/stop_and_reverse.py",
    "monitor/stop_and_reverse.py", "monitor/occ_market.py", "ops/requirements-occ.txt",
    "sma_crossover.py", "factory/sma_replay.py", "factory/sma_research.py",
    "factory/test_sma_research.py", "monitor/sma_market.py", "monitor/sma_paper.py", "test_strategy_rules.py",
}
QI_STATIC = {"pyproject.toml", "README.md", "scripts/bybit_algomaker_history.py",
             "scripts/occ_ema_example.py", "src/quantinsight/strategies/market_reversal.py",
             *("src/quantinsight/strategies/open_close_cross_ema/" + module + ".py"
               for module in ("__init__", "adapter", "engine", "algomaker"))}
REQUIRED = {
    *ROOT_FILES, *NOTICES, MANIFEST, WHEEL_MEMBER,
    *("payload/syfra/" + name for name in SYFRA_STATIC),
    *("payload/zustmme/" + name for name in WORKER_ADDITIONS),
    *("payload/quantinsight/" + name for name in QI_STATIC),
    "payload/syfra/src/main.tsx", "payload/syfra/research/service.py", "payload/syfra/execution/worker.py",
    "payload/zustmme/ops/start-worker.sh", "payload/zustmme/ops/control.py",
    "payload/zustmme/factory/campaign.py", "payload/zustmme/monitor/paper.py",
    "payload/quantinsight/src/quantinsight/structure_flow/bybit_factory.py",
}
MAX_ZIP = 10 * 1024 * 1024
SECRETS = re.compile(
    rb"-----BEGIN (?:RSA |OPENSSH |EC |ENCRYPTED )?PRIVATE KEY-----|"
    rb"(?:AKIA|ASIA)[A-Z0-9]{16}\b|github_pat_[A-Za-z0-9_]{30,}|gh[pousr]_[A-Za-z0-9]{36}\b|"
    rb"\bsk-(?:proj-|ant-|svcacct-)?[A-Za-z0-9_-]{32,}\b|\bxox[baprs]-[A-Za-z0-9-]{24,}\b|"
    rb"\bAIza[A-Za-z0-9_-]{35}\b|SYFRA_PRIVATE_CANARY|"
    rb"""(?i:\b(?:api[_-]?key|api[_-]?secret|secret[_-]?key|password|auth[_-]?token|access[_-]?token|license[_-]?key))"""
    rb"""["']?\s*[:=]\s*["'](?!SYFRA_[A-Z0-9_]+["'])[A-Za-z0-9+_/=.-]{16,}["']"""
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def project_file(project, name):
    p = PurePosixPath(name)
    if project == "syfra":
        if name in SYFRA_STATIC:
            return True
        if p.parts[0] == "src":
            return (p.suffix in {".tsx", ".ts", ".css"} and p.name != "testFixtures.ts"
                    and not re.search(r"\.(?:test|spec)\.", name))
        return (len(p.parts) == 2 and p.parts[0] in {"research", "execution", "diagnostics"}
                and p.suffix == ".py" and not p.name.startswith("test_"))
    if project == "zustmme":
        if name in WORKER_ADDITIONS or name == "ops/start-worker.sh":
            return True
        return (p.suffix == ".py" and not p.name.startswith("test_") and p.name != "dashboard.py"
                and (len(p.parts) == 1 or len(p.parts) == 2 and p.parts[0] in {"factory", "monitor", "ops"}))
    if project == "quantinsight":
        return name in QI_STATIC or (p.parts[:2] == ("src", "quantinsight") and p.suffix == ".py")
    return False


def validate_name(name):
    if (not re.fullmatch(r"[A-Za-z0-9_. /-]+", name)
            or any(not part or part.startswith(".") for part in name.split("/"))):
        raise ValueError("Unsafe path in package")
    if name in ROOT_FILES | NOTICES | {MANIFEST, WHEEL_MEMBER}:
        return
    parts = name.split("/", 2)
    if len(parts) != 3 or parts[0] != "payload" or not project_file(parts[1], parts[2]):
        raise ValueError(f"Unexpected file in package: {name}")
    if name not in {"payload/syfra/research/tests/test_sma_pipeline.py", "payload/syfra/research/tests/test_occ_pipeline.py"}:
        excluded = {"tests", "test", "fixtures", "__pycache__", "node_modules"}
        if excluded.intersection(parts[2].split("/")[:-1]):
            raise ValueError(f"Unexpected source directory: {name}")


def read_source(root, name):
    path = root / name
    if not path.is_file() or path.resolve() != root.resolve() / name:
        raise ValueError(f"Missing, linked or irregular source: {name}")
    return path.read_bytes()


def files(syfra, worker, qi, wheel):
    entries = {name: read_source(syfra / "packaging/macos", name) for name in ROOT_FILES}
    for project, directory, additions in (
        ("syfra", syfra, SYFRA_STATIC | {
            "src/validation/Evidence.tsx", "src/validation/evidence.css",
            "src/server/power.ts", "src/shell/PowerControls.tsx", "src/shell/power.css",
            "research/power.py", "research/power_services.py",
            "src/validation/Discovery.tsx", "src/validation/Opportunities.tsx",
            "src/strategies/visual/discharge.ts", "src/strategies/visual/orbitPaint.ts",
            "src/strategies/visual/registry.ts",
            "src/execution/OrderFields.tsx",
        }),
        ("zustmme", worker, WORKER_ADDITIONS),
        ("quantinsight", qi, QI_STATIC),
    ):
        listed = subprocess.check_output(["git", "-C", str(directory), "ls-files", "-z"])
        tracked = {os.fsdecode(path) for path in listed.split(b"\0") if path}
        for name in sorted(tracked | additions):
            if project_file(project, name):
                archive_name = f"payload/{project}/{name}"
                validate_name(archive_name)
                entries[archive_name] = read_source(directory, name)
    if wheel.name != WHEEL:
        raise ValueError("Unexpected AlgoMaker wheel filename")
    entries[WHEEL_MEMBER] = read_source(wheel.parent, wheel.name)
    if digest(entries[WHEEL_MEMBER]) != WHEEL_SHA:
        raise ValueError("AlgoMaker wheel differs from the pinned vendor build")
    for package in DEPENDENCIES:
        entries[f"licenses/{package}.txt"] = read_source(syfra, f"node_modules/{package}/LICENSE")
    # Feather's license is MIT. Preserve the upstream attribution alongside that text.
    mit = entries["licenses/react.txt"].split(b"Permission is hereby granted", 1)[1]
    entries["licenses/feather.txt"] = (
        b"The MIT License (MIT)\n\nCopyright (c) 2013-2023 Cole Bemis\n\nPermission is hereby granted" + mit
    )
    return entries


def mode_for(name):
    return 0o755 if name.endswith((".command", ".sh")) else 0o644


def sums(entries):
    return "".join(f"{digest(data)}  {name}\n" for name, data in sorted(entries.items())).encode("utf-8")


def verified_manifest(path):
    """Return verified member digests without extracting the payload."""
    if path.stat().st_size > MAX_ZIP:
        raise ValueError("Archive exceeds the 10 MiB distribution budget")
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        if len(members) > 2500 or sum(info.file_size for info in members) > 64 * 1024 * 1024:
            raise ValueError("Unexpected archive size")
        entries = {}
        seen = set()
        for info in members:
            if not info.orig_filename.startswith(KIT):
                raise ValueError("Unexpected archive root")
            name = info.orig_filename[len(KIT):]
            validate_name(name)
            if name.casefold() in seen:
                raise ValueError(f"Duplicate package entry: {name}")
            seen.add(name.casefold())
            if info.create_system != 3 or info.external_attr >> 16 != (stat.S_IFREG | mode_for(name)):
                raise ValueError(f"Unexpected file type or permissions: {name}")
            if info.flag_bits & 1 or info.compress_type != zipfile.ZIP_DEFLATED:
                raise ValueError(f"Unexpected compression or encryption: {name}")
            data = archive.read(info)
            if SECRETS.search(data) or (os.fsencode(Path.home()) + b"/") in data:
                raise ValueError(f"A package file matched a private-data signature: {name}")
            entries[name] = data
        missing = REQUIRED.difference(entries)
        if missing:
            raise ValueError("Required file missing: " + min(missing))
        if digest(entries[WHEEL_MEMBER]) != WHEEL_SHA:
            raise ValueError("AlgoMaker wheel hash mismatch")
        manifest = entries.pop(MANIFEST)
        if manifest != sums(entries):
            raise ValueError("File manifest differs from archive contents")
    return {name: digest(data) for name, data in entries.items()}


def verify(path):
    return len(verified_manifest(path)) + 1


def compare(path, sources):
    actual = verified_manifest(path)
    expected = {name: digest(data) for name, data in sources.items() if name != MANIFEST}
    return {name: {"expected": expected.get(name), "packaged": actual.get(name)}
            for name in sorted(expected.keys() | actual.keys()) if expected.get(name) != actual.get(name)}


def build(output, syfra, worker, qi, wheel):
    entries = files(syfra, worker, qi, wheel)
    entries[MANIFEST] = sums(entries)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".zip", delete=False) as tmp:
        pending = Path(tmp.name)
    try:
        with zipfile.ZipFile(pending, "w") as archive:
            for name, data in sorted(entries.items()):
                info = zipfile.ZipInfo(KIT + name, (1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | mode_for(name)) << 16
                archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        if compare(pending, entries):
            raise ValueError("Verified package differs from the build inputs")
        count = len(entries)
        os.replace(pending, output)
        return count
    finally:
        pending.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--output", type=Path, help="create a local distributable ZIP")
    action.add_argument("--verify", type=Path, help="check an existing ZIP without extracting it")
    parser.add_argument("--worker", type=Path, default=PROJECT.parent / "zustmme")
    parser.add_argument("--quantinsight", type=Path,
                        default=os.environ.get("QUANTINSIGHT_ROOT", PROJECT.parents[1] / "quantum/quantinsight"))
    parser.add_argument("--wheel", type=Path, default=WHEEL_KIT / WHEEL)
    args = parser.parse_args()
    path = args.verify or args.output
    count = verify(path) if args.verify else build(path, PROJECT, args.worker, args.quantinsight, args.wheel)
    print(f"{path}  {count} files  {path.stat().st_size:,} bytes\nSHA-256 {digest(path.read_bytes())}")


if __name__ == "__main__":
    main()
