"""Presentation-only archive of individually selected, unfilled manual entries."""

import json
from decimal import Decimal, InvalidOperation

from .store import ExecutionError, transaction


def _unfilled_entries(db, account, selection, params):
    rows = db.execute(
        f"""SELECT t.id,t.client_id,o.filled
            FROM manual_tickets t
            LEFT JOIN orders o ON o.account=t.account AND o.client_id=t.client_id
            WHERE t.account=? AND t.id IN ({selection})
              AND t.action='open' AND t.status IN ('failed','cancelled')
              AND NOT EXISTS (SELECT 1 FROM orders other WHERE other.account=t.account
                  AND other.receipt='manual:' || t.id AND other.client_id IS NOT t.client_id)
              AND (t.client_id IS NULL OR (
                  o.purpose='entry' AND o.receipt='manual:' || t.id
                  AND o.status IN ('cancelled','rejected')
                  AND NOT EXISTS (SELECT 1 FROM fills f WHERE f.account=o.account
                      AND f.symbol=o.symbol AND f.order_id=o.venue_id)))""",
        (account, *params),
    )
    result = {}
    for ticket, client, filled in rows:
        if client is not None:
            try:
                amount = Decimal(filled)
            except (TypeError, InvalidOperation):
                continue
            if not amount.is_finite() or amount != 0:
                continue
        result[ticket] = client
    return result


def hidden_manual_history(db, account):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hidden_manual_tickets'"
    ).fetchone():
        return (), ()
    # A later fill or correction must restore the order to the visible history.
    entries = _unfilled_entries(db, account,
        "SELECT ticket_id FROM hidden_manual_tickets WHERE account=?", (account,))
    return tuple(entries), tuple(client for client in entries.values() if client is not None)


def archive_manual_tickets(db, account, ticket_ids):
    ids = tuple(dict.fromkeys(ticket_ids))
    if not ids:
        return
    with transaction(db):
        entries = _unfilled_entries(db, account, "SELECT value FROM json_each(?)", (json.dumps(ids),))
        if set(entries) != set(ids):
            raise ExecutionError("A seleção contém uma ordem ausente, pendente ou com execução.", 409)
        db.execute("""CREATE TABLE IF NOT EXISTS hidden_manual_tickets(
            account TEXT NOT NULL REFERENCES accounts(id),
            ticket_id TEXT NOT NULL REFERENCES manual_tickets(id),
            PRIMARY KEY(account,ticket_id))""")
        db.executemany("INSERT OR IGNORE INTO hidden_manual_tickets(account,ticket_id) VALUES (?,?)",
                       ((account, ticket) for ticket in ids))
