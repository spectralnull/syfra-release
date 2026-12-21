"""Read confirmed, USDT-denominated cash flows for the Wallet's rolling day."""

from decimal import Decimal, InvalidOperation

from .position_view import order_origin
from .store import funding_gaps, has_external_close_fills


DAY_MS = 86_400_000


def amount(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def wallet_ledger(db, account, as_of):
    """Local reconciled fills, not the exchange's full historical account statement."""
    if not as_of:
        return None
    since = as_of - DAY_MS
    if not db.execute("SELECT 1 FROM history_cursor WHERE account=? AND until_ms>? LIMIT 1",
                      (account, since)).fetchone():
        return None  # An account without any recent backfill has unknown history.

    # An exchange-initiated exit can belong to a known entry. Only an explicit
    # reconciliation link authorizes attributing it to that entry's origin.
    external_join = ""
    external_receipt = "NULL"
    if has_external_close_fills(db):
        external_join = """LEFT JOIN external_close_fills x
                                ON x.account=f.account AND x.symbol=f.symbol AND x.fill_id=f.id
                           LEFT JOIN orders ext ON ext.client_id=x.entry_id AND ext.account=f.account
                                AND ext.symbol=f.symbol AND ext.purpose='entry'"""
        external_receipt = "ext.receipt"
    fills = db.execute(f"""
        SELECT json_extract(f.payload,'$.pnl'),json_extract(f.payload,'$.fee'),json_extract(f.payload,'$.feeAsset'),
               CASE WHEN count(o.client_id)=1 AND o.side=json_extract(f.payload,'$.side') THEN entry.receipt
                    WHEN count(o.client_id)=0 THEN {external_receipt} END
        FROM fills f
        LEFT JOIN orders o ON o.account=f.account AND o.symbol=f.symbol AND o.venue_id=f.order_id
        LEFT JOIN orders entry ON entry.client_id=coalesce(o.parent,o.client_id)
                       AND entry.account=f.account AND entry.symbol=f.symbol AND entry.purpose='entry'
        {external_join}
        WHERE f.account=? AND f.time>? AND f.time<=?
        GROUP BY f.symbol,f.id
    """, (account, since, as_of))
    totals = dict.fromkeys(("all", "monitor", "manual"), Decimal(0))
    for pnl, fee, asset, receipt in fills:
        pnl, fee = amount(pnl), amount(fee)
        net = pnl - fee if pnl is not None and fee is not None and asset == "USDT" else None
        origin = order_origin(receipt)
        for key in (("all", origin) if origin in ("manual", "monitor") else ("all",)):
            totals[key] = totals[key] + net if totals[key] is not None and net is not None else None
    # A settlement is scoped to a contract. Adding it to both position
    # origins, or guessing an allocation on a shared contract, is incorrect.
    for asset, value in db.execute("""
        SELECT json_extract(payload,'$.asset'),json_extract(payload,'$.amount') FROM funding
        WHERE account=? AND time>? AND time<=?
    """, (account, since, as_of)):
        funding = amount(value)
        if funding is None or asset != "USDT" or totals["all"] is None:
            totals["all"] = None
            break
        totals["all"] += funding
    if any(start <= as_of and end > since for start, end in funding_gaps(db, account).values()):
        totals["all"] = None  # Origin breakdowns are explicitly before funding.
    return {key: str(value) if value is not None else None for key, value in totals.items()}
