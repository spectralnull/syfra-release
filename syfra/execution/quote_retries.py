"""Pre-reservation waits scoped to one live authorization.

The historical bybit_quote_retries table stores Bybit signal envelopes for both
execution venues. Never reconstruct work from historical refusals.
"""

import hashlib

from .store import ExecutionError, account_binding, encode, transaction

WAITING = "Awaiting a current Bybit execution quote."
EXPIRED = "Bybit entry receipt expired before dispatch."
WAITING_DEPTH = "Insufficient depth within the price bound. Waiting for liquidity within the signal window."
DEPTH_EXPIRED = "Signal expired while waiting for depth within the price bound."
DUPLICATE = "Duplicate receipt already waiting for liquidity."
PENDING = (WAITING, WAITING_DEPTH)
REVOKED = "Authorization or campaign changed."


def subscription(account):
    return hashlib.sha256(encode([account_binding(account), account["mode"], account["boundary"],
                                  account["campaign"], account["policy"]]).encode()).hexdigest()


def defer(db, account, seq, event, payload, at, expires, *, depth=None, strategy=None):
    """Inside the decision transaction. A recorded intent or terminal decision can never become a retry."""
    key = (account["id"], seq)
    receipt = event["entry_receipt_id"]
    reason = WAITING_DEPTH if account["venue"] == "bingx" else WAITING
    if at >= expires:
        return False
    if db.execute("SELECT 1 FROM orders WHERE account=? AND campaign=? AND receipt=? AND purpose='entry'",
                  (key[0], account["campaign"], receipt)).fetchone():
        return False
    recorded = db.execute("SELECT reason,receipt FROM decisions WHERE account=? AND seq=?", key).fetchone()
    binding = subscription(account)
    if recorded:
        if recorded["reason"] != reason or recorded["receipt"] != receipt:
            return False
        if not db.execute(
            """UPDATE bybit_quote_retries SET attempted=? WHERE account=? AND seq=?
               AND subscription=? AND expires=?""", (at, *key, binding, expires),
        ).rowcount:
            return False
    else:
        if reason == WAITING_DEPTH and depth is None:
            return False
        db.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?)",
                   (*key, at, event["signal_symbol"], receipt, strategy, reason))
        db.execute("INSERT INTO bybit_quote_retries VALUES(?,?,?,?,?,?)",
                   (*key, binding, expires, at, payload))
        db.execute("UPDATE accounts SET cursor=max(cursor,?),signal_ms=? WHERE id=?", (seq, at, key[0]))
    if depth is not None:
        # One bounded summary per receipt. Keep it when the final decision replaces the wait.
        db.execute("""INSERT INTO entry_depth_checks VALUES(?,?,?,?,?,1,?,?,?)
                      ON CONFLICT(account,seq) DO UPDATE SET at=excluded.at,checks=checks+1,
                      requested=excluded.requested,available=excluded.available,price_bound=excluded.price_bound""",
                   (*key, receipt, at, expires, str(depth.requested), str(depth.available), str(depth.price_bound)))
        db.execute("UPDATE decisions SET time=? WHERE account=? AND seq=?", (at, *key))
    return True


def record_decision(db, ident, seq, at, symbol, receipt, strategy, reason):
    """Replace a pending decision atomically. Its final outcome gets a new rowid for journal ingestion."""
    if reason == "entry reserved" and db.execute(
        "SELECT 1 FROM bybit_quote_retries WHERE account=? AND seq=? AND subscription=''", (ident, seq)
    ).fetchone():
        raise ExecutionError(REVOKED)
    removed = db.execute("""DELETE FROM bybit_quote_retries WHERE account=? AND seq=? AND EXISTS(
        SELECT 1 FROM decisions WHERE account=? AND seq=? AND receipt=? AND reason IN (?,?))""",
                         (ident, seq, ident, seq, receipt, *PENDING))
    values = (ident, seq, at, symbol, receipt, strategy, reason)
    if removed.rowcount:
        db.execute("INSERT OR REPLACE INTO decisions VALUES(?,?,?,?,?,?,?)", values)
    else:
        db.execute("INSERT OR IGNORE INTO decisions VALUES(?,?,?,?,?,?,?)", values)


def retire(db, account, at, *, paused=False):
    """Expire against the original deadline even if account reconciliation is unavailable."""
    ident = account["id"]
    binding = subscription(account)
    invalid = """SELECT r.seq,r.expires,d.symbol,d.receipt,d.reason,d.strategy FROM bybit_quote_retries r
        JOIN decisions d USING(account,seq) WHERE r.account=? AND (r.expires<=? OR r.subscription<>? OR ?)"""
    args = (ident, at, binding, paused)
    if db.execute(invalid + " LIMIT 1", args).fetchone() is None:
        return
    with transaction(db):
        for row in db.execute(invalid, args).fetchall():
            reason = "Resume the research campaign before opening new live positions." if paused else REVOKED
            if at >= row["expires"]:
                reason = DEPTH_EXPIRED if row["reason"] == WAITING_DEPTH else EXPIRED
            record_decision(db, ident, row["seq"], at, row["symbol"], row["receipt"], row["strategy"], reason)


def after_fresh(db, account, queue):
    """Snapshot one old candidate before consuming new receipts, then give new receipts first turn."""
    args = (account["id"], subscription(account))
    row = db.execute("""SELECT seq FROM bybit_quote_retries WHERE account=? AND subscription=?
                        ORDER BY attempted,seq LIMIT 1""", args).fetchone()
    yield from queue
    if row:
        # Fresh admissions may have taken time or changed account state.
        yield from db.execute("SELECT seq,payload FROM bybit_quote_retries WHERE account=? AND subscription=? AND seq=?",
                              (*args, row["seq"])).fetchall()


def duplicate(db, ident, event):
    receipt, symbol = event.get("entry_receipt_id"), event.get("signal_symbol")
    if not isinstance(receipt, str) or not isinstance(symbol, str):
        return False
    return db.execute("""SELECT 1 FROM decisions WHERE account=? AND receipt=? AND symbol=?
                         AND reason=? LIMIT 1""", (ident, receipt, symbol, WAITING_DEPTH)).fetchone() is not None


def depth_candidate(db, account):
    """Return at most one candidate. A busy account never has to drain a retry batch."""
    return db.execute("""SELECT r.seq,r.payload,r.attempted,r.expires,d.strategy FROM bybit_quote_retries r
        JOIN decisions d USING(account,seq)
        WHERE r.account=? AND r.subscription=? AND d.reason=?
        ORDER BY r.attempted,r.seq LIMIT 1""", (account["id"], subscription(account), WAITING_DEPTH)).fetchone()


def when_idle(db, account, queue, candidate, clock, interval, ready):
    """Yield all new receipts OR one retry. Rotate even if a transport read fails."""
    busy = False
    for item in queue:
        busy = True
        yield item
    at = clock()
    if busy or not candidate["attempted"] + interval <= at < candidate["expires"] or not ready():
        return
    # A short compare-and-set only. Do not hold a write transaction across network reads.
    if db.execute("""UPDATE bybit_quote_retries SET attempted=? WHERE account=? AND seq=?
                     AND subscription=? AND attempted=?""",
                  (at, account["id"], candidate["seq"], subscription(account), candidate["attempted"])).rowcount:
        yield candidate["seq"], candidate["payload"]
