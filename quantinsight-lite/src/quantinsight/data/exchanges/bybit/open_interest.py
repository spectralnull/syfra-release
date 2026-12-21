"""Comparable, single-side open interest from Bybit V5 payloads."""

from decimal import Decimal
from typing import Mapping

from quantinsight.market_data.normalizers import normalize_optional_decimal


# A persisted observation can span provider revisions. Preserve its counting basis.
BYBIT_SINGLE_SIDE_OI_BASIS = "single_side"


def bybit_single_side_open_interest(
    row: Mapping[str, object], *, notional: bool = False,
) -> tuple[Decimal | None, str | None]:
    """Return the amount and its source field (or two-sided fallback)."""
    single_field = "singleOpenInterestValue" if notional else "singleOpenInterest"
    total_field = "openInterestValue" if notional else "openInterest"
    value = normalize_optional_decimal(row.get(single_field), field_name=single_field)
    if value is not None:
        if value < 0:
            raise ValueError(f"{single_field} cannot be negative")
        return value, single_field
    value = normalize_optional_decimal(row.get(total_field), field_name=total_field)
    if value is None:
        return None, None
    if value < 0:
        raise ValueError(f"{total_field} cannot be negative")
    return value / Decimal("2"), f"{total_field}/2"


def bybit_oi_notional_conflicts(amount: Decimal | None, value: Decimal | None) -> bool:
    """A positive quantity at a positive market price cannot have zero notional."""
    return amount is not None and value is not None and (amount == 0) != (value == 0)
