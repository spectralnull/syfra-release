"""Start or reattach the native Factory and Monitor for one Paper wallet."""
import argparse
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from importlib.metadata import version
import subprocess
import sys
import time
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from windows_locks import held, install
from monitor_control import load_runtime

# Windows ProcessPoolExecutor reimports this entry point before unpickling Factory callbacks.
install()


def require_license():
    try:
        with open(os.devnull, "w") as quiet, redirect_stdout(quiet), redirect_stderr(quiet):
            from mm_engine.painel.entrada import _licenca_do_disco
            from mm_engine.painel.licenca import Licenca
            _licenca_do_disco()
            valid = Licenca().info_tela().get("ok") is True
    except Exception as error:
        raise ValueError("O motor não conseguiu verificar a licença nesta sessão Windows.") from error
    if not valid:
        raise ValueError("Ative a licença do AlgoMaker nas Configurações com o mesmo usuário Windows.")


def paper_root(base, *, initialize):
    import fcntl
    from ops.control_state import atomic_json
    from research.account_runtime import PAPER, RUNTIMES, UNASSIGNED, isolated_path, live_key
    base = base.absolute()
    if base.resolve() != base:
        raise ValueError("Escolha uma pasta local de estado sem redirecionamentos.")
    if initialize:
        base.mkdir(parents=True, exist_ok=True)
    owner = base / RUNTIMES / "legacy-owner.json"
    lockfile = base / ".desktop-paper-init.lock"
    if owner.resolve() != owner or lockfile.resolve() != lockfile:
        raise ValueError("Registro de destino redirecionado.")
    if not initialize and not owner.is_file():
        raise ValueError("Nenhuma campanha Paper neste diretório.")
    with lockfile.open("a+b") as guard, held(guard, fcntl.LOCK_EX):
        if not owner.exists():
            if not initialize or any(item != lockfile and not (item == owner.parent and item.is_dir() and
                                                               not any(item.iterdir())) for item in base.iterdir()):
                raise ValueError("O diretório existente não tem destino identificado. Escolha uma pasta vazia.")
            owner.parent.mkdir(exist_ok=True)
            atomic_json(owner, PAPER)
        target = json.loads(owner.read_bytes())
        if target != UNASSIGNED and (not isinstance(target, dict) or live_key(target) != target):
            raise ValueError("Registro de destino inválido.")
        root = base if target == PAPER else isolated_path(base, PAPER)
        if root.resolve() != root:
            raise ValueError("Diretório Paper redirecionado.")
        if initialize:
            root.mkdir(parents=True, exist_ok=True)
        for name in ("control.lock", "control.sqlite3", "control-supervisor.lock", "factory.lock", "monitor"):
            if (root / name).resolve() != root / name:
                raise ValueError("O estado da campanha aponta para outro diretório.")
    return root


def campaign_profile(profile_file, compile_profile, preset_timeframe=None):
    from research_profile import DEFAULT_PROFILE
    profile = DEFAULT_PROFILE.copy()
    if preset_timeframe is not None:
        profile["timeframe"] = preset_timeframe
    expected = None
    requested_wallet = None
    if profile_file:
        with Path(profile_file).open("rb") as stream:
            raw = stream.read(32 * 1024 * 1024 + 1)
        if len(raw) > 32 * 1024 * 1024:
            raise ValueError("Exportação maior que 32 MiB.")
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.get("kind") != "syfra.campaign" or data.get("schemaVersion") != 1
                or not isinstance(data.get("target"), dict) or data["target"].get("venue") != "paper"
                or not isinstance(data.get("profile"), dict)):
            raise ValueError("Selecione um JSON de campanha Paper exportado pelo syfra.")
        profile, expected = dict(data["profile"]), data.get("model")
        requested_wallet = data["target"].get("accountId")
        if requested_wallet is not None:
            from monitor.wallets import db_path
            db_path(Path("."), requested_wallet)  # Shared validation of the requested wallet identifier.
    profile["runId"] = str(uuid4())
    compiled = compile_profile(profile)
    compatible = compiled.get("compatibleModels", []) if profile.get("timeframe", "15m") == "15m" else []
    if expected is not None and compiled["model"] != expected and expected not in compatible:
        raise ValueError("O motor instalado diverge do modelo registrado na campanha.")
    return compiled["profile"], requested_wallet


def selected_wallet(root, initial_capital, requested=None):
    from monitor.wallets import command, selection, status
    folder = root / "monitor"
    rev, active, names = selection(folder)
    if names:
        if active not in names:
            raise ValueError("Não foi possível confirmar a carteira selecionada.")
        if requested is not None and requested != active:
            raise ValueError(f"A pesquisa pede a carteira {requested}; a carteira selecionada é {active}.")
        status(folder)  # Validate the existing ledger before it can be used for admission.
        return active
    return command(folder, dict(action="paper-create", walletId=requested or "desktop-paper", initialCapitalUsdt=initial_capital,
                                requestId=str(uuid4()), expectedRevision=rev))["activeWalletId"]


def begin(root, profile, capital, requested_wallet=None, engine_version=None):
    from ops import control
    from ops.control_state import ControlGate
    gate = ControlGate(root)
    policy = gate.policy()
    if policy["intent"] is not None and (policy.get("lastCommand") or {}).get("action") != "reset":
        from monitor.wallets import db_path, wallet_data
        from ops.control_state import read_json
        if not control.factory_ended(policy, read_json(root / "factory.json")):
            raise ValueError("Já existe uma campanha neste destino. Use Retomar para manter sua seleção.")
        old_wallet = require_selected(root)["paperWalletId"]
        previous, _ = wallet_data(db_path(root / "monitor", old_wallet), old_wallet)
        if previous["positions"] or previous.get("pendingEntries"):
            raise ValueError("A campanha concluída tem exposição Paper. Retome o Monitor da carteira.")
    control.select_cpus(profile["factoryCpuCores"])
    wallet = selected_wallet(root, capital, requested_wallet)
    if engine_version:
        from ops.control_state import atomic_json
        from uuid import UUID
        run = str(UUID(profile["runId"]))
        marker = root / "desktop-engines" / (run + ".json")
        if marker.resolve() != marker:
            raise ValueError("Registro de versão do motor redirecionado.")
        marker.parent.mkdir(exist_ok=True)
        atomic_json(marker, {"engine":engine_version})
    control.reconcile(root, {**policy, "intent": None}, lambda *_: None)
    command = dict(requestId=str(uuid4()), expectedRevision=policy["revision"],
                   periodEnd=datetime.now(timezone.utc).date().isoformat(), profile=profile, paperWalletId=wallet)
    code, snapshot = control.dispatch(root, "research", command, manager=lambda: None, ensure=lambda *_: None)
    if code != 202:
        raise ValueError(snapshot.get("error", "O controlador recusou a campanha."))
    return gate.policy()


def require_selected(root):
    from ops.control_state import ControlGate
    from monitor.wallets import selection
    policy = ControlGate(root).policy()
    _, active, names = selection(root / "monitor")
    if (policy["intent"] not in ("start", "pause") or not policy.get("researchProfile") or
            not policy.get("paperEntries", True) or policy.get("paperWalletId") != active or active not in names):
        raise ValueError("Nenhuma campanha compatível com a carteira Paper selecionada.")
    return policy


def verify_campaign_version(root, selected, installed):
    from ops.control import snapshot_matches
    from ops.control_state import read_json
    from uuid import UUID
    run = selected["researchProfile"].get("runId")
    if run:
        bound = read_json(root / "desktop-engines" / (str(UUID(run)) + ".json"))
        if bound:
            if bound.get("engine") != installed:
                raise ValueError("O motor instalado difere da versão usada para iniciar esta campanha.")
            return
    previous = read_json(root / "factory.json")
    if not snapshot_matches(selected, previous) or (previous.get("profile") or {}).get("source") != (
            "QuantInsight / AlgoMaker " + installed):
        raise ValueError("Não foi possível confirmar a versão original do motor desta campanha. Confira a instalação.")


def supervisor(root, options, profile, requested_wallet):
    import fcntl
    from ops import control
    from ops.control_state import ControlGate, active_lock, read_json
    children, retry = {}, {}
    gate = ControlGate(root)
    def launch(_, role):
        prior = children.get(role)
        if prior and prior.poll() is None:
            return
        if time.monotonic() < retry.get(role, 0):
            raise RuntimeError(f"{role} encerrou. Aguardando nova tentativa.")
        args = [sys.executable, "-I", "-B", "-X", "utf8", str(HERE / "paper_campaign.py"), "_worker",
                role, str(options.state_dir), str(options.runtime)]
        children[role] = subprocess.Popen(args)
        retry[role] = time.monotonic() + 12
    with (root / "control-supervisor.lock").open("a+b") as lock, held(lock, fcntl.LOCK_EX | fcntl.LOCK_NB):
        if any(active_lock(root / name) for name in ("monitor/monitor.lock", "factory.lock")):
            raise ValueError("Um worker já está ativo. Abra o Monitor da campanha em execução.")
        if options.action == "start":
            begin(root, profile, options.wallet_capital, requested_wallet, engine_version=version("mm-engine"))
        selected = require_selected(root)
        verify_campaign_version(root, selected, version("mm-engine"))
        run_id = selected["researchProfile"].get("runId")
        wallet = selected["paperWalletId"]
        print(f"Campanha Paper selecionada · carteira {wallet}. Abra o Monitor no syfra.exe. "
              "Mantenha esta janela aberta.", flush=True)
        previous = None
        while True:
            with gate.lock():
                policy = require_selected(root)
                if policy["researchProfile"].get("runId") != run_id or policy["paperWalletId"] != wallet:
                    raise ValueError("A seleção mudou. Reabra a supervisão para o novo destino.")
                control.reconcile(root, policy, launch)
                state = control.projection(root, policy)
                detail = read_json(root / "control-runtime.json").get("errors") or {}
                now = (state["factory"]["state"], state["executor"]["state"],
                       state["factory"].get("reason"), detail)
                if now != previous:
                    print(f"Factory {now[0]} · Monitor {now[1]}", now[2] or "", detail or "", flush=True)
                    previous = now
            time.sleep(3)


def run_worker(role, base, runtime):
    if role not in ("factory", "monitor") or os.name != "nt":
        raise ValueError("Worker nativo inválido.")
    load_runtime(runtime)
    root = paper_root(base, initialize=False)
    policy = require_selected(root)
    require_license()
    if role == "factory":
        from ops.cpu_list import select_cpus
        from windows_job import set_factory_affinity
        count = policy["researchProfile"]["factoryCpuCores"]
        set_factory_affinity(select_cpus(count))
        sys.path.insert(0, str(runtime / "zustmme/factory"))
        from campaign import start_campaign
        start_campaign(root, count)
    else:
        sys.path.insert(0, str(runtime / "zustmme/monitor"))
        from paper import main
        sys.argv[1:] = ["--state-dir", str(root)]
        main()


def main():
    if sys.argv[1:2] == ["_probe"]:
        from probe import main as probe
        del sys.argv[1]
        sys.exit(probe())
    if sys.argv[1:2] == ["_worker"] and len(sys.argv) == 5:
        run_worker(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "resume"))
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--proof", type=Path, required=True)
    parser.add_argument("--runtime", type=Path, default=HERE.parent / "runtime")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--profile", type=Path)
    source.add_argument("--preset-timeframe", choices=("15m", "2h"))
    parser.add_argument("--wallet-capital", default="1000")
    parser.add_argument("--interactive", action="store_true")
    options = parser.parse_args()
    from monitor_host import verify_engine
    verify_engine(options.wheel, options.proof)
    load_runtime(options.runtime.resolve(strict=True))
    require_license()
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[var] = "1"
    from windows_job import own_process_tree
    own_process_tree()
    profile = requested_wallet = None
    if options.action == "start":
        sys.path.insert(0, str(options.runtime / "zustmme/factory"))
        from prepare_research import prepare
        profile, requested_wallet = campaign_profile(options.profile, prepare, options.preset_timeframe)
    root = paper_root(options.state_dir, initialize=options.action == "start")
    supervisor(root, options, profile, requested_wallet)


if __name__ == "__mp_main__" and os.name == "nt":
    require_license()

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        print("Campanha indisponível.", "Outro supervisor já está ativo." if isinstance(error, BlockingIOError)
              else str(error), file=sys.stderr)
        if "--interactive" in sys.argv and sys.stdin.isatty():
            input("Pressione Enter para fechar.")
        sys.exit(1)
