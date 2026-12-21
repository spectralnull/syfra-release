"""Closed LAST bars and market observations. Only public GETs on the configured host."""

import json
import re
from hashlib import sha256
from contextlib import closing
from urllib.parse import urlencode

from .store import external_db
from .system_view import num
from .venue_http import HOSTS, request

INTERVALS = {1: "1m", 5: "5m", 15: "15m", 30: "30m", 60: "1h", 120: "2h", 240: "4h", 1440: "1d"}


def public(venue, environment, path, **params):
    host = HOSTS[venue, environment]
    result = request("GET", host, path + "?" + urlencode(params), {}, None)
    if venue == "bybit" and result.get("retCode") == 0:
        if path == "/v5/market/tickers" and params.get("symbol"):
            return dict(result["result"], _responseTime=result["time"])
        return result["result"]
    if venue == "bingx" and str(result.get("code")) == "0":
        return result["data"]
    raise ValueError("Public market unavailable")


def candles(venue, environment, symbol, minutes, start, end):
    if venue == "bybit":
        result = public(
            venue,
            environment,
            "/v5/market/kline",
            category="linear",
            symbol=symbol,
            interval="D" if minutes == 1440 else minutes,
            start=start,
            end=end - 1,
            limit=1000,
        )
        if result["symbol"] != symbol or result["category"] != "linear":
            raise ValueError("Unexpected instrument")
        return result["list"]
    rows = public(
        venue,
        environment,
        "/openApi/swap/v3/quote/klines",
        interval=INTERVALS[minutes],
        symbol=symbol,
        startTime=start,
        endTime=end - 1,
        limit=1000,
    )
    return [
        [r[k] for k in ("time", "open", "high", "low", "close")]
        for r in rows
        if r.get("symbol", symbol) == symbol
    ]


def recorded(root, symbol, minutes, start, end, at, *, revision=None):
    path = root / "monitor/paper.sqlite3"
    tables = {15: ["observed_mss_bars_15m", "observed_bars"], 120: ["observed_bars_2h"]}
    if revision:
        path = root / "monitor/stock_perpetuals" / (sha256(revision.encode()).hexdigest() + ".sqlite3")
        tables = {15: ["observed_bars", "observed_native_bars_15m", "observed_occ_bars_15m"]}
    elif not path.is_file():
        # The Monitor keeps one public crypto feed. On installations without a
        # legacy ledger it uses the first registered wallet, even after switching.
        registry = root / "monitor/wallet-registry.sqlite3"
        if not registry.is_file() or registry.is_symlink():
            return []
        with closing(external_db(registry)) as db:
            first = db.execute("SELECT name FROM accounts ORDER BY rowid LIMIT 1").fetchone()
        if not first or not isinstance(first[0], str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", first[0]):
            return []
        path = root / "monitor/wallets" / (first[0] + ".sqlite3")
        if path.is_symlink():
            return []
    if not path.is_file() or minutes not in tables:
        return []
    data = {}
    with closing(external_db(path)) as db:
        for table in tables[minutes]:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                for (raw,) in db.execute(
                    f"""SELECT payload FROM {table} WHERE symbol=? AND opened>=?
                        AND opened<? AND received<=?""",
                    (symbol, start, end, at),
                ):
                    bar = json.loads(raw)
                    data.setdefault(int(bar[0]), bar)
    return list(data.values())


def valid(rows, start, end, step):
    data = {}
    for row in rows:
        time = int(row[0])
        o, h, low, c = map(num, row[1:5])
        if (
            start <= time
            and time + step <= end
            and time % step == 0
            and None not in (o, h, low, c)
            and 0 < low <= min(o, c) <= max(o, c) <= h
        ):
            data[time] = [time, o, h, low, c]
    return data


def market(root, q):
    paper = q["scope"] == "paper"
    venue, env = ("bybit", "mainnet") if paper else q["scope"].split("/")[:2]
    symbol, at = q["symbol"], q["at"]
    revision = q.get("stockRevision")
    selection = None
    if paper:
        path = root / "monitor/portfolio.json"
        snap = json.loads((path if path.exists() else root / "monitor/status.json").read_text())
        if revision or q.get("source") or "stockUniverse" in snap:
            from research.stock_universe import validate
            selection = validate(snap.get("stockUniverse"))
            venue = selection["source"]
            benchmark = "BTC-USDT" if venue == "bingx" else "BTCUSDT"
            if (selection["mode"] != "paper" or selection["accountId"] != q["wallet"]
                    or venue != q.get("source") or revision != selection["revision"]
                    or q["view"] != "quotes" and symbol not in selection["symbols"] and symbol != benchmark):
                raise ValueError("Unknown simulation feed")
        if (
            snap.get("wallet_id", "default") != q["wallet"]
            or snap.get("venue") != {"bybit": "Bybit Linear", "bingx": "BingX Linear"}[venue]
            or snap.get("mode") != "paper"
        ):
            raise ValueError("Unknown simulation feed")
    if q["view"] == "oi" and venue == "bingx":
        item = public(venue, env, "/openApi/swap/v2/quote/openInterest", symbol=symbol)
        return num(item["openInterest"]) if item["symbol"] == symbol else None
    if q["view"] == "quotes":
        def spread(row):
            bid,ask=num(row.get("bid1Price")),num(row.get("ask1Price"))
            return (ask-bid)*20000/(ask+bid) if bid and ask and 0 < bid <= ask else None
        if venue == "bybit":
            rows = public(venue, env, "/v5/market/tickers", category="linear")["list"]
        else:
            rows = public(venue, env, "/openApi/swap/v2/quote/premiumIndex")
        return {
            r["symbol"]: [num(r.get("fundingRate", r.get("lastFundingRate"))), num(r.get("openInterest")),spread(r)]
            for r in rows
            if r.get("symbol", "").endswith("USDT")
            and (selection is None or r["symbol"] in selection["instruments"] or r["symbol"] in selection.get("crypto", {}))
        }

    minutes = q["minutes"]
    step = minutes * 60_000
    start, end = q["since"], min(at, q["end"])
    data = {}
    if paper:
        stock_revision = None if selection and symbol in selection.get("crypto", {}) else revision
        data = valid(recorded(root, symbol, minutes, start, end, at, revision=stock_revision), start, end, step)
    issue = False
    sources = [f"Monitor · {venue}" if revision else "Monitor"] if data else []
    expected = end // step - (start + step - 1) // step
    if not revision and len(data) < expected and not q.get("replay") and (venue, env) == ("bybit", "mainnet"):
        from .system_context import ERRORS, series

        try:
            extra = valid(series(root, symbol, minutes, start, end), start, end, step)
            if extra.keys() - data.keys():
                sources.append("OMEX · Bybit mainnet · reconciled")
                data = {**extra, **data}
        except ERRORS:
            pass
    if len(data) < expected and not q.get("replay"):
        try:
            page = candles(venue, env, symbol, minutes, start, end)
            direct = valid(page, start, end, step)
            if selection and symbol in selection["instruments"]:
                from research.stock_catalog import engine
                listing = selection["instruments"][symbol]
                session_at = engine(selection["assetClass"]).session_at
                direct = {t: v for t, v in direct.items() if session_at(listing, t)["state"] == "open"
                          and session_at(listing, t+step-1)["state"] == "open"}
            if direct.keys() - data.keys():
                sources.append(venue + " · " + env)
                data = {**direct, **data}
        except (ValueError, KeyError, TypeError, OSError, IndexError):
            issue = True
    return {"bars": [data[k] for k in sorted(data)], "issue": issue, "source": " + ".join(sources)}
