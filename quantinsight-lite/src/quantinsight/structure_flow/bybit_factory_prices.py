"""Validate native Factory inputs at the decision clock of the selected closed candle."""
from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from math import isfinite
from numbers import Real

from quantinsight.market_data.models import Exchange, MarketDataQuality, OHLCV
from .common import clock
from .feeds import candle_from_ohlcv

PRICE_FIELDS = ("open", "high", "low", "close", "volume")
STEP_MS = 15 * 60_000


def sweep_step_ms(sweep_minutes: int) -> int:
    """Supported native bar lengths for the Bybit pivot-sweep campaign."""
    if type(sweep_minutes) is not int or sweep_minutes not in (15, 120):
        raise ValueError("expected Bybit sweep_minutes of 15 or 120")
    return sweep_minutes * 60_000


def _price_value(value):
    if isinstance(value, bool) or not isinstance(value, (Decimal, Real)) or not isfinite(value):
        raise ValueError("native OHLCV must contain finite numeric values")
    # Decimal(str(...)) permits exact comparison with the text values recorded by the venue.
    return Decimal(str(value))


def validate_price_bars(bars, *, bars_book: str, perspective: str, observed_prices=None, decision_times=None,
                        sweep_minutes: int = 15):
    """Validate a single contiguous native Bybit USDT bar segment, without modifying its frame.

    For as_known, supply {open_ms: (native OHLCV, actual_publication_ms)} and activate
    the book's catalog. Any late/missing/corrected bar invalidates the batch. This avoids
    contaminating native rolling indicators or simulating a next-open fill during a gap.
    """
    from pandas.api.types import is_integer_dtype

    step = sweep_step_ms(sweep_minutes)
    if not isinstance(bars_book, str) or not bars_book.startswith("bybit:linear:") or not bars_book.endswith("USDT"):
        raise ValueError("expected native Bybit linear USDT book")
    base = bars_book[len("bybit:linear:"):-len("USDT")]
    if not base.isalnum() or base != base.upper():
        raise ValueError("missing or non-native Bybit base asset")
    if perspective not in ("as_known", "reconciled"):
        raise ValueError("unknown native price perspective")
    if perspective == "as_known" and not isinstance(observed_prices, Mapping):
        raise ValueError("as_known native prices require actual timestamped OHLCV publications")
    if decision_times is not None and not isinstance(decision_times, Mapping):
        raise TypeError("decision_times must map UTC native opens to actual decision timestamps")
    if (bars.empty or not bars.columns.is_unique or not set(("timestamp", *PRICE_FIELDS)) <= set(bars)
            or not is_integer_dtype(bars["timestamp"])):
        raise ValueError("expected nonempty OHLCV with integer UTC millisecond opens and unique columns")
    previous = None
    values = bars.loc[:, ["timestamp", *PRICE_FIELDS]]
    for opened, *ohlcv in values.itertuples(index=False, name=None):
        # Nullable integer dtypes may yield pd.NA.
        if not isinstance(opened, Real):
            raise ValueError("expected integer UTC millisecond opens")
        opened = clock(int(opened))
        end = clock(opened + step)
        decision = end if decision_times is None else clock(decision_times.get(opened))
        if not end <= decision < end + step:
            raise ValueError("decision must follow the closed bar and precede the next bar close")
        if opened % step or (previous is not None and opened != previous + step):
            raise ValueError(f"partition native prices into contiguous, aligned {sweep_minutes}m segments before evaluation")
        previous = opened
        op, hi, lo, cl, vol = map(_price_value, ohlcv)
        if lo <= 0 or not (lo <= op <= hi and lo <= cl <= hi) or vol < 0:
            raise ValueError("native OHLCV violates price range, positivity or nonnegative volume")
        if perspective != "as_known":
            continue
        proof = observed_prices.get(opened)
        if not isinstance(proof, tuple) or len(proof) != 2 or not isinstance(proof[0], OHLCV):
            raise ValueError(f"missing observed native OHLCV publication for {opened}")
        row, available = proof
        if row.exchange != Exchange.BYBIT or row.quality not in (MarketDataQuality.REAL_TIME, MarketDataQuality.HISTORICAL):
            raise ValueError("expected complete native Bybit price evidence")
        available = clock(available)
        if available > decision:
            raise ValueError(f"native OHLCV publication was unavailable at the decision cutoff {decision}")
        candle = candle_from_ohlcv(row, available_at_ms=available, clock_kind="observed", price_basis="LAST")
        if (candle.book.book != bars_book or candle.start_ms != opened or candle.end_ms != end
                or not candle.closed or row.raw_payload is None):
            raise ValueError("native price receipt differs in book, interval, finality or provenance")
        if (op, hi, lo, cl, vol) != (candle.open, candle.high, candle.low, candle.close, row.volume):
            raise ValueError("native OHLCV differs from the version published by the decision cutoff")
