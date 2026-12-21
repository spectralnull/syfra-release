"""Public Bybit signal listings paired with BingX USDT-M listings in one execution environment."""

import argparse
import fcntl
import json
import os
import re
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlencode

from .bingx_diagnostics import bingx_operation
from .venue_http import (
    HOSTS,
    VenueError,
    decimal,
    flag,
    identifier,
    now_ms,
    request,
    rows,
    unwrap,
)

REFRESH_MS = 3_600_000
MAX_AGE_MS = 2 * REFRESH_MS
RETRY_MS = 60_000
BASE = re.compile(r"[A-Z0-9]{1,25}")
# Do not infer price or quantity conversions for lot-prefixed symbols, or collapse aliases.
BUNDLE = re.compile(r"^(?:10+|1[KM])(?=[A-Z])")
TRADFI = re.compile(r"^NC(?:SK|SI|CO|FX)[A-Z0-9]+2USD$")


def plain_pair(signal_symbol, native_symbol):
    """Only exact, unbundled base-asset units. 1INCH and other numeric names are not lots."""
    if not isinstance(signal_symbol, str) or not signal_symbol.endswith("USDT"):
        return False
    base = signal_symbol[:-4]
    return bool(
        BASE.fullmatch(base)
        and not BUNDLE.match(base)
        and not TRADFI.fullmatch(base)
        and native_symbol == base + "-USDT"
    )


def number(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,18}", value):
        return int(value)
    raise ValueError("Expected a nonnegative integer")


def source_reason(row, at):
    """Match the Factory's crypto classification on Bybit mainnet."""
    if row.get("status") != "Trading" or row.get("contractType") != "LinearPerpetual":
        return "Bybit contract is not a trading linear perpetual."
    if row.get("quoteCoin") != "USDT" or row.get("settleCoin") != "USDT":
        return "Bybit quote or settlement is not USDT."
    if (
        row.get("symbolType") not in ("", "innovation")
        or row.get("marketRegion")
        or row.get("underlyingTicker")
    ):
        return "Bybit underlying is non-crypto or unclassified."
    if row.get("isPreListing") is not False or row.get("preListingInfo") is not None:
        return "Bybit pre-listing or unconfirmed listing status."
    base = row.get("baseCoin")
    if not isinstance(base, str) or not BASE.fullmatch(base) or row.get("symbol") != base + "USDT":
        return "Bybit base and native symbol differ or use unsupported characters."
    try:
        launch, delivery = number(row["launchTime"]), number(row["deliveryTime"])
        if not 0 < launch <= at or (delivery and delivery <= at):
            return "Bybit listing outside its trading period."
        if row.get("symbolId") is not None and not number(row["symbolId"]):
            raise ValueError()
        lot = row["lotSizeFilter"]
        for v in (
            row["priceFilter"]["tickSize"],
            lot["qtyStep"],
            lot["minOrderQty"],
            lot["minNotionalValue"],
        ):
            decimal(v, positive=True)
    except (TypeError, ValueError, KeyError):
        return "Incomplete Bybit listing identity or trading rules."
    return None


def target_reason(row, at):
    """Validate a native USDT-M row returned by the selected BingX contract endpoint."""
    base = row.get("asset")
    if not isinstance(base, str) or not BASE.fullmatch(base) or row.get("symbol") != base + "-USDT":
        return "BingX base and native symbol differ or use unsupported characters."
    if row.get("currency") != "USDT" or str(row.get("status")) != "1":
        return "BingX contract is offline or settlement is not USDT."
    if TRADFI.fullmatch(base) or row.get("displayName") not in (None, "", row["symbol"]):
        return "BingX underlying or displayed asset differs from the native crypto pair."
    try:
        if not flag(row["apiStateOpen"]) or not flag(row["apiStateClose"]):
            return "BingX API opening or closing is disabled."
        launch, end = number(row["launchTime"]), number(row["offTime"])
        if not 0 < launch <= at or (end and end <= at):
            return "BingX listing outside its trading period."
        identifier(row["contractId"])
        if number(row["quantityPrecision"]) > 18 or number(row["pricePrecision"]) > 18:
            raise ValueError()
        for field in ("size", "tradeMinQuantity", "tradeMinUSDT"):
            decimal(row[field], positive=True)
    except (ValueError, TypeError, KeyError):
        return "Incomplete BingX listing identity or trading rules."
    return None


def build_snapshot(bybit, bingx, at):
    # These raw counts are directly comparable to the user's public catalog script.
    raw_bybit = {
        r["baseCoin"]
        for r in bybit
        if r.get("contractType") == "LinearPerpetual"
        and r.get("quoteCoin") == "USDT"
        and r.get("status") == "Trading"
        and isinstance(r.get("baseCoin"), str)
    }
    raw_bingx = {
        r["symbol"][:-5]
        for r in bingx
        if isinstance(r.get("symbol"), str) and r["symbol"].endswith("-USDT") and str(r.get("status")) == "1"
    }
    if not raw_bybit or not raw_bingx:
        raise VenueError("Incomplete public catalog: no active USDT perpetuals returned.")
    target_rows = defaultdict(list)
    for r in bingx:
        if isinstance(r.get("symbol"), str):
            target_rows[r["symbol"]].append(r)
    symbol_counts = Counter(r["symbol"] for r in bybit if isinstance(r.get("symbol"), str))
    target_ids = Counter(str(r.get("contractId")) for r in bingx)
    source_ids = Counter(
        str(r["symbolId"])
        for r in bybit
        if r.get("symbolId") is not None
        and r.get("contractType") == "LinearPerpetual"
        and r.get("settleCoin") == "USDT"
    )
    pairs, excluded = {}, {}
    for r in bybit:
        sym = r.get("symbol")
        if not isinstance(sym, str) or not sym.endswith("USDT"):
            continue
        reason = source_reason(r, at)
        if not reason and (symbol_counts[sym] != 1 or source_ids[str(r.get("symbolId"))] > 1):
            reason = "Ambiguous Bybit listing identity."
        native = sym[:-4] + "-USDT"
        matches = target_rows[native]
        if not reason and not plain_pair(sym, native):
            reason = "Unverified contract multiplier or underlying."
        if not reason:
            if not matches:
                reason = "No exact BingX USDT-M listing."
            elif len(matches) != 1 or target_ids[str(matches[0].get("contractId"))] > 1:
                reason = "Ambiguous BingX listing identity."
            else:
                reason = target_reason(matches[0], at)
        if reason:
            excluded[sym] = reason
            continue
        target = matches[0]
        launched = number(r["launchTime"])
        dest_launch = number(target["launchTime"])
        dest_id = identifier(target["contractId"])
        end_dates = [t for t in (number(r["deliveryTime"]), number(target["offTime"])) if t]
        source_id = number(r["symbolId"]) if r.get("symbolId") is not None else None
        pairs[sym] = {
            "symbol": native,
            "base": r["baseCoin"],
            "sourceListing": [source_id, launched],
            "contractId": dest_id,
            "launchTimeMs": dest_launch,
            "validUntilMs": min(end_dates, default=None),
            "version": f"pair-v1:{sym}:{launched}:{dest_id}:{dest_launch}",
        }
    common = raw_bybit & raw_bingx
    common_reasons = Counter(
        excluded.get(base + "USDT", "Bybit base and native symbol differ.")
        for base in common
        if base + "USDT" not in pairs
    )
    return {
        "updatedAtMs": at,
        "bybitCount": len(raw_bybit),
        "bingxCount": len(raw_bingx),
        "intersectionCount": len(common),
        "commonExclusions": dict(common_reasons),
        "listings": pairs,
        "excluded": excluded,
    }


def fetch_snapshot(environment, transport=request, clock=now_ms):
    bybit, seen, cursor = [], set(), ""
    while True:
        query = {"category": "linear", "limit": 1000}
        if cursor:
            query["cursor"] = cursor
        path = "/v5/market/instruments-info?" + urlencode(query)
        page = unwrap(transport("GET", HOSTS["bybit", "mainnet"], path, {}, None), "bybit")
        if not isinstance(page, dict) or page.get("category") != "linear":
            raise VenueError("Unexpected Bybit catalog category.")
        batch = rows(page.get("list"))
        cursor = page.get("nextPageCursor")
        if not isinstance(cursor, str) or cursor in seen or (cursor and not batch):
            raise VenueError("Incomplete or repeated Bybit catalog page.")
        bybit.extend(batch)
        if not cursor:
            break
        seen.add(cursor)
    path = "/openApi/swap/v2/quote/contracts"
    bingx = unwrap(
        transport("GET", HOSTS["bingx", environment], path, {}, None), "bingx",
        operation=bingx_operation("GET", path),
    )
    return build_snapshot(bybit, rows(bingx), clock())


def _file(root, environment):
    if environment not in ("mainnet", "vst"):
        raise VenueError("Select a BingX mainnet or VST environment.")
    return Path(root) / "catalog" / f"bingx-{environment}.json"


def _validated_cache(data, environment):
    if (
        not isinstance(data, dict)
        or type(data.get("schema")) is not int
        or data["schema"] != 1
        or data["environment"] != environment
    ):
        raise ValueError()
    for key in ("nextRefreshMs", "bybitCount", "bingxCount", "intersectionCount"):
        if type(data[key]) is not int or data[key] < 0:
            raise ValueError()
    if data["lastError"] is not None and not isinstance(data["lastError"], str):
        raise ValueError()
    at = data["updatedAtMs"]
    if at is not None and (type(at) is not int or at <= 0):
        raise ValueError()
    attempt = data["lastAttemptMs"]
    if type(attempt) is not int or attempt <= 0:
        raise ValueError()
    if data["lastError"] is None:
        if at != attempt or data["nextRefreshMs"] != attempt + REFRESH_MS:
            raise ValueError()
    elif data["nextRefreshMs"] != attempt + RETRY_MS:
        raise ValueError()
    records, excluded = data["listings"], data["excluded"]
    if not isinstance(records, dict) or not isinstance(excluded, dict) or records.keys() & excluded.keys():
        raise ValueError()
    if any(not isinstance(reason, str) or not reason for reason in excluded.values()):
        raise ValueError()
    count = data["intersectionCount"]
    if not len(records) <= count <= min(data["bybitCount"], data["bingxCount"]):
        raise ValueError()
    reasons = data["commonExclusions"]
    if (
        not isinstance(reasons, dict)
        or any(type(n) is not int or n <= 0 for n in reasons.values())
        or sum(reasons.values()) != count - len(records)
    ):
        raise ValueError()
    if at is None and (records or excluded or data["bybitCount"] or data["bingxCount"]):
        raise ValueError()
    identities = set()
    for signal, rec in records.items():
        if not isinstance(rec, dict) or not plain_pair(signal, rec["symbol"]) or rec["base"] != signal[:-4]:
            raise ValueError()
        source_id, source_start = rec["sourceListing"]
        if source_id is not None and (type(source_id) is not int or source_id <= 0):
            raise ValueError()
        native_id, start, end = rec["contractId"], rec["launchTimeMs"], rec["validUntilMs"]
        if (
            type(start) is not int
            or type(source_start) is not int
            or min(start, source_start) <= 0
            or max(start, source_start) > at
            or not isinstance(native_id, str)
            or identifier(native_id) in identities
            or (end is not None and (type(end) is not int or end <= at))
            or rec["version"] != f"pair-v1:{signal}:{source_start}:{native_id}:{start}"
        ):
            raise ValueError()
        identities.add(native_id)
    return data


def _read(path, environment):
    error = None
    try:
        return _validated_cache(json.loads(path.read_text(encoding="utf8")), environment)
    except FileNotFoundError:
        pass
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        error = "Stored public catalog is unreadable or invalid. Refresh required."
    return {
        "schema": 1,
        "environment": environment,
        "listings": {},
        "excluded": {},
        "updatedAtMs": None,
        "lastAttemptMs": 0,
        "nextRefreshMs": 0,
        "lastError": error,
        "bybitCount": 0,
        "bingxCount": 0,
        "intersectionCount": 0,
        "commonExclusions": {},
    }


def _write(path, state):
    fd, tmp = tempfile.mkstemp(prefix=".catalog-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf8") as f:
            json.dump(state, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        raw = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(raw)
        finally:
            os.close(raw)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _freshness(data, at):
    stamp = data["updatedAtMs"]
    if stamp is None:
        return "unavailable"
    return "ready" if 0 <= at - stamp < MAX_AGE_MS else "stale"


def _status(data, at):
    pairs, excluded = {}, dict(data["excluded"])
    common_exclusions = Counter(data["commonExclusions"])
    for sym, listing in data["listings"].items():
        if listing["validUntilMs"] is not None and at >= listing["validUntilMs"]:
            excluded[sym] = "Listing reached its scheduled end."
            common_exclusions[excluded[sym]] += 1
        else:
            pairs[sym] = listing["symbol"]
    return {
        **{
            k: data[k]
            for k in (
                "environment",
                "bybitCount",
                "bingxCount",
                "intersectionCount",
                "updatedAtMs",
                "lastError",
            )
        },
        "status": _freshness(data, at),
        "expiresAtMs": data["updatedAtMs"] + MAX_AGE_MS if data["updatedAtMs"] is not None else None,
        "nextRefreshMs": data["nextRefreshMs"] or None,
        "symbols": sorted(pairs),
        "pairs": pairs,
        "excluded": excluded,
        "commonExclusions": dict(common_exclusions),
    }


def catalog_status(root, environment, at=None):
    return _status(_read(_file(root, environment), environment), now_ms() if at is None else at)


def lookup_pair(root, environment, signal_symbol, at=None):
    at = now_ms() if at is None else at
    state = _read(_file(root, environment), environment)
    if _freshness(state, at) != "ready":
        raise VenueError("BingX coverage is unavailable or stale.")
    listing = state["listings"].get(signal_symbol)
    if not listing:
        raise VenueError(state["excluded"].get(signal_symbol, "Outside the Bybit / BingX coverage."))
    if listing["validUntilMs"] is not None and at >= listing["validUntilMs"]:
        raise VenueError("Listing reached its scheduled end.")
    return listing


def refresh_catalog(root, environment, *, force=False, transport=request, clock=now_ms):
    path = _file(root, environment)
    path.parent.mkdir(parents=True, exist_ok=True)
    # A manual refresh, another process and the worker must not publish over each other.
    with path.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return catalog_status(root, environment, clock())
        state = _read(path, environment)
        at = clock()
        if not force and state["lastAttemptMs"] <= at < state["nextRefreshMs"]:
            return _status(state, at)
        try:
            state.update(fetch_snapshot(environment, transport, clock))
            state.update(
                nextRefreshMs=state["updatedAtMs"] + REFRESH_MS,
                lastAttemptMs=state["updatedAtMs"],
                lastError=None,
            )
        except (OSError, KeyError, ValueError, TypeError) as exc:
            attempt = clock()
            state.update(
                nextRefreshMs=attempt + RETRY_MS,
                lastAttemptMs=attempt,
                lastError=str(exc) if isinstance(exc, VenueError) else "Public catalog could not be read.",
            )
        _write(path, state)
        return _status(state, clock())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--environment", choices=("mainnet", "vst"))
    parser.add_argument("action", choices=("status", "refresh", "sync-due"))
    args = parser.parse_args(argv)
    if args.action == "sync-due":
        if args.environment:
            parser.error("sync-due synchronizes both BingX environments")
        failed = False
        for env in ("mainnet", "vst"):
            try:
                state = refresh_catalog(args.state_dir, env)
            except OSError:
                print(f"BingX {env}: public catalog storage unavailable", flush=True)
                failed = True
                continue
            line = f"BingX {env}: {state['status']}, {len(state['symbols'])} pairs"
            if state["lastError"]:
                line += f", {state['lastError']}"
                failed = True
            print(line, flush=True)
        return int(failed)
    if not args.environment:
        parser.error("--environment is required for status and refresh")
    state = (
        refresh_catalog(args.state_dir, args.environment, force=True)
        if args.action == "refresh"
        else catalog_status(args.state_dir, args.environment)
    )
    print(json.dumps(state, ensure_ascii=False))
    return int(args.action == "refresh" and (state["lastError"] is not None or state["status"] != "ready"))


if __name__ == "__main__":
    raise SystemExit(main())
