"""Versioned wire representation of OI and funding, and UTC-grid coverage."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Iterable

from .models import ContractType, FundingRatePoint, OpenInterestPoint

SCHEMA_VERSION = "quantinsight.derivative_observation.v1"
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_LOCAL = {"received_at", "receipt", "local_receipt", "client_receipt"}
_INFERRED = {"previous_settlement_delta", "next_settlement_delta", "observed_spacing"}


def unix_ms(value: datetime) -> int:
    if value.utcoffset() is None:
        raise ValueError("derivative observation time requires an explicit UTC offset")
    return (value - _EPOCH) // timedelta(milliseconds=1)


def from_ms(value: int) -> datetime:
    if type(value) is not int:
        raise TypeError("Unix milliseconds must be an integer")
    return _EPOCH + timedelta(milliseconds=value)


def _times(name, value):
    ms = unix_ms(value) if value is not None else None
    iso = from_ms(ms).isoformat(timespec="milliseconds").replace("+00:00", "Z") if ms is not None else None
    return {name + "_ms": ms, name + "_iso": iso}


def _decimal(value):
    if value is None:
        return None
    if isinstance(value, bool) or not Decimal(str(value)).is_finite():
        raise ValueError("derivative measurements must be finite decimals")
    return str(value)


def funding_state(point: FundingRatePoint) -> str:
    state = point.source_metadata.metadata.get("funding_state")
    if state is None:
        state = "realized" if point.settled is True else "unknown"
    if state not in ("predicted", "current", "realized", "unknown"):
        raise ValueError(f"unknown funding state {state!r}")
    if point.settled is not None and (state == "realized") != point.settled:
        raise ValueError("funding state contradicts settlement flag")
    return state


def comparable_funding_8h(point: FundingRatePoint) -> Decimal | None:
    return point.funding_rate_8h


def _timestamp_basis(point):
    basis = point.source_metadata.metadata.get("timestamp_basis")
    if basis:
        return basis
    if isinstance(point, FundingRatePoint) and point.settlement_time and funding_state(point) == "realized":
        return "settlement"
    return "unknown"


def derivative_event_time(point: OpenInterestPoint | FundingRatePoint) -> datetime | None:
    basis = _timestamp_basis(point)
    if basis == "settlement":
        return getattr(point, "settlement_time", None) or point.timestamp
    return None if basis in _LOCAL or basis == "unknown" else point.timestamp


def derivative_observation(point: OpenInterestPoint | FundingRatePoint, *, historical=False,
                           max_age=None, future_tolerance=timedelta(seconds=5)) -> dict:
    """Build a JSON-ready observation. The original decoded venue row stays alongside the values."""
    if not isinstance(point, (OpenInterestPoint, FundingRatePoint)):
        raise TypeError("expected normalized OI or funding")
    oi = isinstance(point, OpenInterestPoint)
    source = point.source_metadata
    meta = source.metadata
    state = None if oi else funding_state(point)
    basis = _timestamp_basis(point)
    if max_age is None:
        max_age = timedelta(minutes=10)
        # CDE publishes the funding observation once per funding period.
        if not oi and basis == "funding_time" and source.provider_namespace == "coinbase:cde" and point.funding_interval_hours:
            max_age = timedelta(hours=float(point.funding_interval_hours))
    if min(max_age, future_tolerance) < timedelta(0):
        raise ValueError("time tolerances must be non-negative")
    event = derivative_event_time(point)
    ingested = source.received_at
    delay = unix_ms(ingested) - unix_ms(event) if ingested is not None and event is not None else None
    flags = []
    if event is None:
        flags.append("event_time_unavailable")
    if ingested is None:
        flags.append("ingested_at_unavailable")
    if delay is not None:
        if delay < -(future_tolerance // timedelta(milliseconds=1)):
            flags.append("future_event")
        elif not historical and delay > max_age // timedelta(milliseconds=1):
            flags.append("stale")
    if point.raw_payload is None:
        flags.append("raw_record_unavailable")

    contract = meta.get("contract_type") or (point.contract_type.value if oi else "unknown")
    family = ContractType(contract)
    base = meta.get("base_asset") or (point.asset if oi else None)
    quote = meta.get("quote_asset")
    settlement = meta.get("settlement_asset") or (point.settlement_asset if oi else None)
    expiry = meta.get("expiry")
    if isinstance(expiry, str) and expiry:
        expiry = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
    if isinstance(expiry, int):
        expiry = from_ms(expiry)
    expiry_clock = _times("expiry", expiry or None)
    instrument = dict(exchange=point.exchange.value, product=point.product.value,
                      symbol=point.symbol, native_id=meta.get("inst_id") or point.symbol,
                      base=base, quote=quote, settlement=settlement, pair=f"{base}/{quote}".upper() if base and quote else None,
                      contract_type=family.value, contract_style=meta.get("contract_style"),
                      expiry=expiry_clock["expiry_iso"], expiry_ms=expiry_clock["expiry_ms"],
                      market_type=("perpetual" if family.value.endswith("_perpetual") else
                                   "future" if family.value.endswith("_future") else
                                   family.value if family is not ContractType.UNKNOWN else point.product.value),
                      price_model=("inverse" if family.value.startswith("inverse_") else
                                   "linear" if family.value.startswith("linear_") else None))
    if not all((base, instrument["quote"], settlement)) or family is ContractType.UNKNOWN:
        flags.append("incomplete_instrument")
    if instrument["market_type"] == "future" and expiry is None:
        flags.append("expiry_unavailable")
    if oi:
        if point.unit == "native_unverified" and (point.open_interest_base is not None or point.open_interest_usd is not None):
            raise ValueError("unverified OI unit cannot carry a comparable value")
        values = dict(native=_decimal(point.open_interest_native), unit=point.unit,
                      quantity_base=_decimal(point.open_interest_base), usd=_decimal(point.open_interest_usd),
                      contract_size=_decimal(point.contract_size), mark_price=_decimal(point.mark_price),
                      counting_basis=meta.get("open_interest_counting_basis") or meta.get("counting_basis"),
                      native_counting_basis=meta.get("native_counting_basis"),
                      valuation_currency=(meta.get("notional_currency") or instrument["quote"]) if point.open_interest_usd is not None else None,
                      conversion_basis=meta.get("conversion_basis") or meta.get("open_interest_basis"))
        if point.unit == "native_unverified":
            flags.append("oi_unit_unverified")
        if values["quantity_base"] is None:
            flags.append("oi_base_unavailable")
        if values["usd"] is None:
            flags.append("oi_usd_unavailable")
    else:
        hours = point.funding_interval_hours
        interval_source = meta.get("funding_interval_source")
        inferred = interval_source in _INFERRED
        values = dict(rate_fraction=_decimal(point.funding_rate), state=state,
                      interval_native=meta.get("funding_interval_native"),
                      interval_native_unit=meta.get("funding_interval_native_unit"),
                      observed_spacing_hours=_decimal(hours) if inferred else None,
                      interval_hours=_decimal(point.verified_interval_hours), interval_source=interval_source,
                      rate_8h=_decimal(comparable_funding_8h(point)),
                      **_times("next_funding", point.next_funding_time), **_times("settlement", point.settlement_time))
        if state == "unknown":
            flags.append("funding_state_unknown")
        if values["rate_8h"] is None:
            flags.append("funding_interval_unverified")
    return dict(schema_version=SCHEMA_VERSION, metric="open_interest" if oi else "funding", instrument=instrument,
                timezone="UTC", timestamp_basis=basis, **_times("event_time", event), **_times("ingested_at", ingested),
                source_age_at_ingest_ms=delay, quality=point.quality.value, flags=flags, values=values,
                source={"endpoint": source.endpoint, "stream": source.stream, "namespace": source.provider_namespace,
                        "transport": source.source_type.value, "metadata": dict(meta)},
                raw_record=point.raw_payload)


def audit_grid(times: Iterable[int], *, start_ms: int, end_ms: int, cadence_ms: int,
               anchor_ms: int = 0, tolerance_ms: int = 0) -> dict:
    """Count scheduled UTC buckets; jitter mapping never changes an event timestamp."""
    if cadence_ms < 1 or end_ms < start_ms or tolerance_ms < 0 or tolerance_ms * 2 >= cadence_ms:
        raise ValueError("invalid grid cadence, tolerance or range")
    first = start_ms + (anchor_ms - start_ms) % cadence_ms
    gaps, off_grid, seen, occupied = [], set(), set(), set()
    duplicates = collisions = 0
    for t in times:
        if not start_ms <= t <= end_ms:
            continue
        if t in seen:
            duplicates += 1
            continue
        seen.add(t)
        offset = (t - anchor_ms) % cadence_ms
        bucket = t - offset if 2 * offset <= cadence_ms else t - offset + cadence_ms
        if abs(t - bucket) > tolerance_ms or not start_ms <= bucket <= end_ms:
            off_grid.add(t)
        elif bucket in occupied:
            collisions += 1
        else:
            occupied.add(bucket)
    cursor = first
    for t in sorted(occupied):
        if t > cursor:
            gaps.append((cursor, t - cadence_ms))
        cursor = t + cadence_ms
    if cursor <= end_ms:
        gaps.append((cursor, end_ms - (end_ms - anchor_ms) % cadence_ms))
    return {"expected": max(0, (end_ms - first) // cadence_ms + 1), "observed": len(occupied),
            "duplicate_times": duplicates, "bucket_collisions": collisions, "off_grid": sorted(off_grid),
            "missing_ranges_ms": gaps, "cadence_ms": cadence_ms, "anchor_ms": anchor_ms, "tolerance_ms": tolerance_ms}
