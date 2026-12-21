"""Point-in-time Trade Flow over one economic market and a fixed universe."""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from heapq import merge
from itertools import groupby
from typing import TypeVar

from .aggregate_minute import MinuteFlow, reduce_minute
from .aggregate_time import FlowPeriod, TemporalFold, fold_minutes
from .domain import MINUTE_MS, Bucket, Instrument
from .series_spec import BookSelector, SeriesSpec, resolve_book
from .store import SQLiteFlowStore

_T = TypeVar("_T")
_DAY_MS = 1_440 * MINUTE_MS


def _sources(spec: SeriesSpec, streams: Mapping[BookSelector, _T]) -> dict[Instrument, _T]:
    result = {}
    for key, source in streams.items():
        book = resolve_book(spec.asset, spec.market, key)
        if book not in spec.books or book in result:
            raise ValueError(f"unexpected or duplicate source for {book.book}")
        result[book] = source
    return result


def _interval(spec: SeriesSpec, start_ms: int, end_ms: int, as_of_ms: int, *, allow_empty=False) -> int:
    if any(type(t) is not int or not 0 <= t < 2**63 - MINUTE_MS for t in (start_ms, end_ms, as_of_ms)):
        raise ValueError("expected non-negative Unix timestamps in milliseconds")
    anchor = spec.anchor_for(start_ms)
    period = spec.period_minutes * MINUTE_MS
    if start_ms < anchor or (start_ms - anchor) % period or (end_ms - anchor) % period:
        raise ValueError("range must use exact output-period boundaries from the selected anchor")
    if end_ms > as_of_ms or end_ms < start_ms or (not allow_empty and end_ms == start_ms):
        raise ValueError("select elapsed output periods ending by the decision cutoff")
    return anchor


def _selected(book: Instrument, rows: Iterable[Bucket], first: int, end: int, cutoff: int) -> Iterator[Bucket]:
    previous_start = -1
    for stamp, revisions in groupby(rows, key=lambda b: b.start_ms):
        if stamp <= previous_start:
            raise ValueError("bucket streams must be ordered by UTC minute")
        previous_start = stamp
        if stamp >= end:
            return
        previous = selected = None
        for item in revisions:
            if item.instrument != book or stamp % MINUTE_MS:
                raise ValueError("bucket source differs from its declared book or minute")
            if previous is not None:
                if item.revision == previous.revision and item == previous:
                    continue  # replay of the identical publication
                if item.revision <= previous.revision or item.available_at_ms < previous.available_at_ms:
                    raise ValueError("conflicting or out-of-order bucket revision")
            previous = item
            if stamp >= first and item.available_at_ms <= cutoff:
                selected = item
        if selected is not None:
            yield selected


def _joined(spec: SeriesSpec, sources: Mapping[Instrument, Iterable[Bucket]],
            first: int, end: int, cutoff: int) -> Iterator[MinuteFlow]:
    readers = {book: iter(rows) for book, rows in sources.items()}
    heads = {book: next(reader, None) for book, reader in readers.items()}
    for stamp in range(first, end, MINUTE_MS):
        here = {book: head for book, head in heads.items() if head is not None and head.start_ms == stamp}
        yield reduce_minute(spec, stamp, here, as_of_ms=cutoff)
        for book in here:
            heads[book] = next(readers[book], None)


def _journal_minutes(spec, journals, first: int, end: int, cutoff: int, cursors) -> Iterator[MinuteFlow]:
    # Release SQLite read cursors before yielding to an arbitrarily slow consumer.
    # Working set is bounded independently of the requested historical span.
    for left in range(first, end, 64 * MINUTE_MS):
        right = min(end, left + 64 * MINUTE_MS)
        pages = {book: tuple(db.buckets_at_publication(book, left, right, cursor=cursors[book]))
                 for book, db in journals.items() if cursors.get(book) is not None}
        yield from _joined(spec, pages, left, right, cutoff)


def aggregate_series(spec: SeriesSpec, buckets: Mapping[BookSelector, Iterable[Bucket]], *,
                     start_ms: int, end_ms: int, as_of_ms: int) -> Iterator[FlowPeriod]:
    """Replay [start,end) at one decision cutoff. Supply each book from the effective anchor.

    Input for each book is ordered by (start_ms,revision), with nondecreasing
    publication time within a minute. Repeated identical revisions are idempotent.
    Missing books or minutes are explicit positions on the expected UTC grid.
    """
    anchor = _interval(spec, start_ms, end_ms, as_of_ms)
    streams = {book: _selected(book, rows, anchor, end_ms, as_of_ms)
               for book, rows in _sources(spec, buckets).items()}
    return fold_minutes(spec, _joined(spec, streams, anchor, end_ms, as_of_ms), start_ms=start_ms, end_ms=end_ms)


@dataclass(frozen=True, slots=True)
class JournalSnapshot:
    """Serializable decision receipt. Source positions disambiguate same-ms publications."""
    series_id: str
    start_ms: int
    end_ms: int
    as_of_ms: int
    publications: tuple[tuple[str, tuple[int, int] | None], ...]

    def __post_init__(self):
        if not isinstance(self.series_id, str) or not self.series_id:
            raise ValueError("invalid snapshot series identity")
        if any(type(t) is not int or not 0 <= t < 2**63 - MINUTE_MS
               for t in (self.start_ms, self.end_ms, self.as_of_ms)):
            raise ValueError("invalid snapshot timestamps")
        if self.start_ms % MINUTE_MS or self.end_ms % MINUTE_MS or not self.start_ms <= self.end_ms <= self.as_of_ms:
            raise ValueError("invalid snapshot range")
        if not isinstance(self.publications, tuple) or not self.publications:
            raise ValueError("snapshot needs immutable source positions")
        previous = ""
        for key, cursor in self.publications:
            if not isinstance(key, str) or key <= previous:
                raise ValueError("snapshot books must be unique and sorted")
            previous = key
            if cursor is not None:
                if not isinstance(cursor, tuple) or len(cursor) != 2:
                    raise ValueError("invalid snapshot publication position")
                stamp, count = cursor
                if type(stamp) is not int or not 0 <= stamp <= self.as_of_ms or type(count) is not int or not 1 <= count < 2**63:
                    raise ValueError("invalid snapshot publication position")

    def to_dict(self) -> dict:
        return {"series_id": self.series_id, "start_ms": self.start_ms, "end_ms": self.end_ms,
                "as_of_ms": self.as_of_ms, "publications": {
                    book: list(cursor) if cursor is not None else None for book, cursor in self.publications}}

    @classmethod
    def from_dict(cls, row: Mapping) -> JournalSnapshot:
        if set(row) != {"series_id", "start_ms", "end_ms", "as_of_ms", "publications"}:
            raise ValueError("expected a Trade Flow journal snapshot")
        cursors = row["publications"]
        if not isinstance(cursors, Mapping):
            raise ValueError("invalid snapshot source positions")
        publications = tuple((book, tuple(cursor) if cursor is not None else None)
                             for book, cursor in sorted(cursors.items()))
        return cls(row["series_id"], row["start_ms"], row["end_ms"], row["as_of_ms"], publications)


class JournalSeries:
    """Incremental derived view over existing canonical journals, with bounded in-memory checkpoints.

    Poll in a single consumer, using nondecreasing end and decision times. A historical
    revision re-emits the affected period and dependent suffix as keyed replacements.
    Consume the iterator fully to commit the cursor. Closing it early permits a full
    retry. No derived time series or checkpoints are written to the journals.
    """
    def __init__(self, spec: SeriesSpec, journals: Mapping[BookSelector, SQLiteFlowStore], *,
                 start_ms: int, checkpoint_minutes: int = 240, max_checkpoints: int = 4):
        self.spec = spec
        self._first = _interval(spec, start_ms, start_ms, start_ms, allow_empty=True)
        for value, title, minimum in ((checkpoint_minutes, "checkpoint_minutes", 1),
                                      (max_checkpoints, "max_checkpoints", 0)):
            if type(value) is not int or value < minimum:
                raise ValueError(f"{title} must be an integer >= {minimum}")
        self._start = start_ms
        self._end = self._first
        self._as_of = 0
        self._journals = _sources(spec, journals)
        self._cursors: dict[Instrument, tuple[int, int] | None] = {}
        self._state = TemporalFold(spec)
        self._checkpoints: dict[int, TemporalFold] = {}
        self._every = checkpoint_minutes * MINUTE_MS
        self._capacity = max_checkpoints
        self._busy = False
        self._snapshot: JournalSnapshot | None = None

    @property
    def snapshot(self) -> JournalSnapshot | None:
        """Receipt for the last completely consumed poll, suitable for decision replay."""
        return self._snapshot

    def replay(self, snapshot: JournalSnapshot, *, start_ms: int | None = None,
               end_ms: int | None = None) -> Iterator[FlowPeriod]:
        """Re-read immutable source revisions from the same journals, even after same-ms corrections."""
        if snapshot.series_id != self.spec.series_id or tuple(k for k, _ in snapshot.publications) != tuple(
            book.book for book in self.spec.books
        ):
            raise ValueError("snapshot does not belong to this series")
        start = snapshot.start_ms if start_ms is None else start_ms
        end = snapshot.end_ms if end_ms is None else end_ms
        anchor = _interval(self.spec, start, end, snapshot.as_of_ms, allow_empty=True)
        if start < snapshot.start_ms or end > snapshot.end_ms:
            raise ValueError("requested range outside the decision receipt")
        cursors = {book: cursor for book, (_, cursor) in zip(self.spec.books, snapshot.publications, strict=True)}
        for book, cursor in cursors.items():
            if cursor is None:
                continue
            db = self._journals.get(book)
            if db is None or not db.has_publication_cursor(book, cursor):
                raise ValueError(f"source revisions unavailable for {book.book}")
        if start == end:
            return iter(())
        minutes = self._minutes(anchor, end, snapshot.as_of_ms, cursors)
        return fold_minutes(self.spec, minutes, start_ms=start, end_ms=end)

    def _publications(self, cutoff):
        return {book: db.publication_cursor(book, as_of_ms=cutoff) for book, db in self._journals.items()}

    def _minutes(self, first: int, end: int, cutoff: int, cursors) -> Iterator[MinuteFlow]:
        yield from _journal_minutes(self.spec, self._journals, first, end, cutoff, cursors)

    def _fold(self, state, checkpoints, left, right, show_from, cutoff, cursors):
        for minute in self._minutes(left, right, cutoff, cursors):
            period = state.push(minute)
            following = minute.end_ms
            if self._capacity and (following - self._first) % self._every == 0:
                checkpoints[following] = state.copy()
                if len(checkpoints) > self._capacity:
                    # Repairing old history can insert a key before an existing newer checkpoint.
                    del checkpoints[min(checkpoints)]
            if period is not None and period.end_ms > show_from and period.start_ms >= self._start:
                yield period

    def _repair_ranges(self, cursors):
        if self._end <= self._first:
            return
        earliest = None
        changes = []
        for book, db in self._journals.items():
            cursor, previous = cursors[book], self._cursors.get(book)
            if cursor is None or cursor == previous:
                continue
            if self.spec.session_offset_minutes is not None:
                changes.append(db.changed_session_starts(book, self._first, self._end,
                                                         previous=previous, current=cursor))
            else:
                bounds = db.changed_bucket_bounds(book, self._first, self._end, previous=previous, current=cursor)
                if bounds is not None:
                    earliest = bounds[0] if earliest is None else min(earliest, bounds[0])
        if earliest is not None:
            yield self.spec.anchor_for(earliest), earliest, self._end
        # Each book supplies chronological session summaries. Only the earliest
        # changed minute across the books in that session invalidates its suffix.
        for anchor, changed in groupby(merge(*changes), self.spec.anchor_for):
            yield anchor, next(changed), min(self._end, anchor + _DAY_MS)

    def poll(self, *, end_ms: int, as_of_ms: int) -> Iterator[FlowPeriod]:
        """Yield new periods and replacements caused by newly visible source revisions."""
        _interval(self.spec, self._start, end_ms, as_of_ms, allow_empty=True)
        if self._busy or end_ms < self._end or as_of_ms < self._as_of:
            raise ValueError("poll requires one active reader and monotone cutoffs")
        self._busy = True
        try:
            cursors = self._publications(as_of_ms)
            state = self._state.copy()
            checkpoints = self._checkpoints.copy()
            for anchor, earliest, repair_end in self._repair_ranges(cursors):
                before = max((t for t in checkpoints if anchor <= t <= earliest), default=None)
                repaired = checkpoints[before].copy() if before is not None else TemporalFold(self.spec)
                for t in tuple(checkpoints):
                    if earliest < t <= repair_end:
                        del checkpoints[t]
                yield from self._fold(repaired, checkpoints, before if before is not None else anchor,
                                      repair_end, earliest, as_of_ms, cursors)
                if repair_end == self._end:
                    state = repaired
            yield from self._fold(state, checkpoints, self._end, end_ms, self._start, as_of_ms, cursors)
            self._state, self._checkpoints, self._cursors = state, checkpoints, cursors
            self._end, self._as_of = end_ms, as_of_ms
            self._snapshot = JournalSnapshot(self.spec.series_id, self._start, end_ms, as_of_ms,
                                             tuple((book.book, cursors.get(book)) for book in self.spec.books))
        finally:
            self._busy = False
