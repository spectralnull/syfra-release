"""Join immutable archived market pages, optionally filling the prefix from public Bybit V5."""

import argparse
import gzip
import hashlib
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

DAY, STEP = 86400000, 900000
START = int(datetime(2026, 6, 12, tzinfo=timezone.utc).timestamp() * 1000)
END = START + 184 * DAY
REF = "bybit-a48efb9de737b0fa-zustmme.bybit.pivot_sweep.v5-p923f74af4b64c3d8be4aa6a2"
ROOT = Path(__file__).resolve().parents[2]
WORKER = Path(os.environ.get("SYFRA_STRATEGY_RUNTIME_DIR", ROOT.parent / "zustmme"))
OUT = ROOT / ".state" / "validacao-v6"
RESULTS = OUT / "individual"
SOURCE = ROOT / ".state" / "sweep-v6"


def load(path):
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt") as f:
        return json.load(f)


def save(path, obj):
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = path.with_suffix(".part." + str(os.getpid()))
    with gzip.open(tmp, "wt", compresslevel=2) if path.suffix == ".gz" else open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False, default=str, allow_nan=False, separators=(",", ":"))
    tmp.replace(path)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def archive():
    (ref,) = list((WORKER / ".state").glob("**/campaigns/" + REF))
    return ref


def specs(ref):
    instruments = {
        r["symbol"]: r
        for p in load(ref / "catalog.json.gz")["pages"]
        for r in p["response"]["result"]["list"]
    }
    return {x.stem: instruments[x.stem] for x in sorted((ref / "results").glob("*.json"))}


gate = threading.Lock()
threads = threading.local()
next_request = 0.0


def fetch(path, symbol, lane, start, end):
    global next_request
    import requests

    if path.exists():
        return load(path)
    endpoint = dict(last="kline", mark="mark-price-kline", funding="funding/history")[lane]
    params = dict(category="linear", symbol=symbol)
    if lane == "funding":
        params.update(startTime=start, endTime=end - 1, limit=200)
    else:
        params.update(interval="15", start=start, end=end - 1, limit=1000)
    if not hasattr(threads, "session"):
        threads.session = requests.Session()
        threads.session.headers["User-Agent"] = "syfra-research-offline-archive/1"
    for attempt in range(5):
        with gate:
            now = time.monotonic()
            delay = max(0, next_request - now)
            next_request = now + delay + 0.047
        time.sleep(delay)
        try:
            response = threads.session.get(
                "https://api.bybit.com/v5/market/" + endpoint, params=params, timeout=18
            )
            response.raise_for_status()
            obj = response.json()
            if obj.get("retCode") or obj["result"].get("category") != "linear":
                raise ValueError(str(obj.get("retMsg")))
            page = {"url": response.url, "received_at_ms": time.time_ns() // 1000000, "response": obj}
            validate(page, symbol, lane, start, end)
            save(path, page)
            return page
        except (requests.RequestException, ValueError, KeyError):
            if attempt == 4:
                raise
            time.sleep(2**attempt)


def validate(page, symbol, lane, start, end):
    res = page["response"]["result"]
    if (
        page["response"]["retCode"] != 0
        or res["category"] != "linear"
        or (lane != "funding" and res["symbol"] != symbol)
    ):
        raise ValueError("wrong feed")
    rows = res["list"]
    stamps = [int(r["fundingRateTimestamp"] if lane == "funding" else r[0]) for r in rows]
    if len(set(stamps)) != len(rows) or any(t < start or t >= end or t % STEP for t in stamps):
        raise ValueError("misaligned or repeated bar")
    if lane == "funding" and any(r["symbol"] != symbol for r in rows):
        raise ValueError("wrong settlement")
    return stamps


def sources(ref):
    paths = [ref]
    for f in sorted((WORKER / ".state").rglob("factory.json")):
        p = load(f).get("profile", {})
        if (
            p.get("oos_start", "9999")[:10] <= "2026-09-29"
            and p.get("oos_end_exclusive", "")[:10] >= "2026-11-13"
            and (f.parent / "public_data").is_dir()
        ):
            paths.append(f.parent)
    return paths


def collect(symbol, spec, roots, out, online):
    if not re.fullmatch(r"[\w-]+", symbol):
        raise ValueError("unsupported symbol")
    target = out / "market" / (symbol + ".json.gz")
    if target.exists():
        return "cached"
    first = max(START, ((int(spec["launchTime"]) + STEP - 1) // STEP) * STEP)
    cursor = END
    data = {k: {} for k in ("last", "mark", "funding")}
    origins = []
    # Prefer reference campaign, then longest prefixes that join it.
    for root in roots:
        path = root / "public_data" / (symbol + ".json.gz")
        if not path.is_file() or cursor <= first:
            continue
        raw = load(path)
        if not raw["from_ms"] < cursor <= raw["to_ms"] or raw["symbol"] != symbol:
            continue
        begin = max(raw["from_ms"], first)
        for lane, merged in data.items():
            for page in raw[lane]:
                stamps = validate(page, symbol, lane, raw["from_ms"], raw["to_ms"])
                for t, r in zip(stamps, page["response"]["result"]["list"]):
                    if begin <= t < cursor:
                        merged[t] = r["fundingRate"] if lane == "funding" else r[1:5]
        origins.append([root.name, digest(path), begin, cursor])
        cursor = begin
    if cursor > first and online:
        for lane, merged in data.items():
            right = cursor
            while right > first:
                left = max(first, right - 1000 * STEP) if lane != "funding" else first
                file = out / "pages" / symbol / f"{lane}-{left}-{right}.json.gz"
                page = fetch(file, symbol, lane, left, right)
                stamps = validate(page, symbol, lane, left, right)
                for t, r in zip(stamps, page["response"]["result"]["list"]):
                    merged[t] = r["fundingRate"] if lane == "funding" else r[1:5]
                origins.append([str(file.relative_to(out)), digest(file), left, right])
                right = min(stamps) if lane == "funding" and len(stamps) == 200 else left
    save(
        target,
        dict(
            symbol=symbol,
            first=first,
            missing_prefix_end=first if online else cursor,
            retrieved=time.time_ns() // 1000000,
            sources=origins,
            **data,
        ),
    )
    return "ok"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public", action="store_true")
    parser.add_argument("--workers", type=int, choices=range(1, 13), default=8)
    args = parser.parse_args()
    ref = archive()
    out = OUT if args.public else OUT / "local"
    roots = sources(ref)
    universe = specs(ref)
    start = time.monotonic()
    # Stable order independent of responses and outcomes.
    order = sorted(universe, key=lambda x: hashlib.sha256(x.encode()).digest())

    def job(s):
        try:
            return collect(s, universe[s], roots, out, args.public)
        except Exception as e:
            print(s, type(e).__name__, str(e)[:160], flush=True)
            return "error"

    from collections import Counter

    totals = Counter()
    with ThreadPoolExecutor(args.workers) as pool:
        for i, status in enumerate(pool.map(job, order), 1):
            totals[status] += 1
            if i % 10 == 0 or i == len(order):
                print(i, dict(totals), round(time.monotonic() - start, 2), flush=True)
    if totals["error"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
