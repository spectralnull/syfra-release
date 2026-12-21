"""Finish reconciliation of BingX IOC orders submitted by older releases."""

from . import ticket_dispatch


def has_archive(db):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='signal_tests'"
    ).fetchone() is not None


def retire_pending(db):
    # Called under the singleton worker lock, before any account polls.
    if has_archive(db):
        db.execute(
            """UPDATE signal_tests SET status='cancelled', reason='Signal order tests retired.'
               WHERE status='queued' AND client_id IS NULL"""
        )


def cancellations(db, account, at):
    if not has_archive(db):
        return []
    # An explicit cancellation or an expired intent survives process restarts. Only
    # orders reserved by this request on this exact exchange account may be touched.
    return db.execute(
        """SELECT t.id,o.client_id,o.venue_id,o.symbol,o.side,o.qty
           FROM signal_tests t JOIN orders o ON o.client_id=t.client_id AND o.account=t.account
           WHERE t.account=? AND t.uid=? AND o.purpose='entry' AND o.receipt='test:' || t.id
           AND o.status IN ('open','partial','unknown','dispatching')
           AND (t.status='cancel_requested' OR (t.status='submitted' AND t.expires<=?))""",
        (account["id"], account["uid"], at),
    ).fetchall()


def settle(db, account):
    if has_archive(db):
        ticket_dispatch.settle(db, account, legacy=True)
