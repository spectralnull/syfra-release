"""Keyset paging over the local journal; each response materializes at most one page."""

import base64
import json
import re

PAGE = 500
FIELDS = ("timestamp", "source", "level", "message", "code", "account", "campaign", "strategy", "symbol")
ANCHOR = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z)\|([a-f0-9]{64})")


def search_text(item):
    return " ".join(str(item[k]) for k in FIELDS if k in item).casefold()


def cursor(stamp, ident):
    return base64.urlsafe_b64encode((stamp + "|" + ident).encode()).decode().rstrip("=")


def read_events(db, unavailable=(), *, query=None):
    params, where = [], []
    query = query or {}
    if before := query.get("before"):
        if not re.fullmatch(r"[A-Za-z0-9_-]{119}", before):
            raise ValueError("Invalid diagnostic cursor")
        anchor = ANCHOR.fullmatch(base64.urlsafe_b64decode(before + "=").decode("ascii"))
        if not anchor:
            raise ValueError("Invalid diagnostic cursor")
        where.append("(stamp,id) < (?,?)")
        params.extend(anchor.groups())
    for field in ("level", "source"):
        if value := query.get(field):
            where.append(f"json_extract(payload,'$.{field}') = ? COLLATE NOCASE")
            params.append(value)
    if text := query.get("q"):
        # Search fields were added after the first schema. Older entries remain searchable
        # without a large blocking transaction to rewrite the existing journal.
        db.create_function("entry_search", 1, lambda raw: search_text(json.loads(raw)), deterministic=True)
        where.append("instr(coalesce(search_text,entry_search(payload)),?) > 0")
        params.append(text.casefold())
    sql = "SELECT stamp,id,payload FROM events"
    if where:
        sql += " WHERE " + " AND ".join(where)
    rows = db.execute(sql + " ORDER BY stamp DESC,id DESC LIMIT ?", (*params, PAGE + 1)).fetchall()
    has_older = len(rows) > PAGE
    result = {
        "entries": [json.loads(row[2]) for row in rows[:PAGE]],
        "unavailableSources": sorted(unavailable),
        "hasOlder": has_older,
    }
    if has_older:
        result["nextCursor"] = cursor(*rows[PAGE - 1][:2])
    return result
