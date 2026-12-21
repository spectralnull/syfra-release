"""Resolve the Factory, Monitor and research state for a single execution destination."""

import argparse
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

RUNTIMES = "account-runtimes"
PAPER = {"venue": "paper", "accountId": None}
UNASSIGNED = {"venue": "legacy", "accountId": None}
VENUES = {"bybit": ("mainnet", "testnet"), "bingx": ("mainnet", "vst")}
ACCOUNT = re.compile(r"[a-zA-Z0-9_-]{1,64}")


def live_key(target):
    venue, env, account = (target.get(k) for k in ("venue", "environment", "accountId"))
    if venue == "paper":
        return PAPER.copy()
    if venue not in VENUES or env not in VENUES[venue] or not isinstance(account, str) or not ACCOUNT.fullmatch(account):
        raise ValueError("Destino de campanha inválido.")
    return {"venue": venue, "environment": env, "accountId": account}


def target_key(text):
    if text == "paper":
        return PAPER
    parts = text.split("/")
    if len(parts) != 3:
        raise ValueError("Destino de campanha inválido.")
    return live_key(dict(zip(("venue", "environment", "accountId"), parts)))


def base_root(state):
    path = Path(state).resolve()
    if path.name == "paper" and path.parent.name == RUNTIMES:
        return path.parent.parent
    if (path.parent.parent.parent.name == RUNTIMES and path.parent.parent.name in VENUES
            and path.parent.name in VENUES[path.parent.parent.name] and ACCOUNT.fullmatch(path.name)):
        return path.parents[3]
    return path


def readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)


def settings_owner(base, default, live=None):
    """Older Settings subscriptions can predate research-target receipts."""
    factory = base / "factory.json"
    ledger = Path(live or os.environ.get("SYFRA_EXECUTION_DIR") or base / "live") / "execution.sqlite3"
    if not ledger.is_file():
        return default
    with closing(readonly(ledger)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='accounts'").fetchone():
            return default
        rows = db.execute("SELECT venue,env,id,campaign FROM accounts WHERE mode IN ('live','draining')").fetchall()
    if not rows:
        return default
    # A populated live ledger can be mounted before the historical Factory
    # snapshot is readable. Never irrevocably assign it to paper in that window.
    campaign = json.loads(factory.read_bytes()).get("campaign_id")
    matches = [live_key({"venue": venue, "environment": env, "accountId": account})
               for venue, env, account, ident in rows if ident and ident == campaign]
    if len(matches) == 1:
        return matches[0]
    return UNASSIGNED if matches else default


def detect_legacy(base, live=None):
    """Use the committed controlling command, even when the UI last displayed another account."""
    control = base / "control.sqlite3"
    if not control.exists():
        return settings_owner(base, PAPER, live)
    with closing(readonly(control)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='commands'").fetchone():
            return settings_owner(base, PAPER, live)
        row = db.execute("""SELECT request_id, command FROM commands
             WHERE json_extract(command,'$.action') IN ('research','period') ORDER BY revision DESC LIMIT 1""").fetchone()
    if not row or json.loads(row[1]).get("paperEntries") is not False:
        return settings_owner(base, PAPER, live)
    path = base / "research" / "requests.sqlite3"
    if not path.exists():
        return settings_owner(base, UNASSIGNED, live)
    with closing(readonly(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='request_targets'").fetchone():
            return settings_owner(base, UNASSIGNED, live)
        found = db.execute("SELECT resolved FROM request_targets WHERE request_id=?", (row[0],)).fetchone()
    if not found or not found[0]:
        return settings_owner(base, UNASSIGNED, live)
    target = live_key(json.loads(found[0]))
    return target if target != PAPER else UNASSIGNED


def write_once(path, value):
    # link publishes only complete bytes and never replaces the first owner's decision.
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        try:
            json.dump(value, output)
            output.flush()
            os.fsync(output.fileno())
            try:
                os.link(output.name, path)
            except FileExistsError:
                pass
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            os.unlink(output.name)


def legacy_owner(base, *, live=None):
    base = Path(base).resolve()
    path = base / RUNTIMES / "legacy-owner.json"
    if not path.is_file():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        gate = base / "control.lock"
        with (gate.open("rb") if gate.exists() else nullcontext(None)) as handle:
            if handle is not None:
                # Synchronize discovery with the pre-upgrade controller's campaign
                # changes. A running worker can still read its shared control gate.
                fcntl.flock(handle, fcntl.LOCK_SH)
            if not path.is_file():
                write_once(path, detect_legacy(base, live))
    owner = json.loads(path.read_text())
    return UNASSIGNED if owner == UNASSIGNED else live_key(owner)


def isolated_path(base, target):
    folder = base / RUNTIMES
    if target["venue"] == "paper":
        return folder / "paper"
    return folder / target["venue"] / target["environment"] / target["accountId"]


def runtime_root(base, target, *, live=None):
    base = Path(base).resolve()
    target = live_key(target)
    if target == legacy_owner(base, live=live):
        return base
    path = isolated_path(base, target)
    if path.resolve() != path:
        raise ValueError("O diretório da campanha aponta para outro destino.")
    if target == PAPER:
        seed_paper_wallets(base, path)
    return path


def seed_paper_wallets(base, paper):
    """Carry existing simulated balances and history over once. Never copy signals or controller state."""
    if (paper / "monitor").is_dir():
        return
    paper.mkdir(parents=True, exist_ok=True)
    with (paper / ".paper-init.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (paper / "monitor").is_dir():
            return
        old = base / "monitor"
        with tempfile.TemporaryDirectory(dir=paper) as tmp:
            stage = Path(tmp) / "monitor"
            stage.mkdir()
            imported = {}
            if old.is_dir():
                with (old / "wallet-selection.lock").open("a") as selection:
                    # The Monitor also uses shared mode. Block wallet selection/creation
                    # during the copy, while its polling and signal publication can continue.
                    fcntl.flock(selection, fcntl.LOCK_SH)
                    files = [old / "wallet-registry.sqlite3", old / "paper.sqlite3", *old.glob("wallets/*.sqlite3")]
                    for source in files:
                        if source.is_file():
                            dest = stage / source.relative_to(old)
                            dest.parent.mkdir(exist_ok=True)
                            with closing(readonly(source)) as src, closing(sqlite3.connect(dest)) as dst:
                                src.backup(dst, pages=256)
                                if dst.execute("SELECT 1 FROM sqlite_master WHERE name='observations'").fetchone():
                                    imported[str(source.relative_to(old))] = dst.execute(
                                        "SELECT COALESCE(MAX(rowid), 0) FROM observations"
                                    ).fetchone()[0]
            # The original Monitor already owns diagnostics for these observations.
            (stage / "imported-observations.json").write_text(json.dumps(imported))
            stage.rename(paper / "monitor")


def live_scopes(base):
    base = Path(base).resolve()
    owner = legacy_owner(base)
    if owner["venue"] in VENUES:
        yield owner, base
    yield from isolated_live_scopes(base, owner)


def isolated_live_scopes(base, owner):
    for venue, environments in VENUES.items():
        for env in environments:
            parent = base / RUNTIMES / venue / env
            if parent.is_dir() and parent.resolve() == parent:
                for path in sorted(parent.iterdir()):
                    if path.is_dir() and not path.is_symlink() and ACCOUNT.fullmatch(path.name):
                        target = live_key({"venue": venue, "environment": env, "accountId": path.name})
                        if target != owner:
                            yield target, path


def existing_scopes(base):
    """Enumerate existing artifacts for diagnostics without assigning an owner or seeding wallets."""
    marker = base / RUNTIMES / "legacy-owner.json"
    owner = json.loads(marker.read_text()) if marker.is_file() else UNASSIGNED
    if owner != UNASSIGNED:
        owner = live_key(owner)
    yield owner, base
    if not marker.is_file():
        return
    paper = isolated_path(base, PAPER)
    if owner != PAPER and paper.is_dir():
        yield PAPER, paper
    yield from isolated_live_scopes(base, owner)


def held(lockfile):
    try:
        handle = lockfile.open("rb")
    except FileNotFoundError:
        return False
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def active_other_accounts(base, target):
    """Include newly admitted starts as well as campaigns whose Monitor outlives the Factory."""
    selected = live_key(target)
    peers = []
    for candidate, root in live_scopes(base):
        path = root / "control.sqlite3"
        if candidate == selected or not path.is_file():
            continue
        with closing(readonly(path)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='commands'").fetchone():
                continue
            row = db.execute("SELECT policy FROM commands ORDER BY revision DESC LIMIT 1").fetchone()
        policy = json.loads(row[0]) if row else {}
        if policy.get("intent") != "start":
            continue
        if not held(root / "monitor" / "monitor.lock") and not held(root / "control-supervisor.lock"):
            at = (policy.get("lastCommand") or {}).get("requestedAt")
            if not at:
                continue
            try:
                age = (datetime.now(timezone.utc) - datetime.fromisoformat(at)).total_seconds()
            except (ValueError, TypeError):
                continue
            if not 0 <= age < 120:
                continue
        cores = (policy.get("researchProfile") or {}).get("factoryCpuCores")
        peers.append({**candidate, "factoryCpuCores": cores})
    return peers


@contextmanager
def admission_lock(base):
    folder = Path(base) / RUNTIMES
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / "admission.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("action", choices=("resolve",))
    parser.add_argument("target")
    args = parser.parse_args()
    print(json.dumps({"root": str(runtime_root(args.state_dir, target_key(args.target)))}))
