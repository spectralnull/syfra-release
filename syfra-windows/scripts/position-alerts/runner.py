"""Temporary bridge for the pre-notification Windows backend. No exchange client."""
from contextlib import closing
import json
import re
from pathlib import Path
import sqlite3
import sys
import threading
import time

BASE = Path(r"C:\ProgramData\Syfra")
STATE = BASE / "state"
HERE = Path(__file__).resolve().parent
STOP = threading.Event()


def pinned_backend(path):
    if not path.is_file() or path.is_symlink():
        return None
    value = path.read_text(encoding="ascii").strip()
    return value if re.fullmatch("[0-9]{14}-[a-f0-9]{12}", value) else None


BACKEND = pinned_backend(HERE / "backend-id.txt")


def ready(root):
    try:
        install = json.loads((root.parent / "installation.json").read_bytes())
        power = json.loads((root / "syfra-power.json").read_bytes())
        health = json.loads((root / "windows-status.json").read_bytes())
        return bool(BACKEND and not STOP.is_set() and install["backend"] == BACKEND and install["bingx"]
                    and not install.get("maintenance") and health["phase"] == power["phase"] == "on"
                    and health["generation"] and health["generation"] == power["generation"]
                    and health["workers"]["execution"] and -2 <= time.time() - health["at"] < 20)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return False


def load():
    if not BACKEND:
        raise ValueError("Missing legacy backend ID")
    release = Path(r"C:\Program Files\Syfra\releases") / BACKEND
    sys.path[:0] = [str(release / part) for part in (
        "engine", "deployment/service", "runtime/syfra", "runtime/zustmme", "runtime/quantinsight/src")]
    import windows_locks
    windows_locks.install()
    import execution
    execution.__path__.insert(0, str(HERE))
    from execution import notifications, notification_events
    if any(Path(m.__file__).resolve().parent != HERE for m in (notifications, notification_events)):
        raise ImportError
    notifications.powered = ready
    return notifications


def check():
    from execution.store import external_db, host_accounts, matches_registration
    from execution.notification_events import live_events
    live = STATE / "live"
    path = live / "execution.sqlite3"
    healthy = False
    for config in host_accounts(live / "accounts.json").values():
        if config["venue"] != "bingx":
            continue
        with closing(external_db(path)) as con:
            con.row_factory = sqlite3.Row
            row = con.execute("SELECT * FROM accounts WHERE id=?", (config["id"],)).fetchone()
            if not row or not matches_registration(row, config):
                continue
            snap = json.loads(row["snapshot"] or "{}")
            pin = config.get("expected_uid_sha256") or config.get("expectedUidSha256")
            eligible = bool(row["uid"] and row["uid"] == snap.get("accountId")
                            and (not pin or row["uid"] == pin) and not snap.get("positionFillHistoryPending")
                            and row["reconciled"] and abs(time.time()*1000 - row["reconciled"]) < 60000)
            print(json.dumps(dict(reconciled=eligible, wallet=snap.get("walletBalance") is not None)))
            healthy |= eligible
        for _ in live_events(path, config, int(time.time()*1000)-60000):
            pass
    if not healthy or not ready(STATE):
        raise RuntimeError


def activate(api, db, url):
    previous = api.public(db)["bingx"]
    if previous["configured"] or previous["revision"] or not api.WEBHOOK.fullmatch(url):
        raise ValueError
    for action, rev, extra in [
        ("save", 0, dict(webhook=url, open=False, close=False)),
        ("test", 1, {}),
        ("save", 1, dict(webhook="", open=True, close=True))
    ]:
        if not ready(STATE):
            raise RuntimeError
        code, _ = api.configure(db, STATE, dict(venue="bingx", action=action, revision=rev, **extra))
        print(action, code, flush=True)
        if code != 200:
            raise RuntimeError


def tick(api, db):
    if not ready(STATE):
        return "paused"
    if db.execute("SELECT 1 FROM channels WHERE venue!='bingx' AND (open IS NOT NULL OR close IS NOT NULL)").fetchone():
        return "other-channel"
    channel = db.execute("SELECT * FROM channels WHERE venue='bingx'").fetchone()
    if not channel["hook"] or channel["open"] is None or channel["close"] is None:
        return "inactive"
    if not api.WEBHOOK.fullmatch(api.secret(channel["hook"], protect=False).decode()):
        return "credential"
    api.poll(db, STATE, STATE / "live")
    return api.public(db)["bingx"]["status"] or "watching"


def watch(api):
    def wait_for_parent():
        try:
            sys.stdin.buffer.read(1)
        finally:
            STOP.set()
    threading.Thread(target=wait_for_parent, daemon=True).start()
    folder = STATE / "notifications"
    while not STOP.is_set():
        try:
            with closing(api.database(STATE)) as db:
                state = tick(api, db)
        except Exception:
            state = "error"
        temp = folder / "observer.tmp"
        temp.write_text(json.dumps(dict(at=int(time.time()), state=state)), encoding="ascii")
        temp.replace(folder / "observer.json")
        STOP.wait(5)


def main(action):
    api = load()
    if action == "watch":
        watch(api)
        return
    if action in ("check", "configure"):
        check()
        if action == "check":
            return
    with closing(api.database(STATE)) as db:
        if action == "configure":
            activate(api, db, sys.stdin.buffer.readline(512).decode("ascii").strip())
        elif action != "status":
            raise ValueError
        status = api.public(db)["bingx"]
        status["since"] = db.execute("SELECT open FROM channels WHERE venue='bingx'").fetchone()[0]
        status["pending"] = db.execute("SELECT COUNT(*) FROM deliveries WHERE due IS NOT NULL").fetchone()[0]
        print(json.dumps(status))


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception as error:
        print(type(error).__name__, getattr(error, "name", None) if isinstance(error, ImportError) else "")
        sys.exit(1)
