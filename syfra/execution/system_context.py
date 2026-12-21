"""Public Bybit context only. No operational database, order transport or strategy inputs."""
import fcntl
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from contextlib import closing, contextmanager
from urllib.parse import urlencode

from research.account_runtime import base_root
from research.omex_data import tunnel_origin, tunnel_opener, _unique_keys, _symbol
from research.omex_tunnel_market import (
    INTERVALS, MAX_RESPONSE_BYTES, _read_candles, _read_funding,
)
from .strategy_health import factory_rows

DAY = 86400000
HOUR = 3600000
ERRORS = (HTTPException, OSError, sqlite3.Error, ValueError, KeyError, TypeError, IndexError, ArithmeticError, RecursionError)
CATALOG = "/v1/terminal/market/instruments"


def clock():
    return time.time_ns() // 1_000_000


def enabled(root):
    gate = base_root(root) / "syfra-power.json"
    return not gate.exists() or json.loads(gate.read_bytes()).get("phase") == "on"


class Transport:
    def __init__(self, root):
        self.root = root
        self.opener = tunnel_opener()

    def open(self, url, *, timeout):
        if not enabled(self.root):
            raise ValueError("System paused")
        return self.opener.open(url, timeout=min(timeout, 6))


def catalog(http, origin):
    total = None
    seen, supported = set(), {}
    for offset in range(0, 5000, 500):
        params = urlencode(dict(venue="bybit", product="perpetuals", active="true", limit=500, offset=offset))
        with http.open(origin + CATALOG + "?" + params, timeout=6) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("Excessive catalog")
        page = json.loads(raw, object_pairs_hook=_unique_keys)
        total = page["total"] if total is None else total
        if (type(total) is not int or total != page["total"] or page["offset"] != offset
                or len(page["items"]) != min(total - offset, 500)):
            raise ValueError("Catalog changed during pagination")
        for row in page["items"]:
            symbol = row["symbol"]
            if (row["venue"] != "bybit" or row["product"] != "perpetuals"
                    or row["active"] is not True or symbol in seen):
                raise ValueError("Foreign or duplicate instrument")
            seen.add(symbol)
            if row["quoteAsset"] != "USDT" or not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,51}USDT", symbol):
                continue
            caps = row["capabilities"]
            frames = [f["id"] for f in row["timeframes"] if f["id"] in INTERVALS]
            supported[symbol] = (frames if caps["historicalOhlcv"] is True else []) + (
                ["funding"] if caps["funding"] is True else [])
        if len(seen) == total and supported:
            return supported
    raise ValueError("Incomplete catalog")


def location(root, origin):
    return base_root(root) / "system-context" / hashlib.sha256(origin.encode()).hexdigest()[:24]


@contextmanager
def writer(root, origin):
    folder = location(root, origin)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.resolve() != folder or (folder / "public.sqlite3").is_symlink():
        raise ValueError("Unexpected public cache path")
    with os.fdopen(os.open(folder / "sync.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(sqlite3.connect(folder / "public.sqlite3", timeout=0.2)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS cache (
                symbol TEXT, frame TEXT, through INTEGER, received INTEGER, body TEXT,
                PRIMARY KEY(symbol,frame))""")
            db.execute("CREATE TABLE IF NOT EXISTS retry (symbol TEXT, frame TEXT, until INTEGER, PRIMARY KEY(symbol,frame))")
            yield db


def reader(root, origin):
    path = location(root, origin) / "public.sqlite3"
    if path.resolve() != path:
        raise ValueError("Unexpected public cache path")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.1)
    db.execute("BEGIN")
    return db


def cached(db, symbol, frame):
    row = db.execute("SELECT through,received,body FROM cache WHERE symbol=? AND frame=?", (symbol, frame)).fetchone()
    return (row[0], row[1], json.loads(row[2])) if row else (0, 0, {} if not symbol else [])


def save(db, symbol, frame, through, body):
    received = clock()
    values = [(symbol, frame, through, received, json.dumps(body, separators=(",", ":")))]
    if frame == "1d":
        # The five windows read one bounded projection instead of decoding 400 OHLC rows per member.
        closes = []
        for row in reversed(body):
            if row[0] != through - (len(closes) + 1) * DAY:
                break
            closes.append(float(row[4]))
            if len(closes) == 31:
                break
        values.append((symbol, "closes", through, received, json.dumps(closes)))
    with db:
        db.executemany("INSERT OR REPLACE INTO cache VALUES(?,?,?,?,?)", values)
        db.execute("DELETE FROM retry WHERE symbol=? AND frame=?", (symbol, frame))


def refresh(db, http, origin, symbol, frame, start, end):
    _symbol(symbol)
    prior, _, old = cached(db, symbol, frame)
    width = HOUR if frame == "funding" else INTERVALS[frame] * 60000
    # Overlap the latest observation for revisions. Replace the overlap even when missing.
    begin = max(start, prior - width) if start < prior <= end and old else start
    rows = [r for r in old if start <= r[0] < begin]
    if frame == "funding":
        points, pages = _read_funding(http, origin, symbol, begin, end)
        if any(p["incompleteRange"] for p in pages):
            raise ValueError("Partial settlements")
        rows.extend([p.effective_ms, str(p.value), p.received_at_ms] for p in points)
    else:
        bars, receipts, _ = _read_candles(http, origin, symbol, frame, begin, end)
        rows.extend([b.open_ms, str(b.open), str(b.high), str(b.low), str(b.close), receipts[b.open_ms]]
                    for b in bars)
    save(db, symbol, frame, end, rows)
    return rows


def universe(root):
    """Share only public symbols across installations of the same strategy runtime."""
    symbols = set()
    paths = [root / "factory.json", root / "account-runtimes/paper/factory.json",
             *(root / "account-runtimes").glob("*/*/*/factory.json")]
    for path in paths:
        try:
            if not path.is_file() or path.is_symlink():
                continue
            campaign, profile, approved = factory_rows(path, path.stat().st_mtime_ns)
            if not campaign or profile.get("venue") != "Bybit Linear":
                continue
            for row in approved:
                symbol = row.get("symbol")
                if isinstance(symbol, str) and re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,51}USDT", symbol):
                    symbols.add(symbol)
        except ERRORS:
            continue
    return symbols | {"BTCUSDT"} if symbols else symbols


def sync(root, origin, now):
    if not origin or not enabled(root):
        return
    origin = tunnel_origin({"SYFRA_OMEX_URL": origin})
    symbols = universe(root)
    if not symbols:
        return
    with writer(root, origin) as db:
        retry = {(s, f) for s, f, until in db.execute("SELECT * FROM retry") if until > now}
        if ("", "catalog") in retry or ("", "transport") in retry:
            return
        http = Transport(root)
        _, updated, instruments = cached(db, "", "catalog")
        symbol, frame = "", "catalog"
        try:
            if not updated or not 0 <= now - updated < 6 * HOUR:
                instruments = catalog(http, origin)
                save(db, symbol, frame, now, instruments)
                with db:
                    db.execute("DELETE FROM cache WHERE symbol<>'' AND received<?", (now - 14 * DAY,))
                    db.execute("DELETE FROM retry WHERE until<?", (now,))
            through = {(s, f): t for s, f, t in db.execute("SELECT symbol,frame,through FROM cache")}
            tasks = []
            for s in symbols & instruments.keys():
                for f, width, span in (("1d", DAY, 400 * DAY), ("funding", HOUR, 24 * HOUR)):
                    end = now // width * width
                    last = through.get((s, f), 0)
                    if f in instruments[s] and last < end and (s, f) not in retry:
                        tasks.append((last, s != "BTCUSDT", s, f, end - span, end))
            for _, _, symbol, frame, start, end in sorted(tasks)[:3]:
                refresh(db, http, origin, symbol, frame, start, end)
        except ERRORS:
            with db:
                db.execute("INSERT OR REPLACE INTO retry VALUES(?,?,?)", (symbol, frame, now + 300000))
                db.execute("INSERT OR REPLACE INTO retry VALUES('','transport',?)", (now + 60000,))
            return


def series(root, symbol, minutes, start, end):
    """Only for interactive Bybit mainnet views outside replay. Never change the candle venue."""
    origin = tunnel_origin()
    if not origin or not enabled(root):
        return []
    frame = next(f for f, m in INTERVALS.items() if m == minutes)
    step = minutes * 60000
    start, end = (start + step - 1) // step * step, min(end, clock()) // step * step
    if not 0 < end - start <= step * 1000:
        return []
    with closing(reader(root, origin)) as db:
        _, received, instruments = cached(db, "", "catalog")
        if not 0 <= clock() - received < 6 * HOUR or frame not in instruments.get(symbol, ()):
            return []
        _, _, rows = cached(db, symbol, frame)
        if rows and (frame == "1d" or rows[0][0] <= start and rows[-1][0] + step >= end):
            return [r for r in rows if start <= r[0] < end]
        if db.execute("SELECT 1 FROM retry WHERE symbol='' AND until>?", (clock(),)).fetchone():
            return []
    if frame == "1d":
        return []
    with writer(root, origin) as db:
        prior, received, rows = cached(db, symbol, frame)
        if prior == end and received > clock() - 60000 and (not rows or rows[0][0] <= start):
            return [r for r in rows if start <= r[0] < end]
        if rows and start < rows[0][0]:
            # Requests for older pages must not discard a prefix or skip an unobserved interval.
            prior = 0
        if not prior or end < prior:
            bars, _, _ = _read_candles(Transport(root), origin, symbol, frame, start, end)
            rows = [[b.open_ms, str(b.open), str(b.high), str(b.low), str(b.close)] for b in bars]
            save(db, symbol, frame, end, rows)
            return rows
        return refresh(db, Transport(root), origin, symbol, frame, start, end)


def context(root, status, at):
    """Only project current Health membership, using the verified Factory source symbol."""
    if not status:
        return None
    members = sorted({m["ref"]["source"] for m in status["items"]
                      if not m.get("inactive") and not m.get("ambiguous") and m.get("ref", {}).get("source")})
    result = dict(total=len(members), rows=[], state="unconfigured")
    try:
        origin = tunnel_origin()
        if not origin:
            return result
        result["state"] = "waiting"
        with closing(reader(root, origin)) as db:
            _, received, catalog_rows = cached(db, "", "catalog")
            result["catalog"] = received
            if not received or not 0 <= at - received < 6 * HOUR:
                return result
            membership = set(members)
            for symbol in sorted(membership | {"BTCUSDT"}):
                through, known, closes = cached(db, symbol, "closes")
                end, settled, rates = cached(db, symbol, "funding")
                caps = catalog_rows.get(symbol, ())
                if "1d" not in caps:
                    closes = []
                if "funding" not in caps:
                    rates = []
                if known > at or through != at // DAY * DAY:
                    closes = []
                last = rates[-1] if rates and settled <= at and 0 <= at - end < 2 * HOUR else None
                if symbol == "BTCUSDT":
                    result["btc"] = closes
                    if symbol not in membership:
                        continue
                result["rows"].append(dict(symbol=symbol, closes=closes, through=through if closes else None,
                                           funding=float(last[1]) if last else None, event=last[0] if last else None,
                                           received=settled if last else None))
            result["state"] = "ready" if len(result["rows"]) == len(members) and all(
                r["closes"] and r["funding"] is not None for r in result["rows"]) else "partial"
    except ERRORS:
        result["state"] = "unavailable"
    return result


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sync(Path(sys.argv[1]), tunnel_origin(), clock())
    except ERRORS:
        sys.exit(1)
