"""Temporal aggregation of one composition, using version-selected UTC minutes.

Rolling delta and anchored CVD require eligible minutes throughout their respective
windows. A partial period may also report the volumes actually observed.
"""
from __future__ import annotations

from collections import Counter, deque
from collections.abc import Iterable, Iterator
from copy import copy, deepcopy
from dataclasses import dataclass
from decimal import Decimal, localcontext
from hashlib import sha256

from .aggregate_minute import ComponentFlow, MinuteFlow, normalized_flow
from .domain import Instrument, MINUTE_MS, PathRange, Volumes, _CONTEXT
from .series_spec import QualityPolicy, SeriesSpec


_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class ComponentPeriod:
    """Counts refer to source-minutes. Native volumes cover the available observations."""
    instrument: Instrument
    expected_minutes: int
    present_minutes: int
    eligible_minutes: int
    contributing_minutes: int
    delayed_minutes: int
    finalized_minutes: int
    coverage_counts: tuple[tuple[str, int], ...]
    reason_counts: tuple[tuple[str, int], ...]
    record_count: int
    unknown_side_records: int
    usd_missing_records: int
    usd_methods: tuple[str, ...]
    contribution: Volumes
    last_event_time_ms: int | None
    available_at_ms: int | None
    observed_base: Volumes
    observed_quote: Volumes

    @property
    def missing_minutes(self) -> int:
        return self.expected_minutes - self.present_minutes

    def to_dict(self) -> dict:
        return {
            "book": self.instrument.book, "expected_minutes": self.expected_minutes,
            "present_minutes": self.present_minutes, "missing_minutes": self.missing_minutes,
            "eligible_minutes": self.eligible_minutes, "contributing_minutes": self.contributing_minutes,
            "delayed_minutes": self.delayed_minutes, "finalized_minutes": self.finalized_minutes,
            "coverage_counts": dict(self.coverage_counts), "reason_counts": dict(self.reason_counts),
            "record_count": self.record_count, "unknown_side_records": self.unknown_side_records,
            "usd_missing_records": self.usd_missing_records, "usd_methods": list(self.usd_methods),
            "contribution": self.contribution.to_dict(),
            "last_event_time_ms": self.last_event_time_ms, "available_at_ms": self.available_at_ms,
            "observed_base": self.observed_base.to_dict(), "base_asset": self.instrument.base_asset,
            "observed_quote": self.observed_quote.to_dict(), "quote_asset": self.instrument.quote_asset,
        }


class _VolumeSum:
    def __init__(self):
        self.seen = False
        self.buy = self.sell = self.unknown = _ZERO

    def add(self, buy, sell, unknown):
        if buy is None:
            return
        self.seen = True
        self.buy += buy
        self.sell += sell
        self.unknown += unknown

    def values(self, eligible=True) -> Volumes:
        if self.seen and eligible:
            return Volumes(self.buy, self.sell, self.unknown)
        return Volumes(None, None, None)


class _SourceMinutes:
    def __init__(self, book):
        self.book = book
        self.present = self.eligible = self.contributing = self.delayed = self.finalized = 0
        self.records = self.unclassified = self.usd_missing = 0
        self.usd_methods = set()
        self.contribution = _VolumeSum()
        self.coverage = Counter()
        self.reasons = Counter()
        self.last_event = self.available = None
        self.base, self.quote = _VolumeSum(), _VolumeSum()

    def add(self, source: ComponentFlow):
        self.eligible += source.eligible
        self.contributing += source.contributing
        self.delayed += source.delayed
        self.reasons.update(source.reasons)
        bucket = source.bucket
        if bucket is None:
            self.coverage["missing"] += 1
            return
        self.present += 1
        self.coverage[bucket.quality.coverage] += 1
        self.finalized += bucket.quality.finalized
        self.records += bucket.record_count
        self.unclassified += bucket.quality.unknown_side_records
        self.usd_missing += bucket.quality.usd_missing_records
        self.usd_methods.update(bucket.quality.usd_methods)
        if source.contributing:
            self.contribution.add(source.selected.buy, source.selected.sell, source.selected.unknown)
        self.available = max(self.available or 0, bucket.available_at_ms)
        if bucket.quality.last_event_time_ms is not None:
            self.last_event = max(self.last_event or 0, bucket.quality.last_event_time_ms)
        self.base.add(bucket.base.buy, bucket.base.sell, bucket.base.unknown)
        self.quote.add(bucket.quote.buy, bucket.quote.sell, bucket.quote.unknown)

    def result(self, minutes, released):
        return ComponentPeriod(
            self.book, minutes, self.present, self.eligible, self.contributing if released else 0,
            self.delayed, self.finalized, tuple(sorted(self.coverage.items())), tuple(sorted(self.reasons.items())),
            self.records, self.unclassified, self.usd_missing, tuple(sorted(self.usd_methods)),
            self.contribution.values(released), self.last_event, self.available, self.base.values(), self.quote.values(),
        )


@dataclass(frozen=True, slots=True)
class FlowPeriod:
    spec: SeriesSpec
    start_ms: int
    end_ms: int
    anchor_ms: int
    buy: Decimal | None
    sell: Decimal | None
    unknown: Decimal | None
    delta: Decimal | None
    normalized_delta: Decimal | None
    excluded_known: Decimal
    excluded_complete: bool
    unvalued_books: tuple[str, ...]
    complete: bool
    finalized: bool
    components: tuple[ComponentPeriod, ...]
    path: PathRange | None
    cvd_open: Decimal | None
    cvd_high: Decimal | None
    cvd_low: Decimal | None
    cvd_close: Decimal | None
    first_ineligible_ms: int | None
    rolling_delta: Decimal | None
    rolling_reason: str | None
    flow_available_at_ms: int
    cvd_available_at_ms: int
    rolling_available_at_ms: int | None
    available_at_ms: int
    flow_revision: str
    cvd_revision: str
    rolling_revision: str | None
    revision: str
    minute: MinuteFlow | None

    @property
    def series_id(self) -> str:
        return self.spec.series_id

    @property
    def segment(self) -> str:
        return self.spec.segment

    @property
    def classified(self) -> Decimal | None:
        with localcontext(_CONTEXT):
            return None if self.buy is None else self.buy + self.sell

    @property
    def expected_books(self) -> tuple[str, ...]:
        return tuple(c.instrument.book for c in self.components)

    @property
    def present_books(self) -> tuple[str, ...]:
        return tuple(c.instrument.book for c in self.components if c.present_minutes)

    @property
    def missing_books(self) -> tuple[str, ...]:
        return tuple(c.instrument.book for c in self.components if c.missing_minutes)

    @property
    def eligible_books(self) -> tuple[str, ...]:
        return tuple(c.instrument.book for c in self.components if c.eligible_minutes == c.expected_minutes)

    @property
    def contributing_books(self) -> tuple[str, ...]:
        return tuple(c.instrument.book for c in self.components if c.contributing_minutes)

    @property
    def gap_books(self) -> tuple[str, ...]:
        return tuple(c.instrument.book for c in self.components if dict(c.coverage_counts).get("gap"))

    @property
    def delayed_books(self) -> tuple[str, ...]:
        return tuple(c.instrument.book for c in self.components if c.delayed_minutes)

    def to_dict(self) -> dict:
        result = {"series": self.spec.to_dict(), "components": [row.to_dict() for row in self.components],
                  "minute": self.minute.to_dict() if self.minute is not None else None,
                  "path": None if self.path is None else {"low": str(self.path.low), "high": str(self.path.high)}}
        for key in ("buy", "sell", "classified", "unknown", "delta", "normalized_delta", "excluded_known",
                    "cvd_open", "cvd_high", "cvd_low", "cvd_close", "rolling_delta"):
            value = getattr(self, key)
            result[key] = str(value) if value is not None else None
        for key in ("start_ms", "end_ms", "anchor_ms", "segment", "complete", "finalized", "excluded_complete",
                    "first_ineligible_ms", "rolling_reason", "flow_available_at_ms", "cvd_available_at_ms",
                    "rolling_available_at_ms", "available_at_ms", "flow_revision", "cvd_revision",
                    "rolling_revision", "revision"):
            result[key] = getattr(self, key)
        for key in ("expected_books", "present_books", "missing_books", "eligible_books", "contributing_books",
                    "gap_books", "delayed_books", "unvalued_books"):
            result[key] = list(getattr(self, key))
        return result


class _Period:
    def __init__(self, spec, start, opening):
        self.start, self.opening = start, opening
        self.complete = self.finalized = self.excluded_complete = True
        self.volume = _VolumeSum()
        self.excluded = _ZERO
        self.unvalued = set()
        self.path = PathRange(_ZERO, _ZERO) if len(spec.books) == 1 else None
        self.offset = _ZERO
        self.available = 0
        self.sources = tuple(_SourceMinutes(book) for book in spec.books)
        self.digest = sha256(f"{spec.series_id}|period|{start}|".encode())

    def add(self, minute, token):
        self.available = max(self.available, minute.available_at_ms)
        self.digest.update(token)
        self.complete &= minute.complete
        self.finalized &= minute.finalized
        self.excluded_complete &= minute.excluded_complete
        self.excluded += minute.excluded_known
        self.unvalued.update(minute.unvalued_books)
        self.volume.add(minute.buy, minute.sell, minute.unknown)
        for source, component in zip(self.sources, minute.components, strict=True):
            source.add(component)
        if self.path is not None and minute.complete and minute.path is not None:
            self.path = PathRange(min(self.path.low, self.offset + minute.path.low),
                                  max(self.path.high, self.offset + minute.path.high))
            self.offset += minute.delta
        else:
            self.path = None


class _Rolling:
    """O(1) amortized append with exact sums and an expiring publication watermark."""
    def __init__(self, size):
        self.size = size
        self.entries = deque()
        self.maximums = deque()
        self.total = _ZERO
        self.invalid = 0
        self.digest = 0  # XOR of SHA-256 leaves bound to distinct UTC minutes.

    def add(self, minute, token):
        if len(self.entries) == self.size:
            old_start, old_delta, old_leaf = self.entries.popleft()
            if old_delta is None:
                self.invalid -= 1
            else:
                self.total -= old_delta
            self.digest ^= old_leaf
            if self.maximums[0][0] == old_start:
                self.maximums.popleft()
        while self.maximums and self.maximums[-1][1] <= minute.available_at_ms:
            self.maximums.pop()
        self.maximums.append((minute.start_ms, minute.available_at_ms))
        delta = minute.delta if minute.complete else None
        if delta is None:
            self.invalid += 1
        else:
            self.total += delta
        leaf = int.from_bytes(token, "big")
        self.digest ^= leaf
        self.entries.append((minute.start_ms, delta, leaf))

    def result(self, series_id, end):
        reason = ("warmup" if len(self.entries) < self.size else
                  "incomplete_window" if self.invalid else None)
        revision = sha256(f"{series_id}|rolling|{self.size}|{self.entries[0][0]}|{end}|{self.digest:x}".encode())
        return self.total if reason is None else None, reason, self.maximums[0][1], revision.hexdigest()


class TemporalFold:
    """Append a dense sequence from its effective anchor. No storage or network access.

    Only a complete *time range* emits a FlowPeriod. Its data can be missing or
    partial. Missing source minutes must be supplied by the canonical minute reducer.
    Historical corrections use a fresh fold over the version-selected source range.
    """

    def __init__(self, spec: SeriesSpec):
        self.spec = spec
        self.next_ms: int | None = None
        self._anchor = self._level = self._first_ineligible = None
        self._rolling = self._window = None
        self._cvd_available = 0
        self._chain = sha256()

    def copy(self) -> TemporalFold:
        """Fork a checkpoint, isolating all mutable counters and hash state."""
        clone = copy(self)
        clone._chain = self._chain.copy()
        if self._window is not None:
            # hashlib state supports copy(), not pickle/deepcopy. Instruments are immutable.
            memo = {id(self._window.digest): self._window.digest.copy()}
            memo.update({id(book): book for book in self.spec.books})
            clone._window = deepcopy(self._window, memo)
        if self._rolling is not None:
            clone._rolling = copy(self._rolling)
            clone._rolling.entries = self._rolling.entries.copy()
            clone._rolling.maximums = self._rolling.maximums.copy()
        return clone

    def push(self, minute: MinuteFlow) -> FlowPeriod | None:
        if minute.spec != self.spec:
            raise ValueError("minute belongs to another series specification")
        start = minute.start_ms
        if self.next_ms is not None and start != self.next_ms:
            raise ValueError("expected one selected revision at each consecutive UTC minute")
        anchor = self.spec.anchor_for(start)
        if anchor != self._anchor:
            if start != anchor:
                raise ValueError("temporal fold must receive all minutes from its effective anchor")
            self._anchor, self._level, self._first_ineligible = anchor, _ZERO, None
            self._cvd_available = anchor
            self._chain = sha256(f"{self.spec.series_id}|cvd|{anchor}|".encode())
            self._rolling = _Rolling(self.spec.rolling_minutes) if self.spec.rolling_minutes is not None else None
        if self._window is None:
            self._window = _Period(self.spec, start, self._level)
        token = sha256(f"{start}|{minute.revision}".encode()).digest()
        self._chain.update(token)
        self._cvd_available = max(self._cvd_available, minute.available_at_ms)
        self.next_ms = minute.end_ms
        with localcontext(_CONTEXT):
            self._window.add(minute, token)
            if self._rolling is not None:
                self._rolling.add(minute, token)
            if not minute.complete:
                if self._first_ineligible is None:
                    self._first_ineligible = start
                self._level = None
            elif self._level is not None:
                self._level += minute.delta
            if minute.end_ms - self._window.start < self.spec.period_minutes * MINUTE_MS:
                return None
            result = self._emit(minute)
            self._window = None
            return result

    def _emit(self, minute):
        w, spec = self._window, self.spec
        released = w.complete or spec.policy == QualityPolicy.PARTIAL
        vol = w.volume.values(released)
        excluded = w.excluded
        if not released:
            excluded += w.volume.buy + w.volume.sell + w.volume.unknown
        path = w.path
        low = high = None
        if w.opening is not None and path is not None:
            high, low = w.opening + path.high, w.opening + path.low
        rolling, reason, rolling_available, rolling_revision = (
            self._rolling.result(spec.series_id, minute.end_ms) if self._rolling
            else (None, None, None, None)
        )
        flow_revision = w.digest.hexdigest()
        cvd_revision = self._chain.hexdigest()
        revision = sha256(f"{flow_revision}|{cvd_revision}|{rolling_revision}".encode()).hexdigest()
        return FlowPeriod(
            spec=spec, start_ms=w.start, end_ms=minute.end_ms, anchor_ms=self._anchor,
            buy=vol.buy, sell=vol.sell, unknown=vol.unknown, delta=vol.delta,
            normalized_delta=normalized_flow(vol.buy, vol.sell) if vol.buy is not None else None,
            excluded_known=excluded, excluded_complete=w.excluded_complete, unvalued_books=tuple(sorted(w.unvalued)),
            complete=w.complete, finalized=w.finalized,
            components=tuple(s.result(spec.period_minutes, released) for s in w.sources),
            path=path, cvd_open=w.opening, cvd_high=high, cvd_low=low, cvd_close=self._level,
            first_ineligible_ms=self._first_ineligible, rolling_delta=rolling, rolling_reason=reason,
            flow_available_at_ms=w.available, cvd_available_at_ms=self._cvd_available,
            rolling_available_at_ms=rolling_available, available_at_ms=max(w.available, self._cvd_available),
            flow_revision=flow_revision, cvd_revision=cvd_revision, rolling_revision=rolling_revision,
            revision=revision, minute=minute if spec.period_minutes == 1 else None,
        )


def fold_minutes(spec: SeriesSpec, minutes: Iterable[MinuteFlow], *, start_ms: int, end_ms: int) -> Iterator[FlowPeriod]:
    """Read dense minutes [anchor_for(start), end), yielding only periods [start, end).

    Exact period boundaries are required. Warmup and incomplete source intervals
    remain distinguishable. The iterator does not consume source data beyond end.
    """
    if any(type(t) is not int or t < 0 or t % MINUTE_MS for t in (start_ms, end_ms)) or end_ms <= start_ms:
        raise ValueError("select a positive interval bounded by exact UTC minutes")
    anchor = spec.anchor_for(start_ms)
    size = spec.period_minutes * MINUTE_MS
    if start_ms < anchor or (start_ms - anchor) % size or (end_ms - anchor) % size:
        raise ValueError("select exact complete output periods aligned to the effective anchor")
    state, source = TemporalFold(spec), iter(minutes)
    for expected in range(anchor, end_ms, MINUTE_MS):
        minute = next(source, None)
        if minute is None or minute.start_ms != expected:
            raise ValueError("supply a dense minute stream from the effective anchor through end_ms")
        result = state.push(minute)
        if result is not None and result.start_ms >= start_ms:
            yield result
