"""Opt-in handoff for idle Windows accounts in observation, never for trading."""
from contextlib import closing
import hashlib
import json
import os
import sqlite3
import time

from bingx_host import registry, config_target
from execution.store import external_db
from execution.position_view import linked_positions
from execution.venues import build_venue
from ops.control_state import active_lock, ControlGate
from research.account_runtime import PAPER, isolated_path
from research.admission import scope_key


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def flat(snapshot, uid):
    require(snapshot["accountId"] == uid and snapshot["positions"] == [] and snapshot["openOrders"] == []
            and not snapshot.get("positionFillHistoryPending"), "Exposure, pending fills or identity mismatch")


def read_account(config):
    try:
        return build_venue(config, allow_writes=False).account([])
    except Exception:
        raise ValueError("Could not verify account directly in read-only mode") from None


def inspect_ledger(live, configs):
    identity = []
    with closing(external_db(live/"execution.sqlite3")) as db:
        db.execute("BEGIN")
        rows = db.execute("SELECT id,venue,env,uid,mode,campaign,policy,snapshot,reconciled,error FROM accounts ORDER BY id").fetchall()
        require(configs and set(configs) == {r[0] for r in rows}, "Different execution registry")
        for ident, venue, env, uid, mode, campaign, policy, raw, stamp, error in rows:
            config = configs[ident]
            require(mode == "observe" and not error and uid and
                    (venue, env, uid) == (config["venue"], config["environment"], config["expected_uid_sha256"]),
                    "Account not confirmed in observation")
            snap = json.loads(raw)
            flat(snap, uid)
            now = time.time_ns()//1_000_000
            require(all(type(t) is int and -2000 <= now-t <= 60000
                        for t in (stamp, snap["positionSnapshotMs"])), "Stale reconciliation")
            db.row_factory = sqlite3.Row
            _, view = linked_positions(db, ident, [])
            db.row_factory = None
            require(not view["divergent"] and all(r["closedAt"] is not None for r in view["records"]),
                    "Unresolved local position")
            identity.append((ident, venue, env, uid, mode, campaign, policy))
        require(not db.execute("SELECT 1 FROM orders WHERE status NOT IN ('filled','cancelled','rejected')").fetchone()
                and not db.execute("SELECT 1 FROM manual_tickets WHERE status NOT IN ('cancelled','rejected','failed','expired','filled')").fetchone()
                and not db.execute("SELECT 1 FROM manual_chase_plans WHERE active!=0").fetchone(),
                "Outstanding order or ticket")
        revision, = db.execute("SELECT revision FROM meta WHERE id=1").fetchone()
        for table in ("commands", "orders", "fills", "manual_tickets"):
            identity.append(db.execute("SELECT count(*) FROM " + table).fetchone())
    return revision, identity


def verify_joint_pause(folder, policy, campaign):
    """Bind the Factory pause and the Monitor acknowledgement to the controller journal."""
    revision = policy["revision"]
    factory_rev = policy.get("factoryRevision")
    require(type(factory_rev) is int and 0 < factory_rev < revision
            and policy["lastCommand"].get("revision") == revision, "Missing pause revisions")
    with closing(external_db(folder/"control.sqlite3")) as db:
        rows = db.execute("SELECT command,policy FROM commands WHERE revision IN (?,?) ORDER BY revision",
                          (factory_rev, revision)).fetchall()
    require(len(rows) == 2, "Missing pause receipts")
    factory_cmd, previous = map(json.loads, rows[0])
    monitor_cmd, current = map(json.loads, rows[1])
    require(factory_cmd.get("action") == "pause" and previous.get("intent") == "pause"
            and previous.get("revision") == factory_rev and previous.get("paperEntries") is False
            and previous.get("researchProfile") == policy.get("researchProfile")
            and monitor_cmd.get("action") == "pause-monitor" and monitor_cmd.get("campaignId") == campaign
            and monitor_cmd.get("expectedRevision") == revision - 1 and current == policy,
            "Pause receipts do not match the completed campaign")


def paused_selection(folder, policy, compatible):
    """A completed, signals-only selection can survive a compatible maintenance window."""
    require(policy.get("intent") in ("start", "pause") and policy.get("monitorPaused") is True
            and policy.get("paperEntries") is False
            and (policy.get("lastCommand") or {}).get("action") == "pause-monitor"
            and type(policy.get("revision")) is int and compatible(), "Campaign not idle")
    factory = json.loads((folder/"factory.json").read_bytes())
    monitor = json.loads((folder/"monitor/status.json").read_bytes())
    campaign = factory.get("campaign_id")
    require(campaign and factory.get("status") == "completed" and monitor.get("campaign_id") == campaign
            and monitor.get("applied_revision") == policy["revision"]
            and monitor.get("paperEntries") is False and monitor.get("admission_state") == "blocked"
            and not monitor.get("errors"), "Monitor did not acknowledge the pause")
    if policy["intent"] == "pause":
        verify_joint_pause(folder, policy, campaign)
    return campaign, hashlib.sha256(json.dumps(factory,sort_keys=True).encode()).hexdigest()


def reconcile(root, source, phase, check_idle, compatible):
    """Verify the old owner, then the maintenance fence, then the release of all locks."""
    home = root.parent
    live = root/"live"
    pointer = json.loads((home/"installation.json").read_bytes())
    stopped = phase == "stopped"
    require(phase in ("preflight","fenced","stopped") and pointer["backend"] == source
            and pointer["bingx"] is True and pointer["maintenance"] is (phase != "preflight"),
            "Wrong backend or maintenance state")
    os.environ["SYFRA_HOME"] = str(home)
    controls = root/"account-runtimes"
    require(not (live/"accounts-bybit.json").exists() and not (controls/"paper").exists()
            and json.loads((controls/"legacy-owner.json").read_bytes()) == PAPER, "Unexpected ownership")
    configs = registry(root)
    paths = {isolated_path(root,config_target(c)): "monitor:"+scope_key(config_target(c)) for c in configs.values()}
    require(paths and set(controls.glob("*/*/*")) == set(paths), "Unregistered runtime")
    power = json.loads((root/"syfra-power.json").read_bytes())
    require(power["phase"] == "on" and power["generation"], "Power intent changed")
    require(active_lock(live/"worker.lock") != stopped and active_lock(root/"control-supervisor.lock") != stopped,
            "Executor ownership mismatch")
    workers = {}
    if not stopped:
        health = json.loads((root/"windows-status.json").read_bytes())
        workers = health["workers"]
        require(health["phase"] == "on" and health["generation"] == power["generation"] and not health["errors"]
                and abs(time.time()-health["at"]) <= 15 and workers.get("execution")
                and not set(workers)-{"execution", *paths.values()}, "Unexpected workers or stale heartbeat")
    require(all(f.name == "ready.json" for f in (home/"exchange").iterdir()), "Execution request in progress")
    policies = {}
    for folder, label in paths.items():
        require(folder.resolve() == folder and folder.is_dir() and not active_lock(folder/"factory.lock")
                and active_lock(folder/"control-supervisor.lock") != stopped
                and active_lock(folder/"monitor/monitor.lock") == bool(workers.get(label)), "Campaign lock mismatch")
        policy = ControlGate(folder).policy()
        if policy.get("intent") and not (policy["intent"] == "pause" and policy.get("paperEntries") is False
                and (policy.get("lastCommand") or {}).get("action") == "reset"):
            require(stopped or workers.get(label), "Paused worker unavailable")
            campaign, checksum = paused_selection(folder, policy, compatible)
            with closing(external_db(live/"execution.sqlite3")) as db:
                require(db.execute("SELECT campaign FROM accounts WHERE id=?", (folder.name,)).fetchone() == (campaign,)
                        and all(not db.execute("SELECT 1 FROM "+table+" WHERE account=?", (folder.name,)).fetchone()
                                for table in ("policy_subscriptions", "research_subscriptions", "watchers"))
                        and not db.execute("SELECT 1 FROM bingx_sweep_protection WHERE retired IS NULL").fetchone(),
                        "Prior execution or protection is still active")
            policies["selection:"+label] = checksum
        check_idle(folder, True)
        policies[label] = policy
    checkpoint = inspect_ledger(live, configs)
    if phase != "fenced":
        for config in configs.values():
            flat(read_account(config), config["expected_uid_sha256"])
    return hashlib.sha256(json.dumps([source, power, configs, policies, checkpoint],sort_keys=True).encode()).hexdigest()
