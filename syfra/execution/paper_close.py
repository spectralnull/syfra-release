"""Settle manual paper exits in the selected Monitor wallet."""

import argparse
from contextlib import closing
from decimal import Decimal
from hashlib import sha256
from http.client import HTTPException
from importlib import import_module
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from uuid import UUID


SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9-]{0,51}USDT")
MANUAL_EXIT = "manual_close"
UNSETTLED_ORDER = {"open", "waiting_trigger", "suspended"}
QUOTE_MAX_AGE_MS = 10_000


def request_values(request, error):
    if not isinstance(request, dict):
        raise error("Invalid paper close command.")
    action = request.get("action")
    fields = {"action", "walletId", "requestId", "expectedRevision"}
    if action == "paper-close":
        fields.update({"symbol", "openedMs"})
        if "intervention" in request:
            fields.update({"intervention", "side", "quantity", "campaignId", "strategyId"})
            if (request["intervention"] != "NET_DRAG" or request.get("side") not in ("long", "short")
                    or not re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,18})?", str(request.get("quantity")))
                    or not isinstance(request.get("quantity"), str) or Decimal(request["quantity"]) <= 0
                    or not all(request.get(k) is None or isinstance(request[k], str) for k in ("campaignId","strategyId"))):
                raise error("Invalid NET close identity.")
    if action not in ("paper-close", "paper-close-all") or set(request) != fields:
        raise error("Invalid paper close command.")
    try:
        key = str(UUID(request["requestId"]))
    except (AttributeError, TypeError, ValueError) as exc:
        raise error("Invalid request ID.") from exc
    revision = request["expectedRevision"]
    if type(revision) is not int or not 0 <= revision < 2 ** 53:
        raise error("Invalid revision.")
    name, symbol, opened = request["walletId"], request.get("symbol"), request.get("openedMs")
    if action == "paper-close" and (not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol)
                                    or type(opened) is not int or not 0 < opened < 2 ** 53):
        raise error("Invalid paper position identity.")
    intent = [action, name, revision, symbol, opened]
    if "intervention" in request:
        intent.extend(request[k] for k in ("intervention", "side", "quantity", "campaignId", "strategyId"))
    return key, json.dumps(intent), name, revision, symbol, opened


def repeated_request(db, key, intent, error):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manual_close_requests'").fetchone():
        return False
    row = db.execute("SELECT intent FROM manual_close_requests WHERE id=?", (key,)).fetchone()
    if row and row[0] != intent:
        raise error("Request ID already used for another paper close.", 409)
    return row is not None


def targets(state, symbol, opened, error, request):
    positions = state["positions"]
    if symbol is None:
        return {name: position["opened_ms"] for name, position in positions.items()}
    position = positions.get(symbol)
    if not position or position["opened_ms"] != opened:
        raise error("The paper position changed or is already closed. Refresh and try again.", 409)
    if "intervention" in request:
        spec = position["spec"]
        if (request["side"] != position["side"] or Decimal(request["quantity"]) != Decimal(position["quantity"])
                or request["strategyId"] != spec.get("strategy_id") or request["campaignId"] != spec.get("campaign_id")):
            raise error("Paper exposure changed. Review the position before closing.", 409)
    return {symbol: opened}


def quote_prices(symbols, paper, public, error):
    if not symbols:
        return {}, None, None
    # The venue returns all linear tickers in one request when no symbol is supplied.
    query = {"symbol": next(iter(symbols))} if len(symbols) == 1 else {}
    try:
        result, _, observed, event = public("tickers", **query)
        prices = {}
        for ticker in result["list"]:
            symbol = ticker["symbol"]
            if symbol not in symbols:
                continue
            book = paper.paper_orders.book({"bid": ticker["bid1Price"], "ask": ticker["ask1Price"]})
            if symbol in prices or book is None:
                raise ValueError("Invalid ticker book")
            prices[symbol] = book
        if prices.keys() != symbols.keys():
            raise ValueError("Missing ticker book")
    except (ArithmeticError, HTTPException, OSError, TypeError, ValueError, KeyError) as exc:
        raise error("Fresh market quotes are unavailable. Retry the paper close.", 503) from exc
    return prices, observed, event


def settle(db, state, position, book, at, key, paper, *, net_drag=False):
    symbol, side, spec = position["symbol"], position["side"], position["spec"]
    qty, entry = Decimal(position["quantity"]), Decimal(position["price"])
    sign = {"long": 1, "short": -1}[side]
    bid, ask = book
    price = paper.fill_price(bid if sign == 1 else ask, sign == -1, spec)
    if not all(value.is_finite() and value > 0 for value in (qty, price, entry)):
        raise ValueError("Invalid paper exit terms")
    fee = price * qty * Decimal(str(spec["fee_bps"])) / 10000
    realized = (price - entry) * sign * qty - fee

    if position["next_funding"] <= at:
        state["funding"].append({"symbol": symbol, "from": position["next_funding"], "until": at,
                                 "signed_qty": str(sign * qty), "opened_ms": position["opened_ms"],
                                 "strategy_id": spec["strategy_id"], "campaign_id": spec.get("campaign_id"),
                                 "require_first": position.get("next_funding_known", True)})

    orders = paper.paper_orders
    audit = {}
    if net_drag:
        audit = dict(actor="USER", method="MARKET", intervention="NET_DRAG",
                     position_origin=position.get("origin", "monitor"))
        if symbol in state.get("pending_entries", {}):
            orders.cancel_entry(db, state, symbol, at, MANUAL_EXIT)
    references = {position.get(field) for field in ("stop_order_id", "target_order_id", "exit_order_id")}
    references.add((position.get("working_exit") or {}).get("order_id"))
    for ident in sorted(references - {None}):
        order = orders.load(db, ident)
        if order["status"] in UNSETTLED_ORDER:
            orders.finish(db, order, "cancelled", at, reason=MANUAL_EXIT)

    receipt = position.get("receipt_id") or position.get("entry_event_id")
    order_spec = {**spec, "campaign_id": spec.get("campaign_id"), "symbol": symbol}
    order = orders.ticket(order_spec, receipt, "exit", "market", side, qty, at)
    identity = json.dumps([key, symbol, position["opened_ms"]]).encode()
    order.update(order_id=sha256(identity).hexdigest(), reason=MANUAL_EXIT, **audit)
    orders.filled(db, order, qty, at, price)

    paper.adjust(state, realized)
    zone = paper.position_zone_source(position)
    entry_event = position.get("entry_event_id")
    paper.log_fill(db, symbol, spec, side, "close", qty, price, fee, realized, at,
                   reason=MANUAL_EXIT, zone_source=zone, request_id=key, **audit,
                   **({"event_id": entry_event} if entry_event else {}))
    closed_qty = Decimal(position.get("closed_quantity", 0)) + qty
    closed_value = Decimal(position.get("closed_value", 0)) + qty * price
    exit_fees = Decimal(position.get("exit_fees", 0)) + fee
    exit_realized = Decimal(position.get("exit_realized", 0)) + realized
    entry_fee = Decimal(position["entry_fee"])
    trade = {"symbol": symbol, "side": side, "strategy_id": spec["strategy_id"],
             "campaign_id": spec.get("campaign_id"), "opened_at": position["opened_at"],
             "opened_ms": position["opened_ms"], "closed_at": paper.iso(at), "entry_price": str(entry),
             "zone_source": zone, "exit_price": str(closed_value / closed_qty), "quantity": str(closed_qty),
             "funding_usdt": position["funding_posted"], "fees_usdt": str(entry_fee + exit_fees),
             "exit_reason": MANUAL_EXIT, "net_before_funding": str(exit_realized - entry_fee), "request_id": key}
    trade.update(audit)
    if entry_event:
        trade["entry_event_id"] = entry_event
    db.execute("INSERT INTO trades VALUES (?,?,?)", (symbol, position["opened_ms"], json.dumps(trade)))
    state["last_exit"][symbol] = at
    del state["positions"][symbol]
    if net_drag:
        # Retain terminal evidence for interrupted reversal legs. The Monitor reads
        # this same ledger inside its admission lock and also checks last_exit.
        pending = state.get("reversal_pending", {})
        for intent_id, item in list(pending.items()):
            if item["spec"]["symbol"] == symbol and item["bar_end"] <= at:
                paper.reversal.trace(db, state, item, MANUAL_EXIT, paper, terminal=True)
                del pending[intent_id]


def publish_portfolio(folder, db, state, name, paper):
    destination = folder / "portfolio.json"
    previous = {}
    for path in (destination, folder / "status.json"):
        try:
            snapshot = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(snapshot, dict) and snapshot.get("wallet_id", "default") == name:
            previous = snapshot
            break
    errors = previous.get("errors")
    view = paper.portfolio_view(db, state, errors if isinstance(errors, list) else [])
    # This writer updates the ledger projection. The Monitor owns its heartbeat.
    projection = {**previous, **view, "wallet_id": name, "heartbeat_at": previous.get("heartbeat_at"),
                  "manual_close_at_ms": paper.milliseconds()}
    temporary = destination.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(projection, ensure_ascii=False, allow_nan=False))
    os.replace(temporary, destination)


def close_positions(folder, request, wallets, paper, public):
    error = wallets.WalletError
    key, intent, name, expected, symbol, opened = request_values(request, error)
    path = wallets.db_path(folder, name)

    def check_selection():
        revision, selected, names = wallets.selection(folder)
        if name not in names or name != selected or expected != revision:
            raise error("Paper wallet selection changed. Refresh and try again.", 409)

    if not path.is_file():
        raise error("Selected paper ledger is missing.", 409)
    with closing(wallets.readonly(path)) as db:
        db.execute("BEGIN")
        replay = repeated_request(db, key, intent, error)
        if not replay:
            check_selection()
            row = db.execute("SELECT value FROM wallet WHERE id=1").fetchone()
            requested = targets(json.loads(row[0]) if row else {"positions": {}}, symbol, opened, error, request)
        else:
            requested = {}
    prices, at, event = quote_prices(requested, paper, public, error)

    with wallets.selection_lock(folder, command=True):
        if wallets.held(folder / "monitor.lock") and not wallets.held(folder / "wallet-protocol-v2.lock"):
            raise error("Restart the updated paper worker before closing positions.", 409)
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=2)) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                replay = repeated_request(db, key, intent, error)
                if not replay:
                    check_selection()
                    state = paper.ledger(db)
                    if targets(state, symbol, opened, error, request) != requested:
                        raise error("Open paper positions changed. Refresh and try again.", 409)
                    if prices and paper.milliseconds() - min(event, at) > QUOTE_MAX_AGE_MS:
                        raise error("Fresh market quotes are unavailable. Retry the paper close.", 503)
                    for target_symbol, book in prices.items():
                        position = state["positions"][target_symbol]
                        if (at < position.get("mark_at_ms", position["opened_ms"]) or
                                event < max(position["opened_ms"], position.get("last_exit_event_ms", -1))):
                            raise error("The quote predates a position update. Retry the paper close.", 503)
                        settle(db, state, position, book, at, key, paper, net_drag="intervention" in request)
                    paper.save(db, state)
                    db.execute("CREATE TABLE IF NOT EXISTS manual_close_requests (id TEXT PRIMARY KEY, intent TEXT NOT NULL)")
                    db.execute("INSERT INTO manual_close_requests VALUES (?,?)", (key, intent))
            if wallets.selection(folder)[1] == name:
                publish_portfolio(folder, db, paper.ledger(db) if replay else state, name, paper)
            return wallets.status(folder)


def runtime_modules(runtime):
    projects = Path(os.environ.get("ZUSTMME_PROJECTS_DIR", Path.home() / "Projects"))
    from research.alg_runtime import quantinsight_root
    qi = quantinsight_root()
    deps = os.environ.get("QI_EXTRA_PACKAGES", str(projects / "OMEX" / "omex-terminal-backend" /
                                                  ".venv" / "lib" / "python3.11" / "site-packages"))
    runtime = runtime.resolve()
    sys.path[:0] = [str(qi / "src"), str(runtime / "monitor"), str(runtime)]
    sys.path.extend(path for path in deps.split(os.pathsep) if path)
    return import_module("wallets"), import_module("paper"), import_module("market").public


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        wallets, paper, public = runtime_modules(args.runtime)
    except (ImportError, OSError, SyntaxError):
        result = {"error": "Paper Monitor runtime is unavailable.", "code": 503}
    else:
        try:
            request = json.load(sys.stdin)
        except (ValueError, UnicodeError):
            result = {"error": "Invalid paper close command.", "code": 400}
        else:
            result = run_close(args.state_dir / "monitor", request, wallets, paper, public)
    print(json.dumps(result, allow_nan=False))
    return 1 if "error" in result else 0


def run_close(folder, request, wallets, paper, public):
    try:
        return close_positions(folder, request, wallets, paper, public)
    except wallets.WalletError as exc:
        return {"error": str(exc), "code": exc.code}
    except (ArithmeticError, AttributeError, IndexError, OSError, sqlite3.Error, TypeError, ValueError, KeyError):
        return {"error": "Could not update the paper wallet ledger. Retry the paper close.", "code": 503}


if __name__ == "__main__":
    sys.exit(main())
