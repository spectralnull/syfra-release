"""Point-in-time Bybit linear OI and native-base aggressor flow on closed UTC bars."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext
from hashlib import sha256
import json

from quantinsight.data.exchanges.bybit.endpoints import BybitMarketRestEndpoint
from quantinsight.data.exchanges.bybit.open_interest import bybit_single_side_open_interest
from quantinsight.market_data.derivative_observations import SCHEMA_VERSION
from quantinsight.market_data.normalizers import normalize_decimal
from quantinsight.structure_flow.common import book_for
from quantinsight.trade_flow import MINUTE_MS, FeatureSnapshot, QualityPolicy, bybit_linear_listing
from quantinsight.trade_flow.features import Perspective

from .oi_cvd_flow import FlowState, flow_direction, oi_cvd_hypothesis


VERSION = "bybit_linear.oi_cvd.v1"
OI_CADENCE_MS = 15 * MINUTE_MS
OI_DEADBAND_PCT = Decimal("0.05")
CVD_DEADBAND_FRACTION = Decimal("0.01")
_HYPOTHESES = {
    "oi_up_buy": "longs_opening", "oi_up_sell": "shorts_opening",
    "oi_down_buy": "shorts_closing", "oi_down_sell": "longs_closing",
}
_RATIO = Context(prec=34, rounding=ROUND_HALF_EVEN)


@dataclass(frozen=True)
class OiSample:
    event_ms: int
    ingested_ms: int
    admission_ms: int
    availability_basis: str
    source_clock_ms: int
    revision: str
    base: Decimal | None
    field: str | None
    raw_fields: tuple[tuple[str, object], ...]
    reason: str | None

    def to_dict(self):
        return dict(event_time_ms=self.event_ms, ingested_at_ms=self.ingested_ms,
                    available_at_ms=self.admission_ms if self.availability_basis == "published" else None,
                    admission_clock_ms=self.admission_ms, availability_basis=self.availability_basis,
                    source_clock_ms=self.source_clock_ms, record_sha256=self.revision, raw_oi_fields=dict(self.raw_fields),
                    quantity_base=None if self.base is None else str(self.base),
                    native_source_field=self.field, reason=self.reason)


@dataclass(frozen=True)
class BybitOiCvdWindow:
    symbol: str
    window_end_ms: int
    window_minutes: int
    decision_at_ms: int
    cutoff_ms: int
    perspective: Perspective
    oi_change_pct: Decimal | None
    cvd_normalized_delta: Decimal | None
    flow_state: FlowState | None
    oi_reasons: tuple[str, ...]
    cvd_reasons: tuple[str, ...]
    samples: tuple[OiSample, ...]
    missing_oi_ms: tuple[int, ...]
    cvd: FeatureSnapshot | None

    def to_dict(self) -> dict:
        cvd = self.cvd
        joined_reasons = sorted(set(self.oi_reasons + self.cvd_reasons))
        values = {"oi_change_pct": None if self.oi_change_pct is None else str(self.oi_change_pct),
                  "cvd_normalized_delta": None if self.cvd_normalized_delta is None else str(self.cvd_normalized_delta)}
        reasons = {"oi_change_pct": list(self.oi_reasons), "cvd_normalized_delta": list(self.cvd_reasons)}
        for key, state in _HYPOTHESES.items():
            values[key] = None if self.flow_state is None else int(self.flow_state == state)
            reasons[key] = joined_reasons.copy()
        evidence = dict(version=VERSION, book=f"bybit:linear:{self.symbol}", perspective=self.perspective,
                        window_start_ms=self.window_end_ms - self.window_minutes * MINUTE_MS,
                        window_end_ms=self.window_end_ms, window_minutes=self.window_minutes,
                        decision_at_ms=self.decision_at_ms, cutoff_ms=self.cutoff_ms,
                        oi_cadence_ms=OI_CADENCE_MS, oi_deadband_pct=str(OI_DEADBAND_PCT),
                        cvd_deadband_fraction=str(CVD_DEADBAND_FRACTION), flow_hypothesis=self.flow_state,
                        oi_expected=self.window_minutes // 15 + 1,
                        oi_eligible=sum(s.reason is None for s in self.samples),
                        oi_missing_times_ms=list(self.missing_oi_ms),
                        oi_observations=[s.to_dict() for s in self.samples],
                        cvd=None if cvd is None else {
                            "revision": cvd.revision, "feature_revision": cvd.normalized_delta.revision,
                            "series_id": cvd.spec.series_id, "config_id": cvd.config_id, "segment": cvd.spec.segment,
                            "event_time_ms": cvd.event_time_ms, "available_at_ms": cvd.available_at_ms,
                            "decision_at_ms": cvd.decision_at_ms, "metadata_known_at_ms": cvd.known_at_ms,
                            "finalized": cvd.normalized_delta.finalized, "coverage": cvd.coverage.to_dict(),
                        })
        return {"values": values, "reasons": reasons, "evidence": evidence}


def _read_oi(row, stamp, received, admission_ms, availability_basis, asset):
    raw = row.get("raw_record")
    source = row.get("source") or {}
    meta = source.get("metadata") or {}
    values = row.get("values") or {}
    instrument = row["instrument"]
    # A slower, older HTTP response must not overwrite a source generation already seen.
    source_clock = meta.get("response_time_ms")
    if source_clock is None:
        source_clock = meta.get("request_started_at_ms", received)
    if isinstance(source_clock, str) and source_clock.isascii() and source_clock.isdigit():
        source_clock = int(source_clock)
    valid_source_clock = type(source_clock) is int and source_clock >= 0
    if not valid_source_clock:
        source_clock = received
    reason = None
    qty = field = None
    if (row.get("schema_version") != SCHEMA_VERSION or row.get("timezone") != "UTC"
            or row.get("timestamp_basis") != "timestamp" or received < stamp or not valid_source_clock
            or source.get("namespace") != "bybit:linear" or source.get("transport") != "rest"
            or source.get("endpoint") != BybitMarketRestEndpoint.OPEN_INTEREST.value
            or meta.get("native_period") != "15min" or meta.get("interval_seconds") != 900):
        reason = "unverified_oi_source_or_clock"
    elif (instrument.get("contract_type") != "linear_perpetual" or instrument.get("price_model") != "linear"
          or instrument.get("base") != asset or instrument.get("quote") != "USDT"
          or instrument.get("settlement") != "USDT" or instrument.get("expiry_ms") is not None
          or values.get("unit") != "base_asset" or values.get("counting_basis") != "single_side"):
        reason = "unverified_oi_unit_or_contract"
    elif row.get("quality") != "historical" or set(row.get("flags", ())) - {"oi_usd_unavailable"}:
        reason = "oi_source_quality"
    elif not isinstance(raw, Mapping) or str(raw.get("timestamp")) != str(stamp):
        reason = "missing_oi_raw_evidence"
    else:
        try:
            with localcontext(_RATIO):
                qty, field = bybit_single_side_open_interest(raw)
                native = normalize_decimal(values.get("quantity_base"))
                if qty is None or qty != native or raw.get("symbol", instrument["symbol"]) != instrument["symbol"]:
                    reason = "conflicting_oi_evidence"
                elif field == "singleOpenInterest" and raw.get("openInterest") not in (None, ""):
                    total = normalize_decimal(raw["openInterest"])
                    # Without a causal instrument tick, tolerate native printed rounding.
                    # Each single-side rounding error may appear twice in the bilateral amount.
                    unit = Decimal(1).scaleb(min(0, qty.as_tuple().exponent))
                    total_unit = Decimal(1).scaleb(min(0, total.as_tuple().exponent))
                    if total < 0 or abs(total - 2 * qty) > unit + min(unit, total_unit):
                        reason = "conflicting_oi_evidence"
        except (ValueError, TypeError, ArithmeticError):
            reason = "invalid_oi_amount"
    digest = sha256(json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    native_fields = tuple((key, raw[key]) for key in ("openInterest", "singleOpenInterest")
                          if isinstance(raw, Mapping) and key in raw)
    return OiSample(stamp, received, admission_ms, availability_basis, source_clock, digest,
                    qty if reason is None else None, field, native_fields, reason)


def _select_oi(observations, book, expected, cutoff, perspective):
    """Admit by publication, prefer the latest source generation, break ties by receipt."""
    selected = {}
    ambiguous = set()
    for row in observations:
        if not isinstance(row, Mapping):
            raise TypeError("expected canonical derivative observation objects")
        identity = row.get("instrument") or {}
        if (row.get("metric"), identity.get("exchange"), identity.get("product"), identity.get("symbol")) != (
                "open_interest", "bybit", "perpetuals", book.symbol):
            continue
        stamp, received = row.get("event_time_ms"), row.get("ingested_at_ms")
        if type(stamp) is not int or stamp not in expected or type(received) is not int:
            continue
        admission_ms = row.get("available_at_ms")
        availability_basis = "published"
        if admission_ms is None and perspective == "reconciled":
            admission_ms = received
            availability_basis = "reconciled_receipt_only"
        if type(admission_ms) is not int or admission_ms < received or admission_ms > cutoff:
            continue
        previous = selected.get(stamp)
        current = _read_oi(row, stamp, received, admission_ms, availability_basis, book.base_asset)
        rank = (current.source_clock_ms, received)
        previous_rank = None if previous is None else (previous.source_clock_ms, previous.ingested_ms)
        if previous_rank is not None and rank < previous_rank:
            continue
        if rank == previous_rank:
            if (current.base, current.reason) != (previous.base, previous.reason):
                ambiguous.add(stamp)
            # Prefer an observed publication to a receipt-only research vintage.
            if ((current.availability_basis != "published", current.admission_ms, current.revision)
                    >= (previous.availability_basis != "published", previous.admission_ms, previous.revision)):
                continue
        else:
            ambiguous.discard(stamp)
        selected[stamp] = current

    for stamp in ambiguous:
        selected[stamp] = replace(selected[stamp], base=None, reason="conflicting_same_clock_oi")
    return selected


def _oi_window(selected, expected):
    samples = tuple(selected[t] for t in sorted(expected) if t in selected)
    missing = tuple(sorted(expected - selected.keys()))
    reasons = {s.reason for s in samples if s.reason}
    if missing:
        reasons.add("oi_grid_gap")
    if samples and samples[0].event_ms == min(expected) and samples[0].base == 0:
        reasons.add("zero_start_oi")
    return samples, missing, tuple(sorted(reasons))


def _cvd_window(cvd, book, end, minutes, cutoff, perspective):
    if cvd is None or max(cvd.known_at_ms or 0, cvd.available_at_ms, cvd.decision_at_ms,
                          cvd.normalized_delta.available_at_ms) > cutoff:
        # A future publication must leave no trace in the original decision receipt.
        return None, ("cvd_not_available_at_cutoff",)
    if cvd.perspective != perspective or (perspective == "as_known" and cvd.known_at_ms is None):
        return None, ("cvd_perspective_mismatch",)
    if (cvd.spec.books != (book,) or cvd.spec.market != "linear" or cvd.spec.unit != "base"
            or cvd.spec.policy != QualityPolicy.STRICT):
        return None, ("cvd_book_unit_or_policy_mismatch",)
    if cvd.event_time_ms != end or cvd.window_minutes != minutes:
        return None, ("cvd_window_mismatch",)
    value, coverage = cvd.normalized_delta, cvd.coverage
    if (not value.finalized or not value.eligible or value.value is None or not cvd.eligible
            or coverage.eligible_source_minutes != minutes or coverage.gap_source_minutes
            or coverage.finalized_minutes != minutes):
        return cvd, value.reasons or ("incomplete_cvd_window",)
    if coverage.unknown != 0:
        return cvd, ("unclassified_trade_volume",)
    if (value.unit != "fraction" or not value.value.is_finite() or not -1 <= value.value <= 1
            or coverage.buy is None or coverage.sell is None or min(coverage.buy, coverage.sell) < 0):
        return cvd, ("invalid_classified_volume",)
    return cvd, ()


def bybit_oi_cvd_window(*, symbol: str, window_end_ms: int, window_minutes: int, decision_at_ms: int,
                       observations: Iterable[Mapping], cvd: FeatureSnapshot | None,
                       perspective: Perspective = "as_known", analysis_at_ms: int | None = None) -> BybitOiCvdWindow:
    """Use only same-book evidence visible at cutoff; bounded storage of 9 or 17 stock observations.

    Trade Flow is measured on [start,end), OI is a stock sampled exactly at both boundaries.
    Reconciled research has an explicit analysis clock. As-known uses the decision cutoff only.
    """
    if type(window_minutes) is not int:
        raise ValueError("choose a 120 or 240 minute window")
    return _bybit_oi_cvd_windows(symbol=symbol, ends={window_minutes: window_end_ms},
                                 decision_at_ms=decision_at_ms, observations=observations,
                                 cvd={window_minutes: cvd}, perspective=perspective,
                                 analysis_at_ms=analysis_at_ms)[window_minutes]


def _bybit_oi_cvd_windows(*, symbol, ends, decision_at_ms, observations, cvd, perspective, analysis_at_ms):
    """Select a single causal OI vintage for the union of the requested 15m grids."""
    book = book_for("bybit", symbol)
    grids = {}
    for minutes, end in ends.items():
        if type(minutes) is not int or minutes not in (120, 240):
            raise ValueError("choose a 120 or 240 minute window")
        duration = minutes * MINUTE_MS
        if (type(end) is not int or end < duration or end % duration
                or type(decision_at_ms) is not int or decision_at_ms < end):
            raise ValueError("require a closed 2h/4h UTC bar and a decision at or after its end")
        grids[minutes] = set(range(end - duration, end + 1, OI_CADENCE_MS))
    if perspective == "as_known":
        if analysis_at_ms is not None and analysis_at_ms != decision_at_ms:
            raise ValueError("an as-known analysis must use the decision cutoff")
        cutoff = decision_at_ms
    elif perspective == "reconciled" and type(analysis_at_ms) is int and analysis_at_ms >= decision_at_ms:
        cutoff = analysis_at_ms
    else:
        raise ValueError("reconciled requires an explicit analysis cutoff at or after decision")
    listing = bybit_linear_listing(book.symbol)
    expected = set.union(*grids.values())
    if listing is not None:
        expected = {t for t in expected if listing.launch_time_ms <= t
                    and (listing.delivery_time_ms is None or t < listing.delivery_time_ms)}
    selected = _select_oi(observations, book, expected, cutoff, perspective)
    return {minutes: _build_window(book, end, minutes, decision_at_ms, cutoff, perspective,
                                   _oi_window(selected, grids[minutes]), cvd.get(minutes),
                                   complete_listing_window=grids[minutes] <= expected)
            for minutes, end in ends.items()}


def _build_window(book, window_end_ms, window_minutes, decision_at_ms, cutoff, perspective, oi_window, cvd, *,
                  complete_listing_window):
    samples, missing, oi_issues = oi_window
    cvd, cvd_issues = _cvd_window(cvd, book, window_end_ms, window_minutes, cutoff, perspective)
    if not complete_listing_window:
        issue = ("window_outside_bybit_listing_lifetime",)
        oi_issues += issue
        cvd, cvd_issues = None, issue
    oi = delta = state = None
    if not oi_issues:
        with localcontext(_RATIO):
            start, end = samples[0].base, samples[-1].base
            oi = (end - start) * 100 / start
    if not cvd_issues:
        delta = cvd.normalized_delta.value
    if oi is not None and delta is not None:
        state = oi_cvd_hypothesis(flow_direction(oi, flat_threshold=OI_DEADBAND_PCT),
                                  flow_direction(delta, flat_threshold=CVD_DEADBAND_FRACTION))
    return BybitOiCvdWindow(book.symbol, window_end_ms, window_minutes, decision_at_ms, cutoff, perspective,
                            oi, delta, state, oi_issues, cvd_issues, samples, missing, cvd)
