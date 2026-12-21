"""Route a host account to its campaign and preserve outbox identities across upgrades."""

from pathlib import Path

from research.account_runtime import base_root, runtime_root

from .spread_audit import worker_feature
from .store import ExecutionError


def account_runtime(base, config, *, live=None):
    return runtime_root(base, {"venue": config["venue"], "accountId": config["id"],
                               "environment": config["environment"]}, live=live)


def account_files(signals, factory, config, *, live=None):
    base = Path(factory).resolve().parent
    scope = account_runtime(base, config, live=live)
    if scope == base:
        return signals, factory
    return scope / "monitor" / "signals.sqlite3", scope / "factory.json"


def sequence_offset(scope):
    # Ledger primary keys use (account, seq). A dedicated Monitor starts a fresh
    # SQLite sequence at 1 even if this account has years of shared-outbox history.
    scope = Path(scope).resolve()
    return 1 << 48 if base_root(scope) != scope else 0


def require_runtime_worker(db, scope, heartbeat, *, account=None):
    if sequence_offset(scope) and not worker_feature(db, "account_runtime_worker", heartbeat, account=account):
        raise ExecutionError("Atualize o executor para usar o Monitor independente desta conta.", 409)
