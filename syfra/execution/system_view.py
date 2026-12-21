"""Read-only System projection. No worker, trading client or account credentials."""

import json
import re
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path

from .position_view import linked_positions
from . import strategy_health as health
from .store import external_db, funding_gaps, open_ledger
from .wallet_view import amount


def stamp(value):
    if isinstance(value, int):
        return value
    return int(
        datetime.fromisoformat(
            value.removesuffix("Z") + "+00:00" if value.endswith("Z") else value
        ).timestamp()
        * 1000
    )


def num(value):
    parsed = amount(value)
    return float(parsed) if parsed is not None else None


def add_fees(net, fee):
    return net + fee if None not in (net, fee) else None


def difference(a, b):
    return a - b if a is not None and b is not None else None


def trade(
    ident,
    symbol,
    strategy,
    campaign,
    side,
    origin,
    opened,
    closed,
    qty,
    entry,
    exit_price,
    fees,
    funding,
    net,
    reason,
    risk=None,
):
    return {
        "id": ident,
        "symbol": symbol,
        "strategy": strategy if origin == "monitor" else None,
        "campaign": campaign,
        "side": side,
        "origin": origin,
        "opened": opened,
        "closed": closed,
        "qty": num(qty),
        "entry": num(entry),
        "exit": num(exit_price),
        "fee": num(fees),
        "funding": num(funding),
        "net": num(net),
        "reason": reason,
        "risk": num(risk),
    }


class Book:
    """Accumulate cash by booking time separately from completed lifetimes."""

    def __init__(self, at, since, today):
        self.at, self.since, self.today = at, since, today
        self.daily = self.rolling = D(0)
        self.costs = {}
        self.trades = []
        self.events = []
        self.equity = []
        self.capital = None
        self.missing = 0
        self.divergent = False
        self.stops = None
        self.covered = True

    def book(self, t, origin, net, volume=D(0), fee=D(0), funding=D(0)):
        if t > self.at:
            return
        if t >= self.today:
            self.daily = self.daily + net if None not in (self.daily, net) else None
        if t > self.at - 86_400_000:
            self.rolling = self.rolling + net if None not in (self.rolling, net) else None
        if t < self.since:
            return
        row = self.costs.setdefault(origin, {"volume": D(0), "fee": D(0), "funding": D(0), "net": D(0)})
        for key, value in zip(("volume", "fee", "funding", "net"), (volume, fee, funding, net)):
            row[key] = row[key] + value if None not in (row[key], value) else None

    def result(self):
        return {
            "trades": sorted(self.trades, key=lambda t: t["closed"] or self.at),
            "events": sorted(self.events, key=lambda e: e["time"]),
            "equity": self.equity,
            "capital": self.capital,
            "missing": self.missing,
            "divergent": self.divergent,
            "stops": self.stops,
            "costs": [
                dict(origin=k, **{name: num(n) for name, n in v.items()}) for k, v in self.costs.items()
            ],
            "today": num(self.daily) if self.covered else None,
            "rolling": num(self.rolling) if self.covered else None,
        }


def live(db, account, venue, environment, book):
    row = db.execute(
        "SELECT snapshot,uid FROM accounts WHERE id=? AND venue=? AND env=?", (account, venue, environment)
    ).fetchone()
    if not row:
        raise ValueError("Account mismatch")
    snap = json.loads(row[0] or "{}")
    if not row["uid"] or row["uid"] != snap.get("accountId"):
        raise ValueError("Account binding changed")
    start = min(book.since, book.today, book.at - 86_400_000)
    _, field = linked_positions(db, account, snap.get("positions", []), history_since=start)
    signals = {}
    book.receipts = {}
    for client, symbol, receipt in db.execute(
        "SELECT client_id,signal_symbol,receipt FROM orders WHERE account=? AND purpose='entry' AND parent IS NULL",
        (account,),
    ):
        signals[client] = symbol
        book.receipts[client] = receipt
    book.divergent = field["divergent"]
    book.covered = bool(
        db.execute(
            "SELECT 1 FROM history_cursor WHERE account=? AND until_ms>? LIMIT 1",
            (account, book.at - 86_400_000),
        ).fetchone()
    )
    lots = {}
    for r in field["records"]:
        if r["openedAt"] > book.at or (r["closedAt"] or 0) > book.at:
            continue
        ident = r["entryId"]
        lots[ident] = r
        if r["closedAt"] is not None and r["closedAt"] < book.since:
            continue
        book.trades.append(
            trade(
                ident,
                r["symbol"],
                r["strategyId"],
                r["campaignId"],
                r["side"],
                r["origin"],
                r["openedAt"],
                r["closedAt"],
                r["quantity"],
                r["entryPrice"],
                r["exitPrice"],
                r["fees"],
                r.get("funding"),
                r.get("netPnl"),
                r.get("closeOrigin"),
            )
        )
        if r.get("roi"):
            book.trades[-1].update(roi=r["roi"], reason=r["roi"]["reason"], exitDueMs=r["exitDueMs"])
        book.trades[-1].update(signalSymbol=signals.get(ident), gross=num(r.get("realizedPnl")))
    if (
        db.execute("SELECT 1 FROM sqlite_master WHERE name='bingx_sweep_protection'").fetchone()
        and venue == "bingx"
    ):
        book.stops = sum(
            1
            for (key,) in db.execute(
                """
            SELECT p.entry FROM bingx_sweep_protection p JOIN orders o ON o.client_id=p.entry
            WHERE o.account=? AND p.stop_id IS NOT NULL AND p.missing_since IS NULL AND p.retired IS NULL
        """,
                (account,),
            )
            if key in lots and not lots[key]["closedAt"]
        )
    links = {(e["symbol"], e["fillId"]): e for e in field["events"] if e["entryId"] in lots}
    for symbol, ident, time, payload in db.execute(
        "SELECT symbol,id,time,payload FROM fills WHERE account=? AND time BETWEEN ? AND ?",
        (account, min(book.since, book.today, book.at - 86_400_000), book.at),
    ):
        f = json.loads(payload)
        link = links.get((symbol, ident))
        lot = lots[link["entryId"]] if link else None
        fee = amount(f.get("fee")) if f.get("feeAsset") == "USDT" else None
        gross = amount(f.get("pnl"))
        book.book(
            time,
            lot["origin"] if lot else "unknown",
            difference(gross, fee),
            D(f["qty"]) * D(f["price"]),
            fee,
        )
        if time < book.since:
            continue
        if not lot:
            book.missing += 1
            continue
        kind = link["kind"]
        if kind == "adjust":
            kind = "add" if (f["side"] == "buy") == (lot["side"] == "long") else "reduce"
        book.events.append(
            {
                "id": ident,
                "trade": link["entryId"],
                "symbol": symbol,
                "time": time,
                "kind": kind,
                "qty": num(f["qty"]),
                "price": num(f["price"]),
                "fee": num(fee),
                "pnl": num(gross),
            }
        )
    for time, payload in db.execute(
        "SELECT time,payload FROM funding WHERE account=? AND time BETWEEN ? AND ?",
        (account, min(book.since, book.today, book.at - 86_400_000), book.at),
    ):
        f = json.loads(payload)
        value = amount(f.get("amount")) if f.get("asset") == "USDT" else None
        book.book(time, "unknown", value, funding=value)
    for first, last in funding_gaps(db, account).values():
        if first <= book.at and last >= start:
            book.book(min(last, book.at), "unknown", None, funding=None)


def paper(db, book):
    wallet = json.loads(db.execute("SELECT value FROM wallet WHERE id=1").fetchone()[0])
    pending = {(p["symbol"], p["opened_ms"]) for p in wallet["funding"]}
    if pending:
        book.covered = False
    links = {}
    book.receipts = {}
    for (raw,) in db.execute(
        "SELECT value FROM equity WHERE slot BETWEEN ? AND ? ORDER BY slot",
        (book.since // 300_000, book.at // 300_000),
    ):
        point = json.loads(raw)
        t = stamp(point["time"])
        if book.since <= t <= book.at:
            book.equity.append([t, num(point["equity"])])

    def register(p, closed):
        symbol, opened = p["symbol"], p["opened_ms"]
        if opened > book.at or (closed and not book.since <= closed <= book.at):
            return
        ident = f"{symbol}/{opened}"
        funding = amount(p.get("funding_usdt" if closed else "funding_posted"))
        if (symbol, opened) in pending:
            funding = None
        before = amount(p.get("net_before_funding"))
        net = before + funding if None not in (before, funding) else None
        item = trade(
            ident,
            symbol,
            p.get("strategy_id"),
            p.get("campaign_id"),
            p["side"],
            "monitor" if p.get("strategy_id") else "unknown",
            opened,
            closed,
            p["quantity"],
            p.get("entry_price"),
            p.get("exit_price"),
            p.get("fees_usdt", p.get("entry_fee")),
            funding,
            net,
            p.get("exit_reason"),
            p.get("initial_risk_usdt"),
        )
        if p.get("roi"):
            goal = p["roi"]
            if not closed and p.get("mark_price"):
                from .roi_protection import api
                cost = (D(p["entry_fee"]) + D(goal["targetPrice"])*D(p["quantity"])
                        * D(str(p["spec"]["fee_bps"]))/10000)
                goal = api().telemetry(goal, p["mark_price"], fees=cost, funding=p["funding_posted"])
            item.update(roi=goal, exitDueMs=p.get("exit_ms"))
        item["gross"] = (
            num(add_fees(before, amount(p.get("fees_usdt"))))
            if closed
            else num(add_fees(amount(p.get("exit_realized")), amount(p.get("exit_fees"))))
        )
        book.trades.append(item)
        # (symbol, opened_ms) is the Monitor's PRIMARY KEY. A close timestamp
        # rounded to seconds is never a join key.
        for key in (
            ("opened", symbol, opened),
            ("request", p.get("request_id")),
            ("event", p.get("entry_event_id")),
            ("receipt", p.get("receipt_id")),
        ):
            if key[-1] is not None:
                links[key] = item if key not in links else None

    for (raw,) in db.execute("SELECT value FROM trades"):
        p = json.loads(raw)
        register(p, stamp(p["closed_at"]))
    for p in wallet["positions"].values():
        register(p, None)
    for ident, raw in db.execute("SELECT id,value FROM fills"):
        f = json.loads(raw)
        t = f.get("at_ms") or stamp(f["time"])
        if t > book.at:
            continue
        symbol, kind = f["symbol"], f["action"]
        net = amount(f.get("pnl_usdt"))
        origin = "monitor" if f.get("strategy_id") else "unknown"
        if kind == "funding":
            book.book(t, origin, net, funding=net)
            continue
        book.book(t, origin, net, D(f["quantity"]) * D(f["price"]), amount(f.get("fee_usdt")))
        if t < book.since:
            continue
        lot = (
            links.get(("opened", symbol, t if kind == "open" else f.get("opened_ms")))
            or links.get(("request", f.get("request_id")))
            or links.get(("event", f.get("event_id")))
            or links.get(("receipt", f.get("receipt_id")))
        )
        if (
            not lot
            or lot["symbol"] != symbol
            or lot["side"] != f["side"]
            or lot["campaign"] != f.get("campaign_id")
            or lot["strategy"] != f.get("strategy_id")
            or kind not in ("open", "add", "reduce", "close")
        ):
            book.missing += 1
            continue
        if kind == "close":
            lot["closed"] = t
        if kind == "open" and f.get("receipt_id"):
            book.receipts[lot["id"]] = f["receipt_id"]
        book.events.append(
            {
                "id": str(ident),
                "trade": lot["id"],
                "symbol": symbol,
                "time": t,
                "kind": kind,
                "price": num(f["price"]),
                "qty": num(f["quantity"]),
                "fee": num(f.get("fee_usdt")),
                "pnl": num(net),
            }
        )


def research_origin(root, campaign, query, account):
    """Display an accepted request only when the resolved destination still matches."""
    from .store import account_binding

    path = root / "research/requests.sqlite3"
    if not path.is_file():
        return None
    try:
        with closing(external_db(path)) as db:
            rows = db.execute("""SELECT r.id,s.received,t.resolved FROM requests r
                JOIN system_intent s ON s.request_id=r.id JOIN request_targets t ON t.request_id=r.id
                WHERE r.status='accepted' AND json_extract(r.receipt,'$.campaignId')=?
                AND s.received<=? ORDER BY s.received DESC""", (campaign, query["at"]))
            for ident, received, raw in rows:
                target = json.loads(raw)
                if account is None:
                    if target["venue"] != "paper" or (target["accountId"] or "default") != query["wallet"]:
                        continue
                elif (target["venue"], target["environment"], target["accountId"], target["identity"]) != (
                    account["venue"], account["env"], account["id"], account_binding(account)
                ):
                    continue
                return dict(requestId=ident, received=received)
    except (sqlite3.Error, TypeError, KeyError, ValueError, OSError):
        return None


def read(root, live_dir, q):
    binding = None
    book = Book(q["at"], q["since"], q["today"])
    if q["scope"] == "paper":
        name = q["wallet"]
        folder = root / "monitor"
        if not re.fullmatch("[a-z0-9][a-z0-9_-]{0,39}", name):
            raise ValueError("Invalid wallet")
        active = "default"
        if (folder / "wallet-registry.sqlite3").is_file():
            with closing(external_db(folder / "wallet-registry.sqlite3")) as registry:
                (active,) = registry.execute("SELECT active FROM selection WHERE id=1").fetchone()
        if name != active:
            raise ValueError("Wallet changed")
        path = folder / "paper.sqlite3" if name == "default" else folder / "wallets" / (name + ".sqlite3")
        with closing(external_db(path)) as db:
            db.execute("BEGIN")
            if q.get("view") != "health":
                paper(db, book)
            status = health.report(db, health.paper_scope(name), book.at)
            if status and q.get("view") == "book":
                from .shadow_portfolio import fixed_forward, projection

                status["portfolio"] = projection(db, root, health.paper_scope(name), status, book)
                if not q.get("replay"):
                    status["prospective"] = fixed_forward(db, health.paper_scope(name), status, book)
    else:
        venue, environment, account = q["scope"].split("/")
        with closing(open_ledger(live_dir, read_only=True)) as db:
            db.execute("BEGIN")
            if q.get("view") != "health":
                live(db, account, venue, environment, book)
            binding = db.execute("SELECT * FROM accounts WHERE id=?", (account,)).fetchone()
            if (
                not binding
                or binding["venue"] != venue
                or binding["env"] != environment
                or not binding["uid"]
                or json.loads(binding["snapshot"] or "{}").get("accountId") != binding["uid"]
            ):
                raise ValueError("Health scope mismatch")
            if q.get("view") == "book" and not q.get("replay"):
                from .capital import attach as attach_capital

                attach_capital(live_dir, db, binding, book)
            status = (
                health.report(db, health.live_scope(binding), book.at, binding["campaign"])
                if binding["campaign"]
                else None
            )
            if not status and binding["campaign"] and not q.get("replay"):
                from .observe import read_status

                key = health.live_scope(binding), binding["campaign"]
                if not health.exists(db) or (
                    health.policy(db, key) == health.DEFAULT
                    and not db.execute(
                        "SELECT 1 FROM health_wallet WHERE scope=? AND campaign=?", key
                    ).fetchone()
                ):
                    try:
                        status = read_status(live_dir, binding, book.at)
                    except (OSError, sqlite3.Error, ValueError, KeyError):
                        status = None
            if status and q.get("view") == "book":
                from .health_projection import attach
                from .shadow_portfolio import fixed_forward, projection

                if not q.get("replay"):
                    attach(root, live_dir, binding, status, book.at)
                    if not status.get("observation") or health.exists(db):
                        status["fixed"] = fixed_forward(db, health.live_scope(binding), status, book, binding)
                health.outcomes(db, account, status, book.at)
                status["portfolio"] = projection(db, root, health.live_scope(binding), status, book, binding)
    if status and q.get("replay") and status["risk"]["at"] > book.at:
        status = None
    if q.get("view") == "health":
        if not status:
            return None
        rows = [m for m in status["items"] if not m.get("inactive")]
        return dict(
            campaign=status["risk"]["campaign"],
            mode=status["risk"]["mode"],
            at=status["risk"]["reconciled"],
            maxAge=status["risk"]["policy"]["maxAgeMs"],
            states={
                m["strategy"]: dict(
                    state=m["state"],
                    blocked=m["blocked"],
                    proposed=m["proposed"],
                    reason=", ".join(m["reasons"] or m["causes"] or m["data"]),
                )
                for m in rows
            },
        )
    if status:
        health.observe_effect(status, book.trades, book.receipts)
    result = {**book.result(), "health": status}
    if status and not q.get("replay"):
        from .system_context import context

        status["research"] = research_origin(root, status["risk"]["campaign"], q, binding)
        result["context"] = context(root, status, book.at)
    return result


if __name__ == "__main__":
    query = json.load(sys.stdin)
    if query["view"] in ("book", "health"):
        result = read(Path(sys.argv[1]), Path(sys.argv[2]), query)
    else:
        from .system_market import market

        result = market(Path(sys.argv[1]), query)
    print(json.dumps(result, allow_nan=False, separators=(",", ":")))
