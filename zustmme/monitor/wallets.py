"""Local paper wallet selection. No imports of trading code and no market requests."""
import argparse
from contextlib import closing, contextmanager
from decimal import Decimal
import fcntl
import json
import re
from pathlib import Path
import sqlite3
import sys
import time
from uuid import UUID

LEGACY = "default"
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
MONEY = re.compile(r"(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,8})?")


class WalletError(ValueError):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.code = code


def money(value):
    if not isinstance(value, str) or not MONEY.fullmatch(value) or Decimal(value) <= 0:
        raise WalletError("Enter positive USDT capital with up to eight decimals.")
    return format(Decimal(value).normalize(), "f")


def db_path(folder, name):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise WalletError("Invalid paper wallet ID.")
    return folder / "paper.sqlite3" if name == LEGACY else folder / "wallets" / (name + ".sqlite3")


def readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)


def wallet_data(path, name):
    if not path.is_file():
        raise WalletError("Selected paper ledger is missing.", 409)
    with closing(readonly(path)) as db:
        row = db.execute("SELECT value FROM wallet WHERE id=1").fetchone()
    if row:
        data = json.loads(row[0])
        if not isinstance(data.get("positions"), dict) or not isinstance(data.get("funding"), list):
            raise WalletError("Paper ledger cannot be verified.", 409)
        capital = data.get("initial_balance_usdt", "1000" if name == LEGACY else None)
        if capital is None:
            raise WalletError("Missing paper wallet capital.", 409)
        return ({"id": name, "initialCapitalUsdt": str(capital), "cashUsdt": str(data["cash"]),
                 "pendingEntries": len(data.get("pending_entries", {})) + len(data.get("reversal_pending", {})), "positions": len(data["positions"])}, bool(data["funding"]))
    if name != LEGACY:
        raise WalletError("Paper ledger has no balance record.", 409)
    return {"id": name, "initialCapitalUsdt": "1000", "cashUsdt": "1000", "positions": 0}, False


def selection(folder):
    registry = folder / "wallet-registry.sqlite3"
    revision, active, names = 0, LEGACY, []
    if registry.is_file():
        with closing(readonly(registry)) as db, db:
            db.execute("BEGIN")
            revision, active = db.execute("SELECT revision,active FROM selection WHERE id=1").fetchone()
            names = [r[0] for r in db.execute("SELECT name FROM accounts ORDER BY rowid")]
    if db_path(folder, LEGACY).is_file():
        names.insert(0, LEGACY)
    return revision, active, names


def status(folder):
    revision, active, names = selection(folder)
    wallets = [wallet_data(db_path(folder, name), name)[0] for name in names]
    return {"revision": revision, "activeWalletId": active if active in names else None, "wallets": wallets}


@contextmanager
def selection_lock(folder, *, command=False):
    with (folder / "wallet-selection.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB if command else fcntl.LOCK_SH)
        except BlockingIOError as error:
            raise WalletError("Paper worker is processing a cycle. Retry between cycles.", 409) from error
        yield


def held(path):
    if not path.is_file():
        return False
    with path.open("r") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def command(folder, request):
    if not isinstance(request, dict):
        raise WalletError("Invalid paper wallet command.")
    action, name = request.get("action"), request.get("walletId")
    required = {"action", "walletId", "requestId", "expectedRevision"}
    if action == "paper-create":
        required.add("initialCapitalUsdt")
    if action not in ("paper-create", "paper-resume") or set(request) != required:
        raise WalletError("Unknown or incomplete paper wallet command.")
    path = db_path(folder, name)
    try:
        key = str(UUID(request["requestId"]))
    except (ValueError, AttributeError, TypeError) as error:
        raise WalletError("Invalid request ID.") from error
    expected = request["expectedRevision"]
    if type(expected) is not int or expected < 0:
        raise WalletError("Invalid revision.")
    capital = money(request["initialCapitalUsdt"]) if action == "paper-create" else None
    if capital and name == LEGACY:
        raise WalletError("This name is reserved for the legacy wallet.")
    folder.mkdir(parents=True, exist_ok=True)
    with selection_lock(folder, command=True):
        # An older monitor holds monitor.lock but does not participate in selection locking.
        if held(folder / "monitor.lock") and not held(folder / "wallet-protocol-v2.lock"):
            raise WalletError("Restart the updated paper worker before changing wallets.", 409)
        with closing(sqlite3.connect(folder / "wallet-registry.sqlite3")) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS selection (id INTEGER PRIMARY KEY CHECK (id=1), revision INTEGER NOT NULL, active TEXT NOT NULL);
                INSERT OR IGNORE INTO selection VALUES (1,0,'default');
                CREATE TABLE IF NOT EXISTS accounts (name TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS requests (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            """)
            with db:
                db.execute("BEGIN IMMEDIATE")
                intent = json.dumps([action, name, capital, expected])
                old = db.execute("SELECT payload FROM requests WHERE id=?", (key,)).fetchone()
                if old:
                    if old[0] != intent:
                        raise WalletError("Request ID already used for another command.", 409)
                    return status(folder)
                revision, active = db.execute("SELECT revision,active FROM selection WHERE id=1").fetchone()
                if revision != expected:
                    raise WalletError("Paper wallet selection changed. Refresh and retry.", 409)
                if capital:
                    if path.is_symlink() or db.execute("SELECT 1 FROM accounts WHERE name=?", (name,)).fetchone():
                        raise WalletError("A paper wallet already uses this name.", 409)
                    # ATTACH can leave an empty file after a rollback. Retry against it
                    # only when it contains no prior user data or tables.
                    if path.exists():
                        with closing(readonly(path)) as existing:
                            if existing.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                                raise WalletError("An existing ledger uses this wallet name.", 409)
                    path.parent.mkdir(exist_ok=True)
                    db.execute("ATTACH DATABASE ? AS created", (str(path),))
                    db.execute("CREATE TABLE created.wallet (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)")
                    wallet = {"cash": capital, "initial_balance_usdt": capital, "positions": {},
                              "funding": [], "seen": {}, "last_exit": {}, "enrolled": {}}
                    db.execute("INSERT INTO created.wallet VALUES (1,?)", (json.dumps(wallet),))
                    db.execute("INSERT INTO accounts VALUES (?)", (name,))
                else:
                    if name != LEGACY and not db.execute("SELECT 1 FROM accounts WHERE name=?", (name,)).fetchone():
                        raise WalletError("Unknown paper wallet.")
                    wallet_data(path, name)
                    if active != name:
                        # A close observed while this wallet was inactive cannot open a position on resume.
                        # Commit the admission boundary and the selection in the same transaction.
                        db.execute("ATTACH DATABASE ? AS resumed", (str(path),))
                        saved = db.execute("SELECT value FROM resumed.wallet WHERE id=1").fetchone()
                        if saved:
                            state = json.loads(saved[0])
                            state["selected_after_ms"] = time.time_ns() // 1_000_000
                            db.execute("UPDATE resumed.wallet SET value=? WHERE id=1", (json.dumps(state),))
                db.execute("UPDATE selection SET active=?, revision=revision+1 WHERE id=1", (name,))
                db.execute("INSERT INTO requests VALUES (?,?)", (key, intent))
        return status(folder)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--state-dir", type=Path, required=True)
    p.add_argument("operation", choices=["status", "command"])
    args = p.parse_args()
    folder = args.state_dir / "monitor"
    try:
        result = status(folder) if args.operation == "status" else command(folder, json.load(sys.stdin))
    except WalletError as error:
        print(json.dumps({"error": str(error), "code": error.code}))
        return 1
    except (ValueError, OSError, sqlite3.Error, TypeError, KeyError):
        print(json.dumps({"error": "Could not read or update the paper wallet ledger.", "code": 503}))
        return 1
    print(json.dumps(result, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
