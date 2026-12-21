"""Durable Paper cursor. Consume atomic UTC 15m batches from the local market producer."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from .alg_contract import digest, encode
from .alg_market import STEP
from .alg_runtime import link


def apply(db, wallet, at, now, batch, quotes, mode="running"):
    from monitor.alg_portfolio import positive, amount

    db.execute(
        "CREATE TABLE IF NOT EXISTS journal(scope TEXT, at INTEGER, payload TEXT, hash TEXT, PRIMARY KEY(scope,at))"
    )
    owner = not db.in_transaction
    if owner:
        db.execute("BEGIN IMMEDIATE")
    try:
        previous = db.execute(
            "SELECT at,payload,hash FROM journal WHERE scope=? ORDER BY at DESC LIMIT 1", (wallet.scope,)
        ).fetchone()
        if previous:
            stamp, payload, control = previous
            rec = json.loads(payload)
            if digest(rec) != control or stamp != rec["state"]["cursor"]:
                raise ValueError("Checkpoint Paper alterado.")
            wallet.restore(rec["state"])
            if at <= stamp:
                if owner:
                    db.rollback()
                return False
            if stamp + STEP != at:
                raise ValueError("Lacuna no cursor da carteira.")
        if mode not in ("pause", "drain", "running") or at > now or at % STEP:
            raise ValueError("Relógio ou gestão inválida.")
        wallet.mode = mode
        for e in batch:
            if e["kind"] == "open" and now - e.get("decision", at) > wallet.policy["maxAgeMs"]:
                e["at"] = at
                e["expired"] = True
        feed = {k: ({at: positive(v["mark"])}, {at: amount(v["funding"])}) for k, v in quotes.items()}
        if "exitSource" in wallet.policy:
            from .alg_roi import Quotes
            feed = {k:(Quotes(marks,{at:quotes[k].get("last")}), rates) for k,(marks,rates) in feed.items()}
        wallet.journal = []
        wallet.tick(at, [e for e in batch if not e.get("expired")], feed, now)
        record = json.loads(
            json.dumps(
                dict(
                    state=wallet.checkpoint(),
                    events=wallet.journal,
                    expired=[e["event"] for e in batch if e.get("expired")],
                ),
                default=str,
            )
        )
        db.execute(
            "INSERT INTO journal VALUES(?,?,?,?)", (wallet.scope, at, encode(record), digest(record))
        )
        if owner:
            db.commit()
        return True
    except Exception:
        if owner:
            db.rollback()
        raise


def advance(db, books, at, now, batch, quotes, mode):
    """One atomic checkpoint across independent allocations of the same observations."""
    db.execute("BEGIN IMMEDIATE")
    with db:
        outcomes = {
            apply(db, book, at, now, [dict(e) for e in batch], quotes, mode)
            for book in books.values()
        }
        if len(outcomes) != 1:
            raise ValueError("Cursores Paper e Shadow divergentes.")


def observation(book, recent):
    from .alg_factory import wire
    from execution.strategy_health import measures

    summary = book.report()
    stats = {}
    for k in book.members:
        try:
            info = measures(book.closed[k])
        except (ValueError, ArithmeticError, KeyError, TypeError):
            info = {"error": "Métricas indisponíveis"}
        stats[k] = dict(info, identity=digest([book.scope, k]), mode="observe", reasons=book.rejected[k])
    return wire(dict(summary, health=stats, recent=recent[-50:]))


def inputs(symbol, stamp, quote, now):
    import math

    if not stamp <= quote["available"] <= now or quote["symbol"] != symbol:
        raise ValueError("Candle indisponível ou de outro contrato.")
    o, h, l, c, v = map(float, quote["last"])
    if not all(map(math.isfinite, (o, h, l, c, v))) or l <= 0 or v < 0 or l > min(o, c) or h < max(o, c):
        raise ValueError("Candle inválido.")
    return dict(timestamp=stamp - STEP, open=o, high=h, low=l, close=c, volume=v, turnover=0.0)


def monitor(root, rev, run, request, save, *, clock=None, idle=None):
    """Dedicated foreground of the detached Factory job. Shares the existing power/lease boundary."""
    import time
    from .alg_market import aggregate, load, collect
    from .alg_campaign import folder
    import pandas as pd

    clock = clock or (lambda: int(time.time() * 1000))
    idle = idle or time.sleep
    link()
    from factory.alg_replay import compile_member, prefix, trades, prehistory, warmup_bars
    from monitor.alg_portfolio import Wallet, events

    data = folder(root) / "runs" / run
    terms = json.loads((data / "instruments.json").read_bytes())
    market = Path((folder(root) / "feeds" / rev["revision"]).read_text())
    from .alg_roi import overlay, shadow_terms
    wallet = overlay(Wallet(rev, terms, request["requestId"]))
    books = {"paper": wallet}
    if wallet.policy.get("shadowCapital") or wallet.policy.get("shadowExitPolicy"):
        policy = shadow_terms(wallet.policy)
        books["shadow"] = overlay(Wallet(rev, terms, request["requestId"] + "/shadow", policy))
    models = {k: compile_member(m) for k, m in wallet.members.items()}
    feeds = Path(root) / "alg-market/closed"
    account = folder(root) / "paper" / request["requestId"]
    account.mkdir(mode=0o700, parents=True, exist_ok=True)
    public = wallet.policy.get("paperFeed") == "bybit-public"
    if public:
        feeds = account / "closed"
    symbols = sorted({m["symbol"] for m in wallet.members.values()})
    bases = {s: load(market, s, rev["market"]["files"][s])[0] for s in symbols}
    with closing(sqlite3.connect(account / "paper.sqlite3")) as db:
        db.execute("CREATE TABLE IF NOT EXISTS batches(at INTEGER PRIMARY KEY, hash TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS enrollment(scope TEXT PRIMARY KEY, start INTEGER)")
        start = clock() // STEP * STEP + STEP
        with db:
            db.execute("INSERT OR IGNORE INTO enrollment VALUES(?,?)", (wallet.scope, start))
        start = db.execute("SELECT start FROM enrollment WHERE scope=?", (wallet.scope,)).fetchone()[0]
        next_at = min(int(f.timestamp.iloc[-1]) + 2 * STEP for f in bases.values())
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='journal'").fetchone():
            for name, book in books.items():
                checkpoint = db.execute(
                    "SELECT at,payload,hash FROM journal WHERE scope=? ORDER BY at DESC LIMIT 1",
                    (book.scope,),
                ).fetchone()
                if checkpoint:
                    snapshot = json.loads(checkpoint[1])
                    if digest(snapshot) != checkpoint[2] or snapshot["state"]["cursor"] != checkpoint[0]:
                        raise ValueError("Checkpoint Paper alterado.")
                    book.restore(snapshot["state"])
                    request[name] = observation(book, snapshot["events"])
            if len({book.cursor for book in books.values()}) > 1:
                raise ValueError("Cursores Paper e Shadow divergentes.")
            request.update(cursor=wallet.cursor)
        request.update(status="running", name=rev["name"], monitor="Paper", scope=wallet.scope, start=start,
                       total=len(models), processed=len(models), contracts=len(symbols), awaiting=next_at)
        for name, book in books.items():
            if name not in request:
                request[name] = observation(book, [])
        save(request)
        while True:
            now = clock()
            packet = feeds / f"{next_at}.json"
            command = account / "mode"
            mode = command.read_text() if command.exists() else "running"
            if mode == "drain" and not any(b.positions for b in books.values()):
                request.update(status="completed", management=mode)
                save(request)
                return
            if public and not packet.is_file() and next_at <= now:
                if next_at <= wallet.cursor:
                    raise ValueError("Lote público já consumido ausente. Restaure a captura.")
                import requests
                try:
                    collect(feeds, symbols, terms, next_at, now)
                except (requests.RequestException, ValueError, KeyError, ArithmeticError) as exc:
                    request.update(awaiting=next_at, management=mode, feedError=str(exc)[:180])
                    save(request)
                    idle(30)
                else:
                    request.pop("feedError", None)
                continue
            if packet.is_file() and next_at <= now:
                payload = json.loads(packet.read_bytes())
                if payload["at"] != next_at or payload["market"] != "bybit_api/linear/LAST":
                    raise ValueError("Mercado ou relógio incompatível.")
                with db:
                    db.execute("INSERT OR IGNORE INTO batches VALUES(?,?)", (next_at, digest(payload)))
                    if db.execute("SELECT hash FROM batches WHERE at=?", (next_at,)).fetchone()[
                        0
                    ] != digest(payload):
                        raise ValueError("Revisão da série após decisão. Reconcilie o lote.")
                quotes = {s: payload["quotes"][s] for s in symbols}
                for symbol in symbols:
                    row = inputs(symbol, next_at, quotes[symbol], now)
                    if row["timestamp"] > bases[symbol].timestamp.iloc[-1]:
                        bases[symbol] = pd.concat([bases[symbol], pd.DataFrame([row])], ignore_index=True)
                if next_at > max(start, wallet.cursor):
                    batch = []
                    frames = {}
                    for key, m in wallet.members.items():
                        step = m["step"]
                        if next_at % step:
                            continue
                        series = (m["symbol"], step)
                        if series not in frames:
                            frames[series] = aggregate(bases[m["symbol"]], step)
                        frame = frames[series]
                        bars = frame[frame.timestamp >= start]
                        if bars.empty:
                            continue
                        warm = prehistory(models[key], frame[frame.timestamp < start])
                        if len(warm) + len(bars) <= warmup_bars(models[key]):
                            continue
                        result = prefix(m, models[key], bars, warm)
                        for e in events(m, dict(trades=trades(result))):
                            # A market fill on this bar is observable only after its close.
                            if e["kind"] == "open" or e["reason"] in ("signal", "reverse", "reversal"):
                                e["at"] += step
                            if e["at"] == next_at:
                                # Native OHLC only knows the fill after the closing bar. Never
                                # backdate an actual broker order or an entry missed during a gap.
                                batch.append(
                                    dict(e, available=quotes[m["symbol"]]["available"], decision=next_at)
                                )
                    advance(db, books, next_at, now, batch, quotes, mode)
                    for name, book in books.items():
                        recent = request.get(name, {}).get("recent", []) + book.journal
                        request[name] = observation(book, recent)
                    request.update(cursor=wallet.cursor, awaiting=next_at + STEP, management=mode)
                    save(request)
                    if mode == "drain" and not any(b.positions for b in books.values()):
                        request.update(status="completed")
                        save(request)
                        return
                next_at += STEP
            else:
                request.update(awaiting=next_at, management=mode)
                save(request)
                idle(5)
                # The running process uses its pinned revision until explicit recovery.
