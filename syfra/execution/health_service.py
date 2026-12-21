"""Isolated observation service. Only sidecar files are writable."""

import fcntl
import json
import os
import re
import signal
import sqlite3
import threading
import time
from collections import defaultdict
from contextlib import closing, contextmanager
from pathlib import Path

from research.account_runtime import base_root
from . import health_capture as capture, observe, strategy_health as h
from .allocation import _saved
from .campaign_runtime import sequence_offset
from .engine import active_orders, BAR, eligible, entry_expiry, ExecutionError
from .position_view import linked_positions
from .quote_retries import PENDING as QUOTE_WAITS
from .shadow_study import MODEL, EXIT_WAIT
from .store import sqlite_busy
from .venue_http import validate_book, VenueError

TERMINAL = ("policy-changed", "binding-changed", "factory-mismatch")
ERRORS = (
    OSError,
    sqlite3.Error,
    ArithmeticError,
    KeyError,
    TypeError,
    ValueError,
    IndexError,
    ExecutionError,
    VenueError,
)


def path(key, ext):
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("Invalid observation key")
    return observe.DIRECTORY / (key + "." + ext)


@contextmanager
def exclusive(key):
    capture.private_dir(observe.DIRECTORY)
    with os.fdopen(os.open(path(key, "lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def marker(key, ext, at):
    file = path(key, ext + ".json")
    if file.is_file() and not file.is_symlink():
        row = json.loads(file.read_bytes())
        if row.get("binding") == key and row["at"] <= at:
            return dict(row, age=at - row["at"])
    return {}


def progress(db):
    return h.read(db, "SELECT body FROM progress WHERE key='cursor'", ())


def save(db, meta):
    db.execute("INSERT OR REPLACE INTO progress VALUES('cursor',?)", (h.encode(meta),))


def base(src, account, snap, status, policy, limits, key, now, seq):
    """No inherited lots. Old outcomes seed Health only."""
    risk = status["risk"]
    if (
        risk["policy"] != h.DEFAULT
        or risk["reconciled"] != account["reconciled"]
        or risk.get("unassigned")
        or risk.get("reasons")
        or risk.get("divergent")
        or risk["at"] > now
    ):
        raise ValueError("Health reconciliation pending")
    if (
        snap.get("positions") != []
        or snap.get("openOrders") != []
        or active_orders(src, account["id"])
        or seq > account["cursor"]
    ):
        raise ValueError("Waiting for flat account and drained orders and signals")
    if (
        account["venue"] not in ("bingx", "bybit")
        or policy.get("positionSizing") != "margin_per_slot"
        or policy.get("exitMode")
        or policy.get(account["venue"] + "EntryMode", "ioc") not in ("market", "fok", "ioc")
    ):
        raise ValueError("Unsupported depth, sizing or exit model")
    if not limits:
        raise ValueError("Dedicated collateral unavailable")
    manual, dedicated = map(h.number, limits)
    equity, available = h.number(snap.get("equity")), h.number(snap.get("available"))
    initial = min(dedicated, h.number(policy["budgetUsdt"]), available - manual, equity - manual)
    if initial <= 0 or not policy.get("maxPositions"):
        raise ValueError("No funded capacity")
    _, ledger = linked_positions(src, account["id"], [], history_since=0)
    if ledger["divergent"]:
        raise ValueError("Ledger divergence")
    members = {m["strategy"]: m for m in status["items"] if not m.get("inactive")}
    rows = defaultdict(list)
    for r in sorted(ledger["records"], key=lambda r: (r["closedAt"] or 0, r["entryId"])):
        if r["origin"] != "monitor" or r["campaignId"] != account["campaign"]:
            continue
        if not r["closedAt"] or r["closedAt"] > now or r.get("netPnl") is None:
            raise ValueError("Unsettled inherited lot, fee or funding")
        if r["closedAt"] <= members.get(r["strategyId"], {}).get("after", 0):
            continue
        rows[r["strategyId"]].append(dict(net=r["netPnl"], fee=r["fees"], at=r["closedAt"]))
    if not members or any(m.get("ambiguous") or m.get("blocked") for m in members.values()):
        raise ValueError("Ambiguous membership")
    return dict(
        model=MODEL,
        binding=key,
        scope=h.live_scope(account),
        campaign=account["campaign"],
        venue=account["venue"],
        env=account["env"],
        at=now,
        reconciled=account["reconciled"],
        boundary=account["boundary"],
        cursor=account["cursor"],
        tape=seq,
        initial=initial,
        equity=equity,
        available=available,
        dedicated=dedicated,
        manual=manual,
        slots=policy["maxPositions"],
        fixed=policy.get("marginPerSlotUsdt"),
        cap=policy["orderCapUsdt"],
        positions=[],
        orders=[],
        fundingPending=[],
        policy=capture.fields(policy, capture.POLICY),
        revision=h.digest(policy),
        health=h.digest(h.DEFAULT),
        exit=dict(kind="timer", barMs=BAR, maxWait=EXIT_WAIT),
        members={s: m["id"] for s, m in members.items()},
        states={s: m["state"] for s, m in members.items()},
        held=[s for s, m in members.items() if m["proposed"]],
        strikes={s: m["strikes"] for s, m in members.items()},
        history={s: rr[-h.DEFAULT["window"] :] for s, rr in rows.items()},
    )


def journal(db, src, account, now, meta):
    """Track revised states, including anonymous fills and externally reduced lots."""
    ident = account["id"]
    fingerprint = [
        src.execute("SELECT count(*) FROM " + table + " WHERE account=?", (ident,)).fetchone()[0]
        for table in ("fills", "funding", "orders", "external_close_fills")
    ]
    fingerprint.append(
        h.digest([(r["client_id"], r["status"], r["filled"]) for r in active_orders(src, ident)])
    )
    if fingerprint == meta.get("journal") and now - meta["audit"] < h.DEFAULT["cadenceMs"]:
        return
    meta.update(journal=fingerprint, audit=now)

    def revision(kind, data, receipt=""):
        fingerprint = h.digest(data)
        if (
            db.execute(
                "SELECT 1 FROM facts WHERE kind=? AND receipt=? AND json_extract(body,'$.data.hash')=?",
                (kind, receipt, fingerprint),
            ).fetchone()
            is None
        ):
            capture.record(db, kind, now, dict(data, hash=fingerprint), receipt)

    for row in src.execute(
        "SELECT * FROM orders WHERE account=? AND campaign=?", (ident, account["campaign"])
    ):
        fields = capture.fields(
            dict(row), "symbol strategy bar due purpose side qty price reserved created status filled".split()
        )
        revision(
            "order",
            dict(
                fields,
                client=h.digest(row["client_id"]),
                parent=h.digest(row["parent"]) if row["parent"] else None,
                venueOrder=h.digest(row["venue_id"]) if row["venue_id"] else None,
            ),
            h.digest(row["receipt"]),
        )
    missing = 0
    for row in src.execute(
        """SELECT f.*,o.receipt, e.entry_id FROM fills f
        LEFT JOIN external_close_fills e ON e.account=f.account AND e.symbol=f.symbol AND e.fill_id=f.id
        LEFT JOIN orders o ON o.account=f.account AND o.symbol=f.symbol AND
          ((e.entry_id IS NULL AND o.venue_id=f.order_id) OR o.client_id=e.entry_id)
        WHERE f.account=? AND f.time>?""",
        (ident, account["boundary"]),
    ):
        fields = capture.fields(
            json.loads(row["payload"]), "side qty price fee feeAsset realizedPnl pnl".split()
        )
        missing += int(not row["receipt"])
        revision(
            "fill",
            dict(
                fields,
                id=h.digest(row["id"]),
                time=row["time"],
                symbol=row["symbol"],
                external=bool(row["entry_id"]),
                venueOrder=h.digest(row["order_id"]),
            ),
            h.digest(row["receipt"]) if row["receipt"] else "",
        )
    meta["unlinked"] = missing
    for row in src.execute("SELECT * FROM funding WHERE account=? AND time>?", (ident, account["boundary"])):
        fields = capture.fields(json.loads(row["payload"]), ("amount", "asset"))
        revision("settlement", dict(fields, id=h.digest(row["id"]), time=row["time"], symbol=row["symbol"]))


def candidates(db, src, tape, root, account, status, meta, now):
    from .system_market import recorded
    from diagnostics.messages import public_reason

    offset = sequence_offset(root)
    members = {m["strategy"]: m for m in status["items"] if not m.get("inactive")}
    last = meta.get("seq", offset)
    if tape.execute("SELECT coalesce(max(seq),0) FROM live_signal_events").fetchone()[0] + offset < last:
        raise ValueError("Outbox rolled back")
    pending = meta.setdefault("pending", {})
    active = meta.setdefault("active", {})
    for seq, raw in tape.execute(
        "SELECT seq,payload FROM live_signal_events WHERE seq>? ORDER BY seq LIMIT 512", (last - offset,)
    ):
        seq += offset
        event = json.loads(raw)
        meta["seq"] = seq
        if event["campaign_id"] != account["campaign"] or event["bar_end_ms"] <= account["boundary"]:
            continue
        when = event["available_at_ms"]
        bar = event["bar_end_ms"]
        receipt = h.digest(event["entry_receipt_id"])
        data = dict(
            receipt=receipt,
            seq=seq,
            available=when,
            source=event["signal_symbol"],
            bar=bar,
            reference=event.get("bybit_reference_price"),
            confirmed=event.get("confirmed_at_ms"),
            side=event["side"],
            variants=[s["strategy_id"] for s in event["eligible_strategies"]],
        )
        pending[str(seq)] = receipt
        try:
            spec = eligible(event, account, when)
            sid = spec["strategy_id"]
            member = members[sid]
            due = bar + spec["hold_bars"] * BAR if spec.get("hold_bars") else None
            data.update(
                symbol=member["symbol"],
                strategy=sid,
                identity=member["id"],
                expires=entry_expiry(event),
                due=due,
            )
            if member["ref"]["source"] != data["source"] or member.get("ambiguous"):
                raise ValueError("Uncertain symbol")
            if due and now <= due + EXIT_WAIT and len(active) < 128 and meta.get("passive"):
                active[receipt] = dict(
                    symbol=data["symbol"], due=due, expires=data["expires"], available=when
                )
        except (ExecutionError, KeyError, ValueError, TypeError):
            data["missing"] = "Unverified eligibility"
        try:
            data["candle"] = [
                r[:6] for r in recorded(root, data["source"], BAR // 60000, bar - BAR, bar, when)
            ]
        except ERRORS:
            data["candle"] = None
        capture.record(db, "signal", now, data, receipt)
    for seq, receipt in list(pending.items()):
        if int(seq) > account["cursor"]:
            continue
        row = src.execute(
            "SELECT * FROM decisions WHERE account=? AND seq=?", (account["id"], int(seq))
        ).fetchone()
        if row and h.digest(row["receipt"]) == receipt:
            reason = row["reason"]
            if reason in ("entry reserved", *QUOTE_WAITS):
                continue
            category = (
                "spread"
                if "spread exceeds" in reason
                else "depth"
                if "Insufficient depth" in reason
                else "expired"
                if "expired" in reason
                else "capacity"
                if ("position count or bar already reserved" in reason or "nova vaga" in reason)
                else "minimum"
                if "below venue minimum" in reason
                else "dispatched"
                if reason == "entry dispatched"
                else "unverified"
            )
            capture.record(
                db,
                "decision",
                now,
                dict(
                    at=row["time"],
                    seq=int(seq),
                    category=category,
                    outcome=public_reason(reason, "See execution ledger"),
                ),
                receipt,
            )
            del pending[seq]
    return meta.get("seq", 0)


def sample(root, live, target, key, now, native, passive, segment=False):
    from .engine import account_for

    with (
        closing(observe.query(live / "execution.sqlite3")) as src,
        closing(observe.query(root / "monitor/signals.sqlite3")) as tape,
    ):
        account = account_for(src, target["accountId"])
        if (
            not account
            or observe.binding(live, account) != key
            or (account["venue"], account["env"]) != (target["venue"], target["environment"])
        ):
            return "binding-changed"
        snap = json.loads(account["snapshot"])
        if snap.get("accountId") != account["uid"]:
            return "binding-changed"
        if not account["reconciled"] or not 0 <= now - account["reconciled"] <= h.DEFAULT["maxAgeMs"]:
            return "stale"
        status = (
            h.report(src, h.live_scope(account), now, account["campaign"])
            if native
            else observe.read_status(live, account, now)
        )
        if native:
            factory = root / "factory.json"
            campaign, _, approved = h.factory_rows(factory, factory.stat().st_mtime_ns)
            if not approved or campaign != account["campaign"]:
                return "factory-mismatch"
        if native and h.policy(src, (h.live_scope(account), account["campaign"])) != h.DEFAULT:
            return "policy-changed"
        if not status:
            return "stale"
        if status["risk"]["policy"] != h.DEFAULT:
            return "policy-changed"
        limits = _saved(src, account)
        policy = json.loads(account["policy"] or "{}")
        revision = h.digest([policy, list(limits) if limits else None, account["boundary"]])
        with closing(capture.database(path(key, "study.sqlite3"))) as db, db:
            meta = progress(db)
            if now < meta.get("at", 0):
                return "stale"
            meta.setdefault("started", now)
            meta.update(
                at=now, passive=passive, mode="native" if native else "isolated", cursor=account["cursor"]
            )
            roster = {
                m["strategy"]: m["id"]
                for m in status["items"]
                if not m.get("inactive")
                and not m.get("ambiguous")
                and not m["full"]["count"]
                and not m.get("proposed")
            }
            if h.digest(roster) != meta.get("roster"):
                capture.record(db, "membership", now, dict(warming=roster))
                meta["roster"] = h.digest(roster)
            seq = candidates(db, src, tape, root, account, status, meta, now)
            if meta.get("reconciled") != account["reconciled"]:
                meta["reconciled"] = account["reconciled"]
                capture.record(
                    db,
                    "equity",
                    now,
                    dict(
                        at=account["reconciled"],
                        equity=snap["equity"],
                        available=snap.get("available"),
                        dedicated=limits["monitor"] if limits else None,
                        exposure=h.positions_sample(snap["positions"]),
                    ),
                )
                nominal = meta.setdefault("nominal", dict(since=account["reconciled"]))
                value = h.number(snap["equity"])
                peak = max(value, h.number(nominal.get("peak", value)))
                dd = 100 * (peak - value) / peak if peak > 0 else None
                nominal.update(
                    nominal=value,
                    through=account["reconciled"],
                    peak=peak,
                    dd=dd,
                    maxDD=max(h.number(nominal.get("maxDD")) or h.ZERO, dd) if dd is not None else None,
                )
                meta["dedicated"] = limits["monitor"] if limits else None
                journal(db, src, account, now, meta)
            if revision != meta.get("revision") or segment:
                capture.record(
                    db,
                    "segment",
                    now,
                    dict(
                        revision=revision,
                        previous=meta.get("base"),
                        reason="gap" if segment else "configuration",
                        policy=capture.fields(policy, capture.POLICY),
                        allocation=list(limits) if limits else None,
                    ),
                )
                meta.update(revision=revision, base=None)
            if not meta["base"]:
                writer = marker(key, "writer", now)
                meta["issue"] = "Waiting for active destination writer and passive coverage"
                if (
                    passive
                    and writer.get("running")
                    and writer["age"] < 10000
                    and not writer.get("queued")
                    and not meta["active"]
                ):
                    try:
                        if tape.execute(
                            "SELECT 1 FROM live_signal_events WHERE seq>? LIMIT 1",
                            (max(0, seq - sequence_offset(root)),),
                        ).fetchone():
                            raise ValueError("Waiting for outbox catch-up")
                        start = base(src, account, snap, status, policy, limits, key, now, seq)
                        meta["base"] = capture.record(db, "base", now, start)
                        meta["issue"] = None
                    except ValueError as exc:
                        meta["issue"] = str(exc)
            save(db, meta)
    return "native-sidecar" if native else "observing"


def bybit_public(fetch, env, symbol, route, params):
    """Map the destination public feed only. Never infer a settlement mark from LAST."""
    endpoint = {"depth": "orderbook", "premiumIndex": "tickers", "fundingRate": "funding/history"}[route]
    raw = fetch("bybit", env, "/v5/market/" + endpoint, category="linear", symbol=symbol, **params)
    if route == "depth":
        if raw["s"] != symbol:
            raise ValueError("Instrument mismatch")
        return dict(symbol=symbol, bids=raw["b"], asks=raw["a"], T=raw["ts"], lastUpdateId=raw.get("u"))
    if raw["category"] != "linear" or any(r["symbol"] != symbol for r in raw["list"]):
        raise ValueError("Instrument mismatch")
    if route == "premiumIndex":
        ticker, = raw["list"]
        return dict(ticker, time=raw["_responseTime"])
    return [dict(r, fundingTime=int(r["fundingRateTimestamp"])) for r in raw["list"]]


def passive_tick(key, env, clock=capture.now, fetch=None, *, venue="bingx"):
    """One public call per tick, never in an operational transaction. Timer exits take priority."""
    from .system_market import public

    fetch = fetch or public
    with closing(capture.database(path(key, "study.sqlite3"))) as db:
        meta = progress(db)
        active = meta.get("active", {})
        now = clock()
        todo = []
        for rid, row in list(active.items()):
            if now > row["due"] + EXIT_WAIT or row.get("closed"):
                del active[rid]
                continue
            if now < row["available"]:
                continue
            if now >= row["due"]:
                todo.append((0, row["due"], rid, "exit"))
            elif now < row["expires"] and not row.get("entry"):
                todo.append((1, row["expires"], rid, "entry"))
            elif row.get("mark") and not row.get("audited") and now - row.get("retry", -5000) >= 5000:
                todo.append((2, row["available"], rid, "horizon"))
            elif row.get("nextFunding") and row["nextFunding"] <= now and now - row.get("retry", 0) >= 5000:
                todo.append((2, row["nextFunding"], rid, "funding"))
            elif not row.get("mark") or now - row["mark"] >= 30000:
                todo.append((3, row.get("mark", 0), rid, "mark"))
        if todo:
            _, _, rid, kind = min(todo)
            row = active[rid]
            symbol = row["symbol"]

            def get(route, **params):
                if venue == "bybit":
                    return bybit_public(fetch, env, symbol, route, params)
                if venue != "bingx":
                    raise ValueError("Unsupported destination")
                return fetch("bingx", env, "/openApi/swap/v2/quote/" + route, symbol=symbol, **params)

            try:
                if kind in ("entry", "exit"):
                    raw = get("depth", limit=50)
                    t = clock()
                    if raw.get("symbol", symbol) != symbol:
                        raise ValueError("Instrument mismatch")
                    book = validate_book(raw["bids"], raw["asks"], raw["T"], t)
                    if not (row["available"] if kind == "entry" else row["due"]) <= book["time"] <= t:
                        raise ValueError("Book outside window")
                    data = dict(book=capture.book_data(book), sequence=raw.get("lastUpdateId"))
                    row["entry" if kind == "entry" else "closed"] = t
                elif kind == "mark":
                    raw = get("premiumIndex")
                    t = clock()
                    if raw["symbol"] != symbol or not t < int(raw["nextFundingTime"]):
                        raise ValueError("Missing settlement horizon")
                    data = dict(
                        mark=h.number(raw["markPrice"]),
                        time=int(raw["time"]),
                        nextFunding=int(raw["nextFundingTime"]),
                    )
                    if not 0 <= t - data["time"] <= 10000 or not data["mark"] or data["mark"] <= 0:
                        raise ValueError("Stale mark")
                    row.update(mark=t, nextFunding=data["nextFunding"])
                elif kind == "horizon":
                    row["retry"] = now
                    raw = get("fundingRate", startTime=row["available"], endTime=row["mark"], limit=10)
                    t = clock()
                    if not isinstance(raw, list) or len(raw) >= 10 or any(r["symbol"] != symbol for r in raw):
                        raise ValueError("Insufficient initial funding coverage")
                    data = dict(
                        start=row["available"],
                        end=row["mark"],
                        settlements=[
                            dict(
                                time=int(r["fundingTime"]),
                                mark=h.number(r.get("markPrice")),
                                rate=h.number(r["fundingRate"]),
                            )
                            for r in raw
                        ],
                    )
                    row["audited"] = True
                else:
                    due = row["nextFunding"]
                    row["retry"] = now
                    raw = get("fundingRate", startTime=due, endTime=now, limit=10)
                    t = clock()
                    (item,) = [r for r in raw if int(r["fundingTime"]) == due and r.get("symbol") == symbol]
                    data = dict(
                        time=due, mark=h.number(item.get("markPrice")), rate=h.number(item["fundingRate"])
                    )
                    if data["mark"] is None:
                        raise ValueError("Missing settlement mark")
                    row.update(nextFunding=None, mark=None)
                capture.record(db, "passive-" + kind, t, dict(data, symbol=symbol, requested=now), rid)
            except ERRORS as exc:
                meta["passiveErrors"] = meta.get("passiveErrors", 0) + 1
                capture.record(db, "passive-error", clock(), dict(kind=kind, error=type(exc).__name__), rid)
        with db:
            save(db, meta)


def cycle(root, live, target, key, passive, segment=False):
    for retry in range(3):
        try:
            now = capture.now()
            state = observe.collect(root, live, target, key, now)
            if state == "paused":
                gate = base_root(root) / "syfra-power.json"
                return (
                    "paused"
                    if gate.exists() and json.loads(gate.read_bytes()).get("phase") != "on"
                    else "missing-heartbeat"
                )
            if state not in ("current", "observing", "native"):
                return state
            return sample(root, live, target, key, now, state == "native", passive, segment)
        except sqlite3.Error as exc:
            if retry == 2 or not sqlite_busy(exc):
                raise
            time.sleep(0.05 * (retry + 1))


def watch(args, target):
    root, live, key = args.runtime.resolve(), args.live.resolve(), args.binding
    if legacy_running(key):
        print("Existing observer session", flush=True)
        return 0
    stop = threading.Event()
    with exclusive(key):
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.set())
        previous = None
        errors = 0
        next_poll = 0
        segment = args.new_segment
        while not stop.is_set():
            try:
                if time.monotonic() >= next_poll:
                    state = cycle(root, live, target, key, args.passive, segment)
                    if state in ("observing", "native-sidecar"):
                        segment = False
                    next_poll = time.monotonic() + 2
                if state in ("observing", "native-sidecar") and args.passive:
                    passive_tick(key, target["environment"], venue=target["venue"])
            except ERRORS as exc:
                state = "unavailable-" + getattr(exc, "sqlite_errorname", type(exc).__name__)
                errors += 1
                next_poll = 0
            data = dict(
                binding=key,
                at=capture.now(),
                state=state,
                errors=errors,
                passive=args.passive,
                authorization="none",
            )
            capture.write_status(path(key, "service.json"), data)
            if previous != state:
                print(
                    h.encode(dict(at=data["at"], state=state, errors=errors, authorization="none")),
                    flush=True,
                )
                previous = state
            if args.service and state == "paused":
                gate = base_root(root) / "syfra-power.json"
                if gate.exists() and json.loads(gate.read_bytes()).get("phase") == "off":
                    return 0
            if state in TERMINAL:
                return 0
            if not args.watch:
                return 0 if state in ("observing", "native-sidecar") else 2
            stop.wait(1 if state in ("observing", "native-sidecar") else 5)
        capture.write_status(path(key, "service.json"), dict(binding=key, at=capture.now(), state="stopped"))
    return 0


def legacy_running(key):
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if proc.name == str(os.getpid()) or proc.stat().st_uid != os.getuid():
                continue
            args = (proc / "cmdline").read_bytes().split(b"\0")
            if b"execution.observe" in args and key.encode() in args and b"--watch" in args:
                return True
        except OSError:
            continue
    return False


def enroll(args, target):
    from research.account_runtime import runtime_root

    root, live, key = args.runtime.resolve(), args.live.resolve(), args.binding
    if root != runtime_root(base_root(root), target, live=live):
        raise ValueError("Unverified runtime")
    with closing(observe.query(live / "execution.sqlite3")) as src:
        account = src.execute(
            "SELECT * FROM accounts WHERE id=? AND venue=? AND env=?",
            (target["accountId"], target["venue"], target["environment"]),
        ).fetchone()
        if not account or not account["campaign"] or observe.binding(live, account) != key:
            raise ValueError("Unverified account")
        src.execute("SELECT heartbeat FROM account_runtime_worker").fetchone()
    with closing(observe.query(root / "monitor/signals.sqlite3")) as tape:
        tape.execute("SELECT max(seq) FROM live_signal_events").fetchone()
    legacy = legacy_running(key)
    print(h.encode(dict(readable=True, legacy=legacy, policy=h.digest(h.DEFAULT), authorization="none")))
    if args.install:
        if legacy:
            raise ValueError("Finish session handoff first")
        with exclusive(key):
            capture.write_status(
                path(key, "enabled"), dict(runtime=str(root), live=str(live), target=args.target)
            )
    return 0


def follow(root, live, target, key, retire):
    """Automatic read-only companion for a single enrolled account in the running worker."""
    ident = target["accountId"]
    if path(key, "enabled").exists() or legacy_running(key):
        return
    with exclusive(key):
        sink = capture.Capture(
            live, key, directory=observe.DIRECTORY,
            capacity=int(os.getenv("SYFRA_EVIDENCE_QUEUE", "1024")),
            retention=int(os.getenv("SYFRA_EVIDENCE_DAYS", "90")),
            batch=int(os.getenv("SYFRA_EVIDENCE_BATCH", "256")),
        )
        sink.thread.start()
        capture.AUTO[ident] = sink
        errors = 0
        try:
            while not retire.is_set():
                try:
                    state = cycle(root, live, target, key, True)
                    if state in ("observing", "native-sidecar") and not retire.is_set():
                        passive_tick(key, target["environment"], venue=target["venue"])
                except ERRORS as exc:
                    state = "unavailable-" + type(exc).__name__
                    errors += 1
                capture.write_status(path(key, "service.json"), dict(
                    binding=key, at=capture.now(), state=state, errors=errors,
                    passive=True, authorization="none"))
                if state in TERMINAL or state == "paused":
                    return
                retire.wait(1 if state in ("observing", "native-sidecar") else 5)
        finally:
            capture.AUTO.pop(ident, None)
            sink.close()
            capture.write_status(path(key, "service.json"), dict(binding=key, at=capture.now(), state="stopped"))


def subscriptions(base, live, *, dedicated=False):
    from research.account_runtime import runtime_root
    from .store import worker_accounts

    gate = base / "syfra-power.json"
    if gate.exists() and json.loads(gate.read_bytes()).get("phase") != "on":
        return {}
    configured = worker_accounts(live / "accounts.json", dedicated=dedicated)
    result = {}
    with closing(observe.query(live / "execution.sqlite3")) as db:
        for account in db.execute("SELECT * FROM accounts WHERE mode='live' AND campaign IS NOT NULL"):
            ident = account["id"]
            config = configured.get(ident)
            if (not config or not account["uid"] or config["venue"] != account["venue"]
                    or config["environment"] != account["env"] or not h.exists(db)
                    or h.policy(db, (h.live_scope(account), account["campaign"])) != h.DEFAULT):
                continue
            key = observe.binding(live, account)
            if path(key, "enabled").exists() or (capture.STREAM and key == capture.STREAM.key):
                continue
            target = dict(accountId=ident, venue=account["venue"], environment=account["env"])
            if dedicated:
                target["_dedicatedBybit"] = True
            root = runtime_root(base, target, live=live)
            if (root / "monitor/signals.sqlite3").is_file() and (root / "factory.json").is_file():
                result[ident] = (root, live, target, key)
    return result


def supervise(live, factory, stop, *, dedicated=False):
    """Reuse worker lifetime and the existing service lock. Explicit enrollment wins."""
    if os.getenv("SYFRA_AUTO_SHADOW") == "0":
        return
    active = {}

    def observe_one(args, event):
        try:
            follow(*args, event)
        except ERRORS:
            # Lock contention or unavailable storage cannot stop account reconciliation.
            return

    try:
        while not stop.is_set():
            try:
                desired = subscriptions(Path(factory).resolve().parent, live, dedicated=dedicated)
            except ERRORS:
                desired = {}
            for ident, (args, retire, thread) in list(active.items()):
                if desired.get(ident) != args:
                    retire.set()
                if not thread.is_alive():
                    del active[ident]
            for ident, args in desired.items():
                if ident in active:
                    continue
                retire = threading.Event()
                thread = threading.Thread(target=observe_one, args=(args, retire), daemon=True, name="syfra-observe")
                active[ident] = (args, retire, thread)
                thread.start()
            stop.wait(5)
    finally:
        for _, retire, _ in active.values():
            retire.set()
        for _, _, thread in active.values():
            thread.join(timeout=3)
