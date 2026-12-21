"""Read-only capital history for the account, independent of campaign and order processing."""

import json
import sqlite3
import sys
from bisect import bisect_right
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from . import health_capture as capture
from . import health_flows as flows
from . import strategy_health as h
from .observe import query
from .store import now_ms, open_ledger, worker_accounts
from .venue_http import VenueAPIError

STREAMS = ("futures", "deposit", "withdrawal")
SUPPORTED = {("bingx", "mainnet")}
WINDOW = 7 * h.DAY
LOOKBACK = 84 * h.DAY
INTERVAL = 60_000
MARK = 15 * INTERVAL
LIMIT = 1000
ERRORS = (OSError, sqlite3.Error, ValueError, TypeError, ArithmeticError, KeyError, IndexError, AttributeError)


def location(root, account):
    return Path(root).resolve() / "capital" / (h.live_scope(account) + ".sqlite3")


def verify_scope(db, account):
    scope = h.read(db, "SELECT body FROM progress WHERE key='scope'", ())
    if scope != {"binding": h.live_scope(account), "schema": "capital.v1"}:
        raise ValueError("Wrong account history")


def database(root, account):
    file = location(root, account)
    new = not file.exists()
    db = capture.database(file)
    try:
        if new:
            with db:
                db.execute(
                    "INSERT INTO progress VALUES('scope',?)",
                    (h.encode({"binding": h.live_scope(account), "schema": "capital.v1"}),),
                )
        verify_scope(db, account)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS marks(
                at INTEGER PRIMARY KEY, known INTEGER NOT NULL, equity TEXT NOT NULL,
                flat INTEGER NOT NULL, anchor INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS anchors ON marks(at) WHERE anchor=1;
            CREATE INDEX IF NOT EXISTS by_source ON facts(
                json_extract(body,'$.data.source'), json_extract(body,'$.data.at')) WHERE kind='flow';
        """)
        return db
    except ERRORS:
        db.close()
        raise


def history(venue, stream, first, last, stop):
    """Do not certify a saturated interval. Split inclusively, including equal timestamps."""
    pending = [(first, last)]
    result = {}
    calls = 0
    while pending:
        a, b = pending.pop()
        calls += 1
        if calls > 31 or stop.is_set():
            raise ValueError("History incomplete")
        if calls > 1 and stop.wait(0.3):
            raise ValueError("Stopping")
        rows = venue.capital_page(stream, a, b, LIMIT)
        if rows is None or len(rows) >= LIMIT:
            if a == b:
                raise ValueError("Saturated timestamp")
            mid = (a + b) // 2
            pending.extend(((mid + 1, b), (a, mid)))
            continue
        for item in rows:
            key = h.digest([stream, item["ref"]])
            item = {k: item[k] for k in ("kind", "amount", "at")}
            if not a <= item["at"] <= b or not (
                item["kind"] in ("transfer-in", "transfer-out")
                if stream == "futures"
                else item["kind"] == stream
            ):
                raise ValueError("Unexpected capital posting")
            if key in result and result[key] != item:
                raise ValueError("Conflicting identity")
            result[key] = item
    return result


def merged(ranges):
    result = []
    for a, b in sorted(ranges):
        if result and result[-1][1] + 1 >= a:
            result[-1][1] = max(result[-1][1], b)
        else:
            result.append([a, b])
    return result


def commit_page(db, account, stream, batch, first, last, known, state):
    """Append once at first discovery. Reject corrections and disappearing events atomically."""
    if known < last:
        raise ValueError("Clock moved backwards")
    binding = h.live_scope(account)
    source = account["venue"] + "." + stream
    with db:
        found = set()
        for key, item in batch.items():
            row = flows.normalize(
                dict(
                    schema="shadow.flow.v1",
                    source=source,
                    binding=binding,
                    id=key,
                    asset="USDT",
                    transfer=key if stream == "futures" else None,
                    revision=1,
                    known=known,
                    fx=1,
                    **item,
                ),
                binding,
            )
            found.add(row["id"])
            prior = db.execute("SELECT * FROM facts WHERE receipt=? AND kind='flow'", (row["id"],)).fetchone()
            if prior:
                old = capture.verified(prior)["data"]
                if any(old[k] != row[k] for k in ("at", "kind")) or h.number(old["amount"]) != row["amount"]:
                    raise ValueError("Revised capital event")
            else:
                capture.record(db, "flow", known, row, row["id"])
        missing = db.execute(
            """SELECT receipt FROM facts WHERE kind='flow' AND json_extract(body,'$.data.source')=?
               AND json_extract(body,'$.data.at') BETWEEN ? AND ?""",
            (source, first, last),
        )
        if any(r[0] not in found for r in missing):
            raise ValueError("Incomplete history")
        state = dict(state, ranges=merged(state.get("ranges", []) + [[first, last]]))
        save(db, stream, state, known)
    return state


def save(db, stream, state, known):
    # Retain the preceding cursor for a dashboard whose reconciled clock trails the worker.
    prior = h.read(db, "SELECT body FROM progress WHERE key=?", (stream,))
    previous = prior.get("current")
    if previous and previous.get("through") == state.get("through") and not state.get("issue"):
        previous = prior.get("previous")
    data = dict(current=dict(state, known=known), previous=previous)
    db.execute("INSERT OR REPLACE INTO progress VALUES(?,?)", (stream, h.encode(data)))


def cursor(db, stream, at):
    data = h.read(db, "SELECT body FROM progress WHERE key=?", (stream,))
    if data:
        for item in (data["current"], data["previous"]):
            if item and item["known"] <= at:
                return item
    return {}


def failure(exc):
    if isinstance(exc, VenueAPIError):
        return "API " + exc.code
    return "History unavailable or inconsistent"


def sample(db, account, now):
    snap = json.loads(account["snapshot"] or "{}")
    at = account["reconciled"]
    if (
        not at
        or not 0 <= now - at <= 2 * INTERVAL
        or account["error"]
        or snap.get("accountId") != account["uid"]
        or snap.get("positionFillHistoryPending")
        or snap.get("positionSnapshotMs", at) != at
        or snap.get("equity") is None
    ):
        return
    prev = db.execute("SELECT max(at) FROM marks").fetchone()[0]
    if prev and prev >= at:
        return
    equity = h.number(snap["equity"])
    flat = snap.get("positions") == [] and h.number(snap.get("unrealizedPnl")) == 0
    with db:
        db.execute(
            "INSERT INTO marks VALUES(?,?,?,?,?)",
            (at, now, str(equity), flat, prev is None or prev // MARK != at // MARK),
        )


def synchronize(root, account, config, venue_factory, stop, clock=now_ms):
    if (
        (account["venue"], account["env"]) not in SUPPORTED
        or not account["uid"]
        or (config["venue"], config["environment"], config["id"])
        != (account["venue"], account["env"], account["id"])
        or stop.is_set()
    ):
        return
    with closing(database(root, account)) as db:
        now = clock()
        try:
            venue = venue_factory(config, allow_writes=False)
            if venue.capital_identity() != account["uid"]:
                raise ValueError("Wrong account")
        except ERRORS as exc:
            with db:
                for stream in STREAMS:
                    save(db, stream, dict(cursor(db, stream, now), issue=failure(exc)), clock())
            return
        try:
            sample(db, account, now)
        except (ValueError, ArithmeticError, TypeError):
            # A malformed snapshot prevents valuation, but cannot erase a confirmed posting.
            pass
        for stream in STREAMS:
            if stop.is_set():
                return
            state = cursor(db, stream, now)
            # Always refresh the recent window. Rotate older weeks to catch late confirmations.
            first = max(1, now - WINDOW + 1)
            try:
                batch = history(venue, stream, first, now, stop)
                state = commit_page(
                    db, account, stream, batch, first, now, clock(), dict(state, through=now, issue=None)
                )
            except ERRORS as exc:
                with db:
                    save(db, stream, dict(state, issue=failure(exc)), clock())
                continue
            if stop.is_set() or now < state.get("nextScan", 0):
                continue
            floor = max(1, now - LOOKBACK + 1)
            end = min(first - 1, state.get("back", first - 1))
            if end < floor:
                end = first - 1
            if end < floor:
                continue
            start = max(floor, end - WINDOW + 1)
            try:
                batch = history(venue, stream, start, end, stop)
                commit_page(
                    db,
                    account,
                    stream,
                    batch,
                    start,
                    end,
                    clock(),
                    dict(state, back=start - 1, nextScan=now + 5 * INTERVAL, archiveIssue=None),
                )
            except ERRORS as exc:
                with db:
                    save(
                        db,
                        stream,
                        dict(state, archiveIssue=failure(exc), failedThrough=end, nextScan=now + 5 * INTERVAL),
                        clock(),
                    )


def watch(root, venue_factory, stop):
    """Run inside the existing power-controlled worker, outside ledger transactions and trading pools."""
    while not stop.is_set():
        try:
            for ident, config in worker_accounts(root / "accounts.json").items():
                if stop.is_set():
                    return
                if (config["venue"], config["environment"]) not in SUPPORTED:
                    continue
                try:
                    with closing(open_ledger(root, read_only=True)) as db:
                        account = db.execute("SELECT * FROM accounts WHERE id=?", (ident,)).fetchone()
                    if account and account["uid"]:
                        synchronize(root, account, config, venue_factory, stop, clock=now_ms)
                except Exception as exc:  # noqa: BLE001 - contain each account in this background loop
                    print("Capital sync unavailable", type(exc).__name__, file=sys.stderr, flush=True)
        except ERRORS as exc:
            print("Capital registry unavailable", type(exc).__name__, file=sys.stderr, flush=True)
        stop.wait(INTERVAL / 1000)


def valuations(db, ledger, account, transfers, until):
    """Value only an isolated, exactly balanced cash change between adjacent flat samples."""
    groups = defaultdict(list)
    for row in transfers:
        groups[row["at"]].append(row)
    if not groups:
        return
    times = sorted(groups)
    # A single range scan for all candidate valuations, even on a busy account.
    activity = sorted(
        t
        for table in ("fills", "funding")
        for (t,) in ledger.execute(
            f"SELECT time FROM {table} WHERE account=? AND time BETWEEN ? AND ?",
            (account["id"], times[0] - 2 * INTERVAL, min(until, times[-1] + 2 * INTERVAL)),
        )
    )
    for at, group in groups.items():
        before = db.execute(
            "SELECT * FROM marks WHERE at<? AND known<=? ORDER BY at DESC LIMIT 1", (at, until)
        ).fetchone()
        after = db.execute(
            "SELECT * FROM marks WHERE at>=? AND known<=? ORDER BY at LIMIT 1", (at, until)
        ).fetchone()
        if not before or not after or not before["flat"] or not after["flat"]:
            continue
        start, end = before["at"], after["at"]
        if end - start > 2 * INTERVAL or bisect_right(times, end) - bisect_right(times, start) != 1:
            continue
        delta = sum(h.number(row["usdt"]) for row in group)
        if h.number(before["equity"]) + delta != h.number(after["equity"]):
            continue
        if bisect_right(activity, end) != bisect_right(activity, start):
            continue
        for row in group:
            row.update(before=before["equity"], after=after["equity"])


def project(db, ledger, account, since, at):
    verify_scope(db, account)
    # Automatic postings are immutable. A later revision requires explicit reconciliation.
    visible = [
        capture.verified(row)["data"]
        for row in db.execute(
            """SELECT * FROM facts WHERE kind='flow' AND at BETWEEN ? AND ?
           AND json_extract(body,'$.data.at') BETWEEN ? AND ? ORDER BY json_extract(body,'$.data.at'),ordinal""",
            (since, at, since, at),
        )
    ]
    reports = {}
    for stream in STREAMS:
        state = cursor(db, stream, at)
        ranges = state.get("ranges", [])
        start, end = ranges[-1] if ranges else (None, None)
        issue = state.get("issue")
        if state.get("archiveIssue") and start:
            # A failed historical recheck cannot certify that week or invalidate
            # a separately refreshed, more recent interval.
            start = max(start, state["failedThrough"] + 1)
            if since < start:
                issue = issue or state["archiveIssue"]
        if not end:
            issue = issue or "Waiting for first statement"
        elif at - end > 3 * INTERVAL:
            issue = issue or "Stale statement"
        complete = not issue and start <= since
        selected = [r for r in visible if r["source"] == account["venue"] + "." + stream]
        reports[stream] = dict(
            since=start,
            through=end,
            issue=issue,
            complete=complete,
            count=len(selected),
            total=sum((h.number(r["usdt"]) for r in selected), h.ZERO) if complete else None,
        )
    # One point per 15-minute bucket plus the actual first and latest samples.
    points = dict(
        db.execute(
            "SELECT at,equity FROM marks WHERE anchor=1 AND at BETWEEN ? AND ? AND known<=? ORDER BY at",
            (since, at, at),
        )
    )
    for order in ("ASC", "DESC"):
        edge = db.execute(
            f"SELECT at,equity FROM marks WHERE at BETWEEN ? AND ? AND known<=? ORDER BY at {order} LIMIT 1",
            (since, at, at),
        ).fetchone()
        if edge:
            points[edge["at"]] = edge["equity"]
    series = sorted(points.items())
    result = None
    if len(series) > 1:
        transfers = [
            r for r in visible if r["kind"].startswith("transfer-") and series[0][0] < r["at"] <= series[-1][0]
        ]
        valuations(db, ledger, account, transfers, at)
        state = cursor(db, "futures", at)
        first, last = reports["futures"]["since"], reports["futures"]["through"]
        coverage = [] if state.get("issue") or not last or at - last > 3 * INTERVAL else [(first, last)]
        result = flows.statement(series, transfers, coverage)
        if at - series[-1][0] > 3 * INTERVAL:
            result["issue"] = "Stale equity samples"
            for key in ("returnPct", "adjustedDD", "adjustedPeak", "adjustedMaxDD", "unit"):
                result[key] = None
    # Keep decimal text for individual postings. No venue identifier is exposed by System.
    items = [
        dict(kind=r["kind"], at=r["at"], amount=r["amount"], known=r["known"]) for r in reversed(visible[-500:])
    ]
    return dict(streams=reports, items=items, count=len(visible), account=result), series


def attach(root, ledger, account, book):
    if (account["venue"], account["env"]) not in SUPPORTED:
        return
    from .shadow_portfolio import display

    file = location(root, account)
    try:
        if not file.is_file():
            book.capital = dict(issue="Waiting for account history worker")
            return
        if file.resolve() != file:
            raise ValueError("Unexpected history location")
        with closing(query(file)) as db:
            capital, points = project(db, ledger, account, book.since, book.at)
        book.capital = display(capital)
        book.equity = display([(t, h.number(v)) for t, v in points])
    except ERRORS:
        book.capital = dict(issue="Account history unavailable or inconsistent")
