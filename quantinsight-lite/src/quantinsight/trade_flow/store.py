"""Opt-in, single-writer SQLite journal for exchange trade flow by book.

Times are integer UTC milliseconds. A search cursor measures traversal; only a
fully reconciled range supplies coverage evidence. Each write is transactional.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from itertools import groupby, islice
import json
import sqlite3
from pathlib import Path
from time import time_ns
from typing import Iterable

from .domain import Bucket, Execution, Instrument, MAX_BUCKET_RECORDS, Witness, build_bucket

MINUTE = 60_000
_SCHEMA = (
    """CREATE TABLE state(
      book TEXT PRIMARY KEY, last_id INTEGER, last_event_ms INTEGER, last_write INTEGER,
      floor INTEGER NOT NULL DEFAULT 0, sealed_id_upper INTEGER, anchor INTEGER, cursor INTEGER,
      last_publication INTEGER NOT NULL DEFAULT 0,
      inserted INTEGER NOT NULL DEFAULT 0, duplicates INTEGER NOT NULL DEFAULT 0,
      late INTEGER NOT NULL DEFAULT 0, expired INTEGER NOT NULL DEFAULT 0,
      conflicts INTEGER NOT NULL DEFAULT 0, overload INTEGER NOT NULL DEFAULT 0,
      revisions INTEGER NOT NULL DEFAULT 0, event_count INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE events(book TEXT NOT NULL, id INTEGER NOT NULL, ts INTEGER NOT NULL,
       payload TEXT NOT NULL, details TEXT, PRIMARY KEY(book,id)) WITHOUT ROWID""",
    "CREATE INDEX event_time ON events(book,ts,id)",
    """CREATE TABLE heads(book TEXT NOT NULL, start INTEGER NOT NULL, revision INTEGER NOT NULL,
       finalized INTEGER NOT NULL, sealed_ids TEXT, sealed_min INTEGER, sealed_max INTEGER, sealed_digest TEXT,
       PRIMARY KEY(book,start)) WITHOUT ROWID""",
    "CREATE INDEX sealed_ids_search ON heads(book,sealed_max) WHERE sealed_max IS NOT NULL",
    "CREATE INDEX awaiting_seal ON heads(book,start) WHERE sealed_ids IS NULL",
    "CREATE INDEX unfinished ON heads(book,finalized,start)",
    """CREATE TABLE versions(book TEXT NOT NULL, start INTEGER NOT NULL, revision INTEGER NOT NULL,
       published INTEGER, declared INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(book,start,revision)) WITHOUT ROWID""",
    "CREATE INDEX pending_publication ON versions(book) WHERE published IS NULL",
    """CREATE TABLE coverage(book TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL,
       PRIMARY KEY(book,start)) WITHOUT ROWID""",
    """CREATE TABLE gaps(id INTEGER PRIMARY KEY, book TEXT NOT NULL, start INTEGER NOT NULL,
       end INTEGER NOT NULL, reason TEXT NOT NULL, published INTEGER NOT NULL)""",
    "CREATE INDEX missing ON gaps(book,start,end)",
    """CREATE TABLE archived_gaps(id INTEGER PRIMARY KEY, book TEXT NOT NULL, start INTEGER NOT NULL,
       end INTEGER NOT NULL, reason TEXT NOT NULL, published INTEGER NOT NULL)""",
    "CREATE INDEX permanent_gap_start ON archived_gaps(book,start,end)",
)


# The first group at a timestamp has no tie marker. Later groups acquire an
# ordinal at commit. Select precisely the new acknowledgements inside (old,new].
_CHANGED_VERSIONS = """
    FROM versions v LEFT JOIN publication_ties t
      ON t.book=v.book AND t.start=v.start AND t.revision=v.revision
    WHERE v.book=:book AND v.published BETWEEN :lower AND :upper
      AND v.start>=:left AND v.start<:end
      AND (v.published>:lower OR :prior_count=0 OR t.ordinal>:prior_count)
      AND (v.published<:upper OR t.ordinal IS NULL OR t.ordinal<=:count)"""


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _db_id(value):
    # BLOB avoids SQLite INTEGER affinity coercing distinct textual IDs like 001 and 1.
    return value.encode("utf-8") if isinstance(value, str) else value


def _native_id(value):
    return value.decode("utf-8") if isinstance(value, bytes) else value


def _fixed(value):
    amount = Decimal(value)
    if not amount:
        return "0"
    number = format(amount, "f")
    return number.rstrip("0").rstrip(".") if "." in number else number


def _sealed_digest(records):
    """Commit to the economics and reconciliation details, in (T,id) order.

    Timestamp of receipt, origin and decimal presentation may differ on replay.
    Per-minute digests add constant archive space after raw journal expiry.
    """
    digest = sha256()
    for row in records:
        fx = row["conversion"]
        if fx is not None:
            fx = {**fx, "rate": _fixed(fx["rate"])}
        normal = row["normal_quantity_base"]
        fields = [row["native_id"], row["event_time_ms"], row["side"], _fixed(row["price"]),
                  _fixed(row["quantity_base"]), fx, row["flags"], row["first_trade_id"], row["last_trade_id"],
                  row["underlying_count"], None if normal is None else _fixed(normal)]
        if row["methodology"] != "binance.agg_trade_flow.v1":
            fields.extend((row["precision"], row["event_time_ns"], row["metadata_version"], row["native_unit"]))
        digest.update((_json(fields) + "\n").encode("utf-8"))
    return digest.hexdigest()


def _ms(value: int) -> int:
    if type(value) is not int or not 0 <= value < 2**63 - MINUTE:
        raise ValueError("expected non-negative integer Unix milliseconds")
    return value


def _range(start, end):
    if _ms(end) <= _ms(start):
        raise ValueError("expected a nonempty half-open interval")


def _publication_key(cursor: tuple[int, int]) -> tuple[int, int]:
    if not isinstance(cursor, tuple) or len(cursor) != 2 or type(cursor[1]) is not int or not 0 < cursor[1] < 2**63:
        raise ValueError("expected (publication Unix ms, positive revision count) cursor")
    return _ms(cursor[0]), cursor[1]


@dataclass(frozen=True)
class Gap:
    start_ms: int
    end_ms: int
    reason: str
    available_at_ms: int


class GapHistory:
    """Lazy disjoint intervals, including archived permanent evidence. Bound memory while reading."""

    def __init__(self, connection, book):
        self._db = connection
        self._book = book

    def __iter__(self):
        # One SQLite statement pins a consistent snapshot. Closing edges sort
        # before opening edges at the same timestamp for half-open intervals.
        edges = self._db.execute("""
            SELECT start AS edge,0 AS permanent,1 AS opening,reason,published FROM gaps WHERE book=:book
            UNION ALL SELECT end,0,0,reason,published FROM gaps WHERE book=:book
            UNION ALL SELECT start,1,1,reason,published FROM archived_gaps WHERE book=:book
            UNION ALL SELECT end,1,0,reason,published FROM archived_gaps WHERE book=:book
            ORDER BY edge, opening""", {"book": self._book})
        active = {}
        previous = None
        for edge, group in groupby(edges, key=lambda row: row["edge"]):
            label = active.get(1) or active.get(0)
            if label is not None:
                yield Gap(previous, edge, *label)
            for row in group:
                if row["opening"]:
                    active[row["permanent"]] = (row["reason"], row["published"])
                else:
                    active.pop(row["permanent"], None)
            previous = edge

    def __len__(self):
        return sum(1 for _ in self)

    def __bool__(self):
        return next(iter(self), None) is not None

    def __getitem__(self, index):
        if index < 0:
            index += len(self)
        result = next(islice(self, max(index, 0), None), None) if index >= 0 else None
        if result is None:
            raise IndexError(index)
        return result


@dataclass(frozen=True)
class Checkpoint:
    last_id: int | str
    last_event_ms: int
    available_at_ms: int


@dataclass
class WriteResult:
    inserted: int = 0
    duplicates: int = 0
    late: int = 0
    revisions: int = 0
    expired: int = 0
    conflicts: int = 0
    overload: int = 0


class MissingPublicationHistory(ValueError):
    """A recognized Trade Flow journal predates the publication positions required for exact replay."""


class SQLiteFlowStore:
    """Local durable archive. Construct explicitly, then close or use with.

    Retention expires whole UTC minutes. Immutable minute summaries outlive
    ticks. Within retention a changed minute is recalculated in event order.
    """

    def __init__(self, path, *, retention_ms=86_400_000, reorder_ms=3_000,
                 max_journal_events=1_000_000, max_batch=1000, max_bucket_events=30_000,
                 max_pending_gaps=256, max_coverage_minutes=120, max_coverage_ranges=2048,
                 commit_hook=None, clock_ms=lambda: time_ns() // 1_000_000, read_only=False, immutable=False):
        for value in (retention_ms,max_journal_events,max_batch,max_bucket_events,
                      max_pending_gaps,max_coverage_minutes,max_coverage_ranges):
            if type(value) is not int or value <= 0:
                raise ValueError("store capacities must be positive integers")
        if type(reorder_ms) is not int or reorder_ms < 0 or retention_ms < MINUTE + reorder_ms:
            raise ValueError("retention must include a full minute and reordering window")
        self.retention_ms, self.reorder_ms = retention_ms, reorder_ms
        self.max_journal_events, self.max_batch = max_journal_events, max_batch
        self.max_bucket_events = min(max_bucket_events, max_journal_events, MAX_BUCKET_RECORDS)
        self.max_pending_gaps, self.max_coverage_minutes = max_pending_gaps, max_coverage_minutes
        self.max_coverage_ranges = max_coverage_ranges
        self._commit_hook = commit_hook
        self._clock_ms = clock_ms
        self._has_publications = False
        if type(read_only) is not bool or type(immutable) is not bool or (immutable and not read_only):
            raise ValueError("immutable applies only to a read-only frozen SQLite backup")
        uri = Path(path).resolve().as_uri() + "?mode=ro" if read_only else path
        if immutable:
            uri += "&immutable=1"  # Reads only the standalone backup bytes covered by its digest.
        self._db = sqlite3.connect(uri, uri=read_only, isolation_level=None, timeout=15)
        self._db.row_factory = sqlite3.Row
        try:
            if read_only:
                app = self._db.execute("PRAGMA application_id").fetchone()[0]
                version = self._db.execute("PRAGMA user_version").fetchone()[0]
                if app != 0x51434631 or version not in (1, 2):
                    raise ValueError("expected a recognized Trade Flow publication journal")
                # Validate the historical schema before classifying a missing receipt table.
                # An unrelated, corrupt or malformed database must still fail the research run.
                self._db.execute("SELECT book,last_publication FROM state LIMIT 0")
                self._db.execute("SELECT book,start,revision FROM heads LIMIT 0")
                self._db.execute("SELECT book,start,revision,published,payload FROM versions LIMIT 0")
                ties = self._db.execute("SELECT type FROM sqlite_master WHERE name='publication_ties'").fetchone()
                if ties is None:
                    raise MissingPublicationHistory("legacy journal lacks publication_ties commit positions")
                if version != 2 or ties[0] != "table":
                    raise ValueError("unrecognized publication journal schema")
                self._db.execute("SELECT book,start,revision,ordinal FROM publication_ties LIMIT 0")
                return
            self._db.execute("BEGIN EXCLUSIVE")
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
            app = self._db.execute("PRAGMA application_id").fetchone()[0]
            if not (app == 0x51434631 and version in (1, 2)):
                if app or version or self._db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone():
                    raise ValueError("expected dedicated QuantInsight trade-flow archive v1")
                for sql in _SCHEMA:
                    self._db.execute(sql)
                self._db.execute("PRAGMA application_id=0x51434631")
            if version < 2:
                # No rewrite of v1 events or immutable published versions. Non-numeric
                # keys need a separate exact membership index after journal eviction.
                self._db.execute("""CREATE TABLE sealed_text_ids(
                    book TEXT NOT NULL, id BLOB NOT NULL, start INTEGER NOT NULL,
                    PRIMARY KEY(book,id)) WITHOUT ROWID""")
                self._db.execute("PRAGMA user_version=2")
            # Cover incremental aggregate readers with the existing immutable revisions.
            self._db.execute("""CREATE INDEX IF NOT EXISTS flow_publication_time ON versions(book,published,start)
                                WHERE published IS NOT NULL""")
            # Stable cursors normally need only the UTC publication millisecond.
            # Record the cumulative group size only for later commits tied at the
            # same stamp. Historical ties from before this upgrade remain one group.
            self._db.execute("""CREATE TABLE IF NOT EXISTS publication_ties(
                book TEXT NOT NULL, start INTEGER NOT NULL, revision INTEGER NOT NULL, ordinal INTEGER NOT NULL,
                PRIMARY KEY(book,start,revision)) WITHOUT ROWID""")
            # The previous writer may have died after durable commit and before
            # recording its acknowledgement. Publish at recovery time in that case.
            for pending in self._db.execute("SELECT DISTINCT book FROM versions WHERE published IS NULL").fetchall():
                self._acknowledge(pending[0])
            self._db.commit()
        except BaseException:
            self._db.close()
            raise

    @classmethod
    def open_readonly(cls, path, *, immutable=False):
        """Read without migrations or pending acknowledgements. Use immutable only for a standalone backup."""
        return cls(path, read_only=True, immutable=immutable)

    def close(self):
        self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _acknowledge(self, book):
        pending, group_size = self._db.execute(
            "SELECT max(declared),count(*) FROM versions WHERE book=? AND published IS NULL", (book,)
        ).fetchone()
        if pending is None:
            return
        previous = self._state(book)["last_publication"]
        observed = max(previous, pending, _ms(self._clock_ms()))
        if observed == previous:
            previous_count = self._db.execute(
                "SELECT count(*) FROM versions WHERE book=? AND published=?", (book, observed)
            ).fetchone()[0]
            if previous_count:
                self._db.execute(
                    """INSERT INTO publication_ties(book,start,revision,ordinal)
                       SELECT book,start,revision,? FROM versions WHERE book=? AND published IS NULL""",
                    (previous_count + group_size, book)
                )
        self._db.execute("UPDATE versions SET published=? WHERE book=? AND published IS NULL", (observed, book))
        self._db.execute("UPDATE state SET last_publication=? WHERE book=?", (observed, book))

    @contextmanager
    def _write(self, book):
        self._db.execute("BEGIN IMMEDIATE")
        try:
            pending = self._db.execute(
                "SELECT 1 FROM versions WHERE book=? AND published IS NULL LIMIT 1", (book,)
            ).fetchone()
            self._has_publications = bool(pending)
            self._db.execute("INSERT OR IGNORE INTO state(book) VALUES(?)", (book,))
            yield
            if self._commit_hook:
                self._commit_hook("before_commit")
            self._db.commit()
        except BaseException:
            self._db.rollback()
            raise
        if self._commit_hook:
            self._commit_hook("after_commit")
        if self._has_publications:
            # Acquire the reader/writer barrier before sampling the publication
            # clock, so a long streaming reader cannot backdate this stamp.
            self._db.execute("BEGIN EXCLUSIVE")
            try:
                self._acknowledge(book)
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise

    def _state(self, book):
        return self._db.execute("SELECT * FROM state WHERE book=?", (book,)).fetchone()

    def checkpoint(self, instrument):
        s = self._state(instrument.book)
        if s is None or s["last_id"] is None:
            return None
        return Checkpoint(_native_id(s["last_id"]), s["last_event_ms"], max(s["last_write"], s["last_publication"]))

    def metrics(self, instrument):
        s = self._state(instrument.book)
        return {**dict(s), "last_id": _native_id(s["last_id"])} if s else {}

    def retention_floor(self, instrument):
        state = self._state(instrument.book)
        return state["floor"] if state else 0

    def recovery_cursor(self, instrument):
        s = self._state(instrument.book)
        return s["cursor"] if s else None

    def recovery_anchor(self, instrument):
        s = self._state(instrument.book)
        return s["anchor"] if s else None

    def start_recovery(self, instrument, start_ms):
        _ms(start_ms)
        with self._write(instrument.book):
            self._db.execute("UPDATE state SET anchor=?,cursor=? WHERE book=? AND cursor IS NULL",
                             (start_ms,start_ms,instrument.book))

    def gaps(self, instrument):
        """Current pending intervals and permanent exceptions after queue compaction."""
        return GapHistory(self._db, instrument.book)

    def first_repairable_gap(self, instrument, before_ms):
        """Oldest actionable interval before a cutoff, without scanning permanent history."""
        _ms(before_ms)
        book = instrument.book
        self._db.execute("SAVEPOINT gap_read")
        try:
            pending = self._db.execute(
                """SELECT start,end,reason,published FROM gaps WHERE book=? AND start<?
                   AND reason NOT LIKE 'unrecoverable:%' ORDER BY start""", (book, before_ms)
            )
            for hole in pending:
                left, right = hole["start"], min(hole["end"], before_ms)
                preceding = self._db.execute(
                    "SELECT end FROM archived_gaps WHERE book=? AND start<=? ORDER BY start DESC LIMIT 1",
                    (book, left)
                ).fetchone()
                if preceding:
                    left = max(left, preceding["end"])
                exclusions = self._db.execute(
                    "SELECT start,end FROM archived_gaps WHERE book=? AND start>=? AND start<? ORDER BY start",
                    (book, left, right)
                )
                for exclusion in exclusions:
                    if left < exclusion["start"]:
                        return Gap(left, exclusion["start"], hole["reason"], hole["published"])
                    left = exclusion["end"]
                if left < right:
                    return Gap(left, right, hole["reason"], hole["published"])
            return None
        finally:
            self._db.execute("RELEASE gap_read")

    def _subtract(self, table, book, start, end):
        # Both tables consist of disjoint half-open intervals for each book.
        right = self._db.execute(
            f"SELECT * FROM {table} WHERE book=? AND start<? ORDER BY start DESC LIMIT 1", (book, end)
        ).fetchone()
        if right is None or right["end"] <= start:
            return
        where = f"FROM {table} WHERE book=? AND start<? AND end>?"
        params = (book, end, start)
        left = self._db.execute(f"SELECT * {where} ORDER BY start LIMIT 1", params).fetchone()
        self._db.execute("DELETE " + where, params)
        for row,a,b in ((left,left["start"],start),(right,end,right["end"])):
            if a < b:
                if table == "coverage":
                    self._db.execute("INSERT INTO coverage VALUES(?,?,?)", (book,a,b))
                else:
                    self._db.execute(f"INSERT INTO {table}(book,start,end,reason,published) VALUES(?,?,?,?,?)",
                                     (book,a,b,row["reason"],row["published"]))

    def _gap(self, book, start, end, reason, now):
        self._subtract("coverage", book, start, end)
        # Overlay only the new interval. A permanent classification must not
        # leak into a neighbouring interval which still admits recovery.
        rows = self._db.execute(
            """SELECT id,start,end,reason,published FROM gaps WHERE book=?
               AND start<=? AND end>=? ORDER BY start""", (book, end, start)
        ).fetchall()
        edges = sorted({start, end, *(r[key] for r in rows for key in ("start", "end"))})
        pieces = []
        idx = 0
        for left, right in zip(edges, edges[1:]):
            while idx < len(rows) and rows[idx]["end"] <= left:
                idx += 1
            previous = rows[idx] if idx < len(rows) and rows[idx]["start"] <= left else None
            applies = start <= left < end
            if previous and (not applies or previous["reason"].startswith("unrecoverable:")):
                label, stamp = previous["reason"], previous["published"]
            elif applies:
                label, stamp = reason, now
            else:
                continue
            if pieces and pieces[-1][1] == left and pieces[-1][2] == label:
                pieces[-1] = (pieces[-1][0], right, label, max(stamp, pieces[-1][3]))
            else:
                pieces.append((left, right, label, stamp))
        self._db.executemany("DELETE FROM gaps WHERE id=?", ((r["id"],) for r in rows))
        self._db.executemany("INSERT INTO gaps(book,start,end,reason,published) VALUES(?,?,?,?,?)",
                             ((book, *piece) for piece in pieces))
        count = self._db.execute("SELECT COUNT(*) FROM gaps WHERE book=?", (book,)).fetchone()[0]
        if count > self.max_pending_gaps:
            # Keep permanent exceptions on disk. Only repairable work is
            # combined into one envelope and consumers see its true exclusions.
            permanent = self._db.execute(
                "SELECT * FROM gaps WHERE book=? AND reason LIKE 'unrecoverable:%'", (book,)
            )
            for hole in permanent:
                self._subtract("archived_gaps", book, hole["start"], hole["end"])
                self._db.execute("INSERT INTO archived_gaps(book,start,end,reason,published) VALUES(?,?,?,?,?)",
                                 (book,hole["start"],hole["end"],hole["reason"],hole["published"]))
            left, right = self._db.execute(
                "SELECT min(start),max(end) FROM gaps WHERE book=? AND reason NOT LIKE 'unrecoverable:%'", (book,)
            ).fetchone()
            self._db.execute("DELETE FROM gaps WHERE book=?", (book,))
            if left is not None:
                self._subtract("coverage", book, left, right)
                self._db.execute("INSERT INTO gaps(book,start,end,reason,published) VALUES(?,?,?,?,?)",
                                 (book,left,right,"pending_capacity",now))
                start, end = min(start, left), max(end, right)
        return start,end

    def _cover(self, book, start, end):
        self._subtract("gaps",book,start,end)
        self._subtract("archived_gaps",book,start,end)
        row = self._db.execute("SELECT min(start),max(end) FROM coverage WHERE book=? AND start<=? AND end>=?",
                               (book,end,start)).fetchone()
        self._db.execute("DELETE FROM coverage WHERE book=? AND start<=? AND end>=?", (book,end,start))
        left,right = (min(start,row[0]),max(end,row[1])) if row[0] is not None else (start,end)
        self._db.execute("INSERT INTO coverage VALUES(?,?,?)", (book,left,right))
        self._db.execute("UPDATE state SET anchor=?,cursor=? WHERE book=? AND cursor IS NULL", (start,start,book))
        self._db.execute("UPDATE state SET cursor=? WHERE book=? AND cursor BETWEEN ? AND ?", (right,book,left,right))

    def _coverage(self, book, start):
        for table in ("gaps", "archived_gaps"):
            previous = self._db.execute(
                f"SELECT end FROM {table} WHERE book=? AND start<? ORDER BY start DESC LIMIT 1",
                (book, start + MINUTE)
            ).fetchone()
            if previous and previous["end"] > start:
                return "gap"
        if self._db.execute("SELECT 1 FROM coverage WHERE book=? AND start<=? AND end>=? LIMIT 1",
                            (book,start,start+MINUTE)).fetchone():
            return "rest_verified"
        return "unverified"

    def _heads_in(self, book, start, end):
        return self._db.execute("SELECT start FROM heads WHERE book=? AND start>=? AND start<? ORDER BY start",
                                (book,start-start%MINUTE,end))

    def _touch_gap_heads(self, instrument, span, now):
        return sum(self._publish(instrument, row[0], now) for row in self._heads_in(instrument.book,*span))

    def mark_gap(self, instrument, start_ms, end_ms, *, reason, now_ms):
        _range(start_ms,end_ms)
        _ms(now_ms)
        if not isinstance(reason,str) or not reason or len(reason)>256:
            raise ValueError("gap requires a short reason")
        with self._write(instrument.book):
            span = self._gap(instrument.book,start_ms,end_ms,reason,now_ms)
            n = self._touch_gap_heads(instrument,span,now_ms)
            self._db.execute("UPDATE state SET revisions=revisions+? WHERE book=?", (n,instrument.book))
            return self._db.execute(
                """SELECT id FROM gaps WHERE book=:book AND start<=:at AND end>:at UNION ALL
                   SELECT id FROM archived_gaps WHERE book=:book AND start<=:at AND end>:at LIMIT 1""",
                {"book": instrument.book, "at": start_ms}
            ).fetchone()[0]

    def verify_recent_membership(self, instrument, events, *, start_ms, end_ms, now_ms):
        """A suffix must also contain previously seen trades *behind* the coverage cursor."""
        _range(start_ms, end_ms)
        if len(events) > self.max_batch:
            raise ValueError("recent evidence exceeds journal batch capacity")
        included = {_db_id(e.native_id) for e in events}
        with self._write(instrument.book):
            ids = self._db.execute("SELECT id FROM events WHERE book=? AND ts>=? AND ts<?",
                                   (instrument.book, start_ms, end_ms))
            if all(row[0] in included for row in ids):
                return True
            span = self._gap(instrument.book, start_ms, end_ms, "rest_omitted_observed_id", now_ms)
            revisions = self._touch_gap_heads(instrument, span, now_ms)
            self._db.execute("UPDATE state SET conflicts=conflicts+1,revisions=revisions+? WHERE book=?",
                             (revisions, instrument.book))
            return False

    def record_uncovered(self, instrument, start_ms, end_ms, *, reason, now_ms, advance=False):
        """Record only holes in this interval, retaining proofs from earlier overlapping suffixes."""
        _range(start_ms, end_ms)
        _ms(now_ms)
        if not reason or not isinstance(reason, str) or len(reason) > 220:
            raise ValueError("expected a short reason")
        book = instrument.book
        with self._write(book):
            # _gap mutates coverage. Materialize this bounded set before writing.
            spans = self._db.execute(
                "SELECT start,end FROM coverage WHERE book=? AND end>? AND start<? ORDER BY start",
                (book, start_ms, end_ms)
            ).fetchall()
            cursor = start_ms
            unknown = revisions = 0
            for left, right in [*spans, (end_ms, end_ms)]:
                if cursor < left:
                    gap = self._gap(book, cursor, left, reason, now_ms)
                    revisions += self._touch_gap_heads(instrument, gap, now_ms)
                    unknown += left - cursor
                cursor = max(cursor, right)
            self._db.execute("UPDATE state SET revisions=revisions+? WHERE book=?", (revisions, book))
            if advance:
                frontier = self.recovery_cursor(instrument)
                if frontier is None or frontier < start_ms:
                    raise ValueError("cannot skip an unprocessed recovery prefix")
                through = max(frontier, end_ms)
                following = self._db.execute(
                    "SELECT end FROM coverage WHERE book=? AND start<=? AND end>?", (book, through, through)
                ).fetchone()
                self._db.execute("UPDATE state SET cursor=? WHERE book=?", (following[0] if following else through, book))
            return unknown

    def advance_recovery(self, instrument, end_ms, *, reason, now_ms):
        _ms(now_ms)
        if not isinstance(reason,str) or not reason or len(reason)>220:
            raise ValueError("skipping a recovery range requires a reason")
        with self._write(instrument.book):
            start = self.recovery_cursor(instrument)
            if start is None:
                raise ValueError("start a recovery cursor before advancing it")
            _range(start,end_ms)
            label = reason if reason.startswith("unrecoverable:") else "unrecoverable:" + reason
            span = self._gap(instrument.book,start,end_ms,label,now_ms)
            n = self._touch_gap_heads(instrument,span,now_ms)
            self._db.execute("UPDATE state SET revisions=revisions+?,cursor=? WHERE book=?", (n,end_ms,instrument.book))

    def executions(self, instrument, start_ms, end_ms):
        """Iterate retained native aggregate observations, ordered by event time then ID.

        A consistent SQLite read statement covers both retention evidence and rows.
        A range straddling the seal fails in full; callers may explicitly narrow it.
        """
        _range(start_ms,end_ms)
        # One statement pins one snapshot even if another connection prunes.
        rows = self._db.execute("""SELECT floor, payload FROM state s LEFT JOIN events e
                ON s.book=e.book AND e.ts>=? AND e.ts<? WHERE s.book=?
                ORDER BY e.ts,e.id""", (start_ms,end_ms,instrument.book))
        for row in rows:
            if start_ms < row["floor"]:
                raise ValueError(f"execution history expired before {row['floor']}")
            if row["payload"] is not None:
                yield Execution.from_dict(json.loads(row["payload"]))

    @staticmethod
    def _published_bucket(row):
        payload = json.loads(row["payload"])
        payload["available_at_ms"] = row["published"]
        return Bucket.from_dict(payload)

    def revisions(self, instrument, start_ms):
        rows = self._db.execute(
            """SELECT payload,published FROM versions WHERE book=? AND start=?
               AND published IS NOT NULL ORDER BY revision""", (instrument.book, start_ms)
        )
        return (self._published_bucket(row) for row in rows)

    def buckets(self, instrument, start_ms, end_ms, *, as_of_ms=None):
        _range(start_ms, end_ms)
        latest = (2**63 - 1) if as_of_ms is None else _ms(as_of_ms)
        rows = self._db.execute(
            """SELECT v.payload,v.published FROM heads h JOIN versions v ON
               v.book=h.book AND v.start=h.start AND v.revision=(
                   SELECT w.revision FROM versions w WHERE w.book=h.book AND w.start=h.start
                   AND w.published<=? ORDER BY w.revision DESC LIMIT 1)
               WHERE h.book=? AND h.start>=? AND h.start<? ORDER BY h.start""",
            (latest, instrument.book, start_ms, end_ms)
        )
        return (self._published_bucket(row) for row in rows)

    def buckets_at_publication(self, instrument: Instrument, start_ms: int, end_ms: int, *,
                               cursor: tuple[int, int]) -> Iterable[Bucket]:
        """Replay an inclusive publication cursor obtained from this journal and book.

        Each acknowledgement transaction becomes visible as a group even when a
        later transaction has the same millisecond. The first group at a timestamp
        (including data published by older writers) has no per-revision marker.
        """
        _range(start_ms, end_ms)
        stamp, count = _publication_key(cursor)
        rows = self._db.execute(
            """SELECT v.payload,v.published FROM heads h JOIN versions v ON
               v.book=h.book AND v.start=h.start AND v.revision=(
                   SELECT w.revision FROM versions w WHERE w.book=h.book AND w.start=h.start
                   AND w.published<=:stamp AND (w.published<:stamp OR NOT EXISTS (
                       SELECT 1 FROM publication_ties t
                       WHERE t.book=w.book AND t.start=w.start AND t.revision=w.revision AND t.ordinal>:count))
                   ORDER BY w.revision DESC LIMIT 1)
               WHERE h.book=:book AND h.start>=:start AND h.start<:end ORDER BY h.start""",
            {"book": instrument.book, "start": start_ms, "end": end_ms, "stamp": stamp, "count": count}
        )
        return (self._published_bucket(row) for row in rows)

    def has_publication_cursor(self, instrument: Instrument, cursor: tuple[int, int]) -> bool:
        """Whether the saved token selects an actual atomic publication boundary for this book."""
        try:
            stamp, count = _publication_key(cursor)
        except ValueError:
            return False
        first_group_size, later_group = self._db.execute(
            """SELECT count(*) - count(t.ordinal),coalesce(max(t.ordinal=:count),0)
               FROM versions v LEFT JOIN publication_ties t USING(book,start,revision)
               WHERE v.book=:book AND v.published=:stamp""",
            {"book": instrument.book, "stamp": stamp, "count": count}
        ).fetchone()
        return first_group_size == count or bool(later_group)

    def publication_cursor(self, instrument: Instrument, *, as_of_ms: int) -> tuple[int, int] | None:
        """Last visible publication time and its multiplicity, including same-ms commits."""
        stamp = _ms(as_of_ms)
        row = self._db.execute(
            """SELECT published, count(*) FROM versions WHERE book=? AND published=(
                   SELECT max(published) FROM versions WHERE book=? AND published<=?)
               GROUP BY published""", (instrument.book, instrument.book, stamp)
        ).fetchone()
        return tuple(row) if row is not None else None

    @staticmethod
    def _change_window(instrument, start_ms, end_ms, previous, current):
        lower, prior_count = previous if previous is not None else (0, 0)
        return {"book": instrument.book, "lower": lower, "prior_count": prior_count,
                "upper": current[0], "count": current[1], "left": start_ms, "end": end_ms}

    def changed_bucket_bounds(self, instrument: Instrument, start_ms: int, end_ms: int, *,
                              previous: tuple[int, int] | None, current: tuple[int, int]) -> tuple[int, int] | None:
        """First and last previously traversed minute touched by a new publication."""
        _range(start_ms, end_ms)
        if current == previous:
            return None
        params = self._change_window(instrument, start_ms, end_ms, previous, current)
        row = self._db.execute("SELECT min(v.start),max(v.start) " + _CHANGED_VERSIONS, params).fetchone()
        return tuple(row) if row[0] is not None else None

    def changed_session_starts(self, instrument: Instrument, start_ms: int, end_ms: int, *,
                              previous: tuple[int, int] | None, current: tuple[int, int]) -> Iterable[int]:
        """Earliest changed minute per UTC day, aligned to the given session origin.

        Each read returns at most 64 session summaries from the publication range.
        The cursor is consumed before the caller handles even the first summary.
        """
        _range(start_ms, end_ms)
        if current == previous:
            return
        params = self._change_window(instrument, start_ms, end_ms, previous, current)
        day = 1440 * MINUTE
        params.update(origin=start_ms, day=day)
        sql = ("SELECT min(v.start) " + _CHANGED_VERSIONS +
               " GROUP BY ((v.start-:origin)/:day) ORDER BY ((v.start-:origin)/:day) LIMIT 64")
        while params["left"] < end_ms:
            rows = self._db.execute(sql, params).fetchall()
            for row in rows:
                yield row[0]
            if len(rows) < 64:
                return
            params["left"] = start_ms + ((rows[-1][0] - start_ms) // day + 1) * day

    def _publish(self, instrument, start, now, *, economics_changed=False):
        book = instrument.book
        row = self._db.execute("""SELECT v.payload,v.published,h.sealed_ids FROM heads h JOIN versions v USING(book,start,revision)
                                  WHERE book=? AND start=?""", (book,start)).fetchone()
        prev = json.loads(row[0]) if row else None
        revision = prev["revision"] + 1 if prev else 1
        coverage = self._coverage(book,start)
        # A clock moving backwards cannot backdate a correction.
        available = max(now, (row["published"] or prev["available_at_ms"]) if prev else 0)
        finalized = start+MINUTE+self.reorder_ms <= now or (prev and prev["quality"]["finalized"])
        sealed = row and row["sealed_ids"] is not None
        if sealed and coverage != "gap":
            return 0
        if prev and not economics_changed:
            # Time and coverage cannot change the path of retained observations.
            # For an empty minute, however, zero becomes unknown without proof.
            quality = {**prev["quality"], "coverage": coverage, "finalized": bool(finalized)}
            if quality == prev["quality"]:
                return 0
            if prev["record_count"]:
                payload = dict(prev, revision=revision, available_at_ms=available, quality=quality)
            else:
                payload = build_bucket(instrument, start, (), coverage=coverage, finalized=bool(finalized),
                                       revision=revision, available_at_ms=available).to_dict()
        else:
            rows = self._db.execute("SELECT payload FROM events WHERE book=? AND ts>=? AND ts<? ORDER BY ts,id",
                                    (book,start,start+MINUTE))
            events = [Execution.from_dict(json.loads(r[0])) for r in rows]
            bucket = build_bucket(instrument,start,events,coverage=coverage,finalized=bool(finalized),
                                  revision=revision,available_at_ms=available)
            payload = bucket.to_dict()
        if prev and all(prev.get(k) == value for k, value in payload.items() if k not in ("revision", "available_at_ms")):
            return 0
        self._db.execute("""INSERT INTO heads(book,start,revision,finalized) VALUES(?,?,?,?)
                      ON CONFLICT(book,start) DO UPDATE SET revision=excluded.revision,finalized=excluded.finalized""",
                      (book,start,revision,int(bool(finalized))))
        self._db.execute("INSERT INTO versions VALUES(?,?,?,NULL,?,?)", (book,start,revision,available,_json(payload)))
        self._has_publications = True
        return 1

    def _prune(self, book, floor):
        s = self._state(book)
        if floor <= s["floor"]:
            return 0
        upper = s["sealed_id_upper"]
        for row in self._db.execute("SELECT start FROM heads WHERE book=? AND sealed_ids IS NULL AND start<?",
                                    (book,floor)):
            start = row[0]
            # Compress only IDs actually observed into exact runs. When an
            # unusually fragmented minute exceeds 128 runs retain no membership claim.
            self._db.execute("""INSERT INTO sealed_text_ids(book,id,start)
                             SELECT book,id,? FROM events WHERE book=? AND ts>=? AND ts<? AND typeof(id)='blob'""",
                             (start, book, start, start + MINUTE))
            ids = self._db.execute("SELECT id FROM events WHERE book=? AND ts>=? AND ts<? AND typeof(id)='integer' ORDER BY id",
                                   (book,start,start+MINUTE))
            runs = []
            for _, group in groupby(enumerate(ids),key=lambda x:x[1][0]-x[0]):
                first = last = next(group)[1][0]
                for _,value in group:
                    last = value[0]
                runs.append((first,last))
                if len(runs)>128:
                    runs = None
                    break
            if runs is None:
                lo,hi = self._db.execute("SELECT min(id),max(id) FROM events WHERE book=? AND ts>=? AND ts<? AND typeof(id)='integer'",
                                         (book,start,start+MINUTE)).fetchone()
            else:
                lo,hi = (runs[0][0],runs[-1][1]) if runs else (None,None)
            if hi is not None:
                upper = hi if upper is None else max(hi,upper)
            records = self._db.execute(
                "SELECT payload FROM events WHERE book=? AND ts>=? AND ts<? ORDER BY ts,id", (book, start, start+MINUTE)
            )
            digest = _sealed_digest(json.loads(record[0]) for record in records)
            self._db.execute(
                "UPDATE heads SET sealed_ids=?,sealed_min=?,sealed_max=?,sealed_digest=? WHERE book=? AND start=?",
                (_json(runs), lo, hi, digest, book, start)
            )
        removed = self._db.execute("DELETE FROM events WHERE book=? AND ts<?", (book,floor)).rowcount
        self._db.execute("UPDATE state SET floor=?,sealed_id_upper=?,event_count=event_count-? WHERE book=?",
                         (floor,upper,removed,book))
        self._db.execute("DELETE FROM coverage WHERE book=? AND end<=?", (book,floor))
        return removed

    def _sealed_replay(self, book, start, events, full_proof, report):
        row = self._db.execute(
            """SELECT v.payload,h.sealed_digest FROM heads h JOIN versions v USING(book,start,revision)
               WHERE book=? AND start=?""", (book, start)
        ).fetchone()
        if row is None:
            report.expired += len(events)
            return "unrecoverable:retention"
        saved = json.loads(row["payload"])
        by_id = {}
        for event in events:
            witness = by_id.get(event.native_id)
            try:
                updated = witness.observe(event) if witness else Witness.first_observation(event)
                updated.canonical  # Two individually valid native detail sets can contradict across a range.
                by_id[event.native_id] = updated
            except ValueError:
                report.conflicts += 1
                return "unrecoverable:sealed_identity_conflict"
        if len(by_id) != saved["record_count"]:
            if full_proof:
                report.conflicts += 1
                return "unrecoverable:sealed_rest_count_conflict"
            report.expired += len(events)
            return "unrecoverable:sealed_partial_replay"
        ordered = sorted((w.canonical for w in by_id.values()), key=lambda e: (e.event_time_ms, isinstance(e.native_id, str), e.native_id))
        if _sealed_digest(e.to_dict() for e in ordered) != row["sealed_digest"]:
            report.conflicts += 1
            return "unrecoverable:sealed_economics_conflict"
        report.duplicates += len(events)
        if full_proof and saved["quality"]["coverage"] != "rest_verified":
            return "unrecoverable:retention"
        return None

    def ingest(self, instrument: Instrument, events: Iterable[Execution], *, now_ms: int, covered=None):
        """Durably publish this bounded batch and any authoritative REST interval."""
        _ms(now_ms)
        if covered:
            _range(*covered)
            if covered[1]-covered[0] > MINUTE*self.max_coverage_minutes or covered[1]>now_ms:
                raise ValueError("coverage must be a bounded interval in the past")
        batch = []
        for e in events:
            if len(batch)>=self.max_batch:
                raise ValueError("batch exceeds max_batch")
            if e.instrument != instrument or e.available_at_ms > now_ms:
                raise ValueError("instrument mismatch or event not yet available")
            batch.append(e)
        book = instrument.book
        report = WriteResult()
        with self._write(book):
            s = self._state(book)
            floor = max(s["floor"], max(0,now_ms-self.retention_ms)//MINUTE*MINUTE)
            # Finalize existing buckets using retained ticks before eviction.
            for row in self._db.execute("SELECT start FROM heads WHERE book=? AND finalized=0 AND start<=?",
                                        (book, now_ms-MINUTE-self.reorder_ms)):
                report.revisions += self._publish(instrument,row[0],now_ms)
            self._prune(book,floor)
            s = self._state(book)
            count, last_id, last_event = s["event_count"],s["last_id"],s["last_event_ms"]
            touched, dirty, minute_counts = set(), set(), {}
            compromised = []
            sealed_replays = {}
            if covered:
                a,b = covered
                supplied = {_db_id(e.native_id) for e in batch if a <= e.event_time_ms < b}
                known_ids = self._db.execute("SELECT id FROM events WHERE book=? AND ts>=? AND ts<?", (book,a,b))
                if any(row[0] not in supplied for row in known_ids):
                    report.conflicts += 1
                    compromised.append((a,b,"rest_omitted_observed_id"))
            sealed_upper = s["sealed_id_upper"]
            first_minute = min((e.event_time_ms//MINUTE*MINUTE for e in batch), default=0)
            for e in batch:
                t = e.event_time_ms
                start = t-t%MINUTE
                key = _db_id(e.native_id)
                if isinstance(key, bytes):
                    sealed = self._db.execute("SELECT start FROM sealed_text_ids WHERE book=? AND id=?",
                                              (book, key)).fetchone()
                    if sealed and sealed[0] != start:
                        report.conflicts += 1
                        compromised.extend(((sealed[0], sealed[0]+MINUTE, "unrecoverable:sealed_identity"),
                                            (start, start+MINUTE, "sealed_identity_conflict")))
                        continue
                elif sealed_upper is not None and e.native_id <= sealed_upper:
                    candidates = self._db.execute("""SELECT start,sealed_ids FROM heads WHERE book=?
                              AND start!=? AND sealed_min<=? AND sealed_max>=?""", (book,start,e.native_id,e.native_id))
                    collision = False
                    for prior in candidates:
                        runs = json.loads(prior["sealed_ids"])
                        if runs is None or any(lo <= e.native_id <= hi for lo,hi in runs):
                            # Missing ranges in a fragmented sealed minute are
                            # ambiguous. Neither case permits counting anew.
                            old_start = prior["start"]
                            span = self._gap(book,old_start,old_start+MINUTE,"unrecoverable:sealed_identity",now_ms)
                            report.revisions += self._touch_gap_heads(instrument,span,now_ms)
                            collision = True
                    if collision:
                        report.conflicts += 1
                        compromised.append((start,start+MINUTE,"sealed_identity_conflict"))
                        continue
                if start < floor:
                    sealed_replays.setdefault(start, []).append(e)
                    continue
                existing = self._db.execute("SELECT payload,ts,details FROM events WHERE book=? AND id=?",
                                            (book,key)).fetchone()
                if existing:
                    old = Execution.from_dict(json.loads(existing[0]))
                    evidence = (Witness.from_dict(json.loads(existing["details"])) if existing["details"]
                                else Witness.first_observation(old))
                    try:
                        updated = evidence.observe(e)
                        canonical = updated.canonical
                    except ValueError:
                        report.conflicts += 1
                        other = existing["ts"]//MINUTE*MINUTE
                        compromised.extend([(start,start+MINUTE,"identity_conflict"),(other,other+MINUTE,"identity_conflict")])
                    else:
                        report.duplicates += 1
                        if updated != evidence:
                            self._db.execute(
                                "UPDATE events SET ts=?,payload=?,details=? WHERE book=? AND id=?",
                                (canonical.event_time_ms, _json(canonical.to_dict()), _json(updated.to_dict()), book, key)
                            )
                            if canonical.event_time_ms != existing["ts"]:
                                # The latest retained timestamp can move in either direction
                                # when the earliest Coinbase observation is replayed last.
                                last_event = self._db.execute(
                                    "SELECT max(ts) FROM events WHERE book=?", (book,)
                                ).fetchone()[0]
                            if canonical != old:
                                touched.add(start)
                                dirty.add(start)
                    continue
                if start not in minute_counts:
                    minute_counts[start] = self._db.execute("SELECT count(*) FROM events WHERE book=? AND ts>=? AND ts<?",
                                                            (book,start,start+MINUTE)).fetchone()[0]
                if count >= self.max_journal_events:
                    oldest = self._db.execute("SELECT MIN(ts) FROM events WHERE book=?", (book,)).fetchone()[0]
                    next_floor = oldest//MINUTE*MINUTE+MINUTE if oldest is not None else floor
                    if floor < next_floor <= min(first_minute,now_ms-self.reorder_ms):
                        count -= self._prune(book,next_floor)
                        floor = next_floor
                        sealed_upper = self._state(book)["sealed_id_upper"]
                if count >= self.max_journal_events or minute_counts[start] >= self.max_bucket_events:
                    report.overload += 1
                    compromised.append((start,start+MINUTE,"journal_capacity"))
                    continue
                self._db.execute("INSERT INTO events(book,id,ts,payload) VALUES(?,?,?,?)", (book,key,t,_json(e.to_dict())))
                report.inserted += 1
                report.late += int(now_ms >= start+MINUTE+self.reorder_ms)
                if not (covered and covered[0] <= t < covered[1]) and self._db.execute(
                    "SELECT 1 FROM coverage WHERE book=? AND start<=? AND end>? LIMIT 1", (book,t,t)).fetchone():
                    compromised.append((start,start+MINUTE,"new_id_after_verification"))
                minute_counts[start] += 1
                count += 1
                if isinstance(key, int) and isinstance(last_id, int):
                    last_id = max(key, last_id)
                elif last_event is None or t >= last_event:
                    last_id = key
                last_event = max(t,last_event) if last_event is not None else t
                touched.add(start)
                dirty.add(start)
            if covered and covered[0] < floor:
                for start in range(covered[0]//MINUTE*MINUTE, min(covered[1], floor), MINUTE):
                    sealed_replays.setdefault(start, [])
            for start, observations in sealed_replays.items():
                full_proof = covered and covered[0] <= start and start+MINUTE <= covered[1]
                reason = self._sealed_replay(book, start, observations, full_proof, report)
                if reason:
                    compromised.append((start, start+MINUTE, reason))
            if covered:
                a, b = max(covered[0], floor), covered[1]
                if not compromised and a < b:
                    # A proof strictly inside a hole would split it into two
                    # pieces. Keep the original hole when the queue is full.
                    split = self._db.execute("SELECT 1 FROM gaps WHERE book=? AND start<? AND end>?",
                                             (book,a,b)).fetchone()
                    gap_count = self._db.execute("SELECT COUNT(*) FROM gaps WHERE book=?", (book,)).fetchone()[0]
                    joins = self._db.execute("SELECT 1 FROM coverage WHERE book=? AND start<=? AND end>=? LIMIT 1",
                                             (book,b,a)).fetchone()
                    ranges = self._db.execute("SELECT count(*) FROM coverage WHERE book=?", (book,)).fetchone()[0]
                    if not joins and ranges >= self.max_coverage_ranges:
                        report.overload += 1
                        compromised.append((a,b,"coverage_capacity"))
                    elif split and gap_count >= self.max_pending_gaps:
                        report.overload += 1
                    else:
                        self._cover(book,a,b)
                        touched.update(range(a//MINUTE*MINUTE,b,MINUTE))
            for a,b,reason in sorted(set(compromised)):
                span = self._gap(book,a,b,reason,now_ms)
                report.revisions += self._touch_gap_heads(instrument,span,now_ms)
            for start in sorted(touched):
                report.revisions += self._publish(instrument,start,now_ms,economics_changed=start in dirty)
            self._db.execute("""UPDATE state SET last_id=?,last_event_ms=?,last_write=?,event_count=?,
              inserted=inserted+?,duplicates=duplicates+?,late=late+?,expired=expired+?,
              conflicts=conflicts+?,overload=overload+?,revisions=revisions+? WHERE book=?""",
              (last_id,last_event,max(s["last_write"] or 0,now_ms),count,report.inserted,report.duplicates,report.late,
               report.expired,report.conflicts,report.overload,report.revisions,book))
        return report
