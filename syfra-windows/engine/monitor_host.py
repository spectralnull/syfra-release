"""Run the shared Monitor on Windows for a completed, already selected campaign."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from windows_locks import held
from monitor_control import current_scope, load_runtime


def verify_engine(wheel, report):
    from probe import check_host, check_runtime, check_wheel
    check_host()
    evidence = json.loads(report.read_bytes())
    if (evidence.get("schema"), evidence.get("scope"), evidence.get("status"), evidence.get("platform")) != (
            1, "native-engine", "passed", "Windows"):
        raise ValueError("A prova completa deste motor no Windows é obrigatória.")
    from replay import FIXTURES, same_observation
    expected = json.loads((FIXTURES / "linux-reference.json").read_bytes())["result"]
    if (not same_observation(expected, evidence.get("replay")) or
            (evidence.get("mcp") or {}).get("capabilities") != "ok"):
        raise ValueError("O relatório precisa conter o replay de paridade e a consulta de capacidades do MCP.")
    artifact = check_wheel(wheel, evidence["wheel"]["sha256"])
    if artifact["version"] == "0.0.223":
        from qualify_campaign import EXPECTED
        if evidence.get("paperCampaign") != EXPECTED:
            raise ValueError("Refaça a prova Windows com Factory e Monitor Paper desta versão.")
    if artifact != evidence["wheel"] or check_runtime(wheel) != evidence.get("runtime"):
        raise ValueError("A prova pertence a outro motor ou ambiente de execução.")
    return artifact["version"]


def run_worker(root, runtime):
    # Parent owns the sole write end. Its disappearance during logoff, crash or
    # service stop must release the worker's NTFS locks before a replacement.
    def watch_parent():
        sys.stdin.buffer.read(1)
        os._exit(0)

    threading.Thread(target=watch_parent, daemon=True).start()
    sys.path.insert(0, str(runtime / "zustmme" / "monitor"))
    import paper
    sys.argv[1:] = ["--state-dir", str(root)]
    paper.main()


def supervise(options, root, campaign):
    import fcntl
    from ops.control import factory_ended, reconcile
    from ops.control_state import ControlGate, active_lock, read_json

    gate = ControlGate(root)
    child = None
    next_start = 0

    def launch(_root, role):
        nonlocal child, next_start
        if role != "monitor":
            raise RuntimeError("Este host atende somente o Monitor de uma pesquisa concluída.")
        if child and child.poll() is None:
            return
        if time.monotonic() < next_start:
            raise RuntimeError("Monitor encerrou; aguardando nova tentativa.")
        if child:
            child.stdin.close()
        argv = [sys.executable, "-I", "-B", "-X", "utf8", __file__, "--state-dir", str(options.state_dir),
                "--scope", options.scope, "--runtime", str(options.runtime),
                "--proof", str(options.proof), "--wheel", str(options.wheel), "--worker"]
        child = subprocess.Popen(argv, stdin=subprocess.PIPE)
        next_start = time.monotonic() + 8

    with (root / "control-supervisor.lock").open("a+b") as owner, held(owner, fcntl.LOCK_EX | fcntl.LOCK_NB):
        if active_lock(root / "monitor/monitor.lock"):
            raise RuntimeError("Outro processo já possui o Monitor desta campanha.")
        try:
            while True:
                with gate.lock():
                    policy = gate.policy()
                    snapshot = read_json(root / "factory.json")
                    if (snapshot.get("campaign_id") != campaign or not factory_ended(policy, snapshot)
                            or (policy.get("lastCommand") or {}).get("action") == "reset"):
                        raise RuntimeError("A seleção da campanha mudou; confira o destino antes de reiniciar.")
                    reconcile(root, policy, launch)
                time.sleep(3)
        finally:
            if child is not None:
                child.stdin.close()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.terminate()
                    child.wait(timeout=5)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--state-dir", type=Path, required=True)
    cli.add_argument("--scope", required=True)
    cli.add_argument("--proof", type=Path, required=True)
    cli.add_argument("--wheel", type=Path, required=True)
    cli.add_argument("--runtime", type=Path, default=HERE.parent / "runtime")
    cli.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    options = cli.parse_args()
    engine_version = verify_engine(options.wheel, options.proof)
    options.runtime = options.runtime.resolve(strict=True)
    load_runtime(options.runtime)
    from ops.control import factory_ended
    from ops.control_state import ControlGate, read_json
    from research.account_runtime import target_key
    target = target_key(options.scope)
    root = current_scope(options.state_dir, target)
    snapshot = read_json(root / "factory.json")
    selected = ControlGate(root).policy()
    if engine_version == "0.0.223" and (options.scope != "paper" or
            (snapshot.get("profile") or {}).get("source") != "QuantInsight / AlgoMaker 0.0.223"):
        raise ValueError("A prova deste motor abrange campanhas Paper geradas pela versão 0.0.223.")
    if (not selected["intent"] or not snapshot.get("campaign_id") or not factory_ended(selected, snapshot)
            or selected.get("paperEntries", True) != (options.scope == "paper")):
        raise ValueError("Escolha a pesquisa concluída correspondente ao destino.")
    if options.worker:
        run_worker(root, options.runtime)
    else:
        supervise(options, root, snapshot["campaign_id"])


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        raise SystemExit(str(exc))
