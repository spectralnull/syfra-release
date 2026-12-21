"""Bounded, provider-neutral historical pagination and incremental sync.

Adapters supply one page fetch and a timestamp/key extractor.  This module
never interprets exchange payloads or indicator requirements.
"""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Callable, Generic, Hashable, Protocol, Sequence, TypeVar


RawT = TypeVar("RawT")
RecordT = TypeVar("RecordT")
KeyT = TypeVar("KeyT", bound=Hashable)


class HistoricalPaginationMode(str, Enum):
    TIMESTAMP_FORWARD = "timestamp_forward"
    TIMESTAMP_BACKWARD = "timestamp_backward"


class HistoricalPageOrder(str, Enum):
    ASCENDING = "ascending"
    DESCENDING = "descending"


class CurrentBucketPolicy(str, Enum):
    INCLUDE = "include"
    EXCLUDE = "exclude"
    PROVIDER = "provider"


class HistoricalStopReason(str, Enum):
    RANGE_COMPLETE = "range_complete"
    PAGE_EXHAUSTED = "page_exhausted"
    EMPTY_PAGE = "empty_page"
    LIMIT = "limit"
    SINGLE_PAGE = "single_page"
    RETENTION = "retention"


class HistoricalPaginationError(RuntimeError):
    """A bounded history request cannot safely continue."""


class HistoricalPaginationProgressError(HistoricalPaginationError):
    """The provider returned a page that cannot advance the cursor."""


class HistoricalPaginationLimitError(HistoricalPaginationError):
    """A safety bound was reached before the requested range finished."""


@dataclass(frozen=True, slots=True)
class HistoricalCapability:
    """One dataset/product's native page contract and application safeguards."""

    page_limit: int
    mode: HistoricalPaginationMode
    page_order: HistoricalPageOrder
    timestamp_field: str | None = None
    forward_cursor_parameter: str | None = None
    backward_cursor_parameter: str | None = None
    cursor_step_ms: int = 1
    retention: timedelta | None = None
    retention_months: int | None = None
    supported_intervals: tuple[str, ...] = ()
    current_bucket: CurrentBucketPolicy = CurrentBucketPolicy.PROVIDER
    max_pages: int = 100
    max_records: int = 100_000

    def __post_init__(self) -> None:
        if self.page_limit <= 0 or self.cursor_step_ms <= 0:
            raise ValueError("page_limit and cursor_step_ms must be positive")
        if self.max_pages <= 0 or self.max_records <= 0:
            raise ValueError("max_pages and max_records must be positive")
        if self.retention is not None and self.retention <= timedelta(0):
            raise ValueError("retention must be positive")
        if self.retention_months is not None and self.retention_months <= 0:
            raise ValueError("retention_months must be positive")
        if self.retention is not None and self.retention_months is not None:
            raise ValueError("use duration or calendar-month retention, not both")


@dataclass(frozen=True, slots=True)
class HistoricalPage(Generic[RawT]):
    """One native provider response; ``exhausted`` is provider-specific."""

    records: Sequence[RawT]
    exhausted: bool = False


@dataclass(frozen=True, slots=True)
class HistoricalCoverage:
    requested_start: datetime | None
    requested_end: datetime | None
    effective_start: datetime | None
    effective_end: datetime | None
    available_start: datetime | None
    available_end: datetime | None
    retention_cutoff: datetime | None
    truncated_start: bool
    stop_reason: HistoricalStopReason
    pages: int
    requested_limit: int | None
    returned_count: int
    duplicate_count: int = 0

    @property
    def incomplete_range(self) -> bool:
        return self.truncated_start or self.stop_reason is HistoricalStopReason.RETENTION or (
            self.stop_reason is HistoricalStopReason.LIMIT and self.requested_start is not None
        ) or (
            self.requested_start is None and self.requested_limit is not None
            and self.returned_count < self.requested_limit
            and self.stop_reason in {HistoricalStopReason.EMPTY_PAGE, HistoricalStopReason.PAGE_EXHAUSTED}
        )


@dataclass(frozen=True, slots=True)
class HistoricalResult(Generic[RecordT]):
    records: tuple[RecordT, ...]
    coverage: HistoricalCoverage


class HistoricalStore(Protocol[KeyT, RecordT]):
    """Optional persisted series boundary; no storage backend is imposed here."""

    def latest_timestamp(self, key: KeyT) -> datetime | None: ...

    def upsert(self, key: KeyT, records: Sequence[RecordT]) -> None: ...


@dataclass(frozen=True, slots=True)
class HistoricalSyncResult(Generic[RecordT]):
    fetched: HistoricalResult[RecordT] | None
    latest_persisted: datetime | None
    fetch_start: datetime | None
    upserted: int


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _ms(value: datetime) -> int:
    return int(_utc(value).timestamp() * 1000)


def _datetime(value: int | None) -> datetime | None:
    return datetime.fromtimestamp(value / 1000, tz=timezone.utc) if value is not None else None


def _months_before(value: datetime, months: int) -> datetime:
    month_index = value.year * 12 + value.month - 1 - months
    year, zero_based_month = divmod(month_index, 12)
    month = zero_based_month + 1
    return value.replace(year=year, month=month, day=min(value.day, monthrange(year, month)[1]))


def paginate_history(
    *,
    capability: HistoricalCapability,
    fetch_page: Callable[[int | None, int | None, int], HistoricalPage[RawT]],
    timestamp_ms: Callable[[RawT], int],
    identity: Callable[[RawT], Hashable] | None = None,
    duplicate_payload: Callable[[RawT], object] | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    limit: int | None = None,
    now: datetime | None = None,
    on_page: Callable[[tuple[RawT, ...]], None] | None = None,
) -> HistoricalResult[RawT]:
    """Page one series with inclusive bounds and deterministic deduplication.

    With duplicate_payload, compare native rows independently of receipt metadata.
    Identical repeats keep their first receipt; different payloads for an identity
    fail the request. Other datasets keep their existing last-page-wins behavior.

    ``fetch_page(cursor, opposite_bound, page_limit)`` performs exactly one
    provider call.  A forward cursor is an inclusive start; a backward cursor
    is an inclusive end.  The callback declares endpoint exhaustion explicitly.
    """

    if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0):
        raise ValueError("limit must be a positive integer")
    if limit is not None and limit > capability.max_records:
        raise HistoricalPaginationLimitError("requested limit exceeds max_records")
    requested_start_ms = _ms(start_time) if start_time is not None else None
    requested_end_ms = _ms(end_time) if end_time is not None else None
    if (requested_start_ms is not None and requested_end_ms is not None
            and requested_start_ms > requested_end_ms):
        raise ValueError("start_time cannot be after end_time")

    now_value = _utc(now or datetime.now(timezone.utc))
    now_ms = _ms(now_value)
    cutoff_ms = (
        _ms(now_value - capability.retention) if capability.retention is not None
        else _ms(_months_before(now_value, capability.retention_months))
        if capability.retention_months is not None else None
    )
    effective_start_ms = requested_start_ms
    if cutoff_ms is not None:
        effective_start_ms = max(requested_start_ms, cutoff_ms) if requested_start_ms is not None else cutoff_ms
    truncated_start = (
        requested_start_ms is not None
        and cutoff_ms is not None
        and requested_start_ms < cutoff_ms
    )
    effective_end_ms = requested_end_ms
    if requested_start_ms is not None and effective_end_ms is None:
        effective_end_ms = now_ms

    duplicate_count = 0

    def result(rows: dict[Hashable, RawT], *, reason: HistoricalStopReason, pages: int) -> HistoricalResult[RawT]:
        ordered = tuple(sorted(rows.values(), key=lambda row: (timestamp_ms(row), str(key_of(row)))))
        return HistoricalResult(
            records=ordered,
            coverage=HistoricalCoverage(
                requested_start=_datetime(requested_start_ms),
                requested_end=_datetime(requested_end_ms),
                effective_start=_datetime(effective_start_ms),
                effective_end=_datetime(effective_end_ms),
                available_start=_datetime(timestamp_ms(ordered[0])) if ordered else None,
                available_end=_datetime(timestamp_ms(ordered[-1])) if ordered else None,
                retention_cutoff=_datetime(cutoff_ms),
                truncated_start=bool(truncated_start),
                stop_reason=reason,
                pages=pages,
                requested_limit=limit,
                returned_count=len(ordered),
                duplicate_count=duplicate_count,
            ),
        )

    key_of = identity or timestamp_ms
    if (effective_start_ms is not None and effective_end_ms is not None
            and effective_start_ms > effective_end_ms):
        return result({}, reason=HistoricalStopReason.RETENTION, pages=0)

    # A bounded start or an explicit multi-page count warrants backfill.  An
    # unbounded latest snapshot remains one provider page by design.
    backfill = requested_start_ms is not None or (limit is not None and limit > capability.page_limit)
    # A latest-N request must walk backwards; a forward request without a
    # requested start would otherwise begin at the retention cutoff.
    mode = capability.mode if requested_start_ms is not None else HistoricalPaginationMode.TIMESTAMP_BACKWARD
    cursor = (
        effective_start_ms if mode is HistoricalPaginationMode.TIMESTAMP_FORWARD
        else (effective_end_ms if effective_end_ms is not None else now_ms if backfill else None)
    )
    opposite = effective_end_ms if mode is HistoricalPaginationMode.TIMESTAMP_FORWARD else effective_start_ms
    rows: dict[Hashable, RawT] = {}

    for page_number in range(1, capability.max_pages + 1):
        remaining = capability.max_records - len(rows)
        if remaining <= 0:
            raise HistoricalPaginationLimitError("historical pagination exceeded max_records")
        page_limit = min(capability.page_limit, remaining)
        if limit is not None:
            # Allow one repeated boundary row without losing a requested
            # unique point on the final native page.
            page_limit = min(page_limit, limit - len(rows) + (1 if rows else 0))
        page = fetch_page(cursor, opposite, page_limit)
        if not page.records:
            return result(rows, reason=HistoricalStopReason.EMPTY_PAGE, pages=page_number)

        timestamps = [timestamp_ms(row) for row in page.records]
        accepted: list[RawT] = []
        for row, timestamp in zip(page.records, timestamps):
            if effective_start_ms is not None and timestamp < effective_start_ms:
                continue
            if effective_end_ms is not None and timestamp > effective_end_ms:
                continue
            key = key_of(row)
            if key in rows:
                duplicate_count += 1
                if duplicate_payload is not None:
                    if duplicate_payload(rows[key]) != duplicate_payload(row):
                        raise ValueError(f"conflicting historical observations for key {key}")
                    continue
            rows[key] = row
            accepted.append(row)
        if on_page is not None and accepted:
            on_page(tuple(accepted))
        newest, oldest = max(timestamps), min(timestamps)
        reached_bound = (
            effective_end_ms is not None and newest >= effective_end_ms
            if mode is HistoricalPaginationMode.TIMESTAMP_FORWARD
            else effective_start_ms is not None and oldest <= effective_start_ms
        )
        if reached_bound:
            if limit is not None and len(rows) > limit:
                ordered_keys = sorted(rows, key=lambda key: (timestamp_ms(rows[key]), str(key)))
                selected = ordered_keys[:limit] if mode is HistoricalPaginationMode.TIMESTAMP_FORWARD else ordered_keys[-limit:]
                rows = {key: rows[key] for key in selected}
            return result(rows, reason=HistoricalStopReason.RANGE_COMPLETE, pages=page_number)
        if limit is not None and len(rows) >= limit:
            ordered_keys = sorted(rows, key=lambda key: (timestamp_ms(rows[key]), str(key)))
            selected = ordered_keys[:limit] if mode is HistoricalPaginationMode.TIMESTAMP_FORWARD else ordered_keys[-limit:]
            return result({key: rows[key] for key in selected}, reason=HistoricalStopReason.LIMIT, pages=page_number)
        if not backfill:
            return result(rows, reason=HistoricalStopReason.SINGLE_PAGE, pages=page_number)

        next_cursor = (
            newest + capability.cursor_step_ms
            if mode is HistoricalPaginationMode.TIMESTAMP_FORWARD
            else oldest - capability.cursor_step_ms
        )
        if cursor is not None and (
            (mode is HistoricalPaginationMode.TIMESTAMP_FORWARD and next_cursor <= cursor)
            or (mode is HistoricalPaginationMode.TIMESTAMP_BACKWARD and next_cursor >= cursor)
        ):
            raise HistoricalPaginationProgressError("historical pagination did not advance")
        if page.exhausted:
            return result(rows, reason=HistoricalStopReason.PAGE_EXHAUSTED, pages=page_number)
        cursor = next_cursor

    raise HistoricalPaginationLimitError("historical pagination exceeded max_pages")


def sync_history(
    *,
    store: HistoricalStore[KeyT, RecordT],
    key: KeyT,
    fetch_history: Callable[[datetime | None, datetime], HistoricalResult[RecordT]],
    start_time: datetime | None,
    end_time: datetime,
    cursor_step: timedelta = timedelta(milliseconds=1),
    refresh_last: bool = False,
) -> HistoricalSyncResult[RecordT]:
    """Acquire only the missing tail and upsert it into an external store."""

    if cursor_step <= timedelta(0):
        raise ValueError("cursor_step must be positive")
    latest = store.latest_timestamp(key)
    fetch_start = max(
        (value for value in (
            _utc(start_time) if start_time else None,
            (_utc(latest) if refresh_last else _utc(latest) + cursor_step) if latest else None,
        ) if value is not None),
        default=None,
    )
    if fetch_start is not None and _utc(fetch_start) > _utc(end_time):
        return HistoricalSyncResult(None, latest, fetch_start, 0)
    fetched = fetch_history(fetch_start, end_time)
    if fetched.records:
        store.upsert(key, fetched.records)
    return HistoricalSyncResult(fetched, latest, fetch_start, len(fetched.records))


__all__ = [
    "CurrentBucketPolicy", "HistoricalCapability", "HistoricalCoverage",
    "HistoricalPage", "HistoricalPageOrder", "HistoricalPaginationError",
    "HistoricalPaginationLimitError", "HistoricalPaginationMode",
    "HistoricalPaginationProgressError", "HistoricalResult", "HistoricalStopReason",
    "HistoricalStore", "HistoricalSyncResult", "paginate_history", "sync_history",
]
