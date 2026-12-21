"""Loopback API subprocess and independent Linux service for live execution."""

import argparse
import fcntl
import json
import os
import sqlite3
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
from functools import partial
from pathlib import Path
from threading import Event, Thread

from .bingx_diagnostics import STREAM_CHANGED, STREAM_CONNECTING
from .campaign_runtime import account_files, account_runtime
from .catalog import catalog_status, refresh_catalog
from .engine import command, cycle_account, projection, safe_error, watching
from .store import (
    ExecutionError,
    encode,
    host_accounts,
    now_ms,
    open_ledger,
    record_account_error,
    transaction,
    worker_accounts,
)

CATALOG_ENVIRONMENTS = ("mainnet", "vst")
EXIT_CHASE_POLL_SECONDS = 0.25


def sync_listings(root, environment, stop):
    """Public I/O runs independently of account polling and scheduled exits."""
    while not stop.is_set():
        try:
            status = refresh_catalog(root, environment)
            next_check = status["nextRefreshMs"]
            delay = max(1, (next_check - now_ms()) / 1000) if next_check else 1
        except Exception as exc:  # noqa: BLE001 -- retry one environment without interrupting accounts
            print(f"BingX {environment} catalog: {safe_error(exc)}", file=sys.stderr, flush=True)
            delay = 60
        stop.wait(delay)


def public_projection(db, registry, root, factory):
    from .wallet_view import wallet_ledger

    def factory_for(config):
        return account_runtime(Path(factory).parent, config, live=root) / "factory.json"

    result = projection(db, registry, factory_for=factory_for if factory else None)
    result["catalogs"] = {env: catalog_status(root, env) for env in CATALOG_ENVIRONMENTS}
    for account in result["accounts"]:
        as_of = account["positionSnapshotMs"] or account["lastReconciledMs"]
        account["walletDay"] = None
        if account["connected"] and not account["historyBackfillIssue"]:
            try:
                account["walletDay"] = wallet_ledger(db, account["id"], as_of)
            except sqlite3.DatabaseError:
                # Optional historical metrics may be unavailable on a legacy ledger.
                # Keep the reconciled positions and balances available to the terminal.
                pass
    return result


def refresh_from_terminal(root, environment):
    # Several terminal tabs may request the same public snapshot at once. Respect
    # the retry interval after an upstream error and reuse very recent successes.
    state = catalog_status(root, environment)
    now = now_ms()
    retry_pending = state["lastError"] and (state["nextRefreshMs"] or 0) > now
    just_updated = state["updatedAtMs"] is not None and 0 <= now - state["updatedAtMs"] < 60_000
    if not (retry_pending or just_updated):
        refresh_catalog(root, environment, force=True)


def poll_account(root, config, signals, factory, venue_factory):
    from . import monitor_chase, monitor_methods
    from .ticket_dispatch import pending

    with closing(open_ledger(root)) as db:
        signals, factory = account_files(signals, factory, config, live=root)
        cycle_account(db, config, signals, factory, venue_factory, wait_for_signals=True)
        row = db.execute("SELECT mode,error FROM accounts WHERE id=?", (config["id"],)).fetchone()
        if row and monitor_methods.urgent_exit_chase(db, config["id"], now_ms()):
            return "monitor_exit_chase", row["error"]
        if row and monitor_chase.pending(db, config["id"]):
            return "monitor_chase", row["error"]
        if row and row["mode"] == "observe" and pending(db, config["id"]):
            return "manual", row["error"]
        return (
            ("watch" if watching(db, config["id"]) else row["mode"], row["error"])
            if row
            else ("observe", None)
        )


def poll_shared(root, config, signals, factory, venue_factory):
    if worker_accounts(root / "accounts.json").get(config["id"]) != config:
        return "observe", None
    return poll_account(root, config, signals, factory, venue_factory)


def wait_account_polls(stop, accounts, running, retry_at):
    # Wake when a poll creates a short Chase window, including its first order.
    now = time.monotonic()
    next_poll = min((retry_at[ident] for ident in accounts if ident not in running and ident in retry_at),
                    default=now + 1)
    delay = max(0, min(1, next_poll - now))
    if running:
        wait(running.values(), timeout=delay, return_when=FIRST_COMPLETED)
    else:
        stop.wait(delay)


def publish_heartbeat(db, at):
    with transaction(db):
        db.execute("UPDATE meta SET heartbeat=? WHERE id=1", (at,))
        db.execute("INSERT OR REPLACE INTO research_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO account_runtime_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO policy_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO position_slots_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO monitor_margin_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO fixed_margin_slot_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO destination_replay_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO position_sizing_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO mss_execution_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO net_drag_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO position_close_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO technical_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO bingx_spread_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO bingx_entry_spread_cap_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO bybit_entry_spread_cap_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO monitor_methods_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO monitor_passive_chase_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO bybit_market_entry_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO research_leverage_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO allocation_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO sweep_bracket_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO bingx_sweep_execution_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO bingx_protection_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO ticket_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO bingx_order_types_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO manual_gtc_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO chase_worker VALUES(1,?)", (at,))
        db.execute("INSERT OR REPLACE INTO bybit_chase_worker VALUES(1,?)", (at,))


def run(root, signals, factory, venue_factory):
    # One deployment-wide writer. Each account owns a separate ledger namespace.
    with closing(open_ledger(root)) as db, (root / "worker.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ExecutionError("An execution worker already owns this ledger.", 409) from None
        from .bingx_stream import stop_account
        from .capital import watch as watch_capital
        from .health_service import supervise
        from .legacy_signal_orders import retire_pending
        from .monitor_chase_deadlines import start_deadline_watchers

        retire_pending(db)

        stop = Event()
        background_threads = [
            Thread(target=sync_listings, args=(root, env, stop), name=f"syfra-listings-{env}", daemon=True)
            for env in CATALOG_ENVIRONMENTS
        ]
        background_threads.append(
            Thread(target=watch_capital, args=(root, venue_factory, stop), name="syfra-capital", daemon=True)
        )
        background_threads.append(
            Thread(target=supervise, args=(root, factory, stop), name="syfra-shadow", daemon=True)
        )
        for thread in background_threads:
            thread.start()
        running, retry_at, backoff = {}, {}, {}
        deadline_watchers = {}
        last_revision = None
        next_heartbeat = 0
        try:
            with ThreadPoolExecutor(thread_name_prefix="syfra-account") as pool:
                while True:
                    now = time.monotonic()
                    if now >= next_heartbeat:
                        publish_heartbeat(db, now_ms())
                        next_heartbeat = now + 1
                    start_deadline_watchers(db, root, venue_factory, stop, deadline_watchers)
                    now = time.monotonic()
                    for ident, future in list(running.items()):
                        if not future.done():
                            continue
                        del running[ident]
                        try:
                            mode, error = future.result()
                        except Exception as exc:  # noqa: BLE001 -- isolate failure to this account
                            saved = db.execute("SELECT mode FROM accounts WHERE id=?", (ident,)).fetchone()
                            mode, error = (saved["mode"] if saved else "observe"), safe_error(exc)
                            record_account_error(db, ident, error, now_ms())
                        # A fresh snapshot is expected on startup or after a private event.
                        # Each poll still performs full REST/stream reconciliation.
                        failing = error is not None and error not in (STREAM_CHANGED, STREAM_CONNECTING)
                        backoff[ident] = min(30, backoff.get(ident, 1) * 2) if failing else 1
                        if mode == "monitor_exit_chase" and not failing:
                            retry_at[ident] = now + EXIT_CHASE_POLL_SECONDS
                        elif mode == "monitor_chase" and not failing:
                            retry_at[ident] = now + 1
                        else:
                            retry_at[ident] = now + max(backoff[ident], 10 if mode == "observe" else 2)
                    accounts = {}
                    try:
                        accounts = worker_accounts(root / "accounts.json")
                        revision = db.execute("SELECT revision FROM meta WHERE id=1").fetchone()[0]
                        if revision != last_revision:
                            # Wake an idle observed account on an operator confirmation or cancellation.
                            for (ident,) in db.execute(
                                """SELECT DISTINCT account FROM manual_tickets
                                   WHERE status IN ('queued','cancel_requested')"""
                            ):
                                retry_at.pop(ident, None)
                            last_revision = revision
                        for ident, config in accounts.items():
                            if ident not in running and now >= retry_at.get(ident, 0):
                                running[ident] = pool.submit(
                                    poll_shared, root, config, signals, factory, venue_factory
                                )
                        for row in db.execute(
                            "SELECT id,env,uid FROM accounts WHERE venue='bingx' AND uid IS NOT NULL"
                        ):
                            if row["id"] not in accounts and row["id"] not in running:
                                stop_account(row["env"], row["uid"])
                    except ExecutionError as exc:
                        print(safe_error(exc), file=sys.stderr, flush=True)
                    wait_account_polls(stop, accounts, running, retry_at)
        finally:
            stop.set()
            for thread in deadline_watchers.values():
                thread.join()
            for thread in background_threads:
                thread.join()
            publish_heartbeat(db, None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--signals-db", type=Path, required=True)
    parser.add_argument("--factory", type=Path, required=True)
    parser.add_argument("action", choices=["status", "onboard-bybit", "manual-quote", "chase-quote", "command", "run"])
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.action == "status":
            with closing(open_ledger(args.state_dir, read_only=True)) as db:
                db.execute("BEGIN")
                reply = public_projection(
                    db, host_accounts(args.state_dir / "accounts.json"), args.state_dir, args.factory
                )
        else:
            from .venues import build_venue

            venue_factory = partial(build_venue, catalog_root=args.state_dir)
            if args.action == "run":
                from . import health_capture
                health_capture.start(args.state_dir)
                run(args.state_dir, args.signals_db, args.factory, venue_factory)
                return 0
            raw = sys.stdin.buffer.read(16385)
            if len(raw) > 16384:
                raise ExecutionError("Execution command too large.")
            try:
                cmd = json.loads(raw)
            except ValueError:
                raise ExecutionError("Invalid execution command JSON.") from None
            if args.action == "onboard-bybit":
                from .account_onboarding import configure_bybit

                print(encode(configure_bybit(args.state_dir, cmd)))
                return 0
            if args.action in ("manual-quote", "chase-quote"):
                from .manual_quote import manual_quote
                from .manual_chase import chase_quote

                with closing(open_ledger(args.state_dir, read_only=True)) as db:
                    review = chase_quote if args.action == "chase-quote" else manual_quote
                    reply = review(db, host_accounts(args.state_dir / "accounts.json"), cmd, venue_factory)
                print(encode(reply))
                return 0
            public_refresh = isinstance(cmd, dict) and cmd.get("action") == "refresh-catalog"
            if public_refresh:
                if (
                    set(cmd) != {"action", "requestId", "expectedRevision", "environment"}
                    or cmd["environment"] not in CATALOG_ENVIRONMENTS
                ):
                    raise ExecutionError("Select a BingX catalog environment.")
                refresh_from_terminal(args.state_dir, cmd["environment"])
            with closing(open_ledger(args.state_dir, read_only=public_refresh)) as db:
                registry = host_accounts(args.state_dir / "accounts.json")
                if not public_refresh:
                    signals, factory = args.signals_db, args.factory
                    if isinstance(cmd, dict) and cmd.get("action") in ("arm", "arm-research", "watch"):
                        config = registry.get(cmd.get("accountId"))
                        if config:
                            signals, factory = account_files(signals, factory, config, live=args.state_dir)
                    command(db, registry, cmd, signals, factory, venue_factory,
                            read_registry=partial(host_accounts, args.state_dir / "accounts.json"))
                reply = public_projection(db, registry, args.state_dir, args.factory)
        print(encode(reply))
        return 0
    except Exception as exc:  # noqa: BLE001 -- the CLI protocol exposes only sanitized errors
        print(encode({"error": safe_error(exc), "status": getattr(exc, "status", 503)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
