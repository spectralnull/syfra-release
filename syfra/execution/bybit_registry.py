"""Transfer one idle Bybit registration to its dedicated worker without stopping the shared worker."""
import argparse
import fcntl
import json
import os
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path

from .account_onboarding import credential_lock, load_registries, registry_contents, replace_file
from .credentials import credential_file
from .engine import active_orders, attributed, watching
from .factory_start import service_status
from .service_scope import PROJECT, check_unit_scope
from .store import (ExecutionError, HANDOFF_REF, dispatch_lock, matches_registration, now_ms,
                    open_ledger, parse_host_accounts, transaction)
from .ticket_dispatch import pending as manual_pending


# registration() returns this error before constructing an exchange adapter. The legacy
# scheduler records it only after collecting its sole poll future for this account id.
ACK = "Account alias already belongs to another venue or environment."


def marker(config):
    environment = "testnet" if config["environment"] == "mainnet" else "mainnet"
    return {**config, "environment": environment, "api_key_ref": HANDOFF_REF, "secret_key_ref": HANDOFF_REF}


def require_idle(db, config, *, draining_marker=False):
    ident = config["id"]
    row = db.execute("SELECT * FROM accounts WHERE id=?", (ident,)).fetchone()
    if (not row or not matches_registration(row, config) or not row["uid"] or row["mode"] != "observe" or
            watching(db, ident) or (row["error"] and not (draining_marker and row["error"] == ACK))):
        raise ExecutionError("A Bybit precisa estar conectada e em observação para transferir seu executor.", 409)
    snap = json.loads(row["snapshot"] or "{}")
    if (not row["reconciled"] or not 0 <= now_ms() - row["reconciled"] < 120_000 or
            snap.get("accountId") != row["uid"] or snap.get("positions") != [] or snap.get("openOrders") != [] or
            active_orders(db, ident) or attributed(db, ident) or manual_pending(db, ident) or
            db.execute("SELECT 1 FROM bybit_quote_retries WHERE account=?", (ident,)).fetchone()):
        raise ExecutionError("A transferência requer conciliação recente da Bybit sem posições, ordens ou entradas pendentes.", 409)


@contextmanager
def drained(root, db, ident, timeout):
    # If a legacy process is alive it can still hold a previously-read real config.
    # One completed poll with the marker proves its previous future has finished.
    # If stopped, owning worker.lock through removal fences a concurrent startup.
    with (root / "worker.lock").open("a+") as lock:
        end = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                row = db.execute("SELECT error FROM accounts WHERE id=?", (ident,)).fetchone()
                if row and row[0] == ACK:
                    break
                if time.monotonic() >= end:
                    raise ExecutionError("O executor anterior não confirmou a liberação da Bybit.", 409)
                time.sleep(.2)
            else:
                break
        yield


def write_group(path, group, source):
    if registry_contents(path) != source:
        raise ExecutionError("O cadastro mudou durante a transferência da Bybit.", 409)
    replace_file(path, (json.dumps(list(group.values()), ensure_ascii=False, indent=2) + "\n").encode())


def move(root, ident, *, timeout=65):
    shared, own = root / "accounts.json", root / "accounts-bybit.json"
    journal = root / ".bybit-handoff.json"
    with credential_lock(credential_file().parent), closing(open_ledger(root)) as db, dispatch_lock(db, ident):
        sources, groups = load_registries(root)
        entry = groups[shared].get(ident)
        old = registry_contents(journal)
        if old is None:
            config = entry
        else:
            staged = parse_host_accounts(old)
            if set(staged) != {ident}:
                raise ExecutionError("A transferência pendente pertence a outro cadastro.", 409)
            config = staged[ident]
        if ident in groups[own]:
            if old:
                if config != groups[own][ident]:
                    raise ExecutionError("A transferência pendente pertence a outro cadastro.", 409)
                with transaction(db):
                    require_idle(db, config, draining_marker=True)
                    db.execute("UPDATE accounts SET error=NULL WHERE id=? AND error=?", (ident, ACK))
                    db.execute("UPDATE meta SET revision=revision+1 WHERE id=1")
                replace_file(journal, None)
            return
        if not config or config["id"] != ident or config["venue"] != "bybit" or (old and entry not in (None, config, marker(config))):
            raise ExecutionError("Selecione o registro Bybit original para transferir o executor.", 409)
        sentinel = marker(config)
        try:
            require_idle(db, config, draining_marker=bool(old))
            if not old:
                replace_file(journal, json.dumps([config]).encode())
            if entry == config:
                groups[shared][ident] = sentinel
                write_group(shared, groups[shared], sources[shared])
            # A crash between removing the marker and publishing the sidecar leaves the
            # durable original in the journal. Removing the marker follows drain ACK.
            if entry is not None:
                with drained(root, db, ident, timeout):
                    require_idle(db, config, draining_marker=True)
                    sources, groups = load_registries(root)
                    if groups[shared].get(ident) != sentinel:
                        raise ExecutionError("O cadastro Bybit mudou durante a liberação.", 409)
                    del groups[shared][ident]
                    write_group(shared, groups[shared], sources[shared])
            sources, groups = load_registries(root)
            if ident in groups[shared] or ident in groups[own]:
                raise ExecutionError("Conflito de titularidade do worker Bybit.", 409)
            groups[own][ident] = config
            write_group(own, groups[own], sources[own])
            with transaction(db):
                db.execute("UPDATE accounts SET error=NULL WHERE id=? AND error=?", (ident, ACK))
                db.execute("UPDATE meta SET revision=revision+1 WHERE id=1")
            replace_file(journal, None)
        except BaseException:
            # Restore the original owner on a failed drain, without reverting another
            # registration changed independently. A completed sidecar can be finalized on retry.
            sources, groups = load_registries(root)
            if ident not in groups[own] and groups[shared].get(ident) in (None, config, sentinel):
                if groups[shared].get(ident) != config:
                    groups[shared][ident] = config
                    write_group(shared, groups[shared], sources[shared])
                if registry_contents(journal) is not None:
                    db.execute("UPDATE accounts SET error=NULL WHERE id=? AND error=?", (ident, ACK))
                    replace_file(journal, None)
            raise


def move_installed(strategy_root, live, ident):
    state = service_status(strategy_root, live, "bybit")
    if state == "missing":
        raise ExecutionError("Instale syfra-execution-bybit.service e execute systemctl --user daemon-reload antes da transferência.", 409)
    if state not in ("active", "inactive"):
        raise ExecutionError("Verifique a unidade de usuário syfra-execution-bybit.service antes da transferência.", 409)
    check_unit_scope(strategy_root, live, "bybit")
    move(live, ident)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--strategy-state-dir", type=Path,
                        default=os.getenv("SYFRA_STRATEGY_STATE_DIR") or os.getenv("ZUSTMME_STATE_DIR")
                        or PROJECT.parent / "zustmme" / ".state")
    parser.add_argument("--account", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        move_installed(args.strategy_state_dir, args.state_dir, args.account)
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    print("Cadastro pronto para o executor dedicado da Bybit.")
