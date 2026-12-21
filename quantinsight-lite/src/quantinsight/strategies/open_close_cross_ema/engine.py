"""OCC EMA V1. One closed-bar transition for batches and contiguous blocks."""

import math
from dataclasses import dataclass
from numbers import Real

import numpy as np
import pandas as pd

from quantinsight.strategies.foundation import (
    InvalidStrategyDataError,
    StrategyParameterDefinition,
    StrategyParameterType,
)

STRATEGY_ID = "open_close_cross_ema_15m"
STRATEGY_VERSION = "1.0.0"
DURATION = pd.Timedelta(minutes=15)
DEFAULT_PERIOD = 726
EMA_PERIOD = StrategyParameterDefinition(
    key="ema_period",
    label="EMA period (15m bars)",
    type=StrategyParameterType.INTEGER,
    default_value=DEFAULT_PERIOD,
    minimum=1,
    maximum=2000,
    step=1,
)


def warmup_bars(ema_period: int) -> int:
    """Number of preceding observations. Registry limit is 10,000."""
    return 5 * EMA_PERIOD.validate(ema_period)


def _ema(previous: float | None, value: float, alpha: float) -> float:
    return value if previous is None else alpha * value + (1 - alpha) * previous


def original_cross(previous: float | None, spread: float) -> int:
    """V1 pulse. A future band rule can reuse both EMAs unchanged."""
    if previous is not None:
        if previous <= 0 < spread:
            return 1
        if previous >= 0 > spread:
            return -1
    return 0


@dataclass(frozen=True, slots=True)
class Observation:
    bar_time: pd.Timestamp
    reason: str | None
    samples: int = 0
    close: float | None = None
    ema_open: float | None = None
    ema_close: float | None = None
    spread: float | None = None
    cross: int | None = None
    direction: int | None = None
    direction_changed: bool | None = None

    @property
    def ready(self) -> bool:
        return self.reason is None

    @property
    def available_at(self) -> pd.Timestamp | None:
        # Normalize inclusive millisecond and exclusive end timestamps.
        return self.bar_time + DURATION if self.samples else None


_COLUMNS = ["open", "high", "low", "close", "close_time", "is_closed"]


def _validate_frame(data: pd.DataFrame) -> None:
    if (
        not isinstance(data, pd.DataFrame)
        or data.empty
        or not data.columns.is_unique
        or not set(_COLUMNS).issubset(data.columns)
    ):
        raise InvalidStrategyDataError("expected nonempty OHLC with close_time and is_closed")
    index = data.index
    if not isinstance(index, pd.DatetimeIndex) or index.tz is None or index.hasnans:
        raise InvalidStrategyDataError("expected timezone-aware opening timestamps")
    if not index.is_unique or not index.is_monotonic_increasing:
        raise InvalidStrategyDataError("bar times must be unique and chronological")
    utc = index.tz_convert("UTC")
    if not utc.equals(utc.floor(DURATION)):
        raise InvalidStrategyDataError("expected a UTC-aligned 15m grid")
    if data.attrs.get("price_source", "LAST") != "LAST":
        raise InvalidStrategyDataError("expected LAST prices")


def _invalid_reason(t, opening, high, low, close, end, closed):
    if not isinstance(closed, (bool, np.bool_)) or not closed:
        return "unconfirmed"
    try:
        end = pd.Timestamp(end)
    except (ValueError, TypeError, OverflowError):
        return "invalid_close_time"
    boundary = t + DURATION
    if end not in (boundary, boundary - pd.Timedelta(milliseconds=1)):
        return "invalid_close_time"
    if any(
        isinstance(v, bool) or not isinstance(v, Real) or not math.isfinite(v) or v <= 0
        for v in (opening, high, low, close)
    ):
        return "invalid_ohlc"
    if low > min(opening, close) or high < max(opening, close):
        return "invalid_ohlc"
    return None


def _scan(data: pd.DataFrame, ema_period: int, previous: Observation | None) -> tuple[Observation, ...]:
    required = warmup_bars(ema_period)
    _validate_frame(data)
    alpha = 2.0 / (ema_period + 1)
    rows = []
    for t, *fields in data[_COLUMNS].itertuples(name=None):
        t = t.tz_convert("UTC")
        if previous is not None and not previous.samples:
            reason = "incomplete_history"
        elif previous is not None and t != previous.bar_time + DURATION:
            reason = "gap" if t > previous.bar_time else "overlap"
        else:
            reason = _invalid_reason(t, *fields)
        if reason:
            # Never bridge a hole, skip a bad row or reseed a running EMA.
            previous = Observation(t, reason)
        else:
            opening, close = float(fields[0]), float(fields[3])
            ema_open = _ema(previous.ema_open if previous else None, opening, alpha)
            ema_close = _ema(previous.ema_close if previous else None, close, alpha)
            spread = ema_close - ema_open
            cross = original_cross(previous.spread if previous else None, spread)
            direction = previous.direction if previous else 0
            count = previous.samples if previous else 0
            previous = Observation(
                bar_time=t,
                reason="warmup" if count < required else None,
                samples=count + 1,
                close=close,
                ema_open=ema_open,
                ema_close=ema_close,
                spread=spread,
                cross=cross,
                direction=cross or direction,
                direction_changed=bool(cross and cross != direction),
            )
        rows.append(previous)
    return tuple(rows)


def calculate(data: pd.DataFrame, *, ema_period: int = DEFAULT_PERIOD) -> tuple[Observation, ...]:
    """Return one diagnostic per input bar, including warmup and invalid history."""
    return _scan(data, ema_period, None)
