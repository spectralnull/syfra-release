"""Read the installed motor's public catalog and optional native status, never run a job."""
import contextlib
import hashlib
import importlib
import inspect
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import tempfile

MODULES = {
    "backtest": ("run_backtest_rpc", "run"),
    "generator": ("generator_run_rpc", "preflight", "run", "status"),
    "optimizer": ("optimizer_run_rpc", "run"),
    "whatif": ("whatif_run_rpc", "run"),
    "robustness": ("robustness_run_rpc", "run", "deflacao"),
    "walkforward": ("walkforward_run_rpc", "run", "matrix"),
    "montecarlo": ("montecarlo_run_rpc", "run"),
    "portfolio": ("portfolio_run_rpc", "run", "split", "montecarlo", "estrutura", "dimensionar"),
}


def api_module(module):
    # The whatif.run handler shares its implementation package with robustness.run.
    return "robustness" if module == "whatif" else module


def restriction(event, args):
    if event in {"socket.connect", "socket.bind", "socket.getaddrinfo", "os.system", "os.exec",
                 "subprocess.Popen", "os.remove", "os.rename", "os.chmod", "os.link", "os.symlink"}:
        raise PermissionError("offline")
    if event == "open" and isinstance(args[0], (bytes, str)):
        path = Path(os.fsdecode(args[0])).resolve()
        if path.name.startswith(".env") or ".state" in path.parts and not path.is_relative_to(Path.cwd()):
            raise PermissionError("private")
        if args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT) and not path.is_relative_to(Path.cwd()):
            raise PermissionError("read only")
    if event == "os.mkdir" and not Path(args[0]).resolve().is_relative_to(Path.cwd()):
        if not Path(args[0]).is_dir():
            raise PermissionError("read only")


def probe(use_panel):
    from importlib.metadata import version
    from mm_engine import license_guard as guard
    from mm_engine.rpc.handlers import build_default_handlers
    from mm_engine.rpc.capacidades import capacidades_rpc
    from research.official_motor import RESEARCH_READS

    handlers = build_default_handlers()
    catalog = capacidades_rpc({})
    result = dict(schema=1, version=version("mm-engine"), catalog=catalog.get("ok") is True,
                  mcp=sorted(RESEARCH_READS), authorization="none", modules={})
    active = None
    if use_panel:
        try:
            # Same read-only status interface as research.algomaker_license.
            from research.algomaker_license import load_panel_license
            from mm_engine.painel.licenca import Licenca
            load_panel_license()
            status = Licenca().info_tela().get("ok")
            if type(status) is bool and status == bool(guard.license_ok()):
                active = status
        except Exception:
            pass
    result["panelActive"] = active
    result["miningAllowed"] = bool(guard.mining_allowed()) if active else None
    for module, (symbol, *suffixes) in MODULES.items():
        methods = [module + "." + s for s in suffixes if callable(handlers.get(module + "." + s))]
        info = dict(importable=False, methods=methods, mcp=sorted(set(methods) & RESEARCH_READS),
                    syfra="research.databank_factory (ID)" if module == "backtest" else (
                        "validation.native_lab (comparison)" if module == "whatif" else None),
                    entitlement=None, job="not-run")
        result["modules"][module] = info
        try:
            api = importlib.import_module("mm_engine." + api_module(module) + ".api")
            fn = getattr(api, symbol)
            info.update(importable=callable(fn), entry=symbol, parameters=list(inspect.signature(fn).parameters),
                        apiSha256=hashlib.sha256(Path(api.__file__).read_bytes()).hexdigest())
            method = module + ".run"
            info["premiumOnly"] = method in guard.PREMIUM_METHODS
            if method in methods and active is True:
                info["entitlement"] = bool(guard.premium_allowed(method)) and (
                    module != "generator" or result["miningAllowed"])
            if module == "montecarlo":
                info["dailyBlocks"] = list(inspect.signature(api.mc_from_daily_blocks).parameters)
        except Exception as exc:
            info["unavailable"] = type(exc).__name__
    return result


def audit(status=False):
    from research.databank import motor_python
    from .runner import HISTORY
    HISTORY.mkdir(parents=True, exist_ok=True)
    if not Path(motor_python()).is_file():
        return dict(schema=1, authorization="none", unavailable="motor ausente")
    with tempfile.TemporaryDirectory(dir=HISTORY) as temp:
        env = dict(PATH=os.defpath, HOME=str(Path.home()) if status else temp, TMPDIR=temp,
                   OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", LANG="C.UTF-8")
        proc = subprocess.run([motor_python(), "-I", "-B", __file__, "--child", str(int(status))],
                              env=env, cwd=temp, timeout=20, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if proc.returncode:
            return dict(schema=1, authorization="none", unavailable="inventário indisponível")
        return json.loads(proc.stdout)


if __name__ == "__main__":
    if __package__ is None and len(sys.argv) == 3 and sys.argv[1] == "--child":
        resource.setrlimit(resource.RLIMIT_CPU, (10, 11))
        resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        sys.addaudithook(restriction)
        with contextlib.redirect_stdout(sys.stderr):
            try:
                data = probe(sys.argv[2] == "1")
            except Exception as exc:
                data = dict(schema=1, authorization="none", unavailable=type(exc).__name__)
        print(json.dumps(data))
    else:
        import argparse
        from .runner import HISTORY, publish
        parser = argparse.ArgumentParser()
        parser.add_argument("--status", action="store_true", help="consultar apenas o status do painel local")
        report = audit(parser.parse_args().status)
        print(json.dumps(dict(id=publish(HISTORY / "motors", report), **report), indent=2))
        if "unavailable" in report:
            sys.exit(2)
