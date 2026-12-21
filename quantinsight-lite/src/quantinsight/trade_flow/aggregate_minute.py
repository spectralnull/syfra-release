"""Reduce one UTC minute of version-selected canonical books into a comparable flow."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext
from hashlib import sha256
import json

from .domain import Bucket, Instrument, MINUTE_MS, PathRange, Volumes, _CONTEXT
from .series_spec import QualityPolicy, SeriesSpec

_ZERO = Decimal(0)
_EMPTY = Volumes(_ZERO, _ZERO, _ZERO)
_UNAVAILABLE = Volumes(None, None, None)
_RATIO_CONTEXT = Context(prec=34, rounding=ROUND_HALF_EVEN)


def normalized_flow(buy: Decimal, sell: Decimal) -> Decimal | None:
    """Ratio of signed to classified volume, rounded once to 34 significant digits."""
    with localcontext(_CONTEXT):
        classified, delta = buy + sell, buy - sell
    if not classified:
        return None
    with localcontext(_RATIO_CONTEXT):
        return delta / classified


def _wire(number: Decimal | None) -> str | None:
    return None if number is None else str(number)


@dataclass(frozen=True, slots=True)
class ComponentFlow:
    """Input as known at the decision cutoff, including its original units and evidence."""
    instrument: Instrument
    bucket: Bucket | None
    selected: Volumes | None
    eligible: bool
    contributing: bool
    delayed: bool
    reasons: tuple[str, ...]

    @property
    def present(self) -> bool:
        return self.bucket is not None

    @property
    def coverage(self) -> str:
        return self.bucket.quality.coverage if self.bucket is not None else "missing"

    def to_dict(self) -> dict:
        return {"book": self.instrument.book, "present": self.present, "eligible": self.eligible,
                "contributing": self.contributing, "delayed": self.delayed, "coverage": self.coverage,
                "reasons": list(self.reasons), "selected": self.selected.to_dict() if self.selected else None,
                "bucket": self.bucket.to_dict() if self.bucket is not None else None}


@dataclass(frozen=True, slots=True)
class MinuteFlow:
    spec: SeriesSpec
    start_ms: int
    available_at_ms: int
    revision: str
    components: tuple[ComponentFlow, ...]
    volumes: Volumes
    path: PathRange | None
    excluded_known: Decimal
    excluded_complete: bool

    @property
    def end_ms(self) -> int:
        return self.start_ms + MINUTE_MS

    @property
    def buy(self) -> Decimal | None:
        return self.volumes.buy

    @property
    def sell(self) -> Decimal | None:
        return self.volumes.sell

    @property
    def unknown(self) -> Decimal | None:
        return self.volumes.unknown

    @property
    def delta(self) -> Decimal | None:
        return self.volumes.delta

    @property
    def classified(self) -> Decimal | None:
        with localcontext(_CONTEXT):
            return None if self.buy is None else self.buy + self.sell

    @property
    def normalized_delta(self) -> Decimal | None:
        return None if self.buy is None else normalized_flow(self.buy, self.sell)

    @property
    def complete(self) -> bool:
        return all(c.eligible for c in self.components)

    @property
    def finalized(self) -> bool:
        return all(c.bucket is not None and c.bucket.quality.finalized for c in self.components)

    @property
    def expected_books(self) -> tuple[str, ...]:
        return tuple(c.instrument.book for c in self.components)

    @property
    def present_books(self) -> tuple[str, ...]:
        return tuple(c.instrument.book for c in self.components if c.present)

    @property
    def eligible_books(self) -> tuple[str, ...]:
        return tuple(c.instrument.book for c in self.components if c.eligible)

    @property
    def contributing_books(self) -> tuple[str, ...]:
        return tuple(c.instrument.book for c in self.components if c.contributing)

    @property
    def missing_books(self) -> tuple[str, ...]:
        return tuple(c.instrument.book for c in self.components if not c.present)

    @property
    def delayed_books(self) -> tuple[str, ...]:
        return tuple(c.instrument.book for c in self.components if c.delayed)

    @property
    def gap_books(self) -> tuple[str, ...]:
        return tuple(c.instrument.book for c in self.components if c.coverage == "gap")

    @property
    def unvalued_books(self) -> tuple[str, ...]:
        return tuple(c.instrument.book for c in self.components
                     if c.bucket is not None and c.bucket.record_count and c.selected is None)

    def to_dict(self) -> dict:
        return {"series": self.spec.to_dict(),
                "start_ms": self.start_ms, "end_ms": self.end_ms, "available_at_ms": self.available_at_ms,
                "revision": self.revision, **self.volumes.to_dict(), "delta": _wire(self.delta),
                "classified": _wire(self.classified), "normalized_delta": _wire(self.normalized_delta),
                "path": None if self.path is None else {"low": str(self.path.low), "high": str(self.path.high)},
                "complete": self.complete, "finalized": self.finalized, "excluded_known": str(self.excluded_known),
                "excluded_complete": self.excluded_complete, "unvalued_books": list(self.unvalued_books),
                "components": [c.to_dict() for c in self.components]}


def _select(spec: SeriesSpec, bucket: Bucket) -> tuple[Volumes | None, str | None]:
    if not bucket.record_count:
        # No rate is needed to value the empty sum in any requested unit.
        if bucket.quality.complete:
            return _EMPTY, None
        return None, "empty_without_coverage"
    if spec.unit == "usd":
        methods = bucket.quality.usd_methods
        if bucket.quality.usd_missing_records:
            return None, "missing_fx"
        if len(methods) != 1:
            return None, "mixed_fx_methods"
        if methods[0] not in ("native_usd", spec.conversion):
            return None, "incompatible_fx_method"
    return getattr(bucket, spec.unit), None


def _component(spec: SeriesSpec, book: Instrument, bucket: Bucket | None) -> ComponentFlow:
    if bucket is None:
        return ComponentFlow(book, None, None, False, False, False, ("missing_bucket",))
    quality = bucket.quality
    volumes, issue = _select(spec, bucket)
    reasons = []
    if not quality.complete:
        reasons.append(quality.coverage)
    if not quality.finalized:
        reasons.append("not_finalized")
    if issue:
        reasons.append(issue)
    eligible = not reasons
    delayed = spec.max_delay_ms is not None and bucket.available_at_ms > bucket.end_ms + spec.max_delay_ms
    if delayed:
        reasons.append("late_publication")
    if quality.unknown_side_records:
        reasons.append("unknown_side")
    return ComponentFlow(book, bucket, volumes, eligible, volumes is not None, delayed, tuple(reasons))


def reduce_minute(spec: SeriesSpec, start_ms: int, buckets: Mapping[Instrument, Bucket], *, as_of_ms: int) -> MinuteFlow:
    """Assess one version per book. Future publications are indistinguishable from absent inputs.

    The delay threshold diagnoses *publication of this revision*. A source without
    a bucket has no measured latency; its silence cannot certify an empty interval.
    """
    if type(start_ms) is not int or start_ms < 0 or start_ms % MINUTE_MS:
        raise ValueError("expected a non-negative UTC minute boundary")
    if type(as_of_ms) is not int or as_of_ms < start_ms:
        raise ValueError("decision cutoff must be at or after the minute start")
    if any(book not in spec.books for book in buckets):
        raise ValueError("bucket from a book outside the series composition")
    components = []
    for book in spec.books:
        bucket = buckets.get(book)
        if bucket is not None:
            if not isinstance(bucket, Bucket) or bucket.instrument != book or bucket.start_ms != start_ms:
                raise ValueError("input book or minute does not match its bucket")
            if bucket.available_at_ms > as_of_ms:
                bucket = None
            else:
                bucket._validate_replay()
        components.append(_component(spec, book, bucket))

    if spec.policy is QualityPolicy.STRICT and not all(c.eligible for c in components):
        components = [replace(c, contributing=False, reasons=c.reasons + ("strict_universe_incomplete",))
                      if c.contributing else c for c in components]
    selected = [c.selected for c in components if c.contributing]
    with localcontext(_CONTEXT):
        volumes = (Volumes(sum((v.buy for v in selected), _ZERO), sum((v.sell for v in selected), _ZERO),
                           sum((v.unknown for v in selected), _ZERO)) if selected else _UNAVAILABLE)
        excluded_known = sum((c.selected.buy + c.selected.sell + c.selected.unknown for c in components
                              if c.selected is not None and not c.contributing), _ZERO)
    # The observed-path extrema are available for a single complete trajectory.
    path = None
    if len(components) == 1 and components[0].eligible:
        bucket = components[0].bucket
        path = getattr(bucket, spec.unit + "_path") if bucket.record_count else PathRange(_ZERO, _ZERO)
    excluded_complete = all(c.bucket is not None and c.bucket.quality.complete and c.selected is not None
                            for c in components)
    clock = max((c.bucket.available_at_ms for c in components if c.present), default=0)
    if any(not c.present or not c.bucket.quality.finalized for c in components):
        clock = max(clock, min(as_of_ms, start_ms + MINUTE_MS))
    # Content-addressed even for independent offline tapes sharing revision numbers.
    # The decision cutoff itself is not part of an unchanged input revision.
    dependency = [spec.series_id, start_ms, [c.bucket.to_dict() if c.present else None for c in components]]
    revision = sha256(json.dumps(dependency, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
    return MinuteFlow(spec, start_ms, clock, revision, tuple(components), volumes, path,
                      excluded_known, excluded_complete)
