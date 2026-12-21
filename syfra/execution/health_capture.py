"""Account-bound, loss-aware evidence stream. No SQL, file access or RPC in signal callbacks."""

import atexit
import functools
import gzip
import json
import os
import queue
import sqlite3
import threading
import time
from pathlib import Path

from .strategy_health import digest, encode, live_scope

DIRECTORY = Path(__file__).resolve().parents[1] / ".state" / "strategy-observe"
VERSION = "shadow.market.v2"
CAPABILITIES = {
    "bingx": ("linear-usdt", "market", "timer", "depth", "premium"),
    "bybit": ("linear-usdt", "depth"),
}
POLICY = (
    "budgetUsdt orderCapUsdt maxPositions maxSpreadBps maxBasisBps maxSlippageBps "
    "maxQuoteAgeMs maxLeverage minLeverage requireLeverage10x exactLeverage universe "
    "positionSizing splitPositionBudget reviewedMarginUsdt marginPerSlotUsdt useVenueLeverage "
    "bingxEntryMode bingxExitMode bingxEntrySpreadCapBps bybitEntryMode exitMode authorizedEntryWindowSeconds"
).split()
INSTRUMENT = (
    "symbol base tick step minQty minNotional maxQty maxMarketQty version targetLaunchTimeMs canOpen canClose"
).split()
STREAM = None
AUTO = {}
_local = threading.local()


def now():
    return time.time_ns() // 1_000_000


def fields(row, names):
    return {k: row[k] for k in names if k in row}


def book_data(book):
    if book is None:
        return None
    data = fields(book, ("time", "receivedAt", "sequence", "updateId"))
    for side in ("bids", "asks"):
        data[side] = [[str(level[0]), str(level[1])] for level in book[side][:100]]
    data["truncated"] = any(len(book[k]) > 100 for k in ("asks", "bids"))
    return data


def private_dir(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.resolve() != folder or folder.stat().st_mode & 0o077:
        raise PermissionError("Evidence directory must be private")


def write_status(path, value):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as stream:
        stream.write(encode(value))
    os.replace(tmp, path)


def database(path):
    private_dir(path.parent)
    if path.is_symlink():
        raise ValueError("Linked evidence")
    if not path.exists():
        path.touch(mode=0o600, exist_ok=False)
    db = sqlite3.connect(path, timeout=0.3)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS facts(
            ordinal INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, at INTEGER NOT NULL,
            kind TEXT NOT NULL, receipt TEXT NOT NULL, body TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS facts_time ON facts(at,ordinal);
        CREATE INDEX IF NOT EXISTS facts_kind ON facts(kind,at,ordinal);
        CREATE INDEX IF NOT EXISTS facts_receipt ON facts(receipt,ordinal);
        CREATE TABLE IF NOT EXISTS progress(key TEXT PRIMARY KEY, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS rotations(name TEXT PRIMARY KEY, first INTEGER, last INTEGER, hash TEXT);
    """)
    return db


def record(db, kind, at, body, receipt=""):
    item = dict(schema=VERSION, at=at, kind=kind, receipt=receipt, data=body)
    ident = digest(item)
    db.execute(
        "INSERT OR IGNORE INTO facts(id,at,kind,receipt,body) VALUES(?,?,?,?,?)",
        (ident, at, kind, receipt, encode(item)),
    )
    return ident


def verified(row):
    item = json.loads(row["body"])
    if (
        item["schema"] != VERSION
        or digest(item) != row["id"]
        or any(item[k] != row[k] for k in ("at", "kind", "receipt"))
    ):
        raise ValueError("Corrupt evidence")
    return item


def archived(db, path):
    for entry in db.execute("SELECT name,hash FROM rotations ORDER BY first"):
        file = path.with_suffix("." + entry["hash"] + ".jsonl.gz")
        if file.name != entry["name"] or file.is_symlink():
            raise ValueError("Invalid archive")
        with gzip.open(file, "rt", encoding="utf8") as stream:
            lines = stream.read().splitlines()
        if digest(lines) != entry["hash"]:
            raise ValueError("Archive integrity failure")
        for line in lines:
            row = json.loads(line)
            if digest(row["item"]) != row["id"] or row["item"]["schema"] != VERSION:
                raise ValueError("Corrupt archive entry")
            yield row["item"]


def rotate(db, path, before, size):
    """Only evict previously archived, verified facts. A crash before commit can replay the batch."""
    rows = db.execute("SELECT * FROM facts WHERE at<? ORDER BY ordinal LIMIT ?", (before, size)).fetchall()
    if not rows:
        return
    lines = [encode(dict(ordinal=r["ordinal"], id=r["id"], item=verified(r))) for r in rows]
    key = digest(lines)
    dest = path.with_suffix("." + key + ".jsonl.gz")
    tmp = dest.with_suffix(".part")
    with gzip.open(tmp, "wt", encoding="utf8") as out:
        out.write("\n".join(lines) + "\n")
    with gzip.open(tmp, "rt", encoding="utf8") as data:
        if digest(data.read().splitlines()) != key:
            raise ValueError("Archive mismatch")
    with tmp.open("rb") as file:
        os.fsync(file.fileno())
    os.replace(tmp, dest)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    with db:
        db.execute(
            "INSERT OR IGNORE INTO rotations VALUES(?,?,?,?)",
            (dest.name, rows[0]["ordinal"], rows[-1]["ordinal"], key),
        )
        db.executemany("DELETE FROM facts WHERE id=?", [(r["id"],) for r in rows])
    return len(rows)


class Capture:
    def __init__(self, live, key, directory=DIRECTORY, capacity=1024, retention=90, batch=256):
        self.live = str(Path(live).resolve())
        self.key = key
        self.path = directory / (key + ".market.sqlite3")
        self.status = directory / (key + ".writer.json")
        self.queue = queue.Queue(maxsize=max(1, min(capacity, 8192)))
        self.retention = max(1, retention) * 86400000
        self.batch = min(512, max(batch, 1))
        self.dropped = self.errors = self.stored = 0
        self.stop = threading.Event()
        self.clock = now
        self.thread = threading.Thread(target=self.run, daemon=True, name="shadow-writer")

    def enqueue(self, kind, body, receipt):
        try:
            self.queue.put_nowait((kind, self.clock(), body, receipt))
        except Exception:
            self.dropped += 1

    def run(self):
        db = None
        heartbeat = rotation = 0
        pending = []
        lost = 0
        try:
            while not self.stop.is_set() or pending or not self.queue.empty():
                try:
                    if db is None:
                        db = database(self.path)
                    if not pending:
                        try:
                            pending.append(self.queue.get(timeout=0.2))
                            while len(pending) < self.batch:
                                pending.append(self.queue.get_nowait())
                        except queue.Empty:
                            pass
                    total = self.dropped
                    if pending or total != lost:
                        with db:
                            if total != lost:
                                record(db, "loss", self.clock(), dict(count=total - lost))
                            for item in pending:
                                record(db, *item)
                        self.stored += len(pending)
                        pending.clear()
                        lost = total
                    t = self.clock()
                    if t >= rotation:
                        rotated = rotate(db, self.path, t - self.retention, self.batch)
                        rotation = t + (1000 if rotated else 3600000)
                    if t >= heartbeat or self.stop.is_set():
                        write_status(
                            self.status,
                            dict(
                                binding=self.key,
                                at=t,
                                dropped=self.dropped,
                                errors=self.errors,
                                stored=self.stored,
                                queued=self.queue.qsize(),
                                running=not self.stop.is_set(),
                            ),
                        )
                        heartbeat = t + 2000
                except Exception as exc:
                    self.errors += 1
                    if self.errors == 1 or self.errors % 60 == 0:
                        print("Strategy evidence unavailable", type(exc).__name__, flush=True)
                    if db:
                        db.close()
                        db = None
                    if self.stop.wait(1):
                        break
        finally:
            if db:
                db.close()

    def close(self):
        self.stop.set()
        self.thread.join(timeout=3)


def start(live):
    global STREAM
    key = os.getenv("SYFRA_EVIDENCE_BINDING", "")
    if not key or STREAM:
        return
    try:
        if len(key) != 64 or any(ch not in "0123456789abcdef" for ch in key):
            raise ValueError()
        sink = Capture(
            live,
            key,
            capacity=int(os.getenv("SYFRA_EVIDENCE_QUEUE", "1024")),
            retention=int(os.getenv("SYFRA_EVIDENCE_DAYS", "90")),
            batch=int(os.getenv("SYFRA_EVIDENCE_BATCH", "256")),
        )
        sink.thread.start()
        STREAM = sink
        atexit.register(sink.close)
    except Exception:
        print("Strategy evidence initialization failed", flush=True)


def selected():
    return getattr(_local, "sink", None) or STREAM


def stage(kind, **values):
    """Only call with named, sanitized fields. The logger never owns a trading decision."""
    try:
        if selected() and getattr(_local, "context", None):
            context = _local.context
            selected().enqueue(kind, {**context, **values}, context["receipt"])
    except Exception:
        if selected():
            selected().dropped += 1


def begin(account, seq, event):
    sink = selected()
    scope = live_scope(account)
    if digest([sink.live, scope, account["campaign"]]) != sink.key:
        return
    policy = json.loads(account["policy"])
    receipt = digest(event.get("entry_receipt_id"))
    _local.context = dict(
        scope=scope,
        campaign=account["campaign"],
        boundary=account["boundary"],
        venue=account["venue"],
        env=account["env"],
        receipt=receipt,
        seq=seq,
        bar=event.get("bar_end_ms"),
        source=event.get("signal_symbol"),
        side=event.get("side"),
        revision=digest(policy),
    )
    variants = [
        fields(
            s,
            (
                "strategy_id",
                "hold_bars",
                "rule_version",
                "enrolled_at_ms",
                "exit_mode",
                "net_gains_usdt",
                "net_losses_usdt",
            ),
        )
        for s in event.get("eligible_strategies", [])[:256]
    ]
    stage(
        "receipt",
        policy=fields(policy, POLICY),
        variants=variants,
        event=digest(event.get("side_receipt_id")),
        reference=event.get("bybit_reference_price"),
        referenceAt=event.get("bybit_reference_at_ms"),
        confirmed=event.get("confirmed_at_ms"),
        available=event.get("available_at_ms"),
        expires=event.get("valid_until_ms"),
        basis=event.get("price_basis"),
        signalVenue=event.get("signal_venue"),
    )


def traced(fn):
    @functools.wraps(fn)
    def run(db, account, seq, event, *args, **kwargs):
        if not AUTO and STREAM is None:
            return fn(db, account, seq, event, *args, **kwargs)
        try:
            sink = AUTO.get(account["id"]) or STREAM
        except (KeyError, TypeError, IndexError):
            sink = STREAM
        if sink is None:
            return fn(db, account, seq, event, *args, **kwargs)
        _local.sink = sink
        _local.context = None
        try:
            try:
                begin(account, seq, event)
            except Exception:
                selected().dropped += 1
            result = fn(db, account, seq, event, *args, **kwargs)
            stage("completed")
            return result
        except Exception as exc:
            stage("error", error=type(exc).__name__)
            raise
        finally:
            _local.context = None
            _local.sink = None

    return run


def snapshot(inst, snap, leverage, mode, expires):
    if not selected() or not getattr(_local, "context", None):
        return
    try:
        stage(
            "conditions",
            instrument=fields(inst, INSTRUMENT),
            mode=mode,
            deadline=expires,
            leverage=leverage,
            availableMargin=snap.get("available"),
            fee=snap.get("takerFee"),
            equity=snap.get("equity"),
            unit="base",
            multiplier=1,
            positions=[
                fields(p, ("symbol", "quantity", "markPrice", "side", "initialMargin"))
                for p in snap.get("positions", [])[:256]
            ],
        )
    except Exception:
        selected().dropped += 1


def books(attempt, ref, dest):
    if not selected() or not getattr(_local, "context", None):
        return
    try:
        _local.context["attempt"] = attempt
        stage("book", destination=book_data(dest), referenceBook=book_data(ref), sourceType="executor")
    except Exception:
        selected().dropped += 1
