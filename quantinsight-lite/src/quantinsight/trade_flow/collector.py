"""Explicit, single-book ingestion. Only run() starts a WebSocket reader."""
from __future__ import annotations

from collections import OrderedDict
from contextvars import copy_context
from dataclasses import asdict, dataclass
from queue import Empty, Full, Queue
from threading import Event, Thread
import time
from typing import Callable, Protocol, cast

from .domain import Instrument, MINUTE_MS as MINUTE

# USD-M REST is limited to 48 h. Use the same operational cap for Spot.
USABLE_HISTORY_MS = 48 * 60 * MINUTE - MINUTE


class RecoveryStore(Protocol):
    max_batch: int

    def start_recovery(self, instrument, start_ms): ...
    def recovery_cursor(self, instrument): ...
    def retention_floor(self, instrument): ...
    def first_repairable_gap(self, instrument, before_ms): ...
    def ingest(self, instrument, events, *, now_ms, covered=None): ...
    def mark_gap(self, instrument, start_ms, end_ms, *, reason, now_ms): ...
    def advance_recovery(self, instrument, end_ms, *, reason, now_ms): ...


class RecentRecoveryStore(RecoveryStore, Protocol):
    """Suffix reconciliation also needs durable sub-minute evidence and membership checks."""
    def record_uncovered(self, instrument, start_ms, end_ms, *, reason, now_ms, advance=False): ...
    def verify_recent_membership(self, instrument, events, *, start_ms, end_ms, now_ms): ...


@dataclass(frozen=True)
class CollectionPolicy:
    bootstrap_minutes: int = 1
    page_size: int = 1000
    max_pages: int = 32
    max_attempts: int = 3
    backfill_seconds: float = 12
    request_timeout: float = 4
    publication_lag_ms: int = 5_000
    queue_capacity: int = 4096
    batch_size: int = 128
    flush_seconds: float = 0.25
    reconcile_seconds: float = 15
    idle_seconds: float = 30
    backoff_cap_seconds: float = 30
    max_consecutive_failures: int = 12

    def __post_init__(self):
        if not 1 <= self.page_size <= 1000 or not 1 <= self.bootstrap_minutes <= 48 * 60:
            raise ValueError("invalid REST page size or bootstrap window")
        for value in (self.page_size, self.bootstrap_minutes, self.max_pages, self.max_attempts,
                      self.queue_capacity, self.batch_size, self.max_consecutive_failures):
            if type(value) is not int or value <= 0:
                raise ValueError("queue and recovery budgets must be positive integers")
        for value in (self.backfill_seconds, self.request_timeout, self.flush_seconds,
                      self.reconcile_seconds, self.idle_seconds, self.backoff_cap_seconds):
            if not 0 < value < float("inf"):
                raise ValueError("time budgets must be finite and positive")
        if type(self.publication_lag_ms) is not int or self.publication_lag_ms < 0:
            raise ValueError("invalid publication lag")


@dataclass
class CollectorMetrics:
    connections: int = 0
    reconnects: int = 0
    overflows: int = 0
    idle_heartbeats: int = 0
    failed_heartbeats: int = 0
    live_records: int = 0
    rest_records: int = 0
    rest_requests: int = 0
    rest_retries: int = 0
    recoveries_incomplete: int = 0
    overlap_verified: int = 0
    overlap_pending: int = 0
    queue_high_water: int = 0
    max_live_event_to_receipt_ms: int = 0
    max_backfill_age_ms: int = 0
    last_error: str | None = None
    terminal_error: str | None = None


@dataclass(frozen=True)
class Recovery:
    start_ms: int
    target_ms: int
    next_ms: int
    requests: int
    reason: str | None
    skipped_ms: int = 0


class _RecoveryDeferred(Exception):
    pass


class FlowCollector:
    """One coordinator per canonical book. Network operations are dependency-injected."""

    def __init__(self, instrument: Instrument, adapter, store: RecoveryStore, *,
                 policy: CollectionPolicy | None = None,
                 clock_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000,
                 monotonic: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.instrument, self.adapter, self.store = instrument, adapter, store
        self.policy = policy or CollectionPolicy()
        if max(min(self.policy.page_size, getattr(adapter, "max_page_size", self.policy.page_size)),
               self.policy.batch_size) > store.max_batch:
            raise ValueError("REST page and live batch must fit store.max_batch")
        self.clock_ms, self.monotonic, self.sleep = clock_ms, monotonic, sleep
        self.metrics = CollectorMetrics()
        self._retry_not_before = 0.0
        self._live_witnesses = OrderedDict()
        # Stage-one custom stores implement mark_gap for range feeds. New journals
        # can restrict a transport outage to the still-unverified parts of a range.
        self._mark_uncovered = getattr(store, "record_uncovered", store.mark_gap)
        mode = getattr(adapter, "recovery_mode", "range")
        if mode != "range" and not callable(getattr(store, "record_uncovered", None)):
            raise ValueError("this feed requires a journal that preserves sub-minute coverage")
        if getattr(adapter, "recent_can_cover", False) and not callable(getattr(store, "verify_recent_membership", None)):
            raise ValueError("recent suffix reconciliation requires a journal with trade membership checks")
        if not getattr(adapter, "directional_enabled", True):
            raise ValueError("directional capture is disabled for this provider")

    def _target(self):
        return (self.clock_ms() - self.policy.publication_lag_ms) // MINUTE * MINUTE

    def _store_events(self, events, *, covered=None):
        result = self.store.ingest(self.instrument, events, now_ms=self.clock_ms(), covered=covered)
        for event in events:
            age = event.received_at_ms - event.event_time_ms
            if event.origin == "live":
                self._live_witnesses[event.native_id] = event
                self._live_witnesses.move_to_end(event.native_id)
                if len(self._live_witnesses) > self.policy.page_size:
                    self._live_witnesses.popitem(last=False)
                self.metrics.max_live_event_to_receipt_ms = max(self.metrics.max_live_event_to_receipt_ms, age)
            elif event.origin == "backfill":
                self.metrics.max_backfill_age_ms = max(self.metrics.max_backfill_age_ms, age)
        return result

    def recover(self, *, until_ms=None, cancelled=lambda: False) -> Recovery:
        """Reconcile closed UTC minutes in ascending order. Budgets include the REST witness."""
        target = self._target() if until_ms is None else min(until_ms, self._target())
        if type(target) is not int or target < 0 or target % MINUTE:
            raise ValueError("recovery target must be a closed UTC minute boundary")
        self.store.start_recovery(self.instrument, max(0, target - self.policy.bootstrap_minutes * MINUTE))
        frontier = self.store.recovery_cursor(self.instrument)
        start = cursor = frontier
        # A late conflict/gap can predate the search frontier. Spend at most one
        # recovery budget on the oldest repairable range once the backlog is current.
        repair = False
        if frontier >= target:
            gap = self.store.first_repairable_gap(self.instrument, target)
            if gap is not None:
                start = cursor = gap.start_ms
                target = min(target, gap.end_ms)
                repair = True
        p = self.policy
        deadline = self.monotonic() + p.backfill_seconds
        calls = 0

        mode = getattr(self.adapter, "recovery_mode", "range")
        page_size = min(p.page_size, getattr(self.adapter, "max_page_size", p.page_size))

        def fetch(callback=None, **params):
            nonlocal calls
            for attempt in range(p.max_attempts):
                remaining = deadline - self.monotonic()
                if calls >= p.max_pages or remaining <= 0 or cancelled():
                    raise _RecoveryDeferred("recovery budget exhausted or cancelled")
                if self.monotonic() < self._retry_not_before:
                    raise _RecoveryDeferred("provider cooldown")
                calls += 1
                self.metrics.rest_requests += 1
                try:
                    read = callback or self.adapter.fetch_page
                    return read(self.instrument, timeout=min(remaining, p.request_timeout), **params)
                except OSError as exc:
                    status = getattr(exc, "status", None) or getattr(getattr(exc, "response", None), "status_code", None)
                    if (status is not None and status not in (418, 429, 500, 502, 503, 504)
                            and getattr(exc, "retry_after_s", None) is None):
                        raise _RecoveryDeferred(str(exc)) from exc
                    wait = getattr(exc, "retry_after_s", None)
                    if wait is None:
                        wait = min(p.backoff_cap_seconds, 0.25 * 2 ** min(attempt, 10))
                    self._retry_not_before = self.monotonic() + max(0, wait)
                    if (attempt + 1 == p.max_attempts or calls == p.max_pages
                            or wait >= deadline - self.monotonic() or cancelled()):
                        raise _RecoveryDeferred(str(exc)) from exc
                    self.metrics.rest_retries += 1
                    self.sleep(wait)
                except ValueError as exc:
                    raise _RecoveryDeferred(f"invalid REST data: {exc}") from exc

        reason = None
        skipped_ms = 0
        try:
            # A short empty page outside retention cannot establish zero volume.
            now = self.clock_ms()
            rest_floor = max(0, now - getattr(self.adapter, "history_ms", USABLE_HISTORY_MS),
                             getattr(self.adapter, "history_floor", lambda book: 0)(self.instrument))
            journal_floor = max(self.store.retention_floor(self.instrument),
                                (now - getattr(self.store, "retention_ms", USABLE_HISTORY_MS)) // MINUTE * MINUTE)
            floor = max(rest_floor, journal_floor)
            if cursor < min(target, floor):
                skipped_ms = min(target, floor) - cursor
                reason = ("unrecoverable:outside_rest_window" if rest_floor >= min(target, floor)
                          else "unrecoverable:journal_retention")
                cursor = min(target, floor)
                if repair:
                    self.store.mark_gap(self.instrument, start, cursor, reason=reason,
                                        now_ms=self.clock_ms())
                else:
                    self.store.advance_recovery(self.instrument, cursor, reason=reason,
                                                now_ms=self.clock_ms())
            if mode in ("recent", "stream_only"):
                if cursor < target or mode == "recent" and self.adapter.recent_can_cover and self._live_witnesses:
                    cursor, lost, note = self._recent_recovery(
                        cursor, target, repair, mode, page_size, fetch, deadline, cancelled
                    )
                    skipped_ms += lost
                    reason = note or reason
                if reason:
                    self.metrics.recoveries_incomplete += 1
                    self.metrics.last_error = reason
                return Recovery(start, target, cursor, calls, reason, skipped_ms)
            if cursor < target:
                witness = fetch(limit=1)
                if not witness.events:
                    raise _RecoveryDeferred("no REST publication watermark")
                visible = max(event.event_time_ms for event in witness.events)
                if visible > self.clock_ms() + 5_000:
                    raise _RecoveryDeferred("REST watermark ahead of local clock")
            while cursor < target:
                end = min(target, (cursor // MINUTE + 1) * MINUTE)
                if visible < end:
                    raise _RecoveryDeferred("REST has not published a later aggregate yet")
                # Split saturated time ranges. Equal timestamps need no invented ID adjacency.
                stack = [(cursor, end)]
                while stack:
                    left, right = stack.pop()
                    page = fetch(start_ms=left, end_ms=right - 1, limit=page_size)
                    events = page.events
                    if any(event.instrument != self.instrument or not left <= event.event_time_ms < right
                           for event in events):
                        raise _RecoveryDeferred("REST returned a different instrument or time range")
                    self.metrics.rest_records += len(events)
                    if page.exhausted:
                        result = self._store_events(events, covered=(left, right))
                        if result.overload or result.expired or result.conflicts:
                            raise _RecoveryDeferred("journal could not certify REST range")
                        cursor = right
                    else:
                        self._store_events(events)
                        if len(events) < page_size and right - left == 1:
                            raise _RecoveryDeferred("range lacks boundary evidence at source resolution")
                        if right - left == 1:
                            skipped_ms += right - left
                            reason = "unrecoverable:mvp_saturated_millisecond"
                            if repair:
                                self.store.mark_gap(self.instrument, left, right, reason="unrecoverable:mvp_saturated_millisecond",
                                                    now_ms=self.clock_ms())
                            else:
                                self.store.advance_recovery(self.instrument, right, reason="unrecoverable:mvp_saturated_millisecond",
                                                            now_ms=self.clock_ms())
                            cursor = right
                        else:
                            mid = (left + right) // 2
                            stack.extend(((mid, right), (left, mid)))
        except _RecoveryDeferred as exc:
            reason = str(exc)
            if cursor < target:
                self._mark_uncovered(self.instrument, cursor, target, reason="pending_rest_recovery",
                                    now_ms=self.clock_ms())
        if reason:
            self.metrics.recoveries_incomplete += 1
            self.metrics.last_error = reason
        return Recovery(start, target, cursor, calls, reason, skipped_ms)

    def _recent_recovery(self, cursor, target, repair, mode, page_size, fetch, deadline, cancelled):
        """Stitch only complete interiors of independently witnessed recent REST suffixes."""
        store = cast(RecentRecoveryStore, self.store)
        book, now = self.instrument, self.clock_ms()
        rows = ()
        if mode == "recent":
            rows = fetch(self.adapter.fetch_recent, limit=page_size)
            if len(rows) > page_size or any(e.instrument != book or e.event_time_ms > now+5000 for e in rows):
                raise _RecoveryDeferred("invalid recent trade suffix")
            self.metrics.rest_records += len(rows)
            result = self._store_events(rows)
            if result.conflicts or result.overload:
                raise _RecoveryDeferred("conflicting or overloaded recent observations")
        bounded = mode == "recent" and self.adapter.recent_can_cover
        if bounded and rows:
            full_left = max(store.retention_floor(book), min(e.event_time_ms for e in rows) + 1)
            full_right = min(now, max(e.event_time_ms for e in rows))
            if full_left < full_right and not store.verify_recent_membership(
                book, rows, start_ms=full_left, end_ms=full_right, now_ms=self.clock_ms()
            ):
                raise _RecoveryDeferred("recent REST suffix omitted a previously observed trade")
        if not bounded or rows:
            earliest = min(e.event_time_ms for e in rows) + 1 if bounded else target
            skip_to = min(target, earliest)
            note = "unrecoverable:outside_recent_suffix" if bounded else "unrecoverable:no_equivalent_range_proof"
            lost = 0
            if cursor < skip_to:
                lost = store.record_uncovered(book, cursor, skip_to, reason=note, now_ms=now, advance=not repair)
                cursor = skip_to if repair else store.recovery_cursor(book)
            if not bounded:
                return cursor, lost, note if lost else None
        else:
            raise _RecoveryDeferred("empty recent response provides no coverage")
        # Even while the economic minute is open, persist the demonstrated portion.
        # Successive suffixes can then close a minute that no single response spans.
        left = max(earliest, store.retention_floor(book), cursor)
        right = min(max(e.event_time_ms for e in rows), now)
        if repair:
            right = min(right, target)
        if left < right and any(e.native_id in self._live_witnesses and e.compatible_with(self._live_witnesses[e.native_id])
                                for e in rows):
            for _ in range(self.policy.max_pages):
                if left >= right or cancelled() or self.monotonic() >= deadline:
                    break
                end = min(right, (left // MINUTE + 1) * MINUTE)
                batch = [e for e in rows if left <= e.event_time_ms < end]
                admission = self._store_events(batch, covered=(left, end))
                if admission.conflicts or admission.overload or admission.expired:
                    break
                left = end
            cursor = max(cursor, left) if repair else store.recovery_cursor(book)
        if cursor < target:
            store.record_uncovered(book, cursor, target, reason="pending_recent_witness", now_ms=self.clock_ms())
            return cursor, lost, "recent suffix lacks a complete compatible live overlap"
        return cursor, lost, note if lost else None

    def _overlap(self, first, timeout):
        """Re-read the first live ID after connecting without declaring temporal coverage."""
        metrics = self.metrics
        if timeout <= 0 or self.monotonic() < self._retry_not_before:
            metrics.overlap_pending += 1
            return
        mode = getattr(self.adapter, "recovery_mode", "range")
        if mode == "stream_only":
            metrics.overlap_pending += 1
            return
        metrics.rest_requests += 1
        try:
            if mode == "recent":
                count = min(self.policy.page_size, getattr(self.adapter, "max_page_size", self.policy.page_size))
                if hasattr(self.adapter, "fetch_identity"):
                    recent = self.adapter.fetch_identity(self.instrument, first.native_id, timeout=timeout)
                else:
                    recent = self.adapter.fetch_recent(self.instrument, limit=count, timeout=timeout)
                events = tuple(e for e in recent if e.native_id == first.native_id)
            else:
                page = self.adapter.fetch_page(self.instrument, from_id=first.native_id, limit=1, timeout=timeout)
                events = page.events
        except (OSError, ValueError) as exc:
            wait = getattr(exc, "retry_after_s", None)
            if wait is not None:
                self._retry_not_before = max(self._retry_not_before, self.monotonic() + wait)
            metrics.last_error = str(exc)
            events = ()
        if events and events[0].instrument == self.instrument and events[0].native_id == first.native_id:
            repeated = events[0]
            metrics.rest_records += 1
            result = self._store_events((repeated,))
            if repeated.compatible_with(first) and not (result.conflicts or result.overload or result.expired):
                metrics.overlap_verified += 1
                return
        metrics.overlap_pending += 1
        self.store.mark_gap(self.instrument, first.event_time_ms, first.event_time_ms+1,
                            reason="rest_overlap_pending", now_ms=self.clock_ms())

    def _mark_disconnect(self, reason):
        now = self.clock_ms()
        cursor = self.store.recovery_cursor(self.instrument)
        if cursor is not None and cursor <= now:
            self._mark_uncovered(self.instrument, cursor, now + 1, reason=reason, now_ms=now)

    def run(self, *, duration_seconds=None, stop: Event | None = None):
        """Collect until stopped. Storage failures propagate and preserve committed cursors."""
        if duration_seconds is not None and not 0 < duration_seconds < float("inf"):
            raise ValueError("duration must be positive and finite")
        stop = stop if stop is not None else Event()
        deadline = self.monotonic() + duration_seconds if duration_seconds is not None else float("inf")
        stopped = lambda: stop.is_set() or self.monotonic() >= deadline
        p = self.policy
        self.store.start_recovery(self.instrument, max(0, self._target() - p.bootstrap_minutes * MINUTE))
        failures = 0
        initial_connections = self.metrics.connections
        self.metrics.terminal_error = None
        while not stopped():
            cooldown = min(self._retry_not_before, deadline) - self.monotonic()
            if cooldown > 0:
                if self.sleep is time.sleep:
                    stop.wait(cooldown)
                else:
                    self.sleep(cooldown)
                continue
            if failures:
                self.metrics.reconnects += 1
            # Catch transport errors only while opening/reading, not during journal commits.
            try:
                context = self.adapter.stream(self.instrument, open_timeout=min(p.request_timeout, deadline-self.monotonic()),
                                              max_queue=min(128, p.queue_capacity))
                socket = context.__enter__()
            except ValueError as exc:
                self.metrics.last_error = f"invalid listing or subscription: {exc}"
                self.metrics.terminal_error = "listing_or_subscription_invalid"
                self._mark_disconnect("listing_or_subscription_invalid")
                break
            except Exception as exc:
                wait = getattr(exc, "retry_after_s", None)
                if wait is not None:
                    self._retry_not_before = max(self._retry_not_before, self.monotonic() + wait)
                failure = f"connection: {type(exc).__name__}: {exc}"
            else:
                self.metrics.connections += 1
                connected_at = self.monotonic()
                try:
                    failure, had_data = self._connected(socket, stopped, deadline)
                    if had_data and self.monotonic() - connected_at >= p.idle_seconds:
                        failures = 0
                finally:
                    context.__exit__(None, None, None)
                if failure is None:
                    break
            self.metrics.last_error = failure
            self._mark_disconnect("websocket_overload" if failure == "queue_overflow" else "websocket_interruption")
            failures += 1
            if failures >= p.max_consecutive_failures:
                self.metrics.terminal_error = "reconnect_budget_exhausted"
                break
            wait = min(p.backoff_cap_seconds, 0.25 * 2 ** min(failures - 1, 10), max(0, deadline-self.monotonic()))
            if not stopped():
                if self.sleep is time.sleep:
                    stop.wait(wait)
                else:
                    self.sleep(wait)
        if self.metrics.terminal_error is None and self.metrics.connections == initial_connections:
            self.metrics.terminal_error = "no_connection"
        return asdict(self.metrics)

    def _connected(self, socket, stopped, deadline):
        p, metrics = self.policy, self.metrics
        inbox = Queue(maxsize=p.queue_capacity)
        done = Event()
        problems = []
        had_data = False

        def read():
            last = self.monotonic()
            probed_idle = False
            control = getattr(socket, "control_generation", 0)
            try:
                while not done.is_set() and not stopped():
                    try:
                        event = socket.receive(timeout=min(0.5, p.idle_seconds))
                    except TimeoutError:
                        generation = getattr(socket, "control_generation", 0)
                        if generation != control:
                            control = generation
                            last = self.monotonic()
                            probed_idle = False
                        if self.monotonic() - last < p.idle_seconds:
                            continue
                        if probed_idle:
                            raise TimeoutError("no trades across two idle windows")
                        if stopped() or done.is_set():
                            break
                        metrics.idle_heartbeats += 1
                        if not socket.heartbeat(min(1.0, p.idle_seconds)):
                            metrics.failed_heartbeats += 1
                            raise TimeoutError("no WebSocket pong after idle deadline")
                        last = self.monotonic()
                        probed_idle = True
                        continue
                    if event.instrument != self.instrument or event.event_time_ms > self.clock_ms() + 5_000:
                        raise ValueError("wrong book or future execution on stream")
                    last = self.monotonic()
                    probed_idle = False
                    try:
                        inbox.put_nowait(event)
                    except Full:
                        metrics.overflows += 1
                        problems.append("queue_overflow")
                        return
                    metrics.queue_high_water = max(metrics.queue_high_water, inbox.qsize())
            except Exception as exc:
                problems.append(f"{type(exc).__name__}: {exc}")
            finally:
                done.set()

        reader = Thread(target=copy_context().run, args=(read,), name="quantinsight-aggtrade-reader")
        reader.start()
        batch = []
        flush_at = self.monotonic() + p.flush_seconds
        reconcile_at = self.monotonic()
        try:
            while True:
                if not done.is_set() and not stopped() and self.monotonic() >= reconcile_at:
                    self.recover(cancelled=lambda: stopped() or done.is_set())
                    reconcile_at = self.monotonic() + p.reconcile_seconds
                if (done.is_set() or stopped()) and inbox.empty():
                    break
                try:
                    batch.append(inbox.get(timeout=min(0.1, p.flush_seconds)))
                except Empty:
                    pass
                if batch and (len(batch) >= p.batch_size or self.monotonic() >= flush_at):
                    self._store_events(batch)
                    if not had_data and not stopped():
                        self._overlap(batch[0], min(p.request_timeout, deadline-self.monotonic()))
                    metrics.live_records += len(batch)
                    had_data = True
                    batch = []
                    flush_at = self.monotonic() + p.flush_seconds
        finally:
            done.set()
            reader.join()
        # The reader can enqueue its final observation while the main thread is stopping.
        while not inbox.empty():
            batch.append(inbox.get_nowait())
            if len(batch) >= p.batch_size:
                self._store_events(batch)
                metrics.live_records += len(batch)
                had_data = True
                batch = []
        if batch:
            self._store_events(batch)
            metrics.live_records += len(batch)
            had_data = True
        return (problems[0] if problems else None), had_data
