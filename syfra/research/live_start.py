"""Start the local executor for an accepted live research selection."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from execution.account_worker import account_heartbeat
from execution.factory_start import service_status
from execution.campaign_runtime import require_runtime_worker
from execution.allocation import require_allocation
from execution.research_binding import selection_lock
from execution.service_scope import other_shared_account_active, start_scoped_unit
from execution.spread_audit import require_entry_worker
from execution.store import ExecutionError, account_binding, external_db, host_accounts, matches_registration, now_ms, open_ledger
from . import journal
from .account_runtime import base_root, legacy_owner, runtime_root


def start_for_research(root, ident, *, status=None, start=None, clock=now_ms):
    root = Path(root)
    base = base_root(root)
    live = Path(os.environ.get("SYFRA_EXECUTION_DIR") or base / "live")
    if not journal.valid_id(ident):
        return
    try:
        # First use can acquire the original controller lock to establish ownership.
        # Resolve it before exclusively locking the same legacy campaign for admission.
        legacy_owner(base, live=live)
        with selection_lock(root / "factory.json", exclusive=True, wait_seconds=3):
            with journal.session(root) as db:
                pending = db.execute("SELECT status FROM research_live_starts WHERE request_id=?", (ident,)).fetchone()
            if not pending or pending[0] != "pending":
                return
            binding = journal.execution_binding(root, ident)
            target = binding["target"]
            if target["venue"] == "paper" or binding["status"] != "accepted":
                raise ExecutionError("O pedido deixou de ser uma pesquisa live aceita.")
            if runtime_root(base, target, live=live) != root.resolve():
                raise ExecutionError("A campanha não pertence ao Monitor desta conta.")
            with closing(external_db(root / "control.sqlite3")) as db:
                latest = db.execute("SELECT request_id,revision,policy FROM commands ORDER BY revision DESC LIMIT 1").fetchone()
            policy = json.loads(latest[2]) if latest else {}
            if (not latest or (latest[0], latest[1]) != (ident, binding["receipt"]["revision"])
                    or policy.get("intent") != "start" or policy.get("paperEntries") is not False):
                raise ExecutionError("Outra seleção já está ativa.")
            from functools import partial
            registry = live / "accounts.json"
            configs = host_accounts(registry)
            config = configs.get(target["accountId"])
            if not config or (config["venue"], config["environment"]) != (target["venue"], target["environment"]):
                raise ExecutionError("Confira a conexão da conta original nas configurações.")
            venue = config["venue"] if config.get("_dedicatedBybit") else None
            status = status or partial(service_status, venue=venue)
            start = start or partial(start_scoped_unit, venue=venue)
            state = status(base, live)
            if state not in ("active", "activating", "inactive", "failed"):
                raise ExecutionError("Serviço de execução indisponível: " + state)
            starting = state in ("inactive", "failed")
            with closing(open_ledger(live, read_only=True)) as db:
                db.execute("BEGIN")
                account = db.execute("SELECT * FROM accounts WHERE id=?", (target["accountId"],)).fetchone()
                if (not account or not matches_registration(account, config)
                        or account["venue"] != target["venue"] or account["env"] != target["environment"]
                        or not target.get("identity") or account_binding(account) != target["identity"]):
                    raise ExecutionError("Confira a conexão da conta original nas configurações.")
                require_allocation(db, account, "monitor")
                if state == "active":
                    heartbeat = account_heartbeat(db, config)
                    if config.get("_dedicatedBybit") and (heartbeat is None or not 0 <= clock() - heartbeat < 120_000):
                        raise ExecutionError("Aguardando o heartbeat do executor da conta Bybit selecionada.", 409)
                    require_runtime_worker(db, root, heartbeat, account=config)
                    terms = {**target, "exitMode": (policy.get("researchProfile") or {}).get("exitMode")}
                    require_entry_worker(db, terms, heartbeat, research_terms=target, account=config)
                if starting:
                    if not venue and other_shared_account_active(db, configs, account["id"]):
                        raise ExecutionError("Outra conta live ou em encerramento compartilha este executor.")
                    if account["mode"] == "live" and not db.execute(
                        "SELECT 1 FROM research_subscriptions WHERE account=?", (account["id"],)
                    ).fetchone():
                        raise ExecutionError("Revise a autorização live anterior da conta em Configurações.")
            if starting:
                if config != host_accounts(registry).get(target["accountId"]):
                    raise ExecutionError("O registro da conta mudou durante a verificação. Revise o destino.")
                start(base, live)
                if status(base, live) not in ("active", "activating"):
                    raise ExecutionError("O serviço ainda não confirmou o início.")
            with journal.session(root) as db:
                db.execute("UPDATE research_live_starts SET status='active' WHERE request_id=?", (ident,))
                db.execute("UPDATE requests SET message=? WHERE id=?",
                           ("Perfil aceito. Executor live em execução para a conta da pesquisa.", ident))
            return
    except (ExecutionError, journal.ResearchError) as exc:
        message = f"Perfil aceito. Executor live pendente. {exc} Retome em Actions."
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RuntimeError) as exc:
        message = f"Perfil aceito. Falha ao verificar o executor ({type(exc).__name__}). Retome em Actions."
    with journal.session(root) as db:
        if db.execute(
                "UPDATE research_live_starts SET status='blocked' WHERE request_id=? AND status='pending'", (ident,)
        ).rowcount:
            db.execute("UPDATE requests SET message=? WHERE id=? AND status='accepted'", (message, ident))
