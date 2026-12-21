"""Read only Bybit public V5 data and retain the original responses for research replay."""
import gzip
import json
import os
from pathlib import Path
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

STEP = 900_000
DAY = 86_400_000


def save(path, obj):
    path = Path(path)
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(tmp, "wt", encoding="utf-8") as stream:
        json.dump(obj, stream, ensure_ascii=False, allow_nan=False, default=str, separators=(",", ":"))
    os.replace(tmp, path)


def load(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def page(endpoint, **params):
    url = f"https://api.bybit.com/v5/market/{endpoint}?" + urlencode(dict(category="linear", **params))
    for attempt in range(4):
        # Give the Monitor the closing window to collect time-sensitive bars.
        phase = time.time() % (STEP / 1000)
        if phase >= STEP / 1000 - 20:
            time.sleep(STEP / 1000 - phase + 35)
        elif phase < 35:
            time.sleep(35 - phase)
        try:
            with urlopen(Request(url, headers={"User-Agent": "zustmme-public-research/1"}), timeout=20) as r:
                doc = json.load(r)
            if doc["retCode"] != 0:
                raise RuntimeError(f"Bybit {doc['retCode']}: {doc['retMsg']}")
            if doc["result"].get("category") != "linear":
                raise ValueError("unexpected Bybit category")
            if endpoint != "funding/history" and doc["result"]["symbol"] != params["symbol"]:
                raise ValueError("unexpected Bybit symbol")
            return dict(kind="recorded_bybit_rest_response", url=url,
                        response=doc, received_at_ms=time.time_ns() // 1_000_000)
        except Exception:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def capture(state, symbol, start, end):
    cache = state / "public_data" / f"{symbol}.json.gz"
    if cache.exists():
        doc = load(cache)
        if (doc["from_ms"], doc["to_ms"]) != (start, end):
            raise ValueError("existing capture uses other campaign dates")
        return doc
    doc = dict(from_ms=start, to_ms=end, symbol=symbol, last=[], mark=[], funding=[])
    for key, endpoint in (("last", "kline"), ("mark", "mark-price-kline")):
        for first in range(start, end, 1000 * STEP):
            finish = min(first + 1000 * STEP, end)
            doc[key].append(page(endpoint, symbol=symbol, interval="15", start=first, end=finish-1, limit=1000))
    # The endpoint returns at most 200 settlements. Even hourly funding fits in each 4-day batch.
    for first in range(start, end, 4 * DAY):
        raw = page("funding/history", symbol=symbol, startTime=first, endTime=min(end, first+4*DAY)-1, limit=200)
        records = raw["response"]["result"]["list"]
        if len(records) == 200 or any(row["symbol"] != symbol for row in records):
            raise ValueError("funding page truncated or wrong identity")
        doc["funding"].append(raw)
    save(cache, doc)
    return doc


def capture_sweep_candles(state, symbol, start, end, minutes):
    """Archive the independent, native 2h signal stream alongside the finer execution data."""
    from research_profile import TIMEFRAME_MINUTES
    if minutes != TIMEFRAME_MINUTES["2h"]:
        raise ValueError("Expected native 2h signal klines")
    step = minutes * 60_000
    path = state / "public_data" / f"{symbol}.sweep-{minutes}m.{start}-{end}.json.gz"
    if not path.is_file():
        pages = [page("kline", symbol=symbol, interval=str(minutes), start=first,
                      end=min(first + 1000 * step, end) - 1, limit=1000)
                 for first in range(start, end, 1000 * step)]
        save(path, pages)
    return path, load(path)


def execution_minute_file(state, symbol, start, end):
    return state / "public_data" / f"{symbol}.execution-1m.{start}-{end}.json.gz"


def capture_execution_minutes(state, symbol, start, end):
    """Archive public one-minute LAST candles only for simulated resting-order execution."""
    cache = execution_minute_file(state, symbol, start, end)
    if cache.is_file():
        pages = load(cache)
    else:
        pages = [page("kline", symbol=symbol, interval="1", start=first,
                      end=min(first + 60_000_000, end)-1, limit=1000)
                 for first in range(start, end, 60_000_000)]
        save(cache, pages)
    from decimal import Decimal
    bars = {}
    for doc in pages:
        result = doc["response"]["result"]
        if (doc["response"]["retCode"] != 0 or result["category"] != "linear" or result["symbol"] != symbol
                or doc["received_at_ms"] < end):
            raise ValueError("Invalid recorded execution kline response.")
        for row in result["list"]:
            ts = int(row[0])
            if ts in bars or not start <= ts < end or ts % 60_000:
                raise ValueError("Invalid or repeated execution candle timestamp.")
            bars[ts] = tuple(Decimal(value) for value in row[1:5])
    return bars
