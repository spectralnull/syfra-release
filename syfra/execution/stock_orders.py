"""Shared listing checks for Paper and simulated, account-scoped order transport."""
import json
from decimal import Decimal as D

from research import stock_universe as stocks
from research.stock_catalog import ASSETS, SOURCES, digest, engine as qi
from .store import ExecutionError, encode, money

PREFIX = "stock-v1:"


def mapping_version(route):
    # A reduction must never re-resolve a symbol against a different underlying.
    return PREFIX + digest(route) + ":" + encode(route)


def stored_route(version):
    if not isinstance(version, str) or not version.startswith(PREFIX):
        return None
    try:
        _, key, raw = version.split(":", 2)
        route = json.loads(raw)
        if route["assetClass"] in ASSETS and key == digest(route):
            return route
    except (KeyError, TypeError, ValueError):
        pass
    raise ExecutionError("Identidade de execução da posição corrompida.", 409)


def check_clock(signal, spec, event, at):
    side = signal["side"]
    if side not in ("long", "short"):
        raise ExecutionError("stock_no_entry_signal")
    confirmation = signal["receipts"][side]
    close = signal["bar_end"]
    if (confirmation.get("outcome") != "PASS" or not confirmation["id"] or close % 900_000
            or not close <= confirmation["available_at"] <= event <= at < confirmation["valid_until"]
            or at > close + spec["entry_window_seconds"] * 1000):
        raise ExecutionError("stock_receipt_not_available_or_expired")


def check_route(root, record, signal, spec, account, at):
    if (record.get("assetClass") not in ASSETS or record != spec["stockRoute"]
            or record != signal.get("stockRoute") or not account or record["accountId"] != account
            or spec["symbol"] != record["instrument"]["symbol"]
            or signal.get("campaign_id", spec["campaign_id"]) != spec["campaign_id"]):
        raise ExecutionError("stock_account_or_receipt_mismatch")
    if not record["mapping"]:
        raise ExecutionError(record.get("unmapped") or "missing_destination_listing")
    source, destination = stocks.revalidate(root, record, at)
    if qi().session_at(source, signal["bar_end"] - 1)["state"] != "open":
        raise ExecutionError("stock_signal_outside_session")
    if any(qi().session_at(row, at)["state"] != "open" for row in (source, destination)):
        raise ExecutionError("stock_session_not_open")
    if destination["canOpen"] is not True or destination["canClose"] is not True:
        raise ExecutionError("stock_open_or_protection_unavailable")
    if any(D(row[k]) != 1 for row in (source, destination) for k in ("unitsPerContract", "priceFactor")):
        raise ExecutionError("stock_unsupported_execution_unit")
    if any(e["effectiveAtMs"] <= at and e["effectiveAtMs"] > signal["bar_end"]
           and not e.get("continuity") for row in (source, destination) for e in row["events"]):
        raise ExecutionError("stock_event_after_signal")
    return source, destination


def admit_paper(root, route, signal, quote, spec, state, *, paper=None):
    """Gate new requests only. The worker still enforces slot, margin, fill and protection policies."""
    try:
        at = quote["at"]
        check_clock(signal, spec, quote["event"], at)
        if route["mode"] != "paper" or route["destination"] != route["source"] or route["source"] not in SOURCES:
            return "stock_requires_native_destination_book"
        source, target = check_route(root, route, signal, spec, state["walletId"], at)
        if quote.get("symbol", target["symbol"]) != target["symbol"] or at - quote["event"] > 1000:
            return "stock_quote_unverified"
        bingx = target["exchange"] == "bingx"
        if bingx and any(quote.get(k) != target[k] for k in (
                "exchange", "environment", "listingId", "symbol", "revision")):
            return "stock_quote_unverified"
        if qi().session_at(target, quote["event"])["state"] != "open":
            return "stock_closed_at_quote"
        for book in (state["positions"], state.get("pending_entries", {})):
            for position in book.values():
                prior = position.get("spec", {}).get("stockRoute")
                if prior and prior["instrument"]["underlyingId"] == source["underlyingId"]:
                    return "stock_underlying_already_reserved"
        for field, key in (("quantity_step", "qtyStep"), ("tick_size", "tickSize"),
                           ("minimum_quantity", "minQty"), ("minimum_notional_usdt", "minNotional")):
            rule = route["mapping"] if bingx and key == "minQty" else target
            if money(spec[field], positive=True) != money(rule[key], positive=True):
                return "stock_trading_rules_changed"
        policy = spec["paper_execution"]
        leverage = money(policy.get("leverage", 1), positive=True)
        if bingx and (leverage != 1 or policy.get("maxSpreadBps") is None):
            return "stock_unverified_leverage" if leverage != 1 else "stock_missing_spread_limit"
        if not bingx or any(target[k] for k in ("minLeverage", "maxLeverage", "leverageStep")):
            lower = money(target["minLeverage"], positive=True)
            if (not lower <= leverage <= money(target["maxLeverage"], positive=True)
                    or (leverage-lower) % money(target["leverageStep"], positive=True)):
                return "stock_unverified_leverage"
        bid, ask = (money(quote[leg], positive=True) for leg in ("bid", "ask"))
        if not bid < ask or any(price % D(target["tickSize"]) for price in (bid, ask)):
            return "stock_invalid_quote"
        if policy.get("maxSpreadBps") is not None and (ask-bid)*20000 > (ask+bid)*money(policy["maxSpreadBps"]):
            return "stock_spread_exceeded"
        step = D(target["qtyStep"])
        # Public BingX does not provide private order limits. At 1x the simulated wallet
        # and observed top-of-book size bound both market and IOC orders.
        maximum = target["maxMarketQty" if policy["entryMode"] == "market" else "maxQty"]
        if bingx:
            if paper is None or policy["entryMode"] not in ("market", "ioc"):
                return "stock_requires_immediate_execution"
            # Use the actual wallet, committed funds, fee reserve, quantity step and native rounding.
            orders = paper.paper_orders
            buy = signal["side"] == "long"
            price = paper.fill_price(ask if buy else bid, buy, spec)
            sizing = max(price, bid) if policy["entryMode"] == "ioc" else price
            budget = orders.capacity(state, spec, paper.marked_equity(state))
            limit = (money(spec["fixed_quote_usdt"], positive=True)
                     if policy.get("positionSizing", "fixed_notional") == "fixed_notional"
                     and spec.get("backtest_sizing") != "available_equity" else None)
            upper_qty = orders.affordable_quantity(budget, sizing, step, leverage, money(spec["fee_bps"])/10000,
                                                    nominal_limit=limit)
        else:
            # Conservative upper bound before the native wallet deducts fees and other reservations.
            cap = money(state["cash"]) * leverage
            if policy.get("positionSizing") == "margin_per_slot":
                cap /= spec["max_positions"]
            elif spec.get("fixed_quote_usdt") and spec.get("backtest_sizing") != "available_equity":
                cap = min(cap, money(spec["fixed_quote_usdt"], positive=True))
            upper_qty = (cap / (bid * (1 - money(spec["slippage_bps"])/10000)) // step)*step
            price = ask
        if (upper_qty < max(D(target["minQty"]), D(str(spec["minimum_quantity"])))
                or upper_qty * price < D(target["minNotional"])):
            return "stock_below_minimum"
        if (maximum is not None or not bingx) and upper_qty > money(maximum, positive=True):
            return "stock_order_limit_exceeded"
        if bingx or policy["entryMode"] == "market":
            depth = money(quote["ask_size" if signal["side"] == "long" else "bid_size"], positive=True)
            if depth < upper_qty:
                return "stock_unverified_market_depth"
    except (ValueError, KeyError, TypeError, ArithmeticError, ImportError, OSError) as exc:
        return str(exc) if isinstance(exc, ExecutionError) else "stock_admission_evidence_unavailable"
    return None
