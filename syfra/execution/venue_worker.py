"""Run the Bybit consumer in its own service using the deployment's existing ledger."""
import argparse
import fcntl
import os
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import partial
from pathlib import Path
from threading import Event, Thread

from .account_worker import publish_account_heartbeat
from .monitor_chase_deadlines import start_deadline_watchers
from .store import ExecutionError, now_ms, open_ledger, record_account_error, worker_accounts
from .worker import EXIT_CHASE_POLL_SECONDS, poll_account, safe_error, wait_account_polls
from .venues import build_venue


def poll_registered(root, config, signals, factory, venue_factory):
    # A task may have waited in the pool while the host registration changed.
    if worker_accounts(root / "accounts.json", dedicated=True).get(config["id"]) != config:
        return "observe", None
    return poll_account(root, config, signals, factory, venue_factory)


def run(root, signals, factory, venue, venue_factory, stop):
    if venue != "bybit":
        raise ExecutionError("The dedicated worker supports Bybit only.")
    with (root / "worker-bybit.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ExecutionError("The dedicated Bybit worker is already running.", 409) from None
        with closing(open_ledger(root)) as db:
            from .health_service import supervise

            shadow = Thread(target=supervise, args=(root, factory, stop), kwargs={"dedicated": True},
                            name="syfra-bybit-shadow", daemon=True)
            shadow.start()
            running, retry_at, backoff = {}, {}, {}
            published, deadline_watchers = {}, {}
            revision = None
            next_heartbeat = 0
            try:
                with ThreadPoolExecutor(thread_name_prefix="syfra-bybit") as pool:
                    while not stop.is_set():
                        start_deadline_watchers(db, root, venue_factory, stop, deadline_watchers, dedicated=True)
                        accounts = worker_accounts(root / "accounts.json", dedicated=True)
                        if any(c["venue"] != venue for c in accounts.values()):
                            raise ExecutionError("Account outside the dedicated Bybit registry.", 409)
                        for ident in published.keys() - accounts.keys():
                            publish_account_heartbeat(db, published.pop(ident), None)
                        now = time.monotonic()
                        for ident, config in accounts.items():
                            if now >= next_heartbeat or published.get(ident) != config:
                                publish_account_heartbeat(db, config, now_ms())
                                published[ident] = config
                        if now >= next_heartbeat:
                            next_heartbeat = now + 1
                        for ident, future in list(running.items()):
                            if not future.done():
                                continue
                            del running[ident]
                            try:
                                mode, error = future.result()
                            except Exception as exc:
                                mode, error = "retry", safe_error(exc)
                                record_account_error(db, ident, error, now_ms())
                            backoff[ident] = min(30, backoff.get(ident, 1) * 2) if error else 1
                            if mode == "monitor_exit_chase" and not error:
                                retry_at[ident] = now + EXIT_CHASE_POLL_SECONDS
                            else:
                                retry_at[ident] = now + max(backoff[ident], 10 if mode == "observe" else 2)
                        current = db.execute("SELECT revision FROM meta WHERE id=1").fetchone()[0]
                        if current != revision:
                            retry_at.clear()
                            revision = current
                        for ident, config in accounts.items():
                            if stop.is_set():
                                break
                            if ident not in running and now >= retry_at.get(ident, 0):
                                running[ident] = pool.submit(poll_registered, root, config, signals, factory, venue_factory)
                        wait_account_polls(stop, accounts, running, retry_at)
            finally:
                stop.set()
                shadow.join(timeout=4)
                for thread in deadline_watchers.values():
                    thread.join()
                for config in published.values():
                    publish_account_heartbeat(db, config, None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--signals-db", type=Path, required=True)
    parser.add_argument("--factory", type=Path, required=True)
    parser.add_argument("--venue", choices=["bybit"], required=True)
    args = parser.parse_args()
    os.umask(0o077)
    stop = Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    try:
        run(args.state_dir, args.signals_db, args.factory, args.venue,
            partial(build_venue, catalog_root=args.state_dir), stop)
    except (ExecutionError, OSError) as exc:
        print(safe_error(exc), file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
