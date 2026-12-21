"""Read shared Monitor evaluations and their selected destination without changing a worker ledger."""

import hashlib
import json
import math
import re
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from diagnostics.messages import signal_reasons


PAGE_SIZE = 512
TAPE_SIZE = 100
# Refresh cached receipts when their public projection changes.
PROJECTION_VERSION = 3
MAX_MS = 8_640_000_000_000_000
COLUMNS = "rowid,symbol,bar_end,entry_key,original,variants"


def label(value, limit):
    return isinstance(value, str) and 0 < len(value) <= limit and value.isprintable()


def ident(value, limit=256):
    return value if label(value, limit) else None


def timestamp(value):
    return value if type(value) is int and 0 < value <= MAX_MS else None


def utc_stamp(value):
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is not None:
                return stamp.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        except (ValueError, OverflowError):
            pass
    return None


def reference_price(value):
    if not isinstance(value, (int, float, str)):
        return None
    raw = str(value)
    if len(raw) > 64 or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", raw):
        return None
    try:
        if Decimal(raw) > 0:
            return raw
    except InvalidOperation:
        pass
    return None


def object_value(raw):
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


SMA_INDICATORS = (
    "short_sma_previous", "long_sma_previous", "short_sma", "long_sma",
    "rsi", "rsi_ma", "rsi_ma_previous", "rsi_ma_slope", "atr", "risk_distance", "reference_price",
    "planned_initial_stop", "planned_take_profit", "planned_breakeven_trigger",
)


def sma_indicators(features):
    indicators = {}
    for key in SMA_INDICATORS:
        value = features.get(key)
        if type(value) not in (str, int, float):
            continue
        try:
            number = float(value)
        except (ValueError, OverflowError):
            continue
        if math.isfinite(number):
            indicators[key] = number
    return indicators


def side_receipt(raw):
    if not isinstance(raw, dict):
        return None
    features = raw.get("features")
    features = features if isinstance(features, dict) else {}
    return {
        "outcome": raw.get("outcome") if raw.get("outcome") in ("PASS", "FAIL", "UNAVAILABLE", "DISABLED") else None,
        "reasons": signal_reasons(raw),
        "zoneSource": ident(features.get("zone_source"), 100),
        "evaluatedAt": timestamp(features.get("evaluated_ms")),
        "validUntil": timestamp(raw.get("valid_until")),
        "receiptId": ident(raw.get("id")),
        **({"eventId": ident(raw.get("event_id")), "indicators": sma_indicators(features),
            "exitPolicy": "sma_atr_delayed_v1" if features.get("exit_mode") == "sma_atr_delayed_v1" else None,
            "confirmedAt": timestamp(raw.get("confirmed_at_ms"))}
           if features.get("strategy_id") == "sma_crossover_long_rsima" else {}),
    }


def project(campaign, row):
    ordinal, symbol, end, entry_key, raw, variants = row
    if not label(symbol, 64) or not timestamp(end) or not label(entry_key, 256):
        return None
    decision = object_value(raw)
    decision = decision if isinstance(decision, dict) else {}
    receipts = decision.get("receipts")
    receipts = receipts if isinstance(receipts, dict) else {}
    side = decision.get("side")
    selected = receipts.get(side) if side in ("long", "short") else None
    if not isinstance(selected, dict) or selected.get("outcome") != "PASS":
        selected, side = {}, None
    strategies = object_value(variants)
    members = [v for v in strategies if isinstance(v, dict)] if isinstance(strategies, list) else []
    rules = {v["rule_version"] for v in members if label(v.get("rule_version"), 200)}
    key = json.dumps([campaign, symbol, end, entry_key], separators=(",", ":")).encode()
    return {
        "ordinal": ordinal,
        "id": hashlib.sha256(key).hexdigest(),
        "symbol": symbol,
        "barEnd": end,
        "entryKey": entry_key,
        "entryRule": next(iter(rules)) if len(rules) == 1 else None,
        "entryReceiptId": ident(decision.get("entry_receipt_id")),
        **({"stockRoute": decision["stockRoute"]} if isinstance(decision.get("stockRoute"), dict) else {}),
        **({"paperEntries": decision["paperEntries"]} if type(decision.get("paperEntries")) is bool else {}),
        "side": side,
        "detectedAt": timestamp(selected.get("available_at")),
        "long": side_receipt(receipts.get("long")),
        "short": side_receipt(receipts.get("short")),
        "strategies": sorted({v["strategy_id"] for v in members if label(v.get("strategy_id"), 200)}),
        "referencePrice": reference_price(decision.get("reference_price") if
                                         (decision.get("stockRoute") or {}).get("source") == "bingx"
                                         else decision.get("bybit_reference_price")),
    }


def scan_page(db, campaign, cursor, backwards, floor=0):
    if backwards:
        page = db.execute(
            "SELECT rowid FROM decisions WHERE rowid BETWEEN ? AND ? ORDER BY rowid DESC LIMIT ?",
            (floor, cursor, PAGE_SIZE),
        )
    else:
        page = db.execute(
            "SELECT rowid FROM decisions WHERE rowid > ? ORDER BY rowid LIMIT ?", (cursor, PAGE_SIZE)
        )
    ids = [r[0] for r in page]
    if not ids:
        return [], 0 if backwards else cursor
    rows = db.execute(f"""
        SELECT {COLUMNS} FROM decisions NOT INDEXED
        WHERE rowid BETWEEN ? AND ? AND campaign=?
          AND CASE WHEN json_valid(original) THEN json_extract(original,'$.side') END IN ('long','short')
    """, (min(ids), max(ids), campaign))
    found = [event for row in rows if (event := project(campaign, row)) and event["side"]]
    if backwards:
        return found, ids[-1] - 1 if len(ids) == PAGE_SIZE and ids[-1] > floor else 0
    return found, ids[-1]


def latest_detections(db, campaign, source, latest, previous):
    reset = (not isinstance(previous, dict) or previous.get("projection") != PROJECTION_VERSION
             or previous["source"] != source or previous["head"] > latest)
    if reset:
        floor, before = db.execute(
            "SELECT coalesce(min(rowid),0),coalesce(max(rowid),0) FROM decisions WHERE campaign=?",
            (campaign,),
        ).fetchone()
        head = latest
    else:
        floor, before, head = previous["floor"], previous["before"], previous["head"]
    found = []
    if head < latest:
        fresh, head = scan_page(db, campaign, head, False)
        found.extend(fresh)
        if head < latest:
            newest, _ = scan_page(db, campaign, latest, True)
            found.extend(newest)
    if before:
        history, before = scan_page(db, campaign, before, True, floor)
        found.extend(history)
    unique = {event["id"]: event for event in found}
    ordered = sorted(unique.values(), key=lambda e: (e["detectedAt"] or e["barEnd"], e["ordinal"]), reverse=True)
    return {
        "status": "waiting" if before or head < latest else "ready",
        "checkpoint": {"source": source, "head": head, "before": before, "floor": floor,
                       "projection": PROJECTION_VERSION},
        "incremental": True,
        "reset": reset,
        "events": ordered[:TAPE_SIZE + 1],
    }


def archived_rows(db, campaign, view, boundary):
    # The covering campaign index can order evaluation keys before loading the large
    # original receipts. Older detections use the selected side's own recorded time.
    if view == "evaluations":
        candidates = "SELECT rowid AS n, bar_end AS stamp FROM decisions WHERE campaign=?"
    else:
        candidates = """
            SELECT rowid AS n, CASE
                WHEN json_valid(original) THEN CASE json_extract(original,'$.side')
                    WHEN 'long' THEN CASE WHEN json_extract(original,'$.receipts.long.outcome')='PASS'
                        THEN CASE WHEN json_type(original,'$.receipts.long.available_at')='integer'
                          AND json_extract(original,'$.receipts.long.available_at') BETWEEN 1 AND 8640000000000000
                          THEN json_extract(original,'$.receipts.long.available_at') ELSE bar_end END END
                    WHEN 'short' THEN CASE WHEN json_extract(original,'$.receipts.short.outcome')='PASS'
                        THEN CASE WHEN json_type(original,'$.receipts.short.available_at')='integer'
                          AND json_extract(original,'$.receipts.short.available_at') BETWEEN 1 AND 8640000000000000
                          THEN json_extract(original,'$.receipts.short.available_at') ELSE bar_end END END
                END END AS stamp FROM decisions WHERE campaign=?"""
    params = [campaign]
    condition = "stamp IS NOT NULL"
    if boundary:
        condition += " AND n<=? AND (stamp,n)<(?,?)"
        params.extend([boundary["highWater"], boundary["stamp"], boundary["ordinal"]])
    # Only the page keys must be sorted. Materialize them before the primary-key fetch.
    sql = f"""
        WITH candidates AS ({candidates}), page AS MATERIALIZED (
            SELECT stamp,n FROM candidates WHERE {condition}
            ORDER BY stamp DESC,n DESC LIMIT ?)
        SELECT d.rowid,d.symbol,d.bar_end,d.entry_key,d.original,d.variants FROM page
        JOIN decisions d ON d.rowid=page.n ORDER BY page.stamp DESC,page.n DESC
    """
    return [event for row in db.execute(sql, (*params, TAPE_SIZE + 1))
            if (event := project(campaign, row))]


def detail(db, root, live_dir, campaign, request):
    if request["campaign"] != campaign:
        return {"status": "missing"}
    row = db.execute(
        f"SELECT {COLUMNS} FROM decisions WHERE campaign=? AND symbol=? AND bar_end=? AND entry_key=?",
        (campaign, request["symbol"], request["barEnd"], request["entryKey"]),
    ).fetchone()
    event = project(campaign, row) if row else None
    if (not event or event["id"] != request["id"]
            or (request.get("receipt") is not None and event["entryReceiptId"] != request["receipt"])):
        return {"status": "missing"}
    outcomes = []
    if event["side"]:
        from execution.signal_outcomes import execution_outcomes

        outcomes = execution_outcomes(root, live_dir, db, campaign, event["symbol"], event["barEnd"],
                                     event["entryKey"], json.loads(row[4]), event["strategies"],
                                     request["venue"], request["account"])
    return {"id": event["id"], "campaignId": campaign,
            "entryReceiptId": event["entryReceiptId"], "outcomes": outcomes}


def read_page(root, previous=None, query=None, live_dir=None):
    request = query or {}
    view = request.get("view", "detected")
    monitor = root / "monitor"
    result = {"campaignId": None, "heartbeatAt": None, "events": [], "status": "waiting"}
    missing = {"status": "missing"} if view == "detail" else result
    try:
        with (monitor / "status.json").open(encoding="utf-8") as file:
            status = json.load(file)
    except FileNotFoundError:
        return missing
    if not isinstance(status, dict):
        raise ValueError("Invalid Monitor status")
    result["heartbeatAt"] = utc_stamp(status.get("heartbeat_at"))
    campaign = status.get("campaign_id")
    if campaign is None:
        return missing
    if not label(campaign, 256):
        raise ValueError("Invalid Monitor campaign")
    result["campaignId"] = campaign
    path = monitor / "signals.sqlite3"
    try:
        info = path.stat()
        source = [campaign, info.st_dev, str(info.st_ino)]
        generation = hashlib.sha256(json.dumps(source).encode()).hexdigest()
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.4)) as db:
            db.execute("PRAGMA query_only=ON")
            if view == "detail":
                # Receipts and their publications are immutable and correlated by
                # identity. Release each SELECT before waiting on the other ledger
                # so a detail lookup cannot pin the Monitor's commit lock.
                return detail(db, root, live_dir or root / "live", campaign, request)
            db.execute("BEGIN")
            latest = db.execute("SELECT coalesce(max(rowid),0) FROM decisions").fetchone()[0]
            boundary = request.get("before")
            if boundary and (boundary["generation"] != generation or boundary["highWater"] > latest):
                return {**result, "status": "ready", "cursorExpired": True}
            high_water = boundary["highWater"] if boundary else latest
            result["highWater"] = high_water
            if view == "detected" and not boundary:
                result.update(latest_detections(db, campaign, source, latest, previous))
            else:
                checkpoint = {"source": source, "head": high_water, "projection": PROJECTION_VERSION}
                result["checkpoint"] = checkpoint
                result["status"] = "ready"
                if checkpoint == previous:
                    result["unchanged"] = True
                else:
                    result["events"] = archived_rows(db, campaign, view, boundary)
            result["generation"] = generation
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError):
        result["status"] = "unavailable"
    return result


if __name__ == "__main__":
    try:
        request = json.loads(sys.stdin.read())
        print(json.dumps(read_page(Path(sys.argv[1]), request.get("checkpoint"), request,
                                   Path(sys.argv[2])), separators=(",", ":")))
    except (ValueError, OSError, TypeError):
        sys.exit(1)
