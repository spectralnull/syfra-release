"""Observed Bybit heatmap publications from QuantInsight and replay of their original clocks."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import logging
from pathlib import Path
import sqlite3
from time import time_ns
import zlib

from quantinsight.derivatives.bybit_liquidation import (
    BYBIT_VERSION, BybitLiquidationIntelligence, METADATA_TTL_MS, STEP_MS, build_bybit_liquidation_heatmap,
)
from quantinsight.structure_flow.common import Candle, book_for, canonical_hash
from quantinsight.structure_flow.zones import HeatmapClusterSource, ZoneFrame

SUPPORTED = frozenset({"BTCUSDT", "ETHUSDT"})
LOG = logging.getLogger(__name__)


def _now():
    return (time_ns() + 999_999) // 1_000_000


def _pack(value):
    return zlib.compress(json.dumps(value, separators=(",", ":"), allow_nan=False).encode(), level=1)


def _unpack(blob):
    return json.loads(zlib.decompress(blob))


def _path(state, symbol):
    return Path(state) / "heatmaps" / (symbol + ".sqlite")


def _read(state, symbol, opened, query, params):
    if symbol not in SUPPORTED or opened < 0 or opened % STEP_MS:
        return None
    path = _path(state, symbol)
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='frames'").fetchone():
            return None
        return db.execute(query, params).fetchone()


_SELECT_FRAME = """SELECT frame FROM frames
    WHERE end_ms BETWEEN ? AND ? AND published_ms <= ?
    ORDER BY end_ms DESC, published_ms DESC, id DESC LIMIT 1"""


class HistoryHeatmaps:
    """Read many causal opening cuts from a single book's acquisition journal."""
    def __init__(self, state, symbol):
        self.state, self.symbol, self.db = Path(state), symbol, None

    def get(self, open_ms):
        if self.symbol not in SUPPORTED or open_ms < 0 or open_ms % STEP_MS:
            return None
        if self.db is None:
            path = _path(self.state,self.symbol)
            if not path.is_file():
                return None
            self.db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            if not self.db.execute("SELECT 1 FROM sqlite_master WHERE name='frames'").fetchone():
                self.close()
                return None
        row = self.db.execute(_SELECT_FRAME, (open_ms - STEP_MS,open_ms,open_ms)).fetchone()
        return _qualified(self.symbol, open_ms, row)

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None


def history(state, symbol, open_ms):
    """Return the latest eligible observed publication at this candle's opening."""
    row = _read(state, symbol, open_ms, _SELECT_FRAME, (open_ms - STEP_MS,open_ms,open_ms))
    return _qualified(symbol, open_ms, row)


def _qualified(symbol, open_ms, row):
    if not row:
        return None
    frame = ZoneFrame.from_dict(_unpack(row[0]))
    if (frame.book.symbol != symbol or frame.book.venue != "bybit" or frame.model_version != BYBIT_VERSION
            or frame.clock_kind != "observed" or frame.price_basis != "MARK" or frame.source_type != "heatmap"):
        raise ValueError("foreign observed Bybit heatmap frame")
    if not (frame.status == "valid" and frame.available_at_ms <= open_ms
            and (frame.valid_until_ms or 0) >= open_ms + STEP_MS):
        return None
    return frame


def history_mark(state, symbol, open_ms):
    """Return earliest archived public closed MARK candle with original observer clocks."""
    row = _read(state, symbol, open_ms, """SELECT mark FROM frames
        WHERE end_ms=? AND mark IS NOT NULL ORDER BY id LIMIT 1""", (open_ms + STEP_MS,))
    return Candle.from_dict(_unpack(row[0])) if row else None


def _observed_mark(capture):
    symbol, start, end = capture["symbol"], capture["start_ms"], capture["end_ms"]
    page = capture["pages"]["mark"]
    body = page["payload"]
    if (page["requested_at_ms"] < end or body.get("retCode") != 0 or int(body["time"]) < end
            or body["result"].get("symbol") != symbol or body["result"].get("category") != "linear"
            or page["params"] != {"category": "linear", "symbol": symbol, "interval": "15",
                                  "start": start, "end": end - 1, "limit": 1}):
        return None
    rows = body["result"]["list"]
    if len(rows) != 1 or int(rows[0][0]) != start:
        return None
    return Candle(book_for("bybit", symbol), 15, "MARK", start, end, *rows[0][1:5],
                  page["received_at_ms"], page["received_at_ms"], canonical_hash(page))


def _schema(db):
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS frames(
            id INTEGER PRIMARY KEY, end_ms INTEGER NOT NULL, published_ms INTEGER,
            frame BLOB NOT NULL, raw BLOB NOT NULL, mark BLOB, reason TEXT
        );
        CREATE INDEX IF NOT EXISTS heatmap_lookup ON frames(end_ms,published_ms,id);
        CREATE TABLE IF NOT EXISTS metadata(known_ms INTEGER PRIMARY KEY, packet BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS renewal(id INTEGER PRIMARY KEY CHECK(id=1), attempted_ms INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS checkpoint(
            id INTEGER PRIMARY KEY CHECK(id=1), frame_id INTEGER NOT NULL,
            model BLOB NOT NULL, zones BLOB NOT NULL, known_ms INTEGER NOT NULL
        );
    """)


def _listing(capture):
    rows = capture["pages"]["instrument"]["payload"]["result"]["list"]
    return tuple((r.get("symbolId"), r.get("launchTime")) for r in rows)


def _metadata_packet(raw):
    return {"schema_version": raw["schema_version"], "symbol": raw["symbol"],
            "pages": {k: raw["pages"][k] for k in ("instrument", "risk")}}


def _receipt_times(packet):
    stamps = [page["received_at_ms"] for page in packet["pages"].values()]
    return min(stamps), max(stamps)


def _public_capture(db, path, symbol, engine, old_raw, clock):
    now = clock()
    bootstrap = path.parent / "bootstrap" / (symbol + ".json")
    receipts = [_unpack(row[0]) for row in db.execute(
        "SELECT packet FROM metadata WHERE known_ms>=? ORDER BY known_ms DESC", (now - METADATA_TTL_MS,))]
    if old_raw:
        receipts.append(_metadata_packet(old_raw))
    elif bootstrap.is_file():
        receipts.append(_metadata_packet(json.loads(bootstrap.read_text())))
    latest = max(receipts, key=lambda p: _receipt_times(p)[1], default=None)
    if latest and latest["symbol"] != symbol:
        raise ValueError("foreign heatmap metadata")
    attempt = db.execute("SELECT attempted_ms FROM renewal WHERE id=1").fetchone()
    renew = (latest is not None and now - _receipt_times(latest)[0] >= METADATA_TTL_MS // 2
             and (not attempt or now - attempt[0] >= 3_600_000))
    if renew:
        # Fresh public client, deliberately leaving its native metadata cache empty.
        with db:
            db.execute("INSERT OR REPLACE INTO renewal VALUES(1,?)", (now,))
    elif latest:
        try:
            engine.restore_metadata(latest)
        except ValueError as error:
            LOG.warning("Archived metadata unavailable for %s: %s", symbol, error)
    try:
        raw = engine.capture(symbol[:-4])
    except Exception:
        if not renew or not engine.restore_metadata(latest):
            raise
        # A metadata endpoint outage need not interrupt the three price/OI series.
        raw = engine.capture(symbol[:-4])
    acquired = _metadata_packet(raw)
    checker = BybitLiquidationIntelligence(clock_ms=clock)
    for packet in (latest, acquired):
        if packet is None:
            continue
        try:
            valid = checker.restore_metadata(packet)
        except ValueError:
            valid = False
        if not valid:
            continue
        with db:
            db.execute("INSERT OR IGNORE INTO metadata VALUES(?,?)", (_receipt_times(packet)[1], _pack(packet)))
    # A new first tier can be observed midway through a candle. Keep the older,
    # still valid pair for that candle and switch only after the new publication.
    at = clock()
    for blob, in db.execute("SELECT packet FROM metadata WHERE known_ms<=? AND known_ms>=? ORDER BY known_ms DESC",
                            (raw["start_ms"], at - METADATA_TTL_MS)):
        packet = _unpack(blob)
        if (_listing(packet) == _listing(acquired)
                and at - _receipt_times(packet)[0] < METADATA_TTL_MS):
            raw = dict(raw, pages={**raw["pages"], **packet["pages"]})
            break
    return raw


def _observe(state, symbol, *, engine=None, clock=_now):
    """Keep the original public envelopes and inventory checkpoint; one writer per book."""
    path = _path(state, symbol)
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = engine or BybitLiquidationIntelligence(clock_ms=clock)
    with closing(sqlite3.connect(path, timeout=5)) as db:
        _schema(db)
        # If a process died between its data commit and post-commit acknowledgement,
        # make that frame observable only now, never at a guessed earlier time.
        with db:
            db.execute("UPDATE frames SET published_ms=? WHERE published_ms IS NULL", (clock(),))
        prior = db.execute("""SELECT c.model, c.zones, c.known_ms, f.raw, f.end_ms, f.reason
                              FROM checkpoint c JOIN frames f ON f.id=c.frame_id WHERE c.id=1""").fetchone()
        previous = checkpoint = old_raw = None
        known = clock()
        if prior:
            known = prior[2]
            if prior[4] == clock() // STEP_MS * STEP_MS and prior[5] != "missing_aligned_trade_mark_or_oi":
                return prior[4], prior[5]
            previous, checkpoint, old_raw = _unpack(prior[0]), _unpack(prior[1]), _unpack(prior[3])
        capture = _public_capture(db, path, symbol, engine, old_raw, clock)
        if old_raw and _listing(old_raw) != _listing(capture):
            previous = checkpoint = None
            known = clock()
        source = HeatmapClusterSource(book_for("bybit", symbol), known_at_ms=known)
        if checkpoint is not None:
            source.restore(checkpoint)
        model = build_bybit_liquidation_heatmap(capture, available_at_ms=clock(), previous_state=previous)
        # A full native inventory ends this segment. The next state starts at a
        # measured OI baseline; the old inventory must not be read as current.
        if model.get("model_quality", {}).get("reason") == "sparse_inventory_capacity":
            known = clock()
            source = HeatmapClusterSource(book_for("bybit", symbol), known_at_ms=known)
            model = build_bybit_liquidation_heatmap(capture, available_at_ms=clock())
        frame = source.observe(model, received_at_ms=clock())
        mark = _observed_mark(capture)
        reason = model.get("model_quality", {}).get("reason") or (frame.reasons[0] if frame.reasons else None)
        with db:
            cursor = db.execute("""INSERT INTO frames(end_ms,frame,raw,mark,reason) VALUES(?,?,?,?,?)""",
                                (capture["end_ms"], _pack(frame.to_dict()), _pack(capture),
                                 _pack(mark.to_dict()) if mark else None, reason))
            frame_id = cursor.lastrowid
            db.execute("INSERT OR REPLACE INTO checkpoint VALUES(1,?,?,?,?)",
                       (frame_id, _pack(model["model_state"]), _pack(source.checkpoint()), known))
        with db:
            db.execute("UPDATE frames SET published_ms=? WHERE id=?", (clock(), frame_id))
        return capture["end_ms"], reason


class LiveHeatmaps:
    """The paper process records the two homologated books even before its first approval."""
    def __init__(self, state):
        self.state = Path(state)
        self.pool = ThreadPoolExecutor(max_workers=len(SUPPORTED), thread_name_prefix="qi-heatmap")
        self.jobs, self.next_poll = {}, {}

    def prepare(self, symbols, upcoming_open_ms):
        now = _now()
        for symbol in sorted(SUPPORTED):
            job = self.jobs.get(symbol)
            if job is not None:
                if not job.done():
                    continue
                del self.jobs[symbol]
                try:
                    end, reason = job.result()
                    self.next_poll[symbol] = (min(end + STEP_MS, now + 20_000)
                                              if reason == "missing_aligned_trade_mark_or_oi" else end + STEP_MS)
                except Exception:
                    LOG.exception("QuantInsight heatmap capture failed for %s", symbol)
                    self.next_poll[symbol] = now + 20_000
            if now >= self.next_poll.get(symbol, 0):
                self.jobs[symbol] = self.pool.submit(_observe, self.state, symbol)

    def get(self, symbol, open_ms):
        return history(self.state, symbol, open_ms)

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)
