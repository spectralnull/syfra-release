"""Read committed Paper fills and reconciled Syfra lots without touching trading state."""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import re
import sqlite3

from research.account_runtime import PAPER, RUNTIMES, existing_scopes
from .allocation import _margin_entries
from .position_view import linked_positions
from .store import account_binding, encode, external_db, host_accounts, matches_registration
from .wallet_view import amount

VENUES = {"paper": "Paper", "bybit": "Bybit", "bingx": "BingX"}
READ_ERRORS = (OSError, sqlite3.Error, ArithmeticError, ValueError, TypeError, KeyError, IndexError, AttributeError)


def decimal_text(value, unit=""):
    number = amount(value)
    if number is None or abs(number.adjusted()) > 60:
        return "Indisponível"
    text = format(number, "f")
    return (text.rstrip("0").rstrip(".") if "." in text else text) + unit


def positive(value):
    number = amount(value)
    if number is not None and number > 0 and abs(number.adjusted()) <= 60:
        return number


def strategy_text(strategy, symbol):
    if not isinstance(strategy, str) or "://" in strategy:
        return "Indisponível"
    # Match the name shown by Flow, without accepting links or Discord mentions.
    prefix, sep, name = strategy.partition(":")
    if not sep or prefix not in (symbol, symbol.replace("-", "")):
        name = strategy
    name = " ".join(name.replace("_", " ").split())
    return re.sub(r"[^\w .:+/()%-]", "", name).strip()[:160] or "Indisponível"


def margin_text(margin, quantity, entry, leverage, simulated):
    reported = positive(margin)
    if reported is not None:
        return decimal_text(reported, " USDT")
    qty, price = positive(quantity), positive(entry)
    if not qty or not price or not leverage:
        return "Indisponível"
    value = qty * price / leverage
    rounded = Decimal(format(value, ".8f")) or value
    return ("" if simulated else "≈ ") + decimal_text(rounded, " USDT")


def event(scope, identity, kind, at, symbol, side, quantity, entry, *, strategy, leverage,
          margin=None, simulated=False, exit_price=None, net=None):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", symbol) or side not in ("long", "short"):
        raise ValueError("Invalid position")
    opening = kind == "open"
    fields = []

    def field(name, value):
        fields.append(dict(name=name, value=value, inline=True))

    leverage = positive(leverage)
    field("Estratégia", strategy_text(strategy, symbol))
    field("Entrada", decimal_text(entry, " USDT"))
    field("Quantidade", decimal_text(quantity))
    field("Margem utilizada", margin_text(margin, quantity, entry, leverage, simulated))
    field("Alavancagem", decimal_text(leverage, "x"))
    if not opening:
        field("Saída", decimal_text(exit_price, " USDT"))
        field("PnL líquido", decimal_text(net, " USDT"))
    embed = dict(title=("Posição aberta" if opening else "Posição fechada") + f" · {symbol} · {side.upper()}",
                 color=0x56CFB1 if opening else 0xFFAF70, description=scope, fields=fields,
                 timestamp=datetime.fromtimestamp(at / 1000, timezone.utc).isoformat())
    key = hashlib.sha256(encode([identity, kind]).encode()).hexdigest()
    return key, kind, at, {"embeds": [embed], "allowed_mentions": {"parse": []}}


def paper_events(path, wallet, since, now, cursors):
    with closing(external_db(path)) as db:
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='fills'").fetchone():
            return  # New wallet before its first Monitor cycle.
        last = db.execute("SELECT max(id) FROM fills").fetchone()[0]
        if not last or last == cursors.get(wallet):
            return
        previous = cursors.get(wallet, 0)
        if previous > last:
            previous = 0
        row = db.execute("SELECT value FROM wallet WHERE id=1").fetchone()
        if not row:
            return
        state = json.loads(row[0])
        pending = {(r["symbol"], r["opened_ms"]) for r in state["funding"]}
        trades = {}
        for ident, raw in db.execute("SELECT id,value FROM fills WHERE id>? ORDER BY id DESC", (previous,)):
            fill = json.loads(raw)
            kind, at = fill["action"], fill["at_ms"]
            if kind not in ("open", "close"):
                continue
            if at > now:
                return  # Retry this batch once the local clock catches up.
            if at <= since:
                if previous:
                    continue
                break
            symbol = fill["symbol"]
            scope = "Paper · Simulação · " + wallet
            if kind == "open":
                position = state.get("positions", {}).get(symbol, {})
                if position.get("opened_ms") != at or position.get("side") != fill["side"]:
                    position = {}
                margin = position.get("margin_usdt") if not position.get("closed_quantity") else None
                yield event(scope, [wallet, ident, at], kind, at, symbol, fill["side"],
                            fill["quantity"], fill["price"], simulated=True, margin=margin,
                            strategy=fill.get("strategy_id") or position.get("strategy_id"),
                            leverage=fill.get("leverage") or position.get("leverage"))
                continue
            # Only one Paper lot per symbol. Pair final fills with complete trades
            # (including earlier reductions), even across a rapid close/reopen.
            if symbol not in trades:
                trades[symbol] = db.execute("SELECT value FROM trades WHERE symbol=? ORDER BY opened DESC", (symbol,))
            trade = json.loads(next(trades[symbol], (None,))[0])
            if trade["closed_at"] != fill["time"] or trade["side"] != fill["side"]:
                raise ValueError("Paper trade mismatch")
            before = Decimal(trade["net_before_funding"])
            net = None if (symbol, trade["opened_ms"]) in pending else before + Decimal(trade["funding_usdt"])
            yield event(scope, [wallet, ident, at], kind, at, symbol, trade["side"], trade["quantity"],
                        trade["entry_price"], exit_price=trade["exit_price"], net=net, simulated=True,
                        strategy=trade.get("strategy_id") or fill.get("strategy_id"),
                        leverage=fill.get("leverage") or trade.get("leverage"))
        cursors[wallet] = last


def paper_ledgers(root):
    # The owner marker belongs to the campaign router. Never create/migrate a
    # wallet here or consume a live campaign's own simulated positions.
    base = root
    if (root / RUNTIMES / "legacy-owner.json").is_file():
        base = next((folder for target, folder in existing_scopes(root) if target == PAPER), None)
        if base is None:
            return
    monitor = base / "monitor"
    default = monitor / "paper.sqlite3"
    if default.is_file() and not default.is_symlink():
        yield "default", default
    registry = monitor / "wallet-registry.sqlite3"
    if registry.is_file():
        with closing(external_db(registry)) as db:
            wallets = db.execute("SELECT name FROM accounts").fetchall()
        for (name,) in wallets:
            if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", name):
                path = monitor / "wallets" / (name + ".sqlite3")
                if not path.is_symlink():
                    yield name, path


def entry_terms(lot, identity, order, terms, stamp):
    # A native snapshot disappears on close. Keep the first observation for this
    # exact account and entry, never the residual margin after a reduction.
    key = hashlib.sha256(encode(identity).encode()).hexdigest()
    previous = terms.get(key)
    closed = lot["closedAt"] is not None
    partial = not closed and lot["exitPrice"] is not None
    quantity = lot.get("entryQuantity") if partial else lot["quantity"]
    leverage = positive(lot.get("leverage"))
    margin = None if partial else positive(lot.get("margin"))
    if previous:
        _, qty, multiplier, observed = previous
        leverage = positive(multiplier) or leverage
        if positive(qty) == positive(quantity):
            margin = positive(observed) or margin
    if not leverage and order:
        leverage = positive(order["leverage"])
    if closed and lot["closedAt"] <= stamp:
        terms.pop(key, None)
    elif not closed and quantity and (leverage or margin):
        # Refresh long-lived entries without writing to disk every five seconds.
        seen = previous[0] if previous and stamp - previous[0] < 3_600_000 else stamp
        terms[key] = (seen, quantity, str(leverage) if leverage else None, str(margin) if margin else None)
    strategy = "Manual" if lot["origin"] == "manual" else lot["strategyId"]
    return dict(strategy=strategy, leverage=leverage, margin=margin, quantity=quantity)


def live_events(path, config, since, terms=None):
    if terms is None:
        terms = {}
    with closing(external_db(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        account = db.execute("SELECT * FROM accounts WHERE id=?", (config["id"],)).fetchone()
        if not account or not matches_registration(account, config) or not account["reconciled"]:
            return
        snap = json.loads(account["snapshot"] or "{}")
        binding = account_binding(account)
        pinned = config.get("expected_uid_sha256") or config.get("expectedUidSha256")
        if pinned and pinned != account["uid"]:
            return
        if not binding or snap.get("accountId") != account["uid"] or snap.get("positionFillHistoryPending"):
            return
        stamp = min(account["reconciled"], snap.get("positionSnapshotMs", account["reconciled"]))
        if stamp <= since:
            return
        _, view = linked_positions(db, account["id"], snap["positions"], history_since=since)
        orders = _margin_entries(db, account["id"], [r["entryId"] for r in view["records"]])
        scope = f'{VENUES[account["venue"]]} · {account["env"].upper()} · Conta {binding[:8]}'
        for lot in view["records"]:
            opened, closed = lot["openedAt"], lot["closedAt"]
            identity = [binding, lot["entryId"]]
            details = entry_terms(lot, identity, orders.get(lot["entryId"]), terms, stamp)
            if since < opened <= stamp:
                yield event(scope, identity, "open", opened, lot["symbol"], lot["side"],
                            entry=lot["entryPrice"], **details)
            if closed is not None and since < closed <= stamp:
                yield event(scope, identity, "close", closed, lot["symbol"], lot["side"],
                            entry=lot["entryPrice"], exit_price=lot["exitPrice"], net=lot.get("netPnl"), **details)


def sources(root, live, venue, since, now, cursors, terms):
    if venue == "paper":
        for wallet, path in paper_ledgers(root):
            yield paper_events(path, wallet, since, now, cursors)
    elif (live / "execution.sqlite3").is_file():
        for config in host_accounts(live / "accounts.json").values():
            if config["venue"] == venue:
                yield live_events(live / "execution.sqlite3", config, since, terms)
