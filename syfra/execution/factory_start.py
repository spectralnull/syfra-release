"""Read local admission state and recover the user execution service for a Factory start."""

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import ExitStack, closing
from pathlib import Path

from research.account_runtime import runtime_root
from research.mss import is_mss

from .campaign_policy import read_proposal, selected_request, with_execution_terms
from .campaign_runtime import require_runtime_worker
from .account_worker import account_heartbeat, current_feature
from .allocation import require_allocation
from .monitor_methods import validate as validate_monitor_methods
from .research_binding import require_selection, research_target, selection_lock, selection_policy
from .service_scope import other_shared_account_active
from .spread_audit import require_entry_worker
from .store import (
    ExecutionError, account_binding, campaign, encode, external_db, factory_header, host_accounts,
    matches_registration, now_ms, open_ledger,
)


def service_status(root=None, live=None, venue=None):
    from .service_scope import unit_name
    try:
        result = subprocess.run(
            ["systemctl", "--user", "show", unit_name(venue),
             "--property=LoadState", "--property=ActiveState", "--property=MainPID"],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3, check=False,
        )
        info = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        if info.get("LoadState") == "not-found":
            return "missing"
        if not result.returncode and info.get("LoadState") == "loaded":
            state = info.get("ActiveState")
            if state == "active" and root is not None:
                from .service_scope import running_worker_scope
                pid = info.get("MainPID", "")
                if not pid.isdigit():
                    return "unknown"
                matches = running_worker_scope(int(pid), root, live, venue) if venue else running_worker_scope(int(pid), root, live)
                if matches is not True:
                    return "unknown"
            if state in ("active", "activating", "deactivating", "failed", "inactive"):
                return state
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def check_target(db, registry, target, factory, campaign_id, starting, resume, *, isolated=False):
    ident = target["accountId"]
    row = db.execute("SELECT * FROM accounts WHERE id=?", (ident,)).fetchone()
    if (
        row is None or not matches_registration(row, registry.get(ident))
        or (row["venue"], row["env"]) != (target["venue"], target["environment"])
        or not account_binding(row)
    ):
        raise ExecutionError("Connect and verify the selected venue account in Settings.", 409)
    require_allocation(db, row, "monitor")
    config = registry[ident]
    if not starting:
        heartbeat = account_heartbeat(db, config)
        require_runtime_worker(db, factory.parent, heartbeat, account=config)
    if starting and not isolated and other_shared_account_active(db, registry, ident):
        raise ExecutionError("Another live or draining account shares the stopped executor. "
                             "Review the accounts before starting the shared service.", 409)
    if row["mode"] not in ("observe", "live"):
        raise ExecutionError("The selected account is draining existing positions.", 409)

    request_id, selected_live = selected_request(factory)
    if campaign(factory) != campaign_id or not campaign_id:
        raise ExecutionError("The observed Factory campaign changed. Refresh the worker status.", 409)
    receipt = None
    if selected_live:
        receipt = research_target(factory, request_id, row)
        if receipt["campaignId"] != campaign_id:
            raise ExecutionError("The research receipt belongs to another campaign.", 409)
        selection = (factory, request_id, campaign_id, receipt["revision"])
        if resume:
            # Starting the account worker also services exits while new Monitor entries are paused.
            require_selection(*selection, already_admitted=True)
        if not starting:
            _, profile = factory_header(factory)
            research = profile.get("research_profile") or {}
            features = {**receipt, "exitMode": research.get("exitMode")}
            if not is_mss(research) and (receipt.get("useVenueLeverage") or research.get("backtestSizing")):
                features["authorizedEntryWindowSeconds"] = research.get("entryWindowSeconds", 30)
            methods = validate_monitor_methods(selection_policy(*selection).get("monitorExecution"), venue=row["venue"])
            require_entry_worker(db, features, heartbeat, research_terms=receipt,
                                 account=config, methods=methods)
    elif row["mode"] == "observe":
        raise ExecutionError("Select a research campaign bound to this live account.", 409)
    if row["mode"] == "live":
        proposal, _ = read_proposal(factory, row)
        policy = db.execute("SELECT policy_ref FROM policy_subscriptions WHERE account=?", (ident,)).fetchone()
        proposal = with_execution_terms(proposal, receipt, policy[0] if policy else None, environment=row["env"],
                                        reviewed_margin=json.loads(row["policy"] or "{}").get("reviewedMarginUsdt"))
        if not starting:
            require_entry_worker(db, proposal["policy"], heartbeat, account=config)
        subscription = db.execute(
            "SELECT request_id FROM research_subscriptions WHERE account=?", (ident,)
        ).fetchone()
        if (
            row["campaign"] != campaign_id or not policy or policy[0] != proposal["policyRef"]
            or (subscription[0] if subscription else None) != (request_id if selected_live else None)
        ):
            raise ExecutionError("The live authorization does not match the selected campaign and account.", 409)
    return row["mode"]


def monitor_control_status(root, live, target):
    """Offer controls only for the selected research destination and its current worker."""
    from .bingx_protection import WORKER_CAPABILITY

    unavailable = {"monitorCampaignId": None}
    try:
        config = host_accounts(live / "accounts.json").get(target["accountId"])
        if not config or (config["venue"], config["environment"]) != (target["venue"], target["environment"]):
            return unavailable
        with closing(open_ledger(live, read_only=True)) as db:
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM accounts WHERE id=?", (config["id"],)).fetchone()
            if (not row or not matches_registration(row, config) or not account_binding(row) or
                    row["mode"] not in ("live", "observe") or
                    not current_feature(db, config, "monitor_methods_worker", now_ms())):
                return unavailable
            factory = runtime_root(root, target, live=live) / "factory.json"
            request_id, selected_live = selected_request(factory)
            if not selected_live:
                return unavailable
            receipt = research_target(factory, request_id, row)
            campaign_id, profile = factory_header(factory)
            if receipt["campaignId"] != campaign_id:
                return unavailable
            if row["mode"] == "live":
                binding = db.execute("SELECT request_id FROM research_subscriptions WHERE account=?", (config["id"],)).fetchone()
                if row["campaign"] != campaign_id or not binding or binding[0] != request_id:
                    return unavailable
            bracket = (profile.get("research_profile") or {}).get("exitMode") == "sweep_wick_3r"
            result = {"monitorCampaignId": campaign_id, "bybitBracket": config["venue"] == "bybit" and bracket}
            if config["venue"] == "bingx" and current_feature(db, config, "bingx_order_types_worker", now_ms()):
                result["bingxOrderTypes"] = True
            if config["venue"] == "bingx" and current_feature(db, config, WORKER_CAPABILITY, now_ms()):
                result["bingxProtection"] = True
            return result
    except (OSError, KeyError, ValueError, TypeError, sqlite3.Error, ExecutionError):
        return unavailable


def perform(operation, root, live, command, status=None, start=None, check_scope=None):
    from functools import partial
    from .service_scope import check_unit_scope, service_venue, start_scoped_unit

    venue = service_venue(live, command.get("executionTarget"))
    status = status or partial(service_status, root, live, venue)
    if operation == "status":
        state = status()
        target = command.get("executionTarget")
        return {"state": state, **(monitor_control_status(root, live, target) if target and state == "active" else {})}
    state = status()
    check_scope = check_scope or partial(check_unit_scope, venue=venue)
    start = start or partial(start_scoped_unit, venue=venue)
    ensure = operation == "ensure"
    starting = state in ("inactive", "failed")
    # Keep receipts outside the execution ledger. A confirmed retry cannot revive a later
    # operator stop, and a partial start can only be retried for its original destination.
    with (
        closing(sqlite3.connect(live / "factory-start.sqlite3", timeout=2)) as receipts,
        receipts,
        ExitStack() as selection,
    ):
        receipts.execute("""CREATE TABLE IF NOT EXISTS starts (
            request_id TEXT PRIMARY KEY, envelope TEXT NOT NULL, confirmed INTEGER NOT NULL)""")
        receipts.execute("BEGIN IMMEDIATE")
        request_id = command["requestId"]
        envelope = encode([command["expectedRevision"], command["executionTarget"]])
        prior = receipts.execute("SELECT envelope,confirmed FROM starts WHERE request_id=?", (request_id,)).fetchone()
        if prior:
            if prior[0] != envelope:
                raise ExecutionError("Request ID already used for a different start.", 409)
            if prior[1]:
                return {"state": state, "confirmed": True}
        if state in ("missing", "unknown", "deactivating"):
            raise ExecutionError("Live executor service " + state + ". Check syfra-execution.service.", 503)
        scope = runtime_root(root, command["executionTarget"], live=live)
        factory = scope / "factory.json"
        if not (scope / "control.sqlite3").is_file():
            raise ExecutionError("This account is not bound to an active research campaign.", 409)
        selection.enter_context(selection_lock(factory, exclusive=ensure and starting))
        control = selection.enter_context(closing(external_db(scope / "control.sqlite3")))
        current = control.execute("SELECT revision,policy FROM commands ORDER BY revision DESC LIMIT 1").fetchone()
        if not current or current[0] != command["revision"]:
            raise ExecutionError("Controller revision changed. Refresh the worker status.", 409)
        if ensure and json.loads(current[1]).get("intent") != "start":
            raise ExecutionError("The campaign is paused. Refresh the worker status.", 409)
        if not ensure or not starting:
            check_scope(root, live)
        with closing(open_ledger(live, read_only=True)) as db:
            db.execute("BEGIN")
            mode = check_target(
                db, host_accounts(live / "accounts.json"), command["executionTarget"], factory,
                command["campaignId"], starting, ensure, isolated=bool(venue),
            )
        if ensure and starting:
            start(root, live)  # Also checks the effective unit paths immediately before launch.
            state = status()
            if state not in ("active", "activating"):
                raise ExecutionError("Live executor did not start. Check syfra-execution.service and retry.", 503)
        receipts.execute("INSERT OR REPLACE INTO starts VALUES(?,?,?)", (request_id, envelope, int(ensure)))
        return {"state": state, "mode": mode}


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("status", "check", "ensure"))
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--live-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(4096)
        command = {} if args.operation == "status" and not raw else json.loads(raw)
        reply = perform(args.operation, args.state_dir, args.live_dir, command)
        print(encode({"status": 200, "body": reply}))
    except ExecutionError as error:
        print(encode({"status": error.status, "body": {"error": str(error)}}))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error):
        print(encode({"status": 503, "body": {"error": "Live executor admission state unavailable."}}))


if __name__ == "__main__":
    main()
