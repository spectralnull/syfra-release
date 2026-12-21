"""Read-only review of one manual margin entry using the selected execution account."""

import re

from . import engine
from .allocation import bucket_room, margin_account
from .store import ExecutionError, matches_registration, money, now_ms
from .ticket_dispatch import opening_terms
from .tickets import positive_amount


def manual_quote(db, registry, query, venue_factory, clock=now_ms):
    market = isinstance(query, dict) and query.get("orderType") == "market"
    fields = {"accountId", "symbol", "side", "marginUsdt"} | (
        {"orderType"} if market else {"limitPrice", "timeInForce"})
    if (not isinstance(query, dict) or set(query) != fields
            or not all(isinstance(value, str) for value in query.values())
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", query["accountId"])
            or not re.fullmatch(r"[A-Z0-9]{1,32}-?USDT", query["symbol"])
            or query["side"] not in ("long", "short") or (not market and query["timeInForce"] not in ("GTC", "IOC", "FOK"))):
        raise ExecutionError("Parâmetros inválidos para revisar a ordem manual.")
    positive_amount(query["marginUsdt"])
    if not market:
        positive_amount(query["limitPrice"])
    ident, symbol, side = query["accountId"], query["symbol"].replace("-", ""), query["side"]
    account = engine.account_for(db, ident)
    if not account or not account["uid"] or not matches_registration(account, registry.get(ident)):
        raise ExecutionError("Conecte a conta selecionada antes de revisar.", 409)
    if account["venue"] != "bingx" and (market or query["timeInForce"] == "FOK"):
        raise ExecutionError("Tipo ou validade incompatível com a conta.", 409)
    venue = venue_factory(registry[ident], allow_writes=False)
    inst = venue.manual_instrument(symbol)
    if (inst["symbol"].replace("-", "") != symbol or not inst["canOpen"] or not inst["canClose"]
            or not inst["version"]):
        raise ExecutionError("O contrato está indisponível para negociação.", 409)
    snap = margin_account(db, ident, venue, [inst["symbol"]])
    engine.verify_account(account, snap, write=True)
    engine.consistent(db, ident, snap, allow_external=account["venue"] == "bingx", entry_symbol=inst["symbol"])
    if inst["symbol"] in engine.confirmed_positions(snap) or any(
            o["symbol"] == inst["symbol"] for o in engine.active_orders(db, ident)):
        raise ExecutionError("Já existe uma posição ou ordem pendente neste contrato.", 409)
    leverage = engine.configured_leverage(snap, inst["symbol"], side)
    if leverage is None or leverage < 1 or engine.leverage_text(leverage) is None:
        raise ExecutionError("A corretora não confirmou a alavancagem deste contrato e lado.", 409)
    room = bucket_room(db, account, snap, "manual")
    book = venue.book(inst["symbol"])
    ticket = {"margin_usdt": query["marginUsdt"], "leverage": leverage, "price": query.get("limitPrice"),
              "side": side, "notional": None, "time_in_force": query.get("timeInForce", "IOC")}
    at = clock()
    qty, _, reserved, notional = opening_terms(ticket, inst, snap, book, at, account["venue"], room, lambda _: None)
    return {
        **query, "symbol": symbol, "venue": account["venue"], "environment": account["env"],
        "accountTag": account["uid"][:10], "asOfMs": at, "leverage": format(leverage, "f"),
        "base": inst["base"], "quantity": format(qty, "f"), "notionalUsdt": format(notional, "f"),
        "reservedUsdt": format(reserved, "f"),
        "bid": format(money(book["bids"][0][0]), "f"), "ask": format(money(book["asks"][0][0]), "f"),
    }
