"""Bounded feature queries over canonical publication journals and deterministic fault tapes."""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass, replace
from typing import Literal

from .aggregate import JournalSnapshot, _journal_minutes, _sources
from .domain import MINUTE_MS, Execution, Instrument
from .features import FEATURE_VERSION, FeatureConfig, FeatureEngine, FeatureSnapshot, Perspective
from .series_spec import BookSelector, SeriesSpec
from .store import SQLiteFlowStore


class CausalHistoryUnavailable(ValueError):
    """A claimed decision would precede the evidence needed to reproduce it."""


def _clock(stamp: int) -> None:
    if type(stamp) is not int or not 0 <= stamp < 2**63 - MINUTE_MS:
        raise ValueError("expected non-negative Unix milliseconds")


@dataclass(frozen=True, slots=True)
class ExternalAnchor:
    event_time_ms: int
    known_at_ms: int
    source: str

    def __post_init__(self):
        _clock(self.event_time_ms)
        _clock(self.known_at_ms)
        if (self.event_time_ms % MINUTE_MS or self.known_at_ms < self.event_time_ms
                or not isinstance(self.source, str) or not self.source.strip()):
            raise ValueError("external anchor requires an aligned event, knowledge time and source")


@dataclass(frozen=True, slots=True)
class FeatureReceipt:
    journal: JournalSnapshot
    config_id: str
    known_at_ms: int
    perspective: Perspective
    revisions: tuple[str, ...]
    external_anchor: ExternalAnchor | None = None
    version: str = FEATURE_VERSION

    def __post_init__(self):
        _clock(self.known_at_ms)
        if (self.version != FEATURE_VERSION or self.perspective not in ("as_known", "reconciled")
                or not isinstance(self.journal, JournalSnapshot) or self.journal.as_of_ms < self.known_at_ms):
            raise ValueError("invalid feature receipt version, perspective or knowledge time")
        if self.external_anchor is not None and (not isinstance(self.external_anchor, ExternalAnchor)
                or self.external_anchor.known_at_ms > self.known_at_ms):
            raise ValueError("feature receipt predates its external anchor")
        if not isinstance(self.revisions, tuple) or not 1 <= len(self.revisions) <= 16:
            raise ValueError("expected one revision per configured feature window")
        for digest in (self.config_id, *self.revisions):
            if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                raise ValueError("expected SHA-256 feature identities")

    def to_dict(self) -> dict:
        return {**asdict(self), "journal": self.journal.to_dict(), "revisions": list(self.revisions)}

    @classmethod
    def from_dict(cls, row: Mapping) -> FeatureReceipt:
        if set(row) != {"journal", "config_id", "known_at_ms", "perspective", "external_anchor", "revisions", "version"}:
            raise ValueError("invalid feature receipt")
        values = dict(row)
        values["journal"] = JournalSnapshot.from_dict(values["journal"])
        values["revisions"] = tuple(values["revisions"])
        if values["external_anchor"] is not None:
            values["external_anchor"] = ExternalAnchor(**values["external_anchor"])
        return cls(**values)


class FeatureJournal:
    """Single-consumer derived view. Source stores are borrowed, never closed or written.

    known_at_ms declares when the frozen universe/units/metadata were known. Mark
    imports without trustworthy publication history as final_only. The analysis
    cutoff is explicit in both perspectives. Preserve a receipt for exact tie replay.
    """
    def __init__(self, spec: SeriesSpec, config: FeatureConfig, journals: Mapping[BookSelector, SQLiteFlowStore],
                 *, known_at_ms: int, external_anchor: ExternalAnchor | None = None,
                 history_kind: Literal["versioned", "final_only"] = "versioned"):
        _clock(known_at_ms)
        if history_kind not in ("versioned", "final_only"):
            raise ValueError("unknown journal history kind")
        if external_anchor is not None and external_anchor.event_time_ms != spec.anchor_ms:
            raise ValueError("external anchor differs from the series anchor")
        self.spec, self.config = spec, config
        self.known_at_ms = max(known_at_ms, external_anchor.known_at_ms if external_anchor else 0)
        self.external_anchor, self.history_kind = external_anchor, history_kind
        self._journals = _sources(spec, journals)
        self._engine = FeatureEngine(spec, config, known_at_ms=self.known_at_ms)
        self._lookback = max(max(config.windows), config.z_history_minutes + 1)
        self.receipt: FeatureReceipt | None = None

    def _start(self, end: int, cutoff: int, perspective: Perspective) -> int:
        _clock(end)
        _clock(cutoff)
        if end < MINUTE_MS or end % MINUTE_MS or cutoff < end:
            raise ValueError("expected a closed UTC minute ending by the decision cutoff")
        if perspective not in ("as_known", "reconciled"):
            raise ValueError("unknown history perspective")
        if perspective == "as_known" and self.history_kind != "versioned":
            raise CausalHistoryUnavailable("as_known requires trustworthy original publication history")
        if cutoff < self.known_at_ms:
            raise CausalHistoryUnavailable("composition, metadata or external anchor was not known")
        anchor = self.spec.anchor_for(end - MINUTE_MS)
        if end <= anchor:
            raise ValueError("requested minute precedes the anchor")
        return max(anchor, end - self._lookback * MINUTE_MS)

    def _fold(self, engine, first, end, cutoff, perspective, cursors):
        for minute in _journal_minutes(self.spec, self._journals, first, end, cutoff, cursors):
            result = engine.push(minute, decision_at_ms=cutoff, perspective=perspective)
        return result  # all callers request at least one closed minute

    def _can_append(self, first, end, cutoff, perspective, cursors):
        if self.receipt is None or self.receipt.perspective != perspective:
            return False
        previous = self.receipt.journal
        if not first < previous.end_ms < end or cutoff < previous.as_of_ms:
            return False
        old = dict(previous.publications)
        for book, db in self._journals.items():
            cursor = cursors[book]
            if cursor != old[book.book] and (cursor is None or db.changed_bucket_bounds(
                    book, first, previous.end_ms, previous=old[book.book], current=cursor) is not None):
                return False
        return True

    def at(self, end_ms: int, *, decision_at_ms: int,
           perspective: Perspective = "as_known") -> tuple[FeatureSnapshot, ...]:
        first = self._start(end_ms, decision_at_ms, perspective)
        cursors = {book: db.publication_cursor(book, as_of_ms=decision_at_ms) for book, db in self._journals.items()}
        journal = JournalSnapshot(self.spec.series_id, first, end_ms, decision_at_ms,
                                  tuple((book.book, cursors.get(book)) for book in self.spec.books))
        append = self._can_append(first, end_ms, decision_at_ms, perspective, cursors)
        left = self.receipt.journal.end_ms if append else first
        engine = self._engine if append else FeatureEngine(self.spec, self.config, known_at_ms=self.known_at_ms)
        # Invalidate before mutating the incremental state. A failed read retries from a clean bounded prefix.
        self.receipt = None
        result = self._fold(engine, left, end_ms, decision_at_ms, perspective, cursors)
        self._engine = engine
        self.receipt = FeatureReceipt(journal, self.config.config_id, self.known_at_ms, perspective,
                                      tuple(s.revision for s in result), self.external_anchor)
        return result

    def replay(self, receipt: FeatureReceipt) -> tuple[FeatureSnapshot, ...]:
        journal = receipt.journal
        first = self._start(journal.end_ms, journal.as_of_ms, receipt.perspective)
        if (receipt.version != FEATURE_VERSION or receipt.config_id != self.config.config_id
                or receipt.known_at_ms != self.known_at_ms or receipt.external_anchor != self.external_anchor
                or journal.series_id != self.spec.series_id or first != journal.start_ms
                or tuple(key for key, _ in journal.publications) != tuple(b.book for b in self.spec.books)):
            raise ValueError("feature receipt belongs to a different series, configuration or history")
        cursors = {}
        for book, (_, cursor) in zip(self.spec.books, journal.publications, strict=True):
            db = self._journals.get(book)
            if cursor is not None and (db is None or not db.has_publication_cursor(book, cursor)):
                raise CausalHistoryUnavailable(f"source revisions unavailable for {book.book}")
            cursors[book] = cursor
        engine = FeatureEngine(self.spec, self.config, known_at_ms=self.known_at_ms)
        result = self._fold(engine, first, journal.end_ms, journal.as_of_ms, receipt.perspective, cursors)
        if tuple(s.revision for s in result) != receipt.revisions:
            raise CausalHistoryUnavailable("source contents differ from the feature receipt")
        return result

    def trailing_minutes(self, end_ms: int, *, window_minutes: int, decision_at_ms: int,
                         perspective: Perspective = "as_known") -> Iterator[FeatureSnapshot]:
        """Yield one-minute snapshots for a price/flow contrast at one frozen source vintage."""
        self._start(end_ms, decision_at_ms, perspective)
        if type(window_minutes) is not int or not 1 <= window_minutes <= 1440:
            raise ValueError("trailing minute path requires 1..1440 minutes")
        first = end_ms - window_minutes * MINUTE_MS
        if first < self.spec.anchor_for(end_ms - MINUTE_MS):
            raise ValueError("requested price/flow path crosses the series anchor")
        config = replace(self.config, windows=(1,))
        engine = FeatureEngine(self.spec, config, known_at_ms=self.known_at_ms)
        warm = max(self.spec.anchor_for(first), first - config.z_history_minutes * MINUTE_MS)
        cursors = {b: db.publication_cursor(b, as_of_ms=decision_at_ms) for b, db in self._journals.items()}
        for minute in _journal_minutes(self.spec, self._journals, warm, end_ms, decision_at_ms, cursors):
            sample, = engine.push(minute, decision_at_ms=decision_at_ms, perspective=perspective)
            if minute.start_ms >= first:
                yield sample

    def decisions(self, *, start_end_ms: int, end_ms: int, delay_ms: int = 0) -> Iterator[tuple[FeatureSnapshot, ...]]:
        """Chronological as-known decisions, inclusive UTC minute ends, fixed measurement delay."""
        _clock(delay_ms)
        if start_end_ms > end_ms or end_ms % MINUTE_MS:
            raise ValueError("invalid decision range")
        for stamp in range(start_end_ms, end_ms + 1, MINUTE_MS):
            yield self.at(stamp, decision_at_ms=stamp + delay_ms)


@dataclass(frozen=True, slots=True)
class TapeWrite:
    at_ms: int
    book: Instrument
    executions: tuple[Execution, ...] = ()
    covered: tuple[int, int] | None = None


@dataclass(frozen=True, slots=True)
class TapeGap:
    at_ms: int
    book: Instrument
    start_ms: int
    end_ms: int
    reason: str


@dataclass(frozen=True, slots=True)
class TapeDecision:
    at_ms: int
    end_ms: int
    perspective: Perspective = "as_known"


def replay_feature_tape(spec: SeriesSpec, config: FeatureConfig, actions: Iterable[TapeWrite | TapeGap | TapeDecision],
                        *, known_at_ms: int, reorder_ms: int = 3_000) -> Iterator[tuple[FeatureSnapshot, ...]]:
    """Execute an ordered publication tape in an isolated in-memory canonical journal.

    Writes can contain duplicates or delayed backfills. Gaps report outages; an
    authoritative covered write can repair them. Equal timestamps retain input order.
    """
    clock = 0
    with SQLiteFlowStore(":memory:", reorder_ms=reorder_ms, clock_ms=lambda: clock) as db:
        view = FeatureJournal(spec, config, {book: db for book in spec.books}, known_at_ms=known_at_ms)
        for action in actions:
            if not isinstance(action, (TapeDecision, TapeWrite, TapeGap)):
                raise TypeError("unsupported replay action")
            _clock(action.at_ms)
            if action.at_ms < clock:
                raise ValueError("replay actions must follow publication order")
            clock = action.at_ms
            if isinstance(action, TapeDecision):
                yield view.at(action.end_ms, decision_at_ms=clock, perspective=action.perspective)
            elif action.book not in spec.books:
                raise ValueError("replay action outside the declared universe")
            elif isinstance(action, TapeWrite):
                db.ingest(action.book, action.executions, now_ms=clock, covered=action.covered)
            else:
                if action.end_ms > clock:
                    raise ValueError("cannot report a future outage")
                db.mark_gap(action.book, action.start_ms, action.end_ms, reason=action.reason, now_ms=clock)
