"""Read-only checks of campaign and executor state. Never rewind ledgers or assume unknown exposure is zero."""
from contextlib import closing
import hashlib
import json
import time
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / part) for part in ("deployment/service", "engine", "runtime/zustmme",
                                               "runtime/syfra", "runtime/quantinsight/src")]
from windows_locks import install
install()
from ops.control_state import active_lock, ControlGate
from monitor.wallets import status


def compatible_paper(root, target):
    current = json.loads((root.parent/"installation.json").read_bytes())
    before = json.loads((target.parent/current["backend"]/"manifest.json").read_bytes())
    after = json.loads((target/"manifest.json").read_bytes())
    if (before["backendSha256"] != current["backendSha256"] or
            before["stateSchema"] != after["stateSchema"] or before["runtime"] != after["runtime"]):
        return False
    for name in ("zustmme","quantinsight"):
        if before["sources"][name]["contentSha256"] != after["sources"][name]["contentSha256"]:
            return False
    def workers(manifest):
        return {k:v for k,v in manifest["files"].items() if k.startswith("runtime/zustmme/")
                and k != "runtime/zustmme/ops/control.py"}
    return bool(workers(before)) and workers(before) == workers(after)


def check_campaign(root, policy, target, preflight):
    command = (policy.get("lastCommand") or {}).get("action")
    paused = policy.get("intent") == "pause" and command == "pause" and policy.get("paperEntries",True) is True
    if policy.get("intent") and command != "reset":
        if not paused or not target or not compatible_paper(root,target):
            raise ValueError("Campaign checkpoint requires compatible maintenance")
    if active_lock(root/"syfra-power.lock"):
        raise ValueError("Power command in progress")
    for role, name in (("factory","factory.lock"),("monitor","monitor/monitor.lock")):
        if not active_lock(root/name):
            continue
        # The SCM may recover a paused Paper worker stalled during initial
        # imports. A Factory that has started research must drain first.
        if not preflight or not paused or not active_lock(root/"control-supervisor.lock"):
            raise ValueError("Active worker")
        state = json.loads((root/"windows-status.json").read_bytes())
        if (state["phase"]!="on" or abs(time.time()-state["at"])>30 or state["errors"]
                or not state["workers"].get(role) or set(state["workers"])-{"monitor","factory","execution"}):
            raise ValueError("Cannot confirm paused worker ownership")
        if role=="factory" and any((root/item).exists() for item in
                ("factory.json","catalogs","catalog.json.gz","campaigns","control-factory-error.json")):
            raise ValueError("Factory still draining")
    return hashlib.sha256(json.dumps(policy,sort_keys=True).encode()).hexdigest()


def check(root, target=None, preflight=False, transfer_from=None, phase=None):
    transfer = ""
    if transfer_from:
        from observed_transfer import reconcile
        transfer = reconcile(root, transfer_from, phase, check_idle,
                             lambda: target is not None and compatible_paper(root, target))
    if not root.exists():
        return check_campaign(root,ControlGate(root).policy(),target,preflight)
    live = root/"live"
    ledger = live/"execution.sqlite3"
    if not transfer:
        if any((live/name).exists() for name in ("accounts.json","accounts-bybit.json")) or any((root/"account-runtimes").glob("*/*/*")):
            raise ValueError("Live state requires separate reconciliation and ownership transfer")
        if ledger.exists():
            # The Windows executor creates an empty database before the first registration.
            if not (root.parent/"installation.json").is_file() or json.loads(
                    (root.parent/"installation.json").read_bytes()).get("bingx") is not True:
                raise ValueError("Unrecognized live ledger")
            with closing(sqlite3.connect(ledger.as_uri()+"?mode=ro",uri=True)) as conn:
                if conn.execute("SELECT revision FROM meta WHERE id=1").fetchone() != (0,):
                    raise ValueError("Live state requires reconciliation")
                for table in ("accounts","orders","manual_tickets","commands"):
                    if conn.execute("SELECT 1 FROM "+table+" LIMIT 1").fetchone():
                        raise ValueError("Live activity requires reconciliation")

    for db in root.rglob("*.sqlite3"):
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as conn:
            if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite integrity failure")
    check_idle(root)
    policy = ControlGate(root).policy()
    fingerprint = check_campaign(root,policy,target,preflight)
    return fingerprint + transfer


def check_idle(root, isolated=False):
    for request in (root/"research/databank-tests").glob("*.json"):
        record = json.loads(request.read_bytes())
        if record["status"] in ("queued","running") or ("paperRun" in record["period"] and record["status"]!="completed"):
            raise ValueError("Databank or Paper portfolio needs reconciliation")
    for wallet in status(root/"monitor")["wallets"]:
        if wallet["positions"] or wallet.get("pendingEntries",0):
            raise ValueError("Paper exposure or outstanding order")
    if (root/"research/requests.sqlite3").exists():
        path = root/"research/requests.sqlite3"
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as conn:
            if conn.execute("SELECT 1 FROM requests WHERE status IN ('received','interpreting','interpreted') LIMIT 1").fetchone():
                raise ValueError("Research still in progress")
            if isolated and conn.execute("SELECT 1 FROM research_live_starts WHERE status='pending'").fetchone():
                raise ValueError("Live start still pending")


if __name__ == "__main__":
    phase = sys.argv[3]
    print(check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), phase in ("preflight", "fenced"),
                sys.argv[4] if len(sys.argv) == 5 else None, phase))
