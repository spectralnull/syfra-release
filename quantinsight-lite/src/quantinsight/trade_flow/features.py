"""Versioned causal features of fixed-universe directional Trade Flow, on UTC minutes.

Signed quantities always refer to classified aggressor volume. Snapshots also carry
unknown-side volume, qualified source counts, dependency clocks and revision IDs.
"""
from __future__ import annotations

from collections import Counter, deque
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from decimal import Context, Decimal, Inexact, InvalidOperation, Overflow, ROUND_HALF_EVEN, localcontext
from hashlib import sha256
from typing import Literal

from .aggregate_minute import MinuteFlow
from .domain import MINUTE_MS, Instrument
from .series_spec import QualityPolicy, SeriesSpec


FEATURE_VERSION = "trade_flow.features.v1"
Perspective = Literal["as_known", "reconciled"]
FeatureState = Literal["valid", "partial", "unavailable"]
_ZERO = Decimal(0)
# Products/squared sums for variance need twice the precision of the canonical
# bucket accumulators. Division and roots have a separate published precision.
_EXACT = Context(prec=512, rounding=ROUND_HALF_EVEN, traps=[Inexact, InvalidOperation, Overflow])
_RATIO = Context(prec=34, rounding=ROUND_HALF_EVEN)
_SCALARS = ("rolling_delta", "delta_rate", "normalized_delta", "buy_aggression_ratio",
            "delta_zscore", "breadth_positive", "breadth_negative", "breadth_neutral", "concentration")


def _digest(*parts: object) -> str:
    return sha256("|".join(str(p) for p in parts).encode("ascii")).hexdigest()


def _ratio(a: Decimal | int, b: Decimal | int) -> Decimal:
    with localcontext(_RATIO):
        return Decimal(a) / Decimal(b)


@dataclass(frozen=True, slots=True)
class FeatureConfig:
    windows: tuple[int, ...] = (15, 30, 60, 120, 240)
    z_history_minutes: int = 60
    reject_delayed: bool = False

    def __post_init__(self):
        windows = tuple(self.windows)
        if not windows or len(windows) > 16 or any(type(w) is not int or not 1 <= w <= 10_080 for w in windows):
            raise ValueError("choose 1 to 16 window lengths between 1 and 10080 UTC minutes")
        if len(set(windows)) != len(windows):
            raise ValueError("duplicate feature window")
        if type(self.z_history_minutes) is not int or not 2 <= self.z_history_minutes <= 10_080:
            raise ValueError("delta z-score requires 2 to 10080 preceding UTC minutes")
        if type(self.reject_delayed) is not bool:
            raise ValueError("reject_delayed must be boolean")
        object.__setattr__(self, "windows", tuple(sorted(windows)))

    @property
    def config_id(self) -> str:
        return _digest(FEATURE_VERSION, self.windows, self.z_history_minutes, self.reject_delayed)


@dataclass(frozen=True, slots=True)
class FeatureValue:
    value: Decimal | None
    unit: str
    state: FeatureState
    reasons: tuple[str, ...]
    available_at_ms: int
    revision: str
    finalized: bool

    @property
    def eligible(self) -> bool:
        return self.state == "valid"

    def to_dict(self) -> dict:
        return {**asdict(self), "eligible": self.eligible, "reasons": list(self.reasons),
                "value": None if self.value is None else str(self.value)}


@dataclass(frozen=True, slots=True)
class VenueFeature:
    book: Instrument
    present_minutes: int
    eligible_minutes: int
    contributing_minutes: int
    gap_minutes: int
    delayed_minutes: int
    reasons: tuple[tuple[str, int], ...]
    buy: Decimal | None
    sell: Decimal | None
    unknown: Decimal | None
    volume_share: FeatureValue
    delta_contribution: FeatureValue
    # Only eligible observations enter the breadth classification.
    breadth_direction: Literal["positive", "negative", "neutral"] | None

    def to_dict(self) -> dict:
        return dict(book=self.book.book, present_minutes=self.present_minutes,
                    eligible_minutes=self.eligible_minutes, contributing_minutes=self.contributing_minutes,
                    gap_minutes=self.gap_minutes, delayed_minutes=self.delayed_minutes, reasons=dict(self.reasons),
                    buy=None if self.buy is None else str(self.buy), sell=None if self.sell is None else str(self.sell),
                    unknown=None if self.unknown is None else str(self.unknown),
                    volume_share=self.volume_share.to_dict(), delta_contribution=self.delta_contribution.to_dict(),
                    breadth_direction=self.breadth_direction)


@dataclass(frozen=True, slots=True)
class WindowCoverage:
    seen_minutes: int
    expected_minutes: int
    complete_minutes: int
    finalized_minutes: int
    observed_minutes: int
    eligible_duration_seconds: int | None
    expected_source_minutes: int
    eligible_source_minutes: int
    gap_source_minutes: int
    delayed_source_minutes: int
    # Sum of the actual stage-3 contributions, including in ineligible windows.
    buy: Decimal | None
    sell: Decimal | None
    unknown: Decimal | None
    breadth_venues: int

    def to_dict(self) -> dict:
        return {k: str(v) if isinstance(v, Decimal) else v for k, v in asdict(self).items()}


@dataclass(frozen=True, slots=True)
class FeatureSnapshot:
    spec: SeriesSpec
    config: FeatureConfig
    perspective: Perspective
    window_minutes: int
    event_time_ms: int
    anchor_ms: int
    known_at_ms: int | None
    decision_at_ms: int
    available_at_ms: int
    revision: str
    finalized: bool
    coverage: WindowCoverage
    venues: tuple[VenueFeature, ...]
    rolling_delta: FeatureValue
    delta_rate: FeatureValue
    normalized_delta: FeatureValue
    buy_aggression_ratio: FeatureValue
    delta_zscore: FeatureValue
    breadth_positive: FeatureValue
    breadth_negative: FeatureValue
    breadth_neutral: FeatureValue
    concentration: FeatureValue
    z_history_count: int
    z_mean: Decimal | None
    z_stddev: Decimal | None

    @property
    def version(self) -> str:
        return FEATURE_VERSION

    @property
    def config_id(self) -> str:
        return self.config.config_id

    @property
    def window_start_ms(self) -> int:
        return self.event_time_ms - self.window_minutes * MINUTE_MS

    @property
    def eligible(self) -> bool:
        """Whether the full flow window is eligible. Each requested metric has its own gate."""
        return (self.coverage.complete_minutes == self.window_minutes
                and not (self.config.reject_delayed and self.coverage.delayed_source_minutes))

    def for_strategy(self, name: str, *, allow_partial: bool = False) -> Decimal | None:
        """Deliver a scalar only from an as-known decision. Research can inspect the typed value directly."""
        if name not in _SCALARS or type(allow_partial) is not bool:
            raise ValueError("choose a scalar feature and a boolean partial policy")
        if self.perspective != "as_known":
            return None
        item = getattr(self, name)
        return item.value if item.eligible or allow_partial and item.state == "partial" else None

    def to_dict(self) -> dict:
        return {"version": self.version, "series": self.spec.to_dict(), "config_id": self.config_id,
                "windows": list(self.config.windows), "z_history_minutes": self.config.z_history_minutes,
                "reject_delayed": self.config.reject_delayed,
                "perspective": self.perspective, "window_minutes": self.window_minutes,
                "window_start_ms": self.window_start_ms, "event_time_ms": self.event_time_ms,
                "anchor_ms": self.anchor_ms, "known_at_ms": self.known_at_ms, "decision_at_ms": self.decision_at_ms,
                "available_at_ms": self.available_at_ms, "revision": self.revision, "finalized": self.finalized,
                "eligible": self.eligible, "coverage": self.coverage.to_dict(),
                "venues": [r.to_dict() for r in self.venues],
                "z_history_count": self.z_history_count, "z_mean": None if self.z_mean is None else str(self.z_mean),
                "z_stddev": None if self.z_stddev is None else str(self.z_stddev),
                "features": {k: getattr(self, k).to_dict() for k in _SCALARS}}


class _Evidence:
    """XOR of unique UTC-minute hash leaves plus a monotone FIFO maximum clock."""
    def __init__(self):
        self.digest = 0
        self.clocks = deque()

    def add(self, key, clock, digest):
        self.digest ^= digest
        while self.clocks and self.clocks[-1][1] <= clock:
            self.clocks.pop()
        self.clocks.append((key, clock))

    def drop(self, key, digest):
        self.digest ^= digest
        if self.clocks and self.clocks[0][0] == key:
            self.clocks.popleft()

    @property
    def available(self):
        return self.clocks[0][1] if self.clocks else 0


@dataclass(slots=True)
class _Sample:
    flow: MinuteFlow
    leaf: int
    delta: Decimal | None
    rate_duration_known: bool
    delayed: bool

    @classmethod
    def from_minute(cls, flow):
        return cls(flow, int(flow.revision, 16), flow.delta,
                   all(c.eligible for c in flow.components if c.contributing),
                   any(c.delayed for c in flow.components))


class _SourceSum:
    def __init__(self):
        self.present = self.eligible = self.contributing = self.gap = self.delayed = 0
        self.buy = self.sell = self.unknown = _ZERO
        self.eligible_buy = self.eligible_sell = self.eligible_unknown = _ZERO
        self.reasons = Counter()

    def update(self, component, sign):
        self.present += component.present * sign
        self.eligible += component.eligible * sign
        self.contributing += component.contributing * sign
        self.gap += (component.coverage == "gap") * sign
        self.delayed += component.delayed * sign
        for reason in component.reasons:
            self.reasons[reason] += sign
            if not self.reasons[reason]:
                del self.reasons[reason]
        v = component.selected
        if component.contributing:
            self.buy += sign * v.buy
            self.sell += sign * v.sell
            self.unknown += sign * v.unknown
        if component.eligible:
            self.eligible_buy += sign * v.buy
            self.eligible_sell += sign * v.sell
            self.eligible_unknown += sign * v.unknown


class _Window:
    def __init__(self, size, books):
        self.size = size
        self.seen = self.complete = self.finalized = self.observed = self.uncertain_duration = 0
        self.buy = self.sell = self.unknown = _ZERO
        self.sources = [_SourceSum() for _ in books]
        self.evidence = _Evidence()

    def update(self, sample, sign):
        m = sample.flow
        if sign == 1:
            self.evidence.add(m.start_ms, m.available_at_ms, sample.leaf)
        else:
            self.evidence.drop(m.start_ms, sample.leaf)
        self.seen += sign
        self.complete += sign * m.complete
        self.finalized += sign * m.finalized
        if sample.delta is not None:
            self.observed += sign
            self.buy += sign * m.buy
            self.sell += sign * m.sell
            self.unknown += sign * m.unknown
            self.uncertain_duration += sign * (not sample.rate_duration_known)
        for total, component in zip(self.sources, m.components, strict=True):
            total.update(component, sign)


class _Baseline:
    def __init__(self):
        self.seen = self.valid = self.delayed = self.finalized = 0
        self.total = self.squared = _ZERO
        self.evidence = _Evidence()

    def update(self, sample, sign):
        m = sample.flow
        self.seen += sign
        self.delayed += sign * sample.delayed
        self.finalized += sign * m.finalized
        if m.complete and (m.buy or m.sell or not m.unknown):
            self.valid += sign
            self.total += sign * sample.delta
            self.squared += sign * (sample.delta * sample.delta)
        if sign == 1:
            self.evidence.add(m.start_ms, m.available_at_ms, sample.leaf)
        else:
            self.evidence.drop(m.start_ms, sample.leaf)


class FeatureEngine:
    """Consume consecutive, version-selected minutes. Rebuild a bounded prefix for corrections."""
    def __init__(self, spec: SeriesSpec, config: FeatureConfig | None = None, *, known_at_ms: int | None = None):
        if spec.period_minutes != 1:
            raise ValueError("feature inputs require canonical one-minute aggregation")
        if known_at_ms is not None and (type(known_at_ms) is not int or known_at_ms < 0):
            raise ValueError("invalid knowledge time of the composition and external anchor")
        self.spec = spec
        self.config = config if config is not None else FeatureConfig()
        if not isinstance(self.config, FeatureConfig):
            raise ValueError("expected a FeatureConfig")
        if self.config.reject_delayed and spec.max_delay_ms is None:
            raise ValueError("reject_delayed requires a max_delay_ms on the upstream SeriesSpec")
        if spec.session_offset_minutes is not None and max(max(self.config.windows), self.config.z_history_minutes + 1) > 1440:
            raise ValueError("feature dependency windows must fit inside the daily UTC session")
        self.known_at_ms = known_at_ms
        self._id = _digest(FEATURE_VERSION, spec.series_id, self.config.config_id, known_at_ms)
        self._cap = max(*self.config.windows, self.config.z_history_minutes)
        self._last = self._anchor = self._perspective = self._decision = None
        self._reset()

    def _reset(self):
        self._samples = {}
        self._windows = [_Window(w, self.spec.books) for w in self.config.windows]
        self._baseline = _Baseline()

    def state_sizes(self) -> dict[str, int]:
        return {"retained_minutes": len(self._samples), "history_capacity": self._cap,
                "windows": len(self._windows), "venues": len(self.spec.books),
                "clock_entries": len(self._baseline.evidence.clocks) + sum(len(w.evidence.clocks) for w in self._windows)}

    def _z(self, sample, perspective):
        hist = self._baseline
        m = sample.flow
        n = self.config.z_history_minutes
        available = max(self.known_at_ms or 0, m.end_ms, m.available_at_ms, hist.evidence.available)
        revision = _digest(self._id, perspective, "z", m.start_ms, sample.leaf, hist.evidence.digest)
        reason = None
        if hist.seen < n:
            reason = "warmup"
        elif self.config.reject_delayed and (hist.delayed or sample.delayed):
            reason = "late_publication"
        elif hist.valid != n:
            reason = "incomplete_z_history"
        elif not m.complete:
            reason = "ineligible_current_minute"
        elif not m.buy and not m.sell and m.unknown:
            reason = "no_classified_trades"
        mean = stddev = value = None
        if hist.valid == n:
            ss = n * hist.squared - hist.total * hist.total
            mean = _ratio(hist.total, n)
            centered = n * sample.delta - hist.total if reason is None else None
            if not ss and reason is None:
                reason = "zero_standard_deviation"
            # Guard digits for the irrational intermediate. Round published scalars only at the end.
            with localcontext(_RATIO) as ctx:
                ctx.prec *= 2
                sd = (ss / (n * (n - 1))).sqrt()
                z = centered / (n * sd) if reason is None else None
            with localcontext(_RATIO):
                stddev = +sd
                value = +z if z is not None else None
        metric = FeatureValue(value, "standard_deviations", "unavailable" if reason else "valid",
                              (reason,) if reason else (), available, revision, m.finalized and hist.finalized == n)
        return metric, hist.valid, mean, stddev

    def _snapshot(self, w, sample, decision, perspective, z):
        m = sample.flow
        ready = w.seen == w.size
        complete = w.complete == w.size
        available = max(self.known_at_ms or 0, m.end_ms, w.evidence.available)
        finalized = w.finalized == w.size
        rev = _digest(self._id, perspective, w.size, m.end_ms, w.evidence.digest)
        unit = self.spec.unit_asset
        delayed = sum(src.delayed for src in w.sources)
        def metric(value, name, *, reason=None, qualified=complete, units="fraction"):
            state = "valid"
            if not ready:
                reason = "warmup"
            elif self.config.reject_delayed and delayed:
                reason = "late_publication"
            elif reason is None and not qualified:
                if self.spec.policy is QualityPolicy.PARTIAL:
                    state = "partial"
                else:
                    reason = "incomplete_window"
            if reason or value is None:
                return FeatureValue(None, units, "unavailable", (reason or "no_observations",), available,
                                    _digest(rev, name), finalized)
            return FeatureValue(value, units, state, () if state == "valid" else ("partial_coverage",),
                                available, _digest(rev, name), finalized)

        buy, sell = w.buy, w.sell
        gross, delta = buy + sell, buy - sell
        signed_reason = "no_observations" if not w.observed else (
            "no_classified_trades" if not gross and w.unknown else None)
        ratio_reason = signed_reason or ("zero_classified_volume" if not gross else None)
        duration = None if w.uncertain_duration else 60 * w.observed
        rolling = metric(delta, "rolling_delta", reason=signed_reason, units=unit)
        rate = metric(_ratio(delta, duration) if duration else None, "delta_rate",
                      reason=signed_reason or ("duration_unproven" if duration is None else None), units=f"{unit}/s")
        norm = metric(_ratio(delta, gross) if gross else None, "normalized_delta", reason=ratio_reason)
        aggression = metric(_ratio(buy, gross) if gross else None, "buy_aggression_ratio", reason=ratio_reason)

        counts = Counter()
        hhi = _ZERO
        rows = []
        for book, src in zip(self.spec.books, w.sources, strict=True):
            raw_classified = src.eligible_buy + src.eligible_sell
            direction = None
            usable = src.eligible == w.size and not (self.config.reject_delayed and src.delayed)
            if usable and (raw_classified or not src.eligible_unknown):
                diff = src.eligible_buy - src.eligible_sell
                direction = "positive" if diff > 0 else "negative" if diff < 0 else "neutral"
                counts[direction] += 1
            share = signed = None
            source_reason = ratio_reason or ("no_venue_observations" if not src.contributing else None)
            if gross and src.contributing:
                share = _ratio(src.buy + src.sell, gross)
                signed = _ratio(src.buy - src.sell, gross)
                hhi += (src.buy + src.sell) ** 2
            signed_issue = source_reason
            if not signed_issue and not (src.buy or src.sell) and src.unknown:
                signed_issue = "no_classified_trades"
            rows.append(VenueFeature(book, src.present, src.eligible, src.contributing, src.gap, src.delayed,
                                     tuple(sorted(src.reasons.items())),
                                     src.buy if src.contributing else None, src.sell if src.contributing else None,
                                     src.unknown if src.contributing else None,
                                     metric(share, "volume_share_" + book.venue, reason=source_reason),
                                     metric(signed, "contribution_" + book.venue, reason=signed_issue), direction))
        admitted = sum(counts.values())
        breadth = tuple(metric(_ratio(counts[k], admitted) if admitted else None, "breadth_" + k,
                               reason="no_eligible_venues" if not admitted else None,
                               qualified=admitted == len(rows)) for k in ("positive", "negative", "neutral"))
        concentration = metric(_ratio(hhi, gross*gross) if gross else None, "concentration", reason=ratio_reason)
        coverage = WindowCoverage(w.seen, w.size, w.complete, w.finalized, w.observed, duration,
                                  w.size * len(rows), sum(c.eligible_minutes for c in rows),
                                  sum(c.gap_minutes for c in rows), delayed, buy if w.observed else None,
                                  sell if w.observed else None, w.unknown if w.observed else None, admitted)
        zmetric, n, mu, sd = z
        return FeatureSnapshot(self.spec, self.config, perspective, w.size, m.end_ms, self._anchor, self.known_at_ms,
                               decision, max(available, zmetric.available_at_ms), _digest(rev, zmetric.revision),
                               finalized and zmetric.finalized, coverage, tuple(rows), rolling, rate, norm, aggression,
                               zmetric, *breadth, concentration, n, mu, sd)

    def push(self, minute: MinuteFlow, *, decision_at_ms: int, perspective: Perspective = "as_known") -> tuple[FeatureSnapshot, ...]:
        if perspective not in ("as_known", "reconciled") or self._perspective not in (None, perspective):
            raise ValueError("choose one history perspective per feature engine")
        if perspective == "as_known" and self.known_at_ms is None:
            raise ValueError("as_known requires an explicit metadata/anchor known_at_ms")
        if minute.spec != self.spec:
            raise ValueError("feature stream changed composition, anchor or valuation")
        if self._last is not None and minute.start_ms != self._last + MINUTE_MS:
            raise ValueError("feature inputs must advance by one UTC minute; replay corrected history explicitly")
        if (type(decision_at_ms) is not int or decision_at_ms < max(minute.end_ms, self.known_at_ms or 0, minute.available_at_ms)
                or self._decision is not None and decision_at_ms < self._decision):
            raise ValueError("decision precedes closed minute, publication, known metadata/anchor, or prior decision")
        anchor = self.spec.anchor_for(minute.start_ms)
        if minute.start_ms < anchor:
            raise ValueError("feature input precedes anchor")
        if anchor != self._anchor:
            self._reset()
        self._anchor = anchor
        sample = _Sample.from_minute(minute)
        stamp = minute.start_ms
        with localcontext(_EXACT):
            z = self._z(sample, perspective)
            for w in self._windows:
                previous = self._samples.get(stamp - w.size * MINUTE_MS)
                if previous is not None:
                    w.update(previous, -1)
                w.update(sample, 1)
            old = self._samples.get(stamp - self.config.z_history_minutes * MINUTE_MS)
            if old is not None:
                self._baseline.update(old, -1)
            self._baseline.update(sample, 1)
            snapshots = tuple(self._snapshot(w, sample, decision_at_ms, perspective, z) for w in self._windows)
        self._samples.pop(stamp - self._cap * MINUTE_MS, None)
        self._samples[stamp] = sample
        self._last, self._decision, self._perspective = stamp, decision_at_ms, perspective
        return snapshots


def feature_snapshots(spec: SeriesSpec, minutes: Iterable[MinuteFlow], *, as_of_ms: int,
                      config: FeatureConfig | None = None, perspective: Perspective = "reconciled",
                      known_at_ms: int | None = None) -> Iterator[FeatureSnapshot]:
    """Fold an immutable, version-selected input tape at one cutoff, with bounded working state.

    For decisions at successive historical cutoffs, select the revisions actually
    available at each decision. A final vintage supplied here cannot reconstruct them.
    """
    if perspective == "as_known" and known_at_ms is None:
        raise ValueError("as_known requires an explicit metadata/anchor known_at_ms")
    engine = FeatureEngine(spec, config, known_at_ms=known_at_ms)
    for minute in minutes:
        yield from engine.push(minute, decision_at_ms=as_of_ms, perspective=perspective)
