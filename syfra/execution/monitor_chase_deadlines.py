"""Cancel working Monitor GTC entries independently of the account polling cycle."""

import sys
from contextlib import closing
from threading import Thread

from .bingx import SERVER_TIME
from .engine import safe_error
from .monitor_methods import cancel_expired
from .store import ExecutionError, dispatch_lock, matches_registration, now_ms, open_ledger, record_account_error, worker_accounts


PENDING_ACCOUNTS = """
    SELECT DISTINCT account FROM (
        SELECT o.account FROM monitor_chase_plans p JOIN orders o ON o.client_id=p.root WHERE p.state<>'done'
        UNION ALL SELECT o.account FROM monitor_exit_plans p JOIN orders o ON o.client_id=p.leaf
        WHERE p.state<>'done' AND p.expires IS NOT NULL AND o.status NOT IN ('filled','cancelled','rejected')
    ) WHERE 1
"""


def watch_account(root, ident, venue_factory, stop, *, dedicated=False):
    from .monitor_chase import cancel_expiring

    with closing(open_ledger(root)) as db:
        venue = binding = None
        while not stop.is_set() and db.execute(PENDING_ACCOUNTS + " AND account=?", (ident,)).fetchone():
            try:
                account = db.execute("SELECT * FROM accounts WHERE id=?", (ident,)).fetchone()
                config = worker_accounts(root / "accounts.json", dedicated=dedicated).get(ident)
                if not config:
                    return
                if not account or not matches_registration(account, config) or not account["uid"]:
                    raise ExecutionError("Verifique a conta vinculada à ordem GTC do Monitor.", 409)
                if venue is None or binding != (config, account["uid"]):
                    # Authenticate this adapter even when recovering a plan after a restart.
                    # This path can cancel its recorded orders while admission is suspended.
                    venue = venue_factory(config, allow_writes=True)
                    if account["venue"] == "bingx":
                        venue.call(SERVER_TIME, public=True)
                        uid = venue.identity(venue.call("account/v1/uid")["uid"])
                    else:
                        uid = venue.account([])["accountId"]
                    if uid != account["uid"]:
                        raise ExecutionError("Credentials belong to a different account.", 409)
                    binding = (config, account["uid"])
                cancel_expiring(db, account, venue, now_ms)
                with dispatch_lock(db, ident):
                    cancel_expired(db, account, venue, now_ms())
            except Exception as exc:  # isolate a venue failure and retry the outstanding cancellation
                venue = binding = None
                reason = safe_error(exc)
                record_account_error(db, ident, reason, now_ms())
                print("Monitor GTC cancellation: " + reason, file=sys.stderr, flush=True)
                stop.wait(1)
            else:
                stop.wait(0.25)


def start_deadline_watchers(db, root, venue_factory, stop, threads, *, dedicated=False):
    for ident in list(threads):
        if not threads[ident].is_alive():
            del threads[ident]
    pending = [r[0] for r in db.execute(PENDING_ACCOUNTS)]
    configs = worker_accounts(root / "accounts.json", dedicated=dedicated) if pending else {}
    for ident in pending:
        if ident in configs and ident not in threads:
            thread = Thread(target=watch_account, args=(root, ident, venue_factory, stop),
                            kwargs={"dedicated": dedicated}, name="syfra-gtc-expiry", daemon=True)
            thread.start()
            threads[ident] = thread
