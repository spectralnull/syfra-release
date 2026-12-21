"""Admission, dispatch and recovery for confirmed Bybit signals."""

import hashlib
import json
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, nullcontext
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from fractions import Fraction
from itertools import chain
from pathlib import Path

from research.validation import V6_PRESET
from research.mss import ENTRY_WINDOW_SECONDS as MSS_ENTRY_WINDOW_SECONDS

from .account_errors import runtime_diagnostic
from .account_worker import account_heartbeat, worker_feature
from .allocation import (bucket_room, campaign_unsettled, margin_account, project_allocation,
                         require_allocation, save_allocation)
from .bingx import BingXEntryRejected, require_fill_history_start
from .bingx_permissions import IncomeDeferred
from .bingx_diagnostics import STREAM_CHANGED, is_bingx_request_diagnostic
from .bybit import BybitEntryExpired
from . import sweep_bracket, strategy_health, health_capture
from .campaign_policy import (
    bingx_limit_proposal, bingx_market_proposal, bound_selection, bybit_market_proposal, funded_policy, passive_chase_proposal, proposal_for_account,
)
from .campaign_runtime import require_runtime_worker, sequence_offset
from .external_closes import settle_external_closes
from .order_identity import cancel_order, matches_order, read_order
from .order_view import order_executions
from .position_view import linked_positions, order_origin, recent_fills
from .research_binding import ResearchPaused, SelectionChanged, selection_lock
from .spread_audit import BINGX_SPREAD_WARNING_BPS, require_entry_worker
from .store import (
    ExecutionError,
    SignalOutboxBusy,
    campaign,
    check_request,
    dispatch_lock,
    encode,
    external_db,
    factory_header,
    fills_through,
    funding_gaps,
    has_external_close_fills,
    has_ticket_margin,
    matches_registration,
    money,
    now_ms,
    producer,
    read_signal_rows,
    record_account_error,
    registration,
    transaction,
)
from .venue_http import VenueAPIError, VenueError

D = Decimal
FINAL = {"filled", "cancelled", "rejected"}
ORDER_STATES = FINAL | {"open", "partial"}
BAR = 900000
BINGX_SIGNAL_BATCH_SECONDS = 5
ENTRY_PRIORITY_MS = 40_000
ENTRY_QUOTE_ATTEMPTS = 3
QUOTE_RETRY_INTERVAL_MS = 1000
HISTORY_OVERLAP_MS = 60_000
QUOTE_SOURCE = {"bingx": "BingX execution", "bybit": "Bybit execution"}
QUOTE_CLOCK_LEAD_MS = 1000
UNATTRIBUTED_OPEN_ORDER = "Unattributed open order on this account."
PENDING_ORDER_RECONCILIATION = "Order pending reconciliation. New entries suspended."


class StreamReconciliationRequired(ExecutionError):
    """Restart the account cycle before admitting an unreserved signal."""


class QuoteTimingError(ExecutionError):
    """The sampled books do not meet the campaign's timing requirements."""


class InsufficientDepth(ExecutionError):
    """The sample does not cover the full order within its price bound."""

    def __init__(self, requested, available, price_bound):
        super().__init__("Insufficient depth within the price bound.")
        self.requested = requested
        self.available = available
        self.price_bound = price_bound


class RetryPreempted(Exception):
    """Leave the receipt pending and return to higher priority account work."""


def safe_error(exc):
    # Only locally-authored errors are eligible for a public projection.
    if isinstance(exc, (ExecutionError, VenueError)):
        return str(exc)
    return runtime_diagnostic(exc)


def client_id(*parts):
    return "sf" + hashlib.sha256(encode(parts).encode()).hexdigest()[:32]


def rows(db, sql, args):
    return list(db.execute(sql, args))


def active_orders(db, account):
    return rows(
        db,
        """SELECT o.*,a.venue FROM orders o JOIN accounts a ON a.id=o.account
           WHERE o.account=? AND o.status NOT IN ('filled','cancelled','rejected')""",
        (account,),
    )


def pending_market_close(db, account):
    return db.execute(
        """SELECT 1 FROM manual_tickets t JOIN orders o ON o.account=t.account AND o.client_id=t.client_id
           WHERE t.account=? AND t.uid=? AND t.action='close' AND t.status='submitted'
             AND o.price IS NULL AND o.status NOT IN ('filled','cancelled','rejected') LIMIT 1""",
        (account["id"], account["uid"]),
    ).fetchone() is not None


def attributed(db, account):
    """Signed, fill-backed positions. Each reduction references its originating entry."""
    result = {}
    for row in db.execute(
        """SELECT o.client_id,o.parent,o.purpose,o.side,o.symbol,o.strategy,o.due,
                             o.bar,o.reserved,o.qty,o.signal_symbol,o.campaign,o.receipt,o.mapping,f.payload
                             FROM fills f JOIN orders o ON o.account=f.account AND o.symbol=f.symbol
                             AND o.venue_id=f.order_id WHERE f.account=?
                             AND (o.purpose='entry' OR o.parent IS NOT NULL) ORDER BY f.time""",
        (account,),
    ):
        key = row["parent"] or row["client_id"]
        cost = D(row["reserved"]) / D(row["qty"]) if row["purpose"] == "entry" else D(0)
        pos = result.setdefault(
            key,
            {**dict(row), "entry": key, "net": D(0), "cost": D(0), "entry_qty": D(0), "entry_value": D(0),
             "entry_fills": {}},
        )
        fill = json.loads(row["payload"])
        qty = money(fill["qty"], positive=True)
        if cost:
            pos["cost"] = max(pos["cost"], cost)
            pos["side"] = row["side"]
            pos["entry_qty"] += qty
            pos["entry_value"] += qty * money(fill["price"], positive=True)
            pos["entry_fills"][row["client_id"]] = pos["entry_fills"].get(row["client_id"], D(0)) + qty
        pos["net"] += qty if row["side"] == "buy" else -qty
    if result and has_external_close_fills(db):
        for entry, symbol, side, qty in db.execute(
            """SELECT x.entry_id,x.symbol,json_extract(f.payload,'$.side'),json_extract(f.payload,'$.qty')
               FROM external_close_fills x JOIN fills f
               ON f.account=x.account AND f.symbol=x.symbol AND f.id=x.fill_id WHERE x.account=?""", (account,),
        ):
            if entry in result and result[entry]["symbol"] == symbol:
                quantity = money(qty, positive=True)
                result[entry]["net"] += quantity if side == "buy" else -quantity
    return {k: v for k, v in result.items() if v["net"]}


def confirmed_positions(snap):
    result = {}
    for pos in snap["positions"]:
        symbol = pos["symbol"]
        if symbol in result or pos["side"] not in ("long", "short"):
            raise ExecutionError("Position mode or account exposure is ambiguous.")
        result[symbol] = money(pos["quantity"], positive=True) * (1 if pos["side"] == "long" else -1)
    return result


def unlinked_orders(db, account, open_orders):
    """Return unmatched venue orders and whether they could belong to a local intent."""
    if not open_orders:
        return
    local = active_orders(db, account)
    by_client = {row["client_id"]: row for row in local}
    by_native = {(r["symbol"], r["venue_id"]): r for r in local if r["venue_id"]}
    has_bingx_stops = any(o.get("orderType") == "STOP_MARKET" for o in open_orders) and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bingx_sweep_protection'"
    ).fetchone()
    for order in open_orders:
        client = order.get("clientId") or ""
        row = by_client.get(client) or by_native.get((order["symbol"], str(order.get("orderId"))))
        if row is not None and matches_order(db, row, order, row["venue_id"]):
            continue
        if has_bingx_stops and order.get("orderType") == "STOP_MARKET":
            from .bingx_sweep import native_stop

            linked = db.execute("""SELECT o.symbol,o.side,b.stop FROM bingx_sweep_protection s
                                   JOIN sweep_brackets b USING(entry) JOIN orders o ON o.client_id=s.entry
                                   WHERE o.account=? AND o.symbol=? AND s.stop_id=? AND s.retired IS NULL""",
                                (account, order["symbol"], str(order.get("orderId")))).fetchone()
            if linked and native_stop(order, linked, money(linked["stop"], positive=True)):
                continue
        # An open order with a syfra tag, contradictory identifiers or a known
        # terminal order ID must be reconciled before treating it as external.
        known = row is not None or re.fullmatch(r"sf[0-9a-f]{32}", client) or db.execute(
            """SELECT 1 FROM orders WHERE account=? AND (client_id=? OR (symbol=? AND venue_id=?)) LIMIT 1""",
            (account, client, order["symbol"], str(order.get("orderId"))),
        ).fetchone()
        yield order, bool(known)


def unattributed_open_orders(db, account, open_orders):
    return [order for order, _ in unlinked_orders(db, account, open_orders)]


def consistent(db, account, snap, *, allow_external=False, entry_symbol=None):
    real = confirmed_positions(snap)
    managed = attributed(db, account)
    known = {}
    for pos in managed.values():
        known[pos["symbol"]] = known.get(pos["symbol"], D(0)) + pos["net"]
    if any(real.get(symbol) != quantity for symbol, quantity in known.items()):
        raise ExecutionError("Account and attributed positions differ. Reconciliation required.", 409)
    external = real.keys() - known.keys()
    if external:
        # A reduce-only manual close of an exchange position has no syfra entry lot.
        # An outstanding entry on that contract could still acquire a fill.
        if not allow_external or any(
            order["symbol"] in external and not (
                order["purpose"] == "exit" and order["parent"] is None and order["receipt"].startswith("manual:")
            ) for order in active_orders(db, account)
        ):
            raise ExecutionError("Account and attributed positions differ. Reconciliation required.", 409)
    if entry_symbol in external:
        raise ExecutionError("An exchange position already occupies this contract.", 409)
    for order, conflicting in unlinked_orders(db, account, snap["openOrders"]):
        if conflicting or not allow_external:
            raise ExecutionError(UNATTRIBUTED_OPEN_ORDER, 409)
        if order["symbol"] == entry_symbol:
            raise ExecutionError("An exchange order already occupies this contract.", 409)


def verify_account(account, snap, *, write=False):
    if not snap.get("accountId"):
        raise ExecutionError("Venue did not confirm account identity.")
    if account["uid"] and account["uid"] != snap["accountId"]:
        raise ExecutionError("Credentials belong to a different account.", 409)
    money(snap["available"])
    money(snap["equity"])
    if write and (snap.get("oneWay") is not True or snap.get("canTrade") is not True):
        raise ExecutionError("One-way mode and futures trading permission must be confirmed.", 409)


def save_snapshot(db, account, snap, at, *, reconciles_fills=False):
    if not reconciles_fills and snap.get("positionFillHistoryPending") is not True:
        previous = db.execute("SELECT snapshot FROM accounts WHERE id=?", (account,)).fetchone()
        previous = json.loads(previous[0] or "{}") if previous else {}
        if previous.get("positionFillHistoryPending") is True:
            # A reconnect or balance refresh confirms exposure, not the missing execution history.
            snap = {**snap, "positionFillHistoryPending": True,
                    "positionSnapshotMs": snap.get("positionSnapshotMs", at if at is not None else previous["positionSnapshotMs"])}
            at = None
    db.execute(
        "UPDATE accounts SET snapshot=?,reconciled=coalesce(?,reconciled) WHERE id=?",
        (encode(snap), at, account),
    )


def account_for(db, ident):
    return db.execute("SELECT * FROM accounts WHERE id=?", (ident,)).fetchone()


def watching(db, ident):
    return db.execute("SELECT 1 FROM watchers WHERE account=?", (ident,)).fetchone() is not None


def instruments(v, symbols):
    result = {}
    for signal in symbols:
        inst = v.instrument(signal)
        if (
            not inst.get("symbol")
            or not inst.get("version")
            or not inst.get("canOpen")
            or not inst.get("canClose")
        ):
            raise ExecutionError("Contract mapping or trading rules unavailable for " + signal + ".", 409)
        result[signal] = inst
    if len({i["symbol"] for i in result.values()}) != len(result):
        raise ExecutionError("Several signal contracts map to the same execution instrument.", 409)
    return result


def leverage_text(value):
    # Avoid recording arbitrarily long external numbers or rounding a breach away.
    if len(str(value)) > 48 or not 0 <= value.adjusted() <= 28:
        return None
    whole, _, fraction = format(value, "f").partition(".")
    fraction = fraction.rstrip("0")
    if len(fraction) > 8:
        return None
    return whole + "." + fraction if fraction else whole


def configured_leverage(snap, symbol, direction):
    setting = (snap.get("leverages") or {}).get(symbol)
    # Bybit one-way reports a single contract setting. BingX reports both sides.
    raw = setting.get(direction) if isinstance(setting, dict) else setting
    try:
        return money(raw, positive=True)
    except ExecutionError:
        return None


def check_leverage(snap, symbol, direction, policy):
    observed = configured_leverage(snap, symbol, direction)
    if policy.get("useVenueLeverage"):
        setting = (snap.get("leverages") or {}).get(symbol)
        if ((policy.get("universe") != "campaign" and not isinstance(setting, dict))
                or observed is None or observed < 1 or not leverage_text(observed)):
            raise ExecutionError(f"Alavancagem vigente indisponível para {symbol} {direction.upper()}.", 409)
        history = policy.get("exitPolicy", {}).get("history", {})
        if history.get("mode") == "destination_distance":
            source_symbol = symbol.removesuffix("-USDT") + "USDT" if symbol.endswith("-USDT") else symbol
            ref = history.get("references", {}).get(f"{source_symbol}:{direction}")
            if not ref or observed != D(str(ref["leverage"])):
                raise ExecutionError(f"{symbol} {direction.upper()} diverge da alavancagem congelada. Revalide a entrada.", 409)
        if "maxLeverage" not in policy:
            return observed
        # The observed setting still has to satisfy the reviewed ceiling.
    maximum = money(policy["maxLeverage"], positive=True)
    if policy.get("requireLeverage10x") and not policy.get("exactLeverage") and observed != maximum:
        raise ExecutionError("Confirmed leverage of 10x is required for this contract and side.", 409)
    exact = policy.get("exactLeverage", False)
    if observed is not None and (observed == maximum if exact else observed <= maximum):
        return observed
    cap = leverage_text(maximum)
    label = f"{symbol} {direction.upper()}"
    valid_label = re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,39} (?:LONG|SHORT)", label)
    if exact:
        reason = "Venue leverage does not match the required leverage."
        if valid_label and cap is not None:
            if observed is None:
                reason = f"Leverage unverified for {label}. Required {cap}x."
            elif (actual := leverage_text(observed)) is not None:
                reason = f"Leverage mismatch for {label}. Observed {actual}x, required {cap}x."
    elif observed is None:
        reason = "Venue leverage could not be verified."
        if valid_label and cap is not None:
            reason = f"Leverage unverified for {label}. Authorized maximum {cap}x."
    else:
        reason = "Venue leverage exceeds the authorized maximum."
        actual = leverage_text(observed)
        if valid_label and cap is not None and actual is not None:
            reason = f"Leverage exceeds the authorized maximum for {label}. Observed {actual}x, maximum {cap}x."
    raise ExecutionError(reason, 409)


def command(db, configs, cmd, signals, factory, venue_factory, clock=now_ms, *, read_registry=None):
    if isinstance(cmd, dict) and cmd.get("action") == "reconcile-entry":
        from .bingx_recovery import recover_command
        return recover_command(db, configs, cmd, venue_factory, read_registry)
    if isinstance(cmd, dict) and cmd.get("action") in ("manual-chase", "manual-stop-chase"):
        from .manual_chase import chase_command
        return chase_command(db, configs, cmd, venue_factory, clock)
    if isinstance(cmd, dict) and cmd.get("action") == "save-allocation":
        return save_allocation(db, configs, cmd, venue_factory, clock)
    if isinstance(cmd, dict) and cmd.get("action") in ("manual-open", "manual-close", "manual-cancel"):
        from .tickets import ticket_command
        return ticket_command(db, configs, cmd, clock)
    if not isinstance(cmd, dict) or cmd.get("action") not in (
        "connect",
        "arm",
        "arm-research",
        "disarm",
        "watch",
    ):
        raise ExecutionError("Unsupported execution command.")
    action = cmd["action"]
    arming = action in ("arm", "arm-research")
    selecting = arming or action == "watch"
    if set(cmd) != (
        {"requestId", "expectedRevision", "action", "accountId"}
        | ({"policyRef"} if selecting else set())
        | ({"researchRequestId"} if action == "arm-research" else set())
    ):
        raise ExecutionError("Invalid execution command fields.")
    if selecting and (
        not isinstance(cmd["policyRef"], str)
        or len(cmd["policyRef"]) != 64
        or any(c not in "0123456789abcdef" for c in cmd["policyRef"])
    ):
        raise ExecutionError("Revise a política da campanha do AlgoMaker.", 409)
    if not check_request(db, cmd):
        return
    config = configs.get(cmd["accountId"])
    account = account_for(db, cmd["accountId"]) if action in ("disarm", "arm-research") else None
    if not config and account is None:
        raise ExecutionError("Unknown host account.")
    if action == "arm-research" and (account is None or not matches_registration(account, config)):
        raise ExecutionError("Connect the selected venue account and environment before arming.", 409)
    if account is None:
        account = registration(db, config)
    if selecting and (not account["uid"] or account["mode"] != "observe"):
        raise ExecutionError("Connect an observed account first.", 409)
    research_id = cmd.get("researchRequestId")
    if action == "arm-research" and not (isinstance(research_id, str) and research_id):
        raise ExecutionError("Invalid research request ID.", 409)
    policy = None
    methods = None
    if selecting:
        # Verify the immutable research and preview before any private venue reads.
        with selection_lock(factory):
            proposal, receipt = proposal_for_account(
                db, factory, account, expected_ref=cmd["policyRef"], research_id=research_id
            )
        policy = proposal["policy"]
        methods = proposal.get("monitorExecution")
        require_entry_worker(db, policy, account_heartbeat(db, config), research_terms=receipt, account=config,
                             methods=methods)
    if action != "disarm":
        venue = venue_factory(config, allow_writes=False)
        if policy and policy.get("universe") == "intersection":
            catalog = venue.catalog_status()
            if catalog["status"] != "ready" or not catalog["symbols"]:
                raise ExecutionError("A fresh BingX catalog with eligible contracts is required.", 409)
        mapping = instruments(venue, policy["symbols"]) if arming else {}
        native = [i["symbol"] for i in mapping.values()]
        snap = margin_account(db, account["id"], venue, native)
        verify_account(account, snap, write=arming)
        if arming:
            for symbol in native:
                for direction in ("long", "short"):
                    check_leverage(snap, symbol, direction, policy)
            consistent(db, account["id"], snap, allow_external=True)
            if campaign_unsettled(db, account["id"]):
                raise ExecutionError("Resolve existing orders and positions before arming.", 409)
    with (
        dispatch_lock(db, account["id"]),
        selection_lock(factory) if selecting else nullcontext(),
        transaction(db),
    ):
        digest = check_request(db, cmd)
        if not digest:
            return
        account = account_for(db, account["id"])
        if selecting and read_registry is not None and read_registry().get(account["id"]) != config:
            raise ExecutionError("O executor ou o cadastro desta conta mudou. Revise a autorização novamente.", 409)
        at = clock()
        if selecting:
            heartbeat = account_heartbeat(db, config)
            if heartbeat is None or not 0 <= at - heartbeat < 120000:
                raise ExecutionError("Live executor is unavailable or stale.", 409)
            require_runtime_worker(db, Path(factory).parent, heartbeat, account=config)
            if not worker_feature(db, "allocation_worker", heartbeat, account=config):
                raise ExecutionError("Recarregue o executor para aplicar a divisão de saldo.", 409)
            policy = funded_policy(policy, bucket_room(db, account, snap, "monitor"))
            if not worker_feature(db, "policy_worker", heartbeat, account=config):
                raise ExecutionError("Reload the live executor with support for AlgoMaker policy.", 409)
            research = (factory_header(factory)[1] or {}).get("research_profile") or {}
            if policy.get("splitPositionBudget") and not worker_feature(db, "position_slots_worker", heartbeat, account=config):
                raise ExecutionError("Recarregue o executor para repartir a exposição entre as posições.", 409)
            needs_new_worker = (policy.get("requireLeverage10x") or research.get("technicalSearch")
                                or research.get("entryWindowSeconds", 30) > 30)
            if needs_new_worker and not worker_feature(db, "technical_worker", heartbeat, account=config):
                raise ExecutionError("Reload the executor with support for the requested research profile.", 409)
            if (
                research_id
                and not worker_feature(db, "research_worker", heartbeat, account=config)
            ):
                raise ExecutionError("Reload the live executor with support for research-bound entries.", 409)
            cutoff = producer(signals, clock) + sequence_offset(Path(factory).parent)
            proposal, receipt = proposal_for_account(
                db, factory, account, expected_ref=cmd["policyRef"], research_id=research_id
            )
            if proposal.get("monitorExecution") != methods:
                raise SelectionChanged("Os métodos do Monitor mudaram. Revise e confirme novamente.", 409)
            require_entry_worker(db, policy, heartbeat, research_terms=receipt, account=config, methods=methods)
            ident = proposal["campaignId"]
            db.execute(
                "INSERT OR REPLACE INTO policy_subscriptions VALUES(?,?)",
                (account["id"], proposal["policyRef"]),
            )
            db.execute("DELETE FROM research_subscriptions WHERE account=?", (account["id"],))
            if receipt:
                db.execute(
                    "INSERT OR REPLACE INTO research_subscriptions VALUES(?,?,?,?)",
                    (account["id"], receipt["requestId"], ident, receipt["revision"]),
                )
            db.execute(
                """UPDATE accounts SET policy=?,mode=?,boundary=?,cursor=?,campaign=? WHERE id=?""",
                (
                    encode(policy),
                    "live" if arming else "observe",
                    at,
                    cutoff,
                    ident,
                    account["id"],
                ),
            )
        if action == "watch":
            db.execute("INSERT OR IGNORE INTO watchers VALUES(?)", (account["id"],))
        elif action == "disarm" or arming:
            db.execute("DELETE FROM watchers WHERE account=?", (account["id"],))
        if action == "disarm":
            db.execute("DELETE FROM policy_subscriptions WHERE account=?", (account["id"],))
            db.execute("DELETE FROM research_subscriptions WHERE account=?", (account["id"],))
        if action != "disarm":
            try:
                db.execute("""UPDATE accounts SET uid=?,error=CASE
                           WHEN json_extract(snapshot, '$.positionFillHistoryPending')=1 THEN error END WHERE id=?""",
                           (snap["accountId"], account["id"]))
            except sqlite3.IntegrityError:
                raise ExecutionError(
                    "This venue account is already connected under another alias.", 409
                ) from None
            save_snapshot(db, account["id"], snap, at)
        else:
            mode = (
                "draining" if campaign_unsettled(db, account["id"]) else "observe"
            )
            db.execute("UPDATE accounts SET mode=? WHERE id=?", (mode, account["id"]))
        db.execute("INSERT INTO commands VALUES(?,?)", (cmd["requestId"], digest))
        db.execute("UPDATE meta SET revision=revision+1 WHERE id=1")


def capture_history(db, ident, venue, symbol, at, initial, *, one_window=False):
    gap = funding_gaps(db, ident).get(symbol)
    through = fills_through(db, ident, symbol)
    start = max(0, (through if through >= 0 else initial) - HISTORY_OVERLAP_MS)
    while start <= at:
        end = min(at, start + 86400000 - 1)
        ff = venue.fills(symbol, start, end)
        # The exchange settles funding independently of trade receipts. Only
        # an income quota response may defer settlement, never a fill error.
        income_start = min(start, gap[0]) if gap else start
        deferred = False
        try:
            funding = venue.funding(symbol, income_start, end)
        except (VenueAPIError, IncomeDeferred) as exc:
            if isinstance(exc, VenueAPIError) and (exc.venue, exc.code) != ("bingx", "100410"):
                raise
            deferred, funding = True, ()
        with transaction(db):
            for fill in ff:
                if fill["symbol"] != symbol or not fill["id"] or not fill["orderId"]:
                    raise ExecutionError("Fill lacks a stable venue identity.")
                money(fill["qty"], positive=True)
                db.execute(
                    "INSERT OR IGNORE INTO fills VALUES(?,?,?,?,?,?)",
                    (ident, symbol, str(fill["id"]), str(fill["orderId"]), fill["time"], encode(fill)),
                )
            for f in funding:
                if f["symbol"] != symbol or not f["id"]:
                    raise ExecutionError("Funding lacks a stable venue identity.")
                db.execute(
                    "INSERT OR IGNORE INTO funding VALUES(?,?,?,?,?)",
                    (ident, symbol, str(f["id"]), f["time"], encode(f)),
                )
            if deferred:
                db.execute("""INSERT INTO funding_pending VALUES(?,?,?,?)
                              ON CONFLICT(account,symbol) DO UPDATE SET
                              since_ms=min(since_ms,excluded.since_ms),
                              fills_until_ms=max(fills_until_ms,excluded.fills_until_ms)""",
                           (ident, symbol, income_start, end))
                gap = (income_start, end)
            elif through <= end:
                if gap:
                    db.execute("DELETE FROM funding_pending WHERE account=? AND symbol=? AND fills_until_ms<=?",
                               (ident, symbol, end))
                db.execute("INSERT OR REPLACE INTO history_cursor VALUES(?,?,?)", (ident, symbol, end))
                gap = None
        if one_window:
            return
        start = end + 1


def backfill_archived(db, ident, venue, historical, active, at):
    # Cursor-only symbols can originate from exposure reported by the venue.
    for symbol, until in db.execute("SELECT symbol,until_ms FROM history_cursor WHERE account=?", (ident,)):
        historical.setdefault(symbol, until)
    for symbol, (_, until) in funding_gaps(db, ident).items():
        historical.setdefault(symbol, until)
    archived = historical.keys() - active
    if not archived:
        return
    turns = dict(db.execute("SELECT symbol,turn FROM history_backfill WHERE account=?", (ident,)))
    symbol = min(archived, key=lambda sym: (turns.get(sym, 0), sym))
    error = None
    try:
        capture_history(db, ident, venue, symbol, at, historical[symbol], one_window=True)
    except sqlite3.Error:
        raise
    except Exception as exc:  # noqa: BLE001 -- an unavailable archive must not suspend the account
        error = safe_error(exc)
    # Rotate after failures too. The history cursor advances only on successful capture.
    db.execute(
        "INSERT OR REPLACE INTO history_backfill(account,symbol,turn,error) VALUES(?,?,?,?)",
        (ident, symbol, max(turns.values(), default=0) + 1, error),
    )


def require_recoverable_history(db, ident, symbol, at):
    # A new position would turn an unresolved archive into required active history.
    last, issue = db.execute(
        """SELECT (SELECT min(created) FROM orders WHERE account=?1 AND symbol=?2),
             (SELECT error FROM history_backfill WHERE account=?1 AND symbol=?2)""",
        (ident, symbol),
    ).fetchone()
    if issue:
        raise ExecutionError(f"Pending BingX history for {symbol}. {issue}")
    through = fills_through(db, ident, symbol)
    if through >= 0:
        last = through
    if last is not None:
        require_fill_history_start(max(0, last - HISTORY_OVERLAP_MS), at)


def reconcile_orders(db, ident, venue, *, zero_fill_symbol=None, open_orders=None):
    for row in active_orders(db, ident):
        if zero_fill_symbol is not None and (row["symbol"] != zero_fill_symbol or
                row["purpose"] != "entry" or D(row["filled"]) != 0):
            continue
        # Bybit can evict a terminal order before its last execution reaches our ledger.
        receipt = None
        if row["venue"] == "bybit":
            receipt = db.execute("""SELECT status,venue_id AS orderId,filled AS filledQty
                                    FROM bybit_terminal_receipts WHERE client_id=?""",
                                 (row["client_id"],)).fetchone()
        info = receipt or read_order(db, venue, row, open_orders=open_orders)
        if zero_fill_symbol is not None and (not info or info["status"] not in ("cancelled", "rejected")
                or money(info["filledQty"]) != 0):
            continue
        if info is None:
            db.execute("UPDATE orders SET status='unknown' WHERE client_id=? AND status=? AND filled=?",
                       (row["client_id"], row["status"], row["filled"]))
            continue
        filled = money(info["filledQty"])
        if filled > D(row["qty"]) or filled < D(row["filled"]) or info["status"] not in ORDER_STATES:
            raise ExecutionError("Venue order state is inconsistent.")
        applied = sum(
            (
                D(json.loads(r[0])["qty"])
                for r in db.execute(
                    "SELECT payload FROM fills WHERE account=? AND symbol=? AND order_id=?",
                    (ident, row["symbol"], str(info["orderId"])),
                )
            ),
            D(0),
        )
        status = info["status"]
        if applied > D(row["qty"]) or (status == "filled" and filled != D(row["qty"])):
            raise ExecutionError("Order fills exceed or disagree with requested quantity.")
        if status in FINAL and applied != filled:
            status = "awaiting-fills"
        native_status = (info.get("venueStatus") if row["venue"] == "bybit" and receipt is None
                         and info["status"] in FINAL else None)
        with transaction(db) if native_status else nullcontext():
            changed = db.execute(
                """UPDATE orders SET status=?,venue_id=?,filled=?
                   WHERE client_id=? AND status=? AND filled=?""",
                (status, str(info["orderId"]), str(filled), row["client_id"], row["status"], row["filled"]),
            )
            if changed.rowcount and native_status:
                db.execute("INSERT INTO bybit_terminal_receipts VALUES(?,?,?,?,?)",
                           (row["client_id"], info["status"], native_status, str(info["orderId"]), str(filled)))


def log_decision(
    db, ident, seq, event, at, reason, strategy=None, *, observation=False, qty=None, limit=None
):
    from .quote_retries import record_decision

    record_decision(db, ident, seq, at, event.get("signal_symbol"), event.get("entry_receipt_id"), strategy, reason)
    if observation:
        available = event.get("available_at_ms")
        db.execute(
            """INSERT INTO observation_details(account,seq,campaign,symbol,bar,quantity,limit_price,delay_ms)
                      VALUES(?,?,?,?,?,?,?,?)""",
            (
                ident,
                seq,
                event.get("campaign_id"),
                event.get("signal_symbol"),
                event.get("bar_end_ms"),
                str(qty) if qty is not None else None,
                str(limit) if limit is not None else None,
                at - available if type(available) is int else None,
            ),
        )
    db.execute("UPDATE accounts SET cursor=max(cursor,?),signal_ms=? WHERE id=?", (seq, at, ident))


def entry_expiry(event):
    """Exclusive upper bound in UTC ms. A configured N-second window includes close + N seconds."""
    bar, expiry = event["bar_end_ms"], event["valid_until_ms"]
    if "entry_window_seconds" in event:
        window = event["entry_window_seconds"]
        if type(window) is not int or window < 1:
            raise ExecutionError("Invalid Bybit entry window.")
        return min(expiry, bar + window * 1000 + 1)
    return min(expiry, bar + 60_000)


def eligible(event, account, at):
    if "stockRoute" in event or event.get("assetClass") in ("stock_perpetuals", "tradfi_perpetuals"):
        raise ExecutionError("Recibo de ações inelegível para a política de execução cripto.", 409)
    if (
        event.get("schema_version") != 1
        or event.get("signal_venue") != "bybit"
        or event.get("signal_product") != "linear_perpetual_usdt"
        or event.get("price_basis") != "LAST"
        or event.get("perspective") != "as_known"
        or event.get("side") not in ("long", "short")
        or not event.get("side_receipt_id")
        or not event.get("entry_receipt_id")
        or account["campaign"] != event.get("campaign_id")
    ):
        raise ExecutionError("Ineligible Bybit receipt or campaign.")
    v6 = V6_PRESET in account["campaign"]
    if v6 and (account["venue"] != "bingx" or event.get("execution_venue") != "bingx"
               or event.get("rule_version") != V6_PRESET):
        raise ExecutionError("Recibo V6-A incompatível com a campanha BingX.")
    if not v6 and (event.get("rule_version") == V6_PRESET or event.get("execution_venue") == "bingx"):
        raise ExecutionError("O recibo V6-A pertence a outra campanha.")
    bar, available, expiry = (event[k] for k in ("bar_end_ms", "available_at_ms", "valid_until_ms"))
    if not all(type(i) is int for i in (bar, available, expiry)):
        raise ExecutionError("Invalid Bybit receipt timing.")
    expires_at = entry_expiry(event)
    publication_window = event.get("entry_window_seconds", 30) * 1000
    if not bar <= available <= min(at, bar + publication_window):
        raise ExecutionError("Invalid Bybit receipt timing.")
    if bar <= account["boundary"]:
        raise ExecutionError("Signal bar predates the active subscription.")
    if at >= expires_at:
        raise ExecutionError("Bybit entry receipt expired before dispatch.")
    reference = money(event.get("bybit_reference_price"), positive=True)
    mode = event.get("exit_mode")
    if mode not in (None, sweep_bracket.MODE):
        raise ExecutionError("Unknown Bybit receipt exit mode.")
    if mode == sweep_bracket.MODE:
        sweep_bracket.target_price(reference, event.get("sweep_stop_price"), event["side"] == "long")
    if event.get("bybit_reference_at_ms") != bar:
        raise ExecutionError("Missing Bybit LAST price for the signal bar.")
    choices = []
    for s in event["eligible_strategies"]:
        if v6:
            suffix = "3r" if mode else f"t{s['hold_bars']}"
            if (s.get("rule_version") != V6_PRESET or
                    s["strategy_id"] != f"{event['signal_symbol']}:wick_sweep_v6a_{suffix}"):
                continue
        if (
            s.get("exit_mode") != mode
            or (s["hold_bars"] is not None if mode == sweep_bracket.MODE else s["hold_bars"] not in (8, 16))
            or not s["strategy_id"]
            or not s["strategy_id"].startswith(event["signal_symbol"] + ":")
            or s["enrolled_at_ms"] >= bar
        ):
            continue
        gains = Fraction(money(s["net_gains_usdt"]))
        losses = Fraction(money(s["net_losses_usdt"]))
        if not gains or not losses:
            continue
        rank = (-gains / losses, s["strategy_id"])
        choices.append((rank, s))
    if not choices:
        raise ExecutionError("No eligible enrolled variants.")
    chosen = min(choices, key=lambda pair: pair[0])[1]
    if mode is None and at >= bar + BAR * chosen["hold_bars"]:
        raise ExecutionError("The selected strategy's scheduled exit has already been reached.")
    return chosen


def quote(book, at, max_age, *, source=None):
    exchange_time, received_time = book.get("time"), book.get("receivedAt")
    if type(exchange_time) is not int or type(received_time) is not int:
        raise ExecutionError("Invalid market quote timestamp.")
    exchange_age, receipt_age = at - exchange_time, at - received_time
    if min(exchange_age, receipt_age) < -QUOTE_CLOCK_LEAD_MS or max(exchange_age, receipt_age) > max_age:
        if source is None:
            raise QuoteTimingError("Stale market quote.")
        raise QuoteTimingError(
            f"{source} quote outside age limits. Exchange age {exchange_age} ms, "
            f"receipt age {receipt_age} ms, allowed -{QUOTE_CLOCK_LEAD_MS} to {max_age} ms."
        )
    bids = [(money(p, positive=True), money(q, positive=True)) for p, q in book["bids"]]
    asks = [(money(p, positive=True), money(q, positive=True)) for p, q in book["asks"]]
    if (
        not asks
        or not bids
        or bids[0][0] >= asks[0][0]
        or bids != sorted(bids, reverse=True)
        or asks != sorted(asks)
    ):
        raise ExecutionError("Invalid or crossed market depth.")
    return bids, asks


@contextmanager
def entry_transaction(db, account, event, attempt, book, *, recheck=False):
    """Keep valid BingX spread observations even when entry sizing fails."""
    measured = None

    def note_spread(value):
        nonlocal measured
        measured = value

    def store_measurement():
        # Activity shows the last valid BBO for the receipt. A new rowid lets
        # the diagnostics collector see a warning first observed on a recheck.
        conflict = "REPLACE" if recheck else "IGNORE"
        db.execute(
            f"""INSERT OR {conflict} INTO bingx_entry_spreads(account,campaign,symbol,receipt,attempt,at,spread_bps,warning)
                VALUES(?,?,?,?,?,?,?,?)""",
            (account["id"], event["campaign_id"], event["signal_symbol"], event["entry_receipt_id"],
             attempt, book["receivedAt"], format(measured, "f"), measured > BINGX_SPREAD_WARNING_BPS),
        )

    try:
        with transaction(db):
            yield note_spread
            if measured is not None:
                store_measurement()
    except ExecutionError:
        # A later size/depth check may roll back the reservation. Retain the
        # same valid BBO in that case. Success requires only the reservation commit.
        if measured is not None:
            store_measurement()
        raise


def monitor_chase_prices(bid, ask, tick, buying, slip):
    """Passive first price and immutable worst executable price, aligned to the native tick."""
    offset = D("0.002")
    initial = bid * (1 - offset) if buying else ask * (1 + offset)
    worst = ask * (1 + slip) if buying else bid * (1 - slip)
    rounding = ROUND_DOWN if buying else ROUND_UP
    return tuple((price / tick).to_integral_value(rounding=rounding) * tick for price in (initial, worst))


def bybit_market_slippage(policy, inst, book, reference, buying, at):
    """Represent the authorized adverse move in Bybit V5 units, rounding toward the safer price."""
    side = 1 if buying else 0
    age = policy["maxQuoteAgeMs"]
    best = quote(book, at, age, source="Bybit execution")[side][0][0]
    ref = best if reference is book else quote(reference, at, age, source="Bybit reference")[side][0][0]
    basis = D(policy["maxBasisBps"]) / 10000
    reference_room = ref * (1 + basis) - best if buying else best - ref * (1 - basis)
    distance = min(best * D(policy["maxSlippageBps"]) / 10000, reference_room)
    # Percent accepts two decimal places (whole bps). Tiny percentages can
    # still be expressed in whole ticks on fine-grained contracts.
    bps = min(D(1000), distance * 10000 / best).to_integral_value(rounding=ROUND_DOWN)
    if bps >= 1:
        return "Percent", bps / 100
    ticks = min(D(10000), distance / money(inst["tick"], positive=True)).to_integral_value(rounding=ROUND_DOWN)
    if ticks >= 1:
        return "TickSize", ticks
    raise ExecutionError("Bybit market entry: the authorized price tolerance is below one basis point and one tick.")


def entry_reserve_rate(leverage, fee):
    """USDT of collateral and round-trip fee reserve per USDT of entry notional."""
    return D(1) / leverage + 2 * fee


def entry_terms(policy, inst, dest, bybit, snap, buying, at, room, *, execution_venue=None, note_spread=None,
                passive_chase=False, market_slippage=None, market_order=False, plain_gtc=False, evidence=None):
    max_age = policy["maxQuoteAgeMs"]
    bids, asks = quote(dest, at, max_age, source=QUOTE_SOURCE.get(execution_venue))
    bid, ask = bids[0][0], asks[0][0]
    spread = (ask - bid) * 20000 / (ask + bid)
    max_spread = policy["maxSpreadBps"]
    if execution_venue == "bingx":
        max_spread = policy.get("bingxEntrySpreadCapBps")
        if note_spread is not None:
            note_spread(spread)
    if max_spread is not None and spread > D(max_spread):
        health_capture.stage("refusal", reason="spread", spread=spread, maximum=max_spread, atDecision=at)
        source = QUOTE_SOURCE.get(execution_venue, "Execution")
        raise ExecutionError(
            f"{source} bid/ask spread exceeds limit. Observed {spread:.4f} bps, maximum {D(max_spread):.4f} bps."
        )
    best = ask if buying else bid
    slip = D(policy["maxSlippageBps"]) / 10000
    bound = best * (1 + slip if buying else 1 - slip)
    if execution_venue != "bingx" or inst.get("assetClass") in ("stock_perpetuals", "tradfi_perpetuals"):
        origin = "BingX" if inst.get("source") == "bingx" else "Bybit"
        ref_bids, ref_asks = quote(bybit, at, max_age, source=origin + " reference")
        skew = abs(dest["time"] - bybit["time"])
        if skew > max_age:
            raise QuoteTimingError(f"Venue quote timestamps differ by {skew} ms, maximum {max_age} ms.")
        ref = ref_asks[0][0] if buying else ref_bids[0][0]
        basis = D(policy["maxBasisBps"]) / 10000
        if abs(best / ref - 1) > basis:
            raise ExecutionError(f"{origin} / execution price difference exceeds limit.")
        bound = min(bound, ref * (1 + basis)) if buying else max(bound, ref * (1 - basis))
    tick = money(inst["tick"], positive=True)
    if market_slippage is not None:
        kind, value = market_slippage
        distance = best * value / 100 if kind == "Percent" else tick * value
        bound = min(bound, best + distance) if buying else max(bound, best - distance)
    limit = (bound / tick).to_integral_value(rounding=ROUND_DOWN if buying else ROUND_UP) * tick
    if passive_chase:
        limit, worst = monitor_chase_prices(bid, ask, tick, buying, slip)
        if plain_gtc:
            limit = bid if buying else ask
        if min(limit, worst) <= 0:
            raise ExecutionError("Passive entry price is below the minimum tick.")
    fee = money(snap["takerFee"])
    if fee > D(".1"):
        raise ExecutionError("Invalid venue fee rate.")
    # Reserve a price ceiling even for a sell with a downside execution bound.
    if market_slippage is not None:
        sizing_price = best + distance
    else:
        sizing_price = max(best, limit, bid * (1 + slip))
        if passive_chase:
            sizing_price = max(sizing_price, worst)
    margin_slot = policy.get("positionSizing") == "margin_per_slot"
    if ((margin_slot or policy.get("splitPositionBudget")) and not policy.get("useVenueLeverage")
            and "marginPerSlotUsdt" not in policy):
        room = min(room, D(policy["budgetUsdt"]) / policy["maxPositions"])
    room = min(room, money(snap["available"]))
    rate = entry_reserve_rate(D(1), fee)
    if margin_slot:
        leverage = check_leverage(snap, inst["symbol"], "long" if buying else "short", policy)
        rate = entry_reserve_rate(leverage, fee)
        cap = min(room, D(policy["orderCapUsdt"])) / rate
    else:
        cap = min(room / rate, D(policy["orderCapUsdt"]))
    step = money(inst["step"], positive=True)
    permitted = cap / sizing_price
    if market_slippage is not None:
        permitted = min(permitted, money(inst.get("maxMarketQty"), positive=True))
    elif market_order and inst.get("maxMarketQty") is not None:
        permitted = min(permitted, money(inst["maxMarketQty"], positive=True))
    elif inst["maxQty"] is not None:
        permitted = min(permitted, money(inst["maxQty"], positive=True))
    qty = (permitted / step).to_integral_value(rounding=ROUND_DOWN) * step
    lowest = min(best, limit, worst) if passive_chase else min(best, limit)
    if qty <= 0 or qty < money(inst["minQty"]) or qty * lowest < money(inst["minNotional"]):
        raise ExecutionError("Quantity below venue minimum or insufficient budget.")
    if not passive_chase:
        levels = asks if buying else bids
        total = sum((size for p, size in levels if (p <= limit if buying else p >= limit)), D(0))
        if evidence is not None:
            evidence.update(requested=qty, limit=limit, depth=total, sizingPrice=sizing_price)
        health_capture.stage("terms", atDecision=at, limit=limit, requested=qty, depth=total,
                             executable=min(qty,total), spread=spread, room=room, sizingPrice=sizing_price)
        if total < qty:
            health_capture.stage("refusal", reason="depth", atDecision=at)
            raise InsufficientDepth(qty, total, limit)
    return qty, limit, qty * sizing_price * rate


def reserve_order(
    db,
    *,
    client,
    account,
    signal_symbol,
    symbol,
    campaign_id,
    receipt,
    strategy,
    bar,
    due,
    purpose,
    parent,
    side,
    qty,
    price,
    reserved,
    mapping,
    at,
    monitor_margin=None,
):
    if purpose == "entry" and receipt.startswith("manual:"):
        from .monitor_chase import pending_symbols
        if symbol in pending_symbols(db, account):
            raise ExecutionError("O contrato está reservado para uma entrada do Monitor.", 409)
    db.execute(
        """INSERT INTO orders(client_id,account,signal_symbol,symbol,campaign,receipt,strategy,
               bar,due,purpose,parent,side,qty,price,reserved,mapping,created,status)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'dispatching')""",
        (
            client,
            account,
            signal_symbol,
            symbol,
            campaign_id,
            receipt,
            strategy,
            bar,
            due,
            purpose,
            parent,
            side,
            str(qty),
            str(price) if price is not None else None,
            str(reserved),
            str(mapping),
            at,
        ),
    )
    if monitor_margin is not None:
        notional, leverage, fee = monitor_margin
        db.execute("INSERT INTO monitor_margin_entries(client_id,notional,leverage,fee_rate) VALUES(?,?,?,?)",
                   (client, str(notional), str(leverage), str(fee)))


def dispatch(db, venue, client, *, time_in_force="IOC", market_slippage=None, entry_expires_at=None):
    order = db.execute("SELECT * FROM orders WHERE client_id=?", (client,)).fetchone()
    if (order["mapping"] or "").startswith("stock-v1:"):
        from .stock_replay import RecordedVenue
        if type(venue) is not RecordedVenue or venue.db is not db:
            raise ExecutionError("Transporte de ações disponível somente em simulação isolada.", 409)
    root = (order["parent"] or client) if order["purpose"] == "entry" else client
    bracket = db.execute("SELECT stop FROM sweep_brackets WHERE entry=?", (root,)).fetchone()
    try:
        native_id = venue.place(
            order["symbol"],
            order["side"],
            D(order["qty"]),
            D(order["price"]) if order["price"] else None,
            client,
            order["purpose"] == "exit",
            time_in_force=time_in_force,
            **({"sweep_stop": bracket["stop"]} if bracket else {}),
            **({"market_slippage": market_slippage} if market_slippage is not None else {}),
            **({"entry_expires_at": entry_expires_at} if entry_expires_at is not None else {}),
        )
        if not native_id:
            raise ValueError()
    except (BybitEntryExpired, BingXEntryRejected) as exc:
        with transaction(db):
            changed = db.execute("""UPDATE orders SET status='rejected' WHERE client_id=? AND purpose='entry'
                                    AND status IN ('dispatching','unknown') AND venue_id IS NULL AND filled='0'""",
                                 (client,))
            if changed.rowcount:
                db.execute("UPDATE decisions SET reason=? WHERE account=? AND receipt=?",
                           (str(exc), order["account"], order["receipt"]))
        raise
    except Exception as exc:  # noqa: BLE001 -- any failure after a possible POST requires reconciliation
        db.execute("UPDATE orders SET status='unknown' WHERE client_id=? AND status='dispatching'", (client,))
        # Keep the reservation and the precise, allowlisted transport diagnostic.
        # account_cycle_status records it before the next reconciliation replaces the error.
        if isinstance(exc, VenueError) and is_bingx_request_diagnostic(str(exc)):
            raise ExecutionError(str(exc), 409) from None
        raise ExecutionError(
            "Dispatch uncertain. Reserving exposure until venue reconciliation.", 409
        ) from None
    stop_id = getattr(native_id, "sweep_stop_id", None)
    with transaction(db) if bracket and stop_id else nullcontext():
        # A reconciliation can confirm a terminal order while the POST is still in flight.
        acknowledged = db.execute("""UPDATE orders SET venue_id=?1,
                status=CASE WHEN status IN ('dispatching','unknown') THEN 'open' ELSE status END
                WHERE client_id=?2 AND (venue_id IS NULL OR venue_id=?1)""", (str(native_id), client))
        if not acknowledged.rowcount:
            raise ExecutionError("Venue order identity conflicts with the ledger.")
        if bracket and stop_id:
            # Only the POST acknowledgement contains the native child ID.
            db.execute("UPDATE bingx_sweep_protection SET stop_id=?,position_id=? WHERE entry=?",
                       (str(stop_id), getattr(native_id, "sweep_position_id", None), root))


def current_subscription(db, original, observe):
    current = account_for(db, original["id"])
    return (
        current["mode"] == ("observe" if observe else "live")
        and all(current[key] == original[key] for key in ("uid", "venue", "env"))
        and current["boundary"] == original["boundary"]
        and current["campaign"] == original["campaign"]
        and current["policy"] == original["policy"]
        and watching(db, original["id"]) == observe
    )


def require_signal_listing(event, inst):
    expected = event.get("listing_version")
    actual = inst.get("sourceListing")
    for listing in (expected, actual):
        if (
            not isinstance(listing, (list, tuple))
            or len(listing) != 2
            or (listing[0] is not None and (type(listing[0]) is not int or listing[0] <= 0))
            or type(listing[1]) is not int
            or listing[1] <= 0
        ):
            raise ExecutionError("Missing or invalid Bybit listing identity.")
    bar = event.get("bar_end_ms")
    if tuple(actual) != tuple(expected) or type(bar) is not int or expected[1] >= bar:
        raise ExecutionError("Bybit listing differs from the listing at the signal close.")


def entry_books(venue, account, signal_symbol, native_symbol, *, top_only=False):
    if account["venue"] == "bingx":
        return None, venue.book(native_symbol)
    destination_book = venue.monitor_top_book if top_only else venue.book
    if account["venue"] == "bybit" and account["env"] == "mainnet" and signal_symbol == native_symbol:
        book = destination_book(native_symbol)
        return book, book
    # Neither market read needs the other's response. Waiting for a second
    # HTTPS round trip would consume the first book's quote-age budget.
    with ThreadPoolExecutor(max_workers=1) as reader:
        reference = (reader.submit(venue.monitor_top_book, signal_symbol, reference=True) if top_only
                     else reader.submit(venue.signal_book, signal_symbol))
        destination = destination_book(native_symbol)
        return reference.result(), destination


def available_entry_room(db, ident, policy, snap, sym, bar):
    from . import monitor_chase
    from .position_view import order_origin

    account = account_for(db, ident)
    # A user reduction supersedes signals known before the actual reduction fill,
    # including delayed outbox deliveries and pre-reservation retries.
    from .position_close import check_intervention
    check_intervention(db, account, sym, bar)
    current = active_orders(db, ident)
    if any(r["status"] in ("dispatching", "unknown", "awaiting-fills") for r in current):
        raise ExecutionError("Previous dispatch pending reconciliation.")
    managed = attributed(db, ident)
    occupied = {}
    for item in (*managed.values(), *current):
        occupied.setdefault(item["symbol"], set()).add(order_origin(item["receipt"]))
    for symbol in monitor_chase.pending_symbols(db, ident):
        occupied.setdefault(symbol, set()).add("monitor")
    if "manual" in occupied.get(sym, ()):
        raise ExecutionError("Este contrato já tem uma posição ou ordem manual. Entrada do Monitor bloqueada no modo one-way.")
    if account["venue"] == "bingx" and db.execute(
        """SELECT 1 FROM bingx_sweep_protection s JOIN orders o ON o.client_id=s.entry
           WHERE s.retired IS NULL AND o.account=? AND o.symbol=? LIMIT 1""", (ident, sym),
    ).fetchone():
        raise ExecutionError("O contrato da BingX ainda tem uma proteção 3R em conciliação.", 409)
    if (
        sym in occupied
        or sum("monitor" in origins for origins in occupied.values()) >= policy["maxPositions"]
        or db.execute(
            "SELECT 1 FROM orders WHERE account=? AND symbol=? AND bar=? AND purpose='entry'",
            (ident, sym, bar),
        ).fetchone()
    ):
        raise ExecutionError("Instrument, position count or bar already reserved.")
    room = bucket_room(db, account, snap, "monitor", authorized=D(policy["budgetUsdt"]),
                       managed=managed, current=current)
    if "marginPerSlotUsdt" in policy:
        slot = D(policy["marginPerSlotUsdt"])
        if room < slot:
            raise ExecutionError(f"A margem disponível do Monitor não cobre uma nova vaga de {slot:f} USDT.", 409)
    elif policy.get("splitPositionBudget") or policy.get("positionSizing") == "margin_per_slot":
        room = min(room, require_allocation(db, account, "monitor") / policy["maxPositions"])
    return room


@health_capture.traced
def process_signal(db, account, seq, event, signals, factory, venue, clock, require_stream, *,
                   observe=False, refresh_stream=None, retry_ready=None):
    from . import bingx_protection, monitor_chase, monitor_methods

    ident = account["id"]
    policy = json.loads(account["policy"])
    s = eligible(event, account, clock())
    health_capture.stage("winner", strategy=s["strategy_id"], hold=s.get("hold_bars"))
    # Preserve the original winner. A veto must never redirect an old receipt.
    if strategy_health.exists(db):
        strategy_health.live_guard(db, account, s["strategy_id"], event["bar_end_ms"], clock(), "select", event=event, seq=seq)
    if "authorizedEntryWindowSeconds" in policy:
        if event.get("entry_window_seconds") != policy["authorizedEntryWindowSeconds"]:
            raise ExecutionError("A janela do sinal diverge do prazo autorizado.")
    elif policy.get("useVenueLeverage") and event.get("entry_window_seconds") != MSS_ENTRY_WINDOW_SECONDS:
        raise ExecutionError("O sinal MSS deve usar a janela de 120 segundos após o fechamento.")
    methods = None
    if db.execute("SELECT 1 FROM research_subscriptions WHERE account=?", (ident,)).fetchone():
        with bound_selection(db, ident, factory, bar_end=event["bar_end_ms"]) as selected:
            methods = monitor_methods.validate(selected, venue=account["venue"])
    entry_method = methods["entry"] if methods else None
    protection = methods.get("protection") if methods else None
    signal_bracket = event.get("exit_mode") == sweep_bracket.MODE
    bracket = signal_bracket or protection is not None
    if policy.get("exitMode") != event.get("exit_mode") or (signal_bracket and (
        account["venue"] not in ("bybit", "bingx")
        or account["venue"] == "bybit" and (
            entry_method["mode"] == "market" if methods else policy.get("bybitEntryMode") is not None)
        or account["venue"] == "bingx" and not methods and policy.get("bingxEntryMode") not in (None, "market", "fok", "limit_gtc")
    )):
        raise ExecutionError("Signal exit does not match the authorized execution policy.")
    roi_terms = None
    if "exitPolicy" in policy:
        from . import roi_protection
        roi_terms = roi_protection.api().select(policy["exitPolicy"], s["hold_bars"], s["strategy_id"])
        if roi_terms and (bracket or methods and methods["exit"]["mode"] != "market"
                          or not callable(getattr(venue, "place_roi", None))):
            raise ExecutionError("O TP por ROI exige redução nativa a mercado sem outro bracket.", 409)
    untimed = roi_terms and not roi_terms["timeExit"]["enabled"]
    exit_due = 0 if bracket or untimed else event["bar_end_ms"] + BAR * s["hold_bars"]
    expires = min(entry_expiry(event), exit_due) if exit_due else entry_expiry(event)
    require_allocation(db, account, "monitor")
    sig = event["signal_symbol"]
    campaign_scope = (account["venue"], policy.get("universe")) in (
        ("bingx", "intersection"),
        ("bybit", "campaign"),
    )
    if not campaign_scope and sig not in policy["symbols"]:
        raise ExecutionError("Contract outside the authorization.")
    if (
        observe
        and db.execute(
            """SELECT 1 FROM observation_details WHERE account=? AND campaign=?
                       AND symbol=? AND bar=? AND quantity IS NOT NULL""",
            (ident, account["campaign"], sig, event["bar_end_ms"]),
        ).fetchone()
    ):
        raise ExecutionError("A hypothetical entry for this closing bar was already recorded.")
    inst = instruments(venue, [sig])[sig]
    require_signal_listing(event, inst)
    if account["venue"] == "bingx" and inst["targetLaunchTimeMs"] >= event["bar_end_ms"]:
        raise ExecutionError("BingX contract was not listed at the Bybit signal close.")
    sym = inst["symbol"]
    snap = margin_account(db, ident, venue, [sym])
    verify_account(account, snap, write=not observe)
    if observe and snap.get("oneWay") is not True:
        raise ExecutionError("One-way mode must be confirmed.")
    consistent(db, ident, snap, allow_external=True, entry_symbol=sym)
    leverage = check_leverage(snap, sym, event["side"], policy)
    history = policy.get("exitPolicy", {}).get("history", {})
    if history.get("mode") == "destination_distance":
        ref = history["references"].get(f"{sig}:{event['side']}")
        if not ref or leverage != D(str(ref["leverage"])):
            raise ExecutionError("Alavancagem divergente da referência histórica. Revalide a entrada.", 409)
        if ref["source"].startswith("bingx-read-v1/"):
            if inst.get("version") != ref["version"]:
                raise ExecutionError("Contrato divergente da referência congelada. Revalide a entrada.", 409)
            if methods and (entry_method["mode"] != policy.get("bingxEntryMode", "ioc")
                            or methods["exit"]["mode"] != "market" or protection):
                raise ExecutionError("Execução divergente do replay BingX. Revalide os métodos de ordem.", 409)
    bar = event["bar_end_ms"]
    buying = event["side"] == "long"
    wick = event.get("sweep_stop_price")
    atr = None
    if protection:
        need_atr = any(protection[leg]["mode"] == "atr" for leg in ("stop", "target"))
        if need_atr or (protection["stop"]["mode"] == "sweep" and wick is None):
            from .bingx_protection_atr import signal_levels

            candle_wick, atr = signal_levels(venue, sig, bar, need_atr=need_atr, buying=buying)
            if wick is None:
                wick = candle_wick
    mode = entry_method["mode"] if methods else policy.get(account["venue"] + "EntryMode", "ioc")
    passive_chase = mode in monitor_methods.RESTING or mode == "passive_gtc_chase"
    market_entry = mode == "market"
    plain_gtc = mode == "limit_gtc"
    tif = "GTC" if passive_chase else ("FOK" if mode == "fok" else "IOC")
    bybit_entry = account["venue"] == "bybit" and not observe
    destination_source = QUOTE_SOURCE[account["venue"]]
    health_capture.snapshot(inst, snap, leverage, mode, expires)

    def require_current():
        if account["venue"] == "bingx":
            venue.require_current_pair(sig, inst)
            require_recoverable_history(db, ident, sym, clock())
        if not current_subscription(db, account, observe) or campaign(factory) != event["campaign_id"]:
            raise ExecutionError("Authorization or campaign changed.")
        producer(signals, clock)
        require_stream()
        at = clock()
        eligible(event, account, at)
        return at

    client = client_id(account["venue"], account["env"], account["uid"], sym, bar, "entry")

    def record_entry(ref, dest):
        with (bound_selection(db, ident, factory, bar_end=bar) if observe else nullcontext(),
              entry_transaction(db, account, event, f"signal:{seq}", dest, recheck=bool(retry_ready)) as note_spread):
            at = require_current()
            health_capture.stage("check", atDecision=at, symbol=sym)
            if passive_chase:
                monitor_chase.require_time(expires, at, lead=0 if methods else monitor_chase.CANCEL_LEAD_MS)
            room = available_entry_room(db, ident, policy, snap, sym, bar)
            health_capture.stage("capacity",room=room,slots=policy.get("maxPositions"))
            books = [(dest, destination_source)]
            if ref is not None:
                books.append((ref, "Bybit reference"))
            for book, source in books:
                if book["time"] < event["available_at_ms"]:
                    lag = event["available_at_ms"] - book["time"]
                    raise QuoteTimingError(f"{source} quote predates the available signal by {lag} ms.")
            market_slippage = (bybit_market_slippage(policy, inst, dest, ref, buying, at)
                               if market_entry and account["venue"] == "bybit" else None)
            qty, bound_price, reserved = entry_terms(
                policy, inst, dest, ref, snap, buying, at, room,
                execution_venue=account["venue"], note_spread=note_spread, passive_chase=passive_chase,
                market_slippage=market_slippage, market_order=market_entry, plain_gtc=plain_gtc,
            )
            if bracket:
                tick = money(inst["tick"], positive=True)
                # An invalid risk or an already crossed stop cannot open this position.
                book_side = dest["bids"] if buying else dest["asks"]
                near_stop = money(book_side[0][0], positive=True)
                if protection:
                    reference = money(dest["asks" if buying else "bids"][0][0], positive=True) if market_entry else bound_price
                    stop = bingx_protection.stop_price(protection, reference, wick, atr, leverage, tick, buying)
                    for price in (reference, near_stop):
                        bingx_protection.target_price(protection["target"], price, stop, atr, leverage, tick, buying)
                else:
                    stop = money(wick, positive=True)
                    if stop % tick:
                        raise ExecutionError(f"Bybit sweep candle extreme is off the {account['venue']} price grid.")
                    sweep_bracket.target_price(near_stop, stop, buying, tick)
                    if passive_chase:
                        sweep_bracket.target_price(bound_price, stop, buying, tick)
            if strategy_health.exists(db):
                strategy_health.live_guard(db, account, s["strategy_id"], bar, at, "reserve",
                                           target=sym, extra=qty * bound_price)
            limit = None if market_entry else bound_price
            if observe:
                method = "market" if market_entry else ("passive GTC" if passive_chase and not plain_gtc else tif)
                log_decision(
                    db,
                    ident,
                    seq,
                    event,
                    at,
                    f"Hypothetical {method} entry",
                    s["strategy_id"],
                    observation=True,
                    qty=qty,
                    limit=limit,
                )
                return
            margin_terms = None
            if policy.get("positionSizing") == "margin_per_slot":
                fee = money(snap["takerFee"])
                margin_terms = (reserved / entry_reserve_rate(leverage, fee), leverage, fee)
            reserve_order(
                db,
                client=client,
                account=ident,
                signal_symbol=sig,
                symbol=sym,
                campaign_id=event["campaign_id"],
                receipt=event["entry_receipt_id"],
                strategy=s["strategy_id"],
                bar=bar,
                due=exit_due,
                purpose="entry",
                parent=None,
                side="buy" if buying else "sell",
                qty=qty,
                price=limit,
                reserved=reserved,
                mapping=inst["version"],
                at=at,
                monitor_margin=margin_terms,
            )
            if roi_terms:
                roi_protection.bind(db, client, account, roi_terms, inst["tick"], inst.get("multiplier", 1))
            if not market_entry:
                db.execute("INSERT INTO monitor_entry_validity VALUES(?,?,?)",
                           (client, tif, int(passive_chase and not plain_gtc)))
            if methods:
                db.execute("INSERT INTO monitor_order_methods VALUES(?,?,?)", (client, encode(methods), expires))
            if bracket:
                db.execute("INSERT INTO sweep_brackets(entry,stop,tick) VALUES(?,?,?)", (client, str(stop), str(tick)))
                if account["venue"] == "bingx":
                    db.execute("INSERT INTO bingx_sweep_protection(entry,exit_mode) VALUES(?,?)",
                               (client, policy.get("bingxExitMode", "fixed")))
                if protection:
                    db.execute("INSERT INTO bingx_monitor_protection(entry,atr,leverage) VALUES(?,?,?)",
                               (client, str(atr) if atr is not None else None, str(leverage)))
            if passive_chase:
                monitor_chase.reserve(db, account=account, client=client, event=event, expires=expires, instrument=inst,
                                      book=dest, buying=buying, policy=policy, reference=ref)
            log_decision(db, ident, seq, event, at, "entry reserved", s["strategy_id"])
            if bybit_entry:
                # Both dispatch locks are held. An ageing quote rolls back the order,
                # reservation and decision together while repricing is still safe.
                at = clock()
                eligible(event, account, at)
                quote(dest, at, policy["maxQuoteAgeMs"], source=destination_source)
                if ref is not dest:
                    quote(ref, at, policy["maxQuoteAgeMs"], source="Bybit reference")
            return market_slippage

    with ExitStack() as locks:
        def lock_dispatch():
            locks.enter_context(dispatch_lock(db, ident))
            current = locks.enter_context(bound_selection(db, ident, factory, bar_end=bar))
            if methods != current:
                raise ExecutionError("Os métodos de execução do Monitor mudaram antes do envio.", 409)

        for attempt in range(1, ENTRY_QUOTE_ATTEMPTS + 1):
            eligible(event, account, clock())
            if retry_ready and not retry_ready():
                raise RetryPreempted
            # After a stale Bybit snapshot, get a separately timestamped best bid and ask.
            # Only those two levels can support the order on this attempt.
            top_only = account["venue"] == "bybit" and attempt == 2
            try:
                # Do not pair a new snapshot with the first cycle's check in the Health replay.
                sample = clock() if retry_ready else attempt
                health_capture.stage("attempt", attempt=sample, symbol=sym)
                ref, dest = entry_books(venue, account, sig, sym, top_only=top_only)
                if retry_ready and not retry_ready():
                    raise RetryPreempted
                health_capture.books(sample, ref, dest)
                if bybit_entry:
                    # If a concurrent manual action delayed this read, reprice before
                    # creating an intent. After a possible POST it cannot be retried.
                    lock_dispatch()
                market_slippage = record_entry(ref, dest)
                health_capture.stage("admission", observe=observe)
                break
            except (QuoteTimingError, InsufficientDepth, VenueError) as exc:
                locks.close()
                # A thin or unavailable ticker can still be followed by fresh depth.
                if retry_ready or (not top_only and not isinstance(exc, QuoteTimingError)):
                    raise
                delay = 0 if account["venue"] == "bybit" else QUOTE_RETRY_INTERVAL_MS
                if attempt == ENTRY_QUOTE_ATTEMPTS or clock() + delay >= expires:
                    raise
                require_stream()
                if delay:
                    time.sleep(delay / 1000)
        if observe:
            return
        if not bybit_entry:
            try:
                lock_dispatch()
                at = require_current()
                quote(dest, at, policy["maxQuoteAgeMs"], source=destination_source)
                if ref is not None:
                    quote(ref, at, policy["maxQuoteAgeMs"], source="Bybit reference")
                if passive_chase:
                    monitor_chase.require_time(expires, clock(), lead=0 if methods else monitor_chase.CANCEL_LEAD_MS)
            except Exception as exc:
                # Dispatch was durably reserved, but no request left the process.
                with transaction(db):
                    db.execute("UPDATE orders SET status='rejected' WHERE client_id=?", (client,))
                    db.execute(
                        "UPDATE decisions SET reason=? WHERE account=? AND seq=?", (safe_error(exc), ident, seq)
                    )
                raise
        post_deadline = expires if methods or bybit_entry or mode != "ioc" or bracket or policy.get("useVenueLeverage") else None
        if methods and passive_chase:
            post_deadline = db.execute("SELECT expires FROM monitor_chase_plans WHERE root=?", (client,)).fetchone()[0]
        if strategy_health.exists(db):
            try:
                strategy_health.live_guard(db, account, s["strategy_id"], bar, clock(), "dispatch", target=sym)
            except Exception as exc:
                with transaction(db):
                    db.execute("UPDATE orders SET status='rejected' WHERE client_id=?", (client,))
                    db.execute("UPDATE decisions SET reason=? WHERE account=? AND seq=?", (safe_error(exc), ident, seq))
                raise
        health_capture.stage("dispatch", tif=tif, deadline=post_deadline)
        dispatch(db, venue, client, time_in_force=tif,
                 market_slippage=market_slippage, entry_expires_at=post_deadline)
        db.execute("UPDATE decisions SET reason='entry dispatched' WHERE account=? AND seq=?", (ident, seq))
    if bracket:
        # Reconcile the fill-derived target promptly. The entry already carries its native stop.
        try:
            reconcile(db, account, venue, clock, backfill=False)
        except Exception as exc:
            # The receipt and cursor already record the dispatch. An account-level
            # recovery must not reclassify a submitted order as a rejected signal.
            raise sweep_bracket.ProtectionPending(safe_error(exc), 409) from exc
    if passive_chase and not plain_gtc:
        monitor_chase.first_follow_up(db, account, venue, clock, factory, signals, require_stream, client=client,
                                     refresh_stream=refresh_stream)


def reduce_position(db, ident, snap, venue, entry, pos, actual, pending, at):
    sym, net = pos["symbol"], pos["net"]
    if any(r["symbol"] == sym for r in pending):
        raise ExecutionError("Exit due. Awaiting terminal order and fill reconciliation.", 409)
    if (
        actual.get(sym) != net
        or net * (1 if pos["side"] == "buy" else -1) <= 0
        or any(o["symbol"] == sym for o in snap["openOrders"])
        or snap.get("oneWay") is not True
    ):
        raise ExecutionError(
            "Exit due. Venue position or open orders conflict with attributed exposure.", 409
        )
    inst = venue.exit_instrument(sym, pos["mapping"])
    if not inst["canClose"] or inst["symbol"] != sym or str(inst["version"]) != pos["mapping"]:
        raise ExecutionError("Exit due. Instrument mapping or closing permission changed.", 409)
    # Market reduce-only is independent of an expired entry quote or missing Bybit data.
    # Partial terminal exits leave the balance attributed to the same originating trade.
    step = money(inst["step"], positive=True)
    max_qty = inst.get("maxMarketQty", inst["maxQty"])
    permitted = min(abs(net), money(max_qty, positive=True)) if max_qty is not None else abs(net)
    qty = (permitted / step).to_integral_value(rounding=ROUND_DOWN) * step
    if qty <= 0 or qty < money(inst["minQty"]):
        raise ExecutionError("Exit due. Residual quantity below venue minimum.", 409)
    with transaction(db):
        if account_for(db, ident)["mode"] not in ("live", "draining"):
            return
        prior = db.execute("SELECT count(*),max(created) FROM orders WHERE parent=? AND purpose='exit'", (entry,)).fetchone()
        if prior[1] is not None and at - prior[1] < 10000:
            return
        client = client_id(entry, "exit", prior[0])
        reserve_order(
            db,
            client=client,
            account=ident,
            signal_symbol=pos["signal_symbol"],
            symbol=sym,
            campaign_id=pos["campaign"],
            receipt=pos["receipt"],
            strategy=pos["strategy"],
            bar=pos["bar"],
            due=pos["due"],
            purpose="exit",
            parent=entry,
            side="sell" if net > 0 else "buy",
            qty=qty,
            price=None,
            reserved=0,
            mapping=pos["mapping"],
            at=at,
        )
    dispatch(db, venue, client)


def reduce_due(db, account, snap, venue, clock):
    from . import monitor_methods
    ident = account["id"]
    at = clock()
    pending = active_orders(db, ident)
    actual = confirmed_positions(snap)
    problems = []
    for order in pending:
        if ((order["purpose"] == "entry" or order["price"] is not None) and 0 < order["due"] <= at
                and order["status"] in ("open", "partial")):
            try:
                cancel_order(venue, order["symbol"], order["client_id"], order["venue_id"])
            except Exception as exc:  # noqa: BLE001 -- keep servicing exits on other contracts
                problems.append(f"{order['symbol']}: {safe_error(exc)}")
    positions = attributed(db, ident)
    from . import roi_protection
    managed_roi = roi_protection.reconcile(db, account, venue, snap, positions, actual, pending, at, problems)
    for entry, pos in positions.items():
        if entry in managed_roi:
            continue
        bracket = db.execute("SELECT * FROM sweep_brackets WHERE entry=?", (entry,)).fetchone()
        if bracket:
            try:
                sweep_bracket.protect(db, account, snap, venue, bracket, pos, actual, pending, at)
            except Exception as exc:  # Service the remaining positions before reporting this failure.
                problems.append(f"{pos['symbol']}: {safe_error(exc)}")
        elif 0 < pos["due"] <= at:
            try:
                if monitor_methods.for_entry(db, entry):
                    with dispatch_lock(db, ident):
                        managed = monitor_methods.working_orders(db, entry)
                        clients = {row["client_id"] for row in managed}
                        native = {row["venue_id"] for row in managed if row["venue_id"]}
                        sym, net = pos["symbol"], pos["net"]
                        if (not net or (net > 0) != (pos["side"] == "buy") or actual.get(sym) != net
                                or not account["uid"] or snap.get("accountId") != account["uid"]
                                or snap.get("oneWay") is not True
                                or any(r["symbol"] == sym and r["client_id"] not in clients for r in pending)
                                or any(r["symbol"] == sym and str(r["orderId"]) not in native for r in snap["openOrders"])):
                            raise ExecutionError("Exit due. Awaiting exclusive position and order reconciliation.", 409)
                        root = db.execute("SELECT * FROM orders WHERE client_id=?", (entry,)).fetchone()
                        monitor_methods.exit_position(db, ident, root, venue, abs(net), net < 0, at)
                else:
                    reduce_position(db, ident, snap, venue, entry, pos, actual, pending, at)
            except Exception as exc:  # noqa: BLE001 -- a failed reduction must not starve other exits
                problems.append(f"{pos['symbol']}: {safe_error(exc)}")
    try:
        sweep_bracket.retire_managed_targets(db, account, snap, venue, positions, pending)
    except Exception as exc:
        problems.append(safe_error(exc))
    if account["venue"] == "bingx":
        from .bingx_sweep import retire_flat
        try:
            retire_flat(db, account, snap, venue, positions, pending, at)
        except Exception as exc:
            problems.append(safe_error(exc))
    if problems:
        raise ExecutionError(" ".join(problems), 409)


def reconcile(db, account, venue, clock, *, cancel_manual=None, close_selected=None, leverage_symbols=(),
              backfill=True, service_exits=True):
    from . import monitor_methods
    from .legacy_signal_orders import settle as settle_legacy
    from .ticket_dispatch import settle as settle_tickets

    ident = account["id"]
    historical = dict(
        db.execute("SELECT symbol,min(created) FROM orders WHERE account=? GROUP BY symbol", (ident,))
    )
    # Preserve closure of delisted or renamed entries. Current catalog resolution is
    # only needed for new entries; unsettled orders always use stored native IDs.
    # BingX reports positions and all open orders account-wide. Leverage is checked
    # per candidate before entry; a retired contract must not block a reduction.
    bingx = account["venue"] == "bingx"
    local_positions = attributed(db, ident)
    local_orders = active_orders(db, ident)
    unresolved = set(local_positions) | {o["parent"] or o["client_id"] for o in local_orders}
    protected = False
    if account["venue"] == "bybit":
        protected = (json.loads(account["policy"] or "{}").get("exitMode") == sweep_bracket.MODE or
                     bool(unresolved) and db.execute(
                         "SELECT 1 FROM sweep_brackets WHERE entry IN (SELECT value FROM json_each(?)) LIMIT 1",
                         (encode(sorted(unresolved)),),
                     ).fetchone() is not None)
    separate_archive = bingx or protected
    tracked = {p["symbol"] for p in local_positions.values()} | {o["symbol"] for o in local_orders}
    # Bybit returns account-wide positions and open orders even when only active
    # instruments are selected for its additional leverage/fee queries.
    lookup = leverage_symbols if bingx else sorted(historical)
    if protected:
        lookup = sorted(tracked | set(leverage_symbols))
    snapshot_start = clock()
    snap = margin_account(db, ident, venue, lookup, reconcile=True)
    verify_account(account, snap)
    cancelled_here = cancel_manual and cancel_manual(snap)
    if cancelled_here:
        snap = margin_account(db, ident, venue, leverage_symbols, reconcile=True)
        verify_account(account, snap)
    at = clock()
    active = set(historical)
    if separate_archive:
        active = set(tracked)
        # Fill history is essential for syfra-owned lots and in-flight orders.
        # Exchange-only contracts already have authoritative snapshot quantities.
        # Rotate their detailed history independently, including after they close.
        for item in (*snap["positions"], *snap["openOrders"]):
            historical.setdefault(item["symbol"], at)
        active.update(leverage_symbols)  # include the just-cancelled contract before a replacement
    for sym in sorted(active):
        try:
            capture_history(db, ident, venue, sym, at, historical.get(sym, at))
        except (VenueError, OSError) as exc:
            # A missing history page cannot invent a fill. On a flat contract
            # the exchange's terminal zero-fill receipt can still release its reservation.
            # Keep the history cursor and complete-reconciliation clock unchanged.
            if bingx and not any(p["symbol"] == sym for p in (*snap["positions"], *snap["openOrders"])):
                save_snapshot(db, ident, {**snap, "positionSnapshotMs": at, "positionFillHistoryPending": True}, None)
                db.execute("""INSERT INTO history_backfill(account,symbol,turn,error) VALUES(?,?,0,?)
                              ON CONFLICT(account,symbol) DO UPDATE SET error=excluded.error""",
                           (ident, sym, safe_error(exc)))
                reconcile_orders(db, ident, venue, zero_fill_symbol=sym, open_orders=snap["openOrders"])
                settle_tickets(db, ident)
                settle_legacy(db, ident)
            raise
        if bingx:
            db.execute("UPDATE history_backfill SET error=NULL WHERE account=? AND symbol=?", (ident, sym))
    reconcile_orders(db, ident, venue, open_orders=snap["openOrders"])
    if bingx and not cancelled_here and snap["openOrders"]:
        # The expiry watcher can cancel after this cycle took its snapshot.
        # Reread only when a native terminal cancellation proves that snapshot stale.
        native_clients = [o["clientId"] for o in snap["openOrders"] if o.get("clientId")]
        stale = db.execute(
            """SELECT 1 FROM json_each(?) c JOIN monitor_chase_legs l ON l.client_id=c.value
               JOIN orders o USING(client_id)
               WHERE o.account=? AND o.status='cancelled' AND o.venue_id IS NOT NULL LIMIT 1""",
            (encode(native_clients), ident),
        ).fetchone()
        if stale:
            snap = margin_account(db, ident, venue, leverage_symbols, reconcile=True)
            verify_account(account, snap)
    settle_tickets(db, ident)
    if bingx:
        settle_legacy(db, ident)
    sweep_bracket.link_exits(db, account, snap, venue, snapshot_start, at)
    settle_external_closes(db, account, snap, snapshot_start, at)
    snap = {**snap, "positionSnapshotMs": at}
    save_snapshot(db, ident, snap, at if account["mode"] == "observe" else None, reconciles_fills=True)
    if close_selected:
        close_selected()
    if account["mode"] != "observe" and service_exits:
        reduce_due(db, account, snap, venue, clock)
    if separate_archive and backfill and not monitor_methods.urgent_exit_chase(db, ident, clock()):
        backfill_archived(db, ident, venue, historical, active, at)
    if account["mode"] == "observe":
        return snap
    consistent(db, ident, snap, allow_external=True)
    if any(r["status"] in ("dispatching", "unknown", "awaiting-fills") for r in active_orders(db, ident)):
        raise ExecutionError(PENDING_ORDER_RECONCILIATION, 409)
    db.execute("UPDATE accounts SET reconciled=? WHERE id=?", (at, ident))
    from .allocation import campaign_unsettled
    if account["mode"] == "draining" and not campaign_unsettled(db, ident):
        with transaction(db):
            changed = db.execute(
                "UPDATE accounts SET mode='observe' WHERE id=? AND mode='draining'", (ident,)
            )
            if changed.rowcount:
                db.execute("UPDATE meta SET revision=revision+1 WHERE id=1")
    return snap


def close_poll_remaining(at):
    """Budget for fast polling near each candle close. Later receipts are read on ordinary cycles."""
    phase = at % BAR
    if phase >= BAR - 5_000:
        phase -= BAR
    return max(0, ENTRY_PRIORITY_MS + 1 - phase)


def read_signal_batch(src, cursor, at, can_wait):
    # Every SELECT finishes before sleeping so new publisher commits become visible.
    until_end = close_poll_remaining(at)
    stop = time.monotonic() + until_end / 1000 if can_wait and until_end else None
    select = "SELECT seq,payload FROM live_signal_events WHERE seq>? ORDER BY seq LIMIT 100"
    while True:
        try:
            batch = read_signal_rows(src, select, (cursor,))
        except SignalOutboxBusy:
            if stop is None or time.monotonic() >= stop or not can_wait():
                raise
            time.sleep(.05)
            continue
        if batch or stop is None or not can_wait():
            return batch
        remaining = stop - time.monotonic()
        if remaining <= 0:
            return []
        time.sleep(min(.1, remaining))


def signal_queue(src, cursor, clock, *, bingx, can_wait, still_flat):
    batch = read_signal_batch(src, cursor, clock(), can_wait)
    deadline = time.monotonic() + BINGX_SIGNAL_BATCH_SECONDS if bingx else None
    while batch:
        for seq, payload in batch:
            yield seq, payload
            cursor = seq
            if can_wait and not can_wait():
                # Our own POST, an external account event or a manual ticket
                # needs a new account cycle before another private preflight.
                return
            if deadline is not None and time.monotonic() >= deadline:
                if not can_wait or not close_poll_remaining(clock()) or not still_flat():
                    return
        # A receipt may be published while the previous one is being evaluated.
        # A flat, unchanged account can keep listening during this bar instead
        # of paying for a whole worker poll after every declined candidate.
        if not can_wait or not close_poll_remaining(clock()):
            return
        # With verified exposure, inspect only already committed receipts in the
        # remaining slice. Do not idle or defer servicing an open order/position.
        batch = read_signal_batch(src, cursor, clock(), can_wait if still_flat() else None)


@contextmanager
def account_cycle_status(db, account, clock):
    try:
        yield
    except Exception as exc:  # noqa: BLE001 -- isolate failure to this account
        record_account_error(db, account["id"], safe_error(exc), clock())
    else:
        if account["error"] is not None:
            db.execute("UPDATE accounts SET error=NULL WHERE id=?", (account["id"],))


def cycle_account(db, config, signals, factory, venue_factory, clock=now_ms, *, wait_for_signals=False):
    from . import legacy_signal_orders, monitor_chase, quote_retries, ticket_dispatch

    account = registration(db, config)
    if not account["uid"]:
        return
    ident = account["id"]
    with account_cycle_status(db, account, clock):
        quote_retries.retire(db, account, clock())
        writable = account["mode"] in ("live", "draining")
        observe = account["mode"] == "observe" and watching(db, ident)
        ticket_dispatch.expire(db, account, clock())
        ticket_work = ticket_dispatch.pending(db, ident)
        chase_work = monitor_chase.pending(db, ident)
        legacy_due = legacy_signal_orders.cancellations(db, account, clock()) if account["venue"] == "bingx" else []
        stream_needed = account["venue"] == "bingx" and (writable or observe or ticket_work)
        if not stream_needed and account["venue"] == "bingx":
            from .bingx_stream import stop_account

            stop_account(account["env"], account["uid"])
        venue = venue_factory(config, allow_writes=writable or ticket_work or chase_work or bool(legacy_due))
        stream = venue.private_stream(account["uid"]) if stream_needed else None
        if stream:
            stream.start()
        token = stream.checkpoint() if stream else None
        # Establish the marker before the REST read on a newly connecting flat account.
        # Existing managed exposure always starts its reconciliation/exit work immediately.
        if (stream and token is None and (account["mode"] == "live" or ticket_work)
                and not active_orders(db, ident) and not attributed(db, ident)):
            token = stream.checkpoint(timeout=2.0)

        def cancel_pending(snap):
            # The REST account identity was verified before any cancellation.
            chase_cancelled = chase_work and monitor_chase.cancel_ineligible(db, account, venue, clock, factory)
            ticket_cancelled = ticket_work and ticket_dispatch.cancel_pending(db, account, venue, snap, clock())
            if legacy_due:
                cancelled = ticket_dispatch.cancel_confirmed(db, account, venue, snap, legacy_due, legacy=True)
                return cancelled or ticket_cancelled or chase_cancelled
            return ticket_cancelled or chase_cancelled

        def close_selected():
            ticket_dispatch.run_queued(db, account, venue, clock, selected_closes=True)
            if account["venue"] == "bingx":
                from .manual_chase import advance_plans, run_replacements
                run_replacements(db, account, venue, clock, lambda: None, action="close")
                advance_plans(db, account, venue, clock, lambda: None, action="close")
            elif account["venue"] == "bybit":
                from .bybit_chase import run
                run(db, account, venue, clock, action="close")

        # Prioritize a new GTC and its approaching deadline. An hours-long Chase
        # still leaves ordinary cycles for inactive fill and funding histories.
        now = clock()
        chase_window = chase_work and db.execute(
            """SELECT 1 FROM monitor_chase_plans p JOIN orders o ON o.client_id=p.root
               WHERE o.account=? AND p.state IN ('following','replacing') AND p.expires>?
                 AND (o.created>=? OR p.expires<=?) LIMIT 1""",
            (ident, now, now - ENTRY_PRIORITY_MS, now + ENTRY_PRIORITY_MS),
        ).fetchone() is not None
        close_poll = (wait_for_signals and account["venue"] == "bingx" and account["mode"] == "live"
                      and close_poll_remaining(now) > 0)
        try:
            reconcile(db, account, venue, clock, cancel_manual=cancel_pending if ticket_work or chase_work or legacy_due else None,
                      close_selected=close_selected if ticket_work else None, backfill=not (chase_window or close_poll))
        except ExecutionError as exc:
            if account["venue"] == "bingx" and str(exc) == PENDING_ORDER_RECONCILIATION:
                from .bingx_recovery import recover_pending
                if recover_pending(db, account, config, venue_factory, clock()):
                    # Rebuild the snapshot and stream checkpoint on the next poll.
                    return
            raise
        # Run after exits and reconciliation, before consuming new Monitor receipts.
        if account["campaign"]:
            try:
                strategy_health.live_checkpoint(db, account, factory, clock())
            except Exception:
                if strategy_health.exists(db):
                    db.execute("UPDATE health_wallet SET body=json_set(body,'$.reconciled',null) WHERE scope=?",
                               (strategy_health.live_scope(account),))
        if ticket_work:
            if stream:
                stream.confirm(token)

            def require_ticket_stream():
                if stream_needed and (not stream or not stream.current(token)):
                    raise StreamReconciliationRequired("Aguardando conciliação do stream privado da BingX.", 409)

            ticket_dispatch.run_queued(db, account, venue, clock, require_ticket_stream)
            if account["venue"] == "bingx":
                from .manual_chase import advance_plans, run_replacements
                run_replacements(db, account, venue, clock, require_ticket_stream)
                advance_plans(db, account, venue, clock, require_ticket_stream)
            elif account["venue"] == "bybit":
                from .bybit_chase import run
                run(db, account, venue, clock, action="open")
        if (not writable and not observe) or not current_subscription(db, account, observe):
            return
        admission_paused = False
        selection_changed = campaign(factory) != account["campaign"]
        if not selection_changed:
            try:
                with bound_selection(db, ident, factory):
                    pass
            except ResearchPaused:
                # Reconciliation and scheduled exits have finished. Wait for a resumed campaign.
                quote_retries.retire(db, account, clock(), paused=True)
                if not chase_work:
                    return
                admission_paused = True
            except SelectionChanged:
                selection_changed = True
        if selection_changed:
            # Never resume the old selection if another campaign is activated.
            with transaction(db):
                if current_subscription(db, account, observe):
                    if observe:
                        db.execute("DELETE FROM watchers WHERE account=?", (ident,))
                    else:
                        db.execute("UPDATE accounts SET mode='draining' WHERE id=?", (ident,))
                    db.execute("UPDATE meta SET revision=revision+1 WHERE id=1")
            raise ExecutionError("Factory campaign changed. Existing exits retained; re-arm for new entries.")
        producer(signals, clock)
        if stream and not stream.confirm(token) and not observe:
            reason = stream.reconciliation_reason()
            if (not ticket_work or token is None or reason != STREAM_CHANGED
                    or not pending_market_close(db, account)):
                raise StreamReconciliationRequired(reason, 409)
            # A manual order can invalidate the pre-dispatch snapshot before its ACK
            # returns. Refresh the ledger once, without replaying tickets or exits.
            checkpoint = stream.checkpoint()
            if checkpoint is None or checkpoint == token:
                raise StreamReconciliationRequired(stream.reconciliation_reason(), 409)
            reconcile(db, account, venue, clock, backfill=False, service_exits=False)
            if not stream.confirm(checkpoint):
                raise StreamReconciliationRequired(stream.reconciliation_reason(), 409)
            # Leave signal admission and the cursor to the next regular cycle.
            return

        def require_stream():
            if stream_needed and not stream:
                raise StreamReconciliationRequired("BingX private stream unavailable.", 409)
            if stream and not stream.current(token):
                raise StreamReconciliationRequired(stream.reconciliation_reason(), 409)

        def refresh_stream(symbol):
            nonlocal token
            if not stream:
                raise StreamReconciliationRequired("BingX private stream unavailable.", 409)
            checkpoint = stream.checkpoint()
            if checkpoint is None:
                raise StreamReconciliationRequired(stream.reconciliation_reason(), 409)
            # The Chase and subsequent admissions share the last confirmed checkpoint.
            # Never promote a generation that changed during the REST reconciliation.
            snap = reconcile(db, account, venue, clock, leverage_symbols=[symbol], backfill=False)
            if not stream.confirm(checkpoint):
                raise StreamReconciliationRequired(stream.reconciliation_reason(), 409)
            token = checkpoint
            return snap, require_stream

        if chase_work and not observe:
            monitor_chase.advance(db, account, venue, clock, factory, signals, require_stream,
                                  refresh_stream=refresh_stream)
        if admission_paused:
            return

        # Only a flat, reconciled live account may idle here. Exits, open orders
        # and changes to the private stream always return to normal reconciliation.
        def can_wait():
            return (stream.current(token) and current_subscription(db, account, observe)
                    and not ticket_dispatch.pending(db, ident))

        retry_depth = account["venue"] == "bingx" and account["mode"] == "live" and not observe
        candidate = quote_retries.depth_candidate(db, account) if retry_depth else None
        depth_waiting = candidate is not None

        def still_flat():
            # Drain committed receipts, but don't idle through the close-poll window
            # while a deferred entry needs another account cycle.
            return not (depth_waiting or monitor_chase.pending(db, ident)
                        or active_orders(db, ident) or attributed(db, ident))

        listen = wait_for_signals and stream and account["mode"] == "live" and still_flat()

        with closing(external_db(signals)) as src:
            offset = sequence_offset(Path(factory).parent)

            def fresh():
                published = signal_queue(src, account["cursor"] - offset, clock, bingx=account["venue"] == "bingx",
                                         can_wait=can_wait if listen else None, still_flat=still_flat)
                for seq, payload in published:
                    yield seq + offset, payload

            queue = fresh()
            retry_quotes = account["venue"] == "bybit" and account["mode"] == "live" and not observe
            retry_ready = None
            if retry_quotes:
                queue = quote_retries.after_fresh(db, account, queue)
            elif candidate:
                from . import monitor_methods

                arrivals = False
                next_exit = None

                def retry_ready():
                    nonlocal arrivals
                    # Never wait for the outbox while holding a ledger write transaction.
                    if not stream or not can_wait() or chase_window or legacy_due:
                        return False
                    now = clock()
                    if (next_exit and next_exit <= now + BINGX_SIGNAL_BATCH_SECONDS * 1000
                            or monitor_methods.urgent_exit_chase(db, ident, now)):
                        return False
                    arrivals = bool(read_signal_rows(src, "SELECT 1 FROM live_signal_events WHERE seq>? LIMIT 1",
                                                     (account["cursor"] - offset,)))
                    return not arrivals

                def idle():
                    nonlocal next_exit
                    if ticket_work:
                        return False
                    next_exit = min((p["due"] for p in attributed(db, ident).values() if p["due"] > 0), default=None)
                    return retry_ready()

                def late_arrivals():
                    # A publication can preempt an in-progress retry before a reservation.
                    # Service that batch this turn without another private reconciliation.
                    if arrivals and can_wait():
                        yield from fresh()

                queue = chain(quote_retries.when_idle(db, account, queue, candidate, clock,
                                                       QUOTE_RETRY_INTERVAL_MS, idle), late_arrivals())
            for seq, payload in queue:
                event = {}
                deferred = candidate is not None and seq == candidate["seq"]
                try:
                    event = json.loads(payload)
                    if not isinstance(event, dict):
                        event = {}
                        raise ExecutionError("Invalid Bybit signal envelope.")
                    if retry_depth and depth_waiting and not deferred and quote_retries.duplicate(db, ident, event):
                        raise ExecutionError(quote_retries.DUPLICATE)
                    process_signal(
                        db, account, seq, event, signals, factory, venue, clock, require_stream,
                        observe=observe, refresh_stream=refresh_stream,
                        retry_ready=retry_ready if deferred else None,
                    )
                except RetryPreempted:
                    continue
                except (SignalOutboxBusy, StreamReconciliationRequired, sweep_bracket.ProtectionPending):
                    # Pre-reservation failures leave the cursor unchanged. If the final
                    # preflight failed, process_signal already closed the reservation.
                    raise
                except (ExecutionError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
                    with transaction(db):
                        if not current_subscription(db, account, observe):
                            return
                        at = clock()
                        reason = safe_error(exc)
                        depth = exc if retry_depth and isinstance(exc, InsufficientDepth) else None
                        if depth or ((retry_quotes or deferred) and isinstance(exc, QuoteTimingError)):
                            try:
                                strategy = eligible(event, account, at)
                            except ExecutionError as invalid:
                                reason = safe_error(invalid)
                            else:
                                expires = entry_expiry(event)
                                if strategy["hold_bars"] is not None:
                                    expires = min(expires, event["bar_end_ms"] + strategy["hold_bars"] * BAR)
                                if quote_retries.defer(db, account, seq, event, payload, at, expires,
                                                       depth=depth, strategy=strategy["strategy_id"] if depth else None):
                                    depth_waiting = depth_waiting or bool(depth)
                                    continue
                        if deferred and reason == quote_retries.EXPIRED:
                            reason = quote_retries.DEPTH_EXPIRED
                        strategy_id = candidate["strategy"] if deferred else None
                        log_decision(db, ident, seq, event, at, reason, strategy_id, observation=observe)
                    if any(r["status"] == "unknown" for r in active_orders(db, ident)):
                        raise


def order_mapping(version):
    if not (version or "").startswith("stock-v1:"):
        return {"mappingVersion": version}
    from .stock_orders import stored_route
    try:
        return {"mappingVersion": version.split(":", 2)[1],
                "stockRoute": stored_route(version)}
    except ExecutionError:
        return {"mappingVersion": "stock-v1:invalid"}


def projection(db, configs, clock=now_ms, *, factory=None, factory_for=None):
    from .bingx_recovery import pending_entry
    from . import position_close
    from .manual_chase import worker_ready as chase_worker_ready
    from .history_visibility import hidden_manual_history
    from .tickets import project_tickets, worker_supports_tickets
    from .spread_audit import attach_spreads, worker_warning_threshold

    meta = db.execute("SELECT * FROM meta WHERE id=1").fetchone()
    # A pre-upgrade ledger only contains limit IOC entries.
    manual_tif = ("(SELECT t.time_in_force FROM manual_tickets t WHERE t.client_id=o.client_id)"
                  if has_ticket_margin(db) else "NULL")
    entry_tif = ("(SELECT tif FROM monitor_entry_validity v WHERE v.client_id=o.client_id)"
                 if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='monitor_entry_validity'").fetchone()
                 else "NULL")
    chase_tif = ("(SELECT 'GTC' FROM monitor_chase_legs c WHERE c.client_id=o.client_id)"
                 if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='monitor_chase_legs'").fetchone()
                 else "NULL")
    target_tif = ("(SELECT 'GTC' FROM bingx_sweep_targets t WHERE t.client_id=o.client_id)"
                  if db.execute("SELECT 1 FROM sqlite_master WHERE name='bingx_sweep_targets' AND type='table'").fetchone()
                  else "NULL")
    exit_tif = ("(SELECT l.tif FROM monitor_exit_legs l WHERE l.client_id=o.client_id)"
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='monitor_exit_legs' AND type='table'").fetchone()
                else "NULL")
    venue_status = ("(SELECT venue_status FROM bybit_terminal_receipts WHERE client_id=o.client_id)"
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='bybit_terminal_receipts' AND type='table'").fetchone()
                    else "NULL")
    spread_threshold = worker_warning_threshold(db, meta["heartbeat"])
    states = []
    persisted = {r["id"]: r for r in db.execute("SELECT * FROM accounts ORDER BY id")}
    # Read-only clients can inspect a pre-observation ledger before the worker migrates it.
    watch_schema = (
        db.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('watchers','observation_details')"
        ).fetchone()[0]
        == 2
    )
    history_schema = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_backfill'"
    ).fetchone()
    research_links = {}
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_subscriptions'"
    ).fetchone():
        research_links = dict(db.execute("SELECT account,request_id FROM research_subscriptions"))
    policy_links = {}
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='policy_subscriptions'"
    ).fetchone():
        policy_links = dict(db.execute("SELECT account,policy_ref FROM policy_subscriptions"))
    for ident in sorted(set(configs) | set(persisted)):
        account = persisted.get(ident)
        config = configs.get(ident, {})
        heartbeat = account_heartbeat(db, config)
        dedicated = config.get("_dedicatedBybit", False)
        at = clock()
        tickets_supported = worker_supports_tickets(db, at, config=config)
        gtc_supported = worker_supports_tickets(db, at, margin=True, config=config)
        close_supported = position_close.supported(db, at, config=config)
        # Historical fills must keep their original account identity if the host reuses an ID.
        registry_ok = not account or matches_registration(account, config)
        snap = json.loads(account["snapshot"] or "{}") if account else {}
        uid = account["uid"] if account else None
        same_account = bool(registry_ok and uid and uid == snap.get("accountId"))
        entry_hold = None
        unlinked_orders = []
        fill_history_pending = snap.get("positionFillHistoryPending") is True
        close_supported = close_supported and not fill_history_pending
        if same_account:
            if fill_history_pending:
                entry_hold = "fill-history-pending"
            elif account["error"] == UNATTRIBUTED_OPEN_ORDER:
                entry_hold = "unattributed-open-order"
            elif account["error"] == PENDING_ORDER_RECONCILIATION:
                entry_hold = "order-pending-reconciliation"
            for order in unattributed_open_orders(db, ident, snap.get("openOrders", [])):
                public = {key: order.get(key) for key in ("symbol", "orderId", "side", "quantity", "filledQty", "status")}
                if account["venue"] == "bingx":
                    if order.get("orderType") in ("LIMIT", "MARKET", "STOP_MARKET", "TAKE_PROFIT_MARKET"):
                        public["orderType"] = order["orderType"]
                    if order.get("orderType") == "LIMIT":
                        if order.get("timeInForce") in ("GTC", "IOC", "FOK"):
                            public["timeInForce"] = order["timeInForce"]
                        if order.get("price") is not None:
                            public["limitPrice"] = order["price"]
                    if order.get("reduceOnly") is True:
                        public["reduceOnly"] = True
                    if order.get("orderType") in ("STOP_MARKET", "TAKE_PROFIT_MARKET"):
                        if order.get("closePosition") is True:
                            public["closePosition"] = True
                        if order.get("stopPrice") is not None:
                            public["stopPrice"] = str(order["stopPrice"])
                        if order.get("workingType") in ("MARK_PRICE", "CONTRACT_PRICE"):
                            public["workingType"] = order["workingType"]
                unlinked_orders.append(public)
        candidate, policy_error, review = None, None, None
        if (factory or factory_for) and uid and registry_ok:
            try:
                account_factory = factory_for(config) if factory_for else factory
                if snap.get("available") is None or money(snap["available"]) <= 0:
                    raise ExecutionError("Aguardando margem disponível em USDT para a campanha.", 409)
                room = bucket_room(db, account, snap, "monitor")
                with selection_lock(account_factory):
                    proposal, receipt = proposal_for_account(db, account_factory, account,
                                                             preferred_ref=policy_links.get(ident), monitor_room=room,
                                                             preview=True)
                methods = proposal.get("monitorExecution")
                offer = {**proposal, "policy": funded_policy(proposal["policy"], room)}
                if receipt:
                    offer["researchRequestId"] = receipt["requestId"]
                    review = dict(offer)
                    if (not methods and account["venue"] == "bingx"
                            and "bingxEntryMode" not in proposal["policy"]):
                        review["marketEntryRef"] = bingx_market_proposal(proposal)["policyRef"]
                        if worker_feature(db, "bingx_order_types_worker", heartbeat, account=config):
                            review["gtcEntryRef"] = bingx_limit_proposal(proposal, "limit_gtc")["policyRef"]
                            review["fokEntryRef"] = bingx_limit_proposal(proposal, "fok")["policyRef"]
                        if proposal["policy"].get("exitMode") != sweep_bracket.MODE:
                            review["passiveChaseRef"] = passive_chase_proposal(proposal)["policyRef"]
                if proposal.get("paused"):
                    raise ResearchPaused("Pesquisa pausada nesta conta. Retome a campanha em Actions para autorizar o Monitor.", 409)
                require_runtime_worker(db, Path(account_factory).parent, heartbeat, account=config)
                require_entry_worker(db, proposal["policy"], heartbeat, research_terms=receipt, account=config,
                                     methods=methods)
                candidate = offer
                if review and "marketEntryRef" in review:
                    if "fokEntryRef" in review:
                        candidate.update({k: review[k] for k in ("gtcEntryRef", "fokEntryRef")})
                    if worker_feature(db, "bingx_sweep_execution_worker", heartbeat, account=config):
                        candidate["marketEntryRef"] = review["marketEntryRef"]
                    else:
                        candidate["marketEntryUnavailableReason"] = "Atualize o executor BingX para usar Market Order."
                    if ("passiveChaseRef" in review
                            and worker_feature(db, "monitor_passive_chase_worker", heartbeat, account=config)):
                        candidate["passiveChaseRef"] = review["passiveChaseRef"]
                if (not methods and account["venue"] == "bybit" and "bybitEntryMode" not in proposal["policy"]
                        and proposal["policy"].get("exitMode") != "sweep_wick_3r"):
                    try:
                        market = bybit_market_proposal(proposal, account["env"])
                        require_entry_worker(db, market["policy"], heartbeat, account=config)
                        candidate["marketEntryRef"] = market["policyRef"]
                    except ExecutionError as exc:
                        candidate["marketEntryUnavailableReason"] = str(exc)
            except ExecutionError as exc:
                policy_error = str(exc)
        positions, field = linked_positions(db, ident, snap.get("positions", []))
        position_snapshot_ms = snap.get("positionSnapshotMs", account["reconciled"] if account else None)
        close_ready = close_supported and registry_ok and bool(uid) and position_snapshot_ms is not None and (
            0 <= clock() - position_snapshot_ms <= 120_000)
        if close_ready:
            position_close.bind_targets(db, account, snap, positions, field)
        hidden_tickets, hidden_clients = hidden_manual_history(db, ident)
        order_rows = rows(
            db, f"""SELECT o.*,e.receipt AS entry_receipt,{venue_status} AS venue_status,
                   CASE WHEN o.price IS NULL THEN NULL
                        WHEN o.purpose='entry' THEN coalesce({manual_tif},{entry_tif},{chase_tif},'IOC')
                        ELSE coalesce({manual_tif},{target_tif},{exit_tif}) END AS time_in_force FROM orders o
                   LEFT JOIN orders e ON e.account=o.account AND e.symbol=o.symbol AND e.purpose='entry'
                     AND e.client_id=coalesce(o.parent,o.client_id)
                   WHERE o.account=? AND o.client_id NOT IN (SELECT value FROM json_each(?))
                     AND (coalesce(e.receipt,o.receipt) NOT GLOB 'test:*'
                          OR o.status NOT IN ('filled','cancelled','rejected'))
                   ORDER BY o.created DESC,o.rowid DESC LIMIT 100""", (ident, json.dumps(hidden_clients))
        )
        orders = [
            {
                "symbol": r["symbol"],
                "clientId": r["client_id"],
                "orderId": r["venue_id"],
                "status": r["status"],
                "venueStatus": r["venue_status"],
                "side": r["side"],
                "quantity": r["qty"],
                "filledQty": r["filled"],
                "limitPrice": r["price"],
                "orderType": "Market" if r["price"] is None else "Limit",
                "strategyId": r["strategy"],
                "receiptId": r["receipt"],
                "exitDueMs": r["due"] or None,
                "origin": order_origin(r["receipt"] if r["receipt"].startswith("manual:") else r["entry_receipt"]),
                "purpose": r["purpose"],
                "timeInForce": r["time_in_force"],
                **order_mapping(r["mapping"]),
                "time": r["created"],
            }
            for r in order_rows
        ]
        if orders and db.execute("SELECT 1 FROM sqlite_master WHERE name='roi_targets'").fetchone():
            protected = {client:(json.loads(goal), state, due) for client,goal,state,due in db.execute("""
                SELECT o.client_id,t.goal,t.state,e.due FROM orders o
                JOIN roi_targets t ON t.entry=coalesce(o.parent,o.client_id)
                JOIN orders e ON e.client_id=t.entry WHERE o.account=? AND t.goal IS NOT NULL
                AND o.client_id IN (SELECT value FROM json_each(?))
            """, (ident, encode([o["clientId"] for o in orders])))}
            for order in orders:
                if order["clientId"] in protected:
                    goal, state, due = protected[order["clientId"]]
                    order.update(roi=dict(goal,state=state), exitDueMs=due or None)
        exchange_executions = order_executions(db, ident, orders)
        activity = [
            dict(r)
            for r in db.execute(
                """SELECT seq,time,symbol,reason,receipt AS receiptId,
                         strategy AS strategyId FROM decisions WHERE account=? ORDER BY seq DESC LIMIT 100""",
                (ident,),
            )
        ]
        history_issue = (
            db.execute(
                """SELECT symbol,error AS reason FROM history_backfill
                   WHERE account=? AND error IS NOT NULL ORDER BY turn DESC LIMIT 1""",
                (ident,),
            ).fetchone()
            if history_schema
            else None
        )
        details = (
            {
                r["seq"]: r
                for r in db.execute(
                    """SELECT seq,quantity,limit_price,delay_ms FROM observation_details
               WHERE account=? ORDER BY seq DESC LIMIT 100""",
                    (ident,),
                )
            }
            if watch_schema
            else {}
        )
        if account and account["venue"] == "bingx":
            attach_spreads(db, ident, {"signal:" + str(item["seq"]): item for item in activity})
        for item in activity:
            detail = details.get(item.pop("seq"))
            if detail is not None:
                item.update(
                    hypothetical=True,
                    quantity=detail["quantity"],
                    limitPrice=detail["limit_price"],
                    delayMs=detail["delay_ms"],
                )
        states.append(
            {
                "id": ident,
                "alias": config["alias"] if registry_ok else account["alias"],
                "venue": account["venue"] if account else config["venue"],
                "environment": account["env"] if account else config["environment"],
                "registered": ident in configs,
                "mode": account["mode"] if account else "observe",
                "workerHeartbeatMs": heartbeat,
                "workerScope": "dedicated" if dedicated else "shared",
                "campaignId": account["campaign"] if account else None,
                "researchRequestId": research_links.get(ident)
                if account and account["mode"] == "live"
                else None,
                "observing": bool(watch_schema and watching(db, ident)),
                "connected": bool(uid and registry_ok),
                "bybitCanTrade": snap.get("canTrade") if same_account and account["venue"] == "bybit" else None,
                "accountTag": uid[:10] if uid else None,
                "allocation": project_allocation(db, account, snap) if registry_ok else None,
                "policy": json.loads(account["policy"]) if account and account["policy"] else None,
                "campaignPolicy": candidate,
                **({"campaignPolicyPreview": review} if review and (not candidate or any(
                    key in review and key not in candidate for key in ("marketEntryRef", "passiveChaseRef"))) else {}),
                "campaignPolicyError": policy_error,
                "authorizedPolicyRef": policy_links.get(ident)
                if account and (account["mode"] == "live" or (watch_schema and watching(db, ident)))
                else None,
                "equity": snap.get("equity"),
                "available": snap.get("available"),
                "positions": positions,
                "positionField": field,
                "realizedPnl": snap.get("realizedPnl"),
                "unrealizedPnl": snap.get("unrealizedPnl"),
                "lastReconciledMs": account["reconciled"] if account else None,
                "entryHold": entry_hold,
                "pendingEntry": pending_entry(db, account) if entry_hold == "order-pending-reconciliation" else None,
                "unattributedOpenOrders": unlinked_orders,
                "lastSignalMs": account["signal_ms"] if account else None,
                "historyBackfillIssue": dict(history_issue) if history_issue else None,
                "fundingPendingSymbols": sorted(funding_gaps(db, ident)) if same_account else [],
                "error": (
                    "Restore the original host account, venue and environment to reconcile this ledger."
                    if not registry_ok
                    else account["error"]
                    if account
                    else None
                ),
                "orders": orders,
                "exchangeExecutions": exchange_executions,
                "manualTicketSupported": tickets_supported and registry_ok,
                "manualGtcSupported": gtc_supported and registry_ok,
                "bingxOrderTypes": bool(registry_ok and config["venue"] == "bingx" and
                    worker_feature(db, "bingx_order_types_worker", heartbeat, account=config)),
                "positionCloseSupported": close_supported and registry_ok,
                "netDragSupported": close_supported and registry_ok and position_close.net_supported(db, at, config),
                "positionSnapshotMs": position_snapshot_ms,
                "manualChaseSupported": bool(registry_ok and config.get("venue") in ("bybit", "bingx")
                                             and chase_worker_ready(db, at, config["venue"], config=config)),
                "manualTickets": project_tickets(db, ident, hidden_tickets),
                "bingxSpreadWarningBps": spread_threshold if config.get("venue") == "bingx" and registry_ok else None,
                "activity": activity,
                "fills": recent_fills(db, ident),
                "funding": [
                    json.loads(r[0])
                    for r in db.execute(
                        "SELECT payload FROM funding WHERE account=? ORDER BY time DESC LIMIT 100", (ident,)
                    )
                ],
            }
        )
    return {
        "signalVenue": "bybit",
        "revision": meta["revision"],
        "workerHeartbeatMs": meta["heartbeat"],
        "accounts": states,
    }
