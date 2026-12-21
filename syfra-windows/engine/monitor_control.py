"""Read scoped Flow snapshots and control admission of an existing native Syfra Monitor."""
import argparse
from contextlib import closing, contextmanager, nullcontext
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from windows_locks import held, install

ACTIONS = ("pause-monitor", "configure-monitor", "resume-monitor")
READS = ("portfolio", "execution", "signals", "signal-detail")


def unavailable(verb, reason):
    if verb == "signals":
        return 503, {"status": "unavailable", "campaignId": None, "heartbeatAt": None, "events": [], "error": reason}
    if verb in READS:
        return 503, {"unavailable": True, "error": reason}
    if verb == "command":
        return 503, {"error": reason}
    return 200, dict(available=False, revision=0, campaignId=None, intent=None, lastCommand=None,
                     monitorControlSupported=False, factory={"state": "unknown"}, executor={"state": "unknown"},
                     admission={"state": "unknown"}, error=reason)


def load_runtime(root):
    monitor = root / "zustmme"
    syfra = root / "syfra"
    for name in (monitor / "ops" / "control.py", syfra / "execution" / "factory_start.py"):
        if not name.is_file():
            raise FileNotFoundError("Runtime nativo do Monitor indisponível.")
    install()
    sys.path[:0] = [str(monitor.resolve()), str(syfra.resolve())]


def current_scope(base, target, *, require_control=True):
    from research.account_runtime import RUNTIMES, UNASSIGNED, live_key, isolated_path
    # Resolving the scope in the operator API must not create an ownership record or copy a wallet.
    base = base.resolve(strict=True)
    owner_file = base / RUNTIMES / "legacy-owner.json"
    if owner_file.resolve() != owner_file:
        raise ValueError("Registro de destino redirecionado.")
    owner = json.loads(owner_file.read_bytes())
    if owner != UNASSIGNED and owner != live_key(owner):
        raise ValueError("Proprietário do diretório de campanha inválido.")
    root = base if target == owner else isolated_path(base, target)
    if root.resolve() != root or not root.is_dir() or (require_control and not (root / "control.sqlite3").is_file()):
        raise FileNotFoundError("Não há controlador neste destino.")
    return root


def live_capability(base, target):
    from execution.factory_start import monitor_control_status
    from execution.store import dedicated_account
    from ops.control_state import active_lock
    live = base / "live"
    if live.resolve() != live:
        raise ValueError("Diretório do executor redirecionado.")
    dedicated = dedicated_account(live / "accounts.json", target["accountId"])
    if not active_lock(live / ("worker-bybit.lock" if dedicated else "worker.lock")):
        return {"state": "inactive", "monitorCampaignId": None}
    # Shared Syfra verifies registration, worker capability, current research target and subscription.
    return {"state": "active", **monitor_control_status(base, live, target)}


PORTFOLIO_LIMIT = 8 * 1024 * 1024


def checked_path(path):
    if path.resolve() != path:
        raise ValueError("Arquivo do destino redirecionado.")
    return path


def checked_sqlite(path):
    for suffix in ("", "-wal", "-shm", "-journal"):
        checked_path(path.with_name(path.name + suffix))
    return path


@contextmanager
def selected_wallet(root):
    import fcntl
    from monitor.wallets import db_path, selection

    folder = root / "monitor"
    lock = checked_path(folder / "wallet-selection.lock")
    with lock.open("rb") as handle, held(handle, fcntl.LOCK_SH):
        checked_sqlite(folder / "wallet-registry.sqlite3")
        _, active, names = selection(folder)
        ledger = checked_sqlite(db_path(folder, active))
        if active not in names or not ledger.is_file():
            raise FileNotFoundError("Carteira Paper selecionada indisponível.")
        yield active


def paper_portfolio(root):
    with selected_wallet(root) as active:
        path = checked_path(root / "monitor" / "portfolio.json")
        with path.open("rb") as stream:
            data = stream.read(PORTFOLIO_LIMIT + 1)
        if len(data) > PORTFOLIO_LIMIT:
            return unavailable("portfolio", "O snapshot da carteira excede o limite de leitura.")
        raw = json.loads(data)
        if not isinstance(raw, dict) or raw.get("mode") != "paper" or raw.get("wallet_id") != active:
            return unavailable("portfolio", "Aguardando o snapshot da carteira Paper selecionada.")
        return 200, raw


@contextmanager
def registered_account(base, target):
    from execution.store import host_accounts, matches_registration, open_ledger

    live = checked_path(base / "live")
    registry = checked_path(live / "accounts.json")
    checked_path(live / "accounts-bybit.json")
    config = host_accounts(registry).get(target["accountId"])
    if not config or (config["venue"], config["environment"]) != (target["venue"], target["environment"]):
        raise ValueError("Conta não registrada neste destino.")
    if not checked_sqlite(live / "execution.sqlite3").is_file():
        raise FileNotFoundError("Ledger do executor ainda indisponível.")
    with closing(open_ledger(live, read_only=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        row = db.execute("SELECT * FROM accounts WHERE id=?", (config["id"],)).fetchone()
        if not row or not matches_registration(row, config):
            raise ValueError("Ledger de outro destino.")
        yield db, config, row


def live_execution(base, target):
    from execution.engine import projection
    from execution.wallet_view import wallet_ledger

    with registered_account(base, target) as (db, config, row):
        snapshot = json.loads(row["snapshot"] or "{}")
        if snapshot and (not row["uid"] or snapshot.get("accountId") != row["uid"]):
            return unavailable("execution", "Aguardando conciliação da identidade da conta.")
        ident = config["id"]
        result = projection(db, {ident: config}, account_id=ident)
        account, = result["accounts"]
        account["walletDay"] = None
        if account["connected"] and not account["historyBackfillIssue"]:
            try:
                account["walletDay"] = wallet_ledger(db, ident, account["positionSnapshotMs"] or account["lastReconciledMs"])
            except sqlite3.DatabaseError:
                # Older ledgers can have balances before their first history backfill.
                pass
        return 200, {"paper": None, "live": result}


def signal_data(base, root, target, verb, query):
    from execution.signal_tape import read_page
    from execution.store import factory_header
    from research.account_runtime import PAPER

    detail = verb == "signal-detail"
    if not isinstance(query, dict) or query.get("view") not in (("detail",) if detail else ("detected", "evaluations")):
        return 400, {"error": "Consulta de sinais inválida."}
    live = checked_path(base / "live")
    checked_sqlite(root / "monitor" / "signals.sqlite3")
    checked_path(root / "monitor" / "status.json")
    with selected_wallet(root) if target == PAPER else nullcontext(None) as wallet:
        if detail and (query.get("venue"), query.get("account")) != (target["venue"], wallet or target["accountId"]):
            return 403, {"error": "Recibo de outro destino."}
        if detail and target != PAPER:
            if checked_sqlite(live / "execution.sqlite3").exists():
                with registered_account(base, target):
                    pass  # Only a ledger registered for this venue and environment can supply outcomes.
            query = {**query, "environment": target["environment"]}
        path = checked_path(root / "factory.json")
        if not path.is_file():
            return ((404, {"error": "A campanha não está selecionada."}) if detail else
                    (200, {"status": "waiting", "campaignId": None, "heartbeatAt": None, "events": []}))
        campaign, _ = factory_header(path)
        if query.get("campaign") and query["campaign"] != campaign:
            return ((404, {"error": "Seleção da campanha alterada."}) if detail else
                    (200, {"status": "ready", "campaignId": campaign, "heartbeatAt": None, "cursorExpired": True, "events": []}))
        page = read_page(root, query.get("checkpoint"), query, live, expected_campaign=campaign, expected_wallet=wallet)
    if detail and page.get("status") == "missing":
        return 404, {"error": "Avaliação indisponível nesta campanha."}
    if page.get("status") == "unavailable":
        return unavailable(verb, "Não foi possível ler o registro de sinais desta campanha.")
    return 200, page


def dispatch(base, scope, verb, command=None):
    from ops import control
    from ops.control_state import ControlGate, active_lock
    from research.account_runtime import PAPER, target_key

    if verb not in ("command", "status", *READS):
        return 400, {"error": "Operação do Monitor inválida."}
    if verb == "command" and (not isinstance(command, dict) or command.get("action") not in ACTIONS):
        return 400, {"error": "Escolha pausar, configurar ou retomar o Monitor."}
    try:
        target = target_key(scope)
        if target != PAPER and re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9]", target["accountId"], re.I):
            raise ValueError("Identificador de conta reservado no Windows.")
    except ValueError:
        return 400, {"error": "Destino do Monitor inválido."}

    if verb in READS:
        try:
            if verb == "execution":
                if target == PAPER:
                    return 400, {"error": "A carteira Paper usa o extrato do Monitor."}
                return live_execution(base, target)
            if verb == "portfolio" and target != PAPER:
                return 400, {"error": "O extrato Paper pertence ao destino Paper."}
            root = current_scope(base, target, require_control=False)
            if verb == "portfolio":
                return paper_portfolio(root)
            return signal_data(base, root, target, verb, command)
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
            return unavailable(verb, "Aguardando registros válidos para o destino selecionado.")

    root = current_scope(base, target)
    gate = ControlGate(root)

    def inspect():
        available = active_lock(root / "control-supervisor.lock")
        state = control.projection(root, gate.policy(), None if available else "Supervisor da campanha indisponível.")
        if target == PAPER:
            allowed = state["paperEntries"] and bool(state.get("paperWalletId"))
        else:
            service = live_capability(base, target)
            state["liveService"] = service
            allowed = (not state["paperEntries"] and service["state"] == "active" and
                       service["monitorCampaignId"] and service["monitorCampaignId"] == state["campaignId"])
        state["monitorControlSupported"] = bool(state["monitorControlSupported"] and allowed and available)
        return state

    state = inspect()
    if verb == "status":
        return 200, state
    if not state["monitorControlSupported"]:
        return 409, {"error": "Aguardando os workers compatíveis e a campanha do destino selecionado."}
    if command.get("campaignId") != state["campaignId"]:
        return 409, {"error": "A campanha selecionada mudou."}
    if target == PAPER:
        if command.get("paperWalletId") != state["paperWalletId"]:
            return 409, {"error": "Selecione a carteira Paper da campanha."}
    elif "paperWalletId" in command:
        return 409, {"error": "A campanha selecionada pertence à conta live."}
    if command.get("action") == "configure-monitor":
        methods = command.get("monitorExecution")
        if not control.valid_monitor_execution(methods):
            return 400, {"error": "Métodos de execução do Monitor inválidos."}
        if state.get("liveService", {}).get("bybitBracket") and methods["entry"]["mode"] == "market":
            return 409, {"error": "Esta campanha Bybit requer entrada limite com stop anexado."}

    # The shared controller rechecks the campaign, pause state, journal revision, wallet and
    # worker locks inside its commit. Monitor-specific commands never launch a worker.
    def reject_launch(*_):
        raise RuntimeError("Comandos do Monitor não iniciam serviços.")
    code, result = control.dispatch(root, verb, command, manager=lambda: None, ensure=reject_launch)
    if code == 202 and target != PAPER:
        result = {**result, "liveService": state["liveService"]}
    return code, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--scope", required=True)
    parser.add_argument("--runtime", type=Path, default=HERE.parent / "runtime")
    parser.add_argument("operation", choices=("command", "status", *READS))
    args = parser.parse_args()
    try:
        if args.operation == "command" and os.name != "nt":
            response = 503, {"error": "O controle operacional requer Windows."}
        else:
            limit = 1024 if args.operation == "command" else 8192
            takes_input = args.operation in ("command", "signals", "signal-detail")
            raw = sys.stdin.buffer.read(limit + 1) if takes_input else None
            if raw is not None and len(raw) > limit:
                response = 400, {"error": "Comando grande demais."}
            else:
                try:
                    command = json.loads(raw) if raw is not None else None
                except (ValueError, UnicodeError):
                    response = 400, {"error": "JSON inválido."}
                else:
                    load_runtime(args.runtime.resolve())
                    response = dispatch(args.state_dir.resolve(), args.scope, args.operation, command)
    except (FileNotFoundError, ModuleNotFoundError):
        response = unavailable(args.operation, "Runtime, destino ou campanha do Monitor ainda indisponíveis neste host.")
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, sqlite3.Error):
        response = unavailable(args.operation, "Falha ao confirmar o estado do controlador desta campanha.")
    def wire(result):
        return json.dumps({"status": result[0], "body": result[1]}, ensure_ascii=False,
                          separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"

    payload = wire(response)
    if args.operation in READS and len(payload) > PORTFOLIO_LIMIT:
        payload = wire(unavailable(args.operation, "O snapshot completo excede o limite de resposta."))
    sys.stdout.buffer.write(payload)


if __name__ == "__main__":
    main()
