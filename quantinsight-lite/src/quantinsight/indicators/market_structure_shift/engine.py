# Derived from the Pine by @douglas_asm; Mozilla Public License 2.0.
# https://mozilla.org/MPL/2.0/
"""Deterministic protected-structure state and events over OHLC snapshots."""
from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np
import pandas as pd

from quantinsight.indicators.core import average_true_range, rightmost_pivot
from quantinsight.indicators.foundation import InvalidIndicatorParametersError

from .config import CUSTOM_KEYS, DEFAULTS, EVENTS, PARAMETERS, PROFILES, VERSION

_PRICE_COLUMNS = ("open", "high", "low", "close")


@dataclass(frozen=True)
class MarketStructureShiftOutput:
    values: pd.DataFrame
    structure_events: tuple[dict, ...]
    parameters: dict
    warmup_bars: int
    gap_count: int
    version: str = VERSION


def _pivots(source: pd.Series, left: int, right: int, high: bool) -> pd.Series:
    prices = source.to_numpy(dtype=float)
    result = np.full(len(prices), np.nan)
    for bar in range(left + right, len(prices)):
        pivot = rightmost_pivot(prices[bar - left - right : bar + 1], left, high=high)
        if pivot is not None:
            result[bar] = pivot
    return pd.Series(result, index=source.index)


def _profile(parameters):
    profile = parameters["mss_profile"]
    if profile == "Custom":
        return tuple(parameters[key] for key in CUSTOM_KEYS)
    return PROFILES[profile]


def _validated_frame(frame: pd.DataFrame) -> pd.DataFrame:
    index = frame.index
    if (
        isinstance(index, pd.MultiIndex)
        or index.hasnans
        or not index.is_monotonic_increasing
        or not index.is_unique
    ):
        raise ValueError("Indicator bars must have ordered and unique index values")
    if isinstance(index, pd.DatetimeIndex) and index.tz is None:
        raise ValueError("Timezone-aware candle times are required")
    if not set(_PRICE_COLUMNS) <= set(frame.columns) or not frame.columns.is_unique:
        raise ValueError("Open, high, low and close columns are required")
    prices = frame.loc[:, list(_PRICE_COLUMNS)].astype(float)
    if not np.isfinite(prices.to_numpy()).all():
        raise ValueError("Finite OHLC prices are required")
    if (
        (prices <= 0).any().any()
        or (prices.high < prices[["open", "low", "close"]].max(axis=1)).any()
        or (prices.low > prices[["open", "high", "close"]].min(axis=1)).any()
    ):
        raise ValueError("Invalid OHLC range")
    if "closed" in frame:
        closed = frame["closed"]
        if not all(isinstance(value, (bool, np.bool_)) for value in closed):
            raise ValueError("Candle closed flags must be boolean")
        if not closed.iloc[:-1].all():
            raise ValueError("Only the last indicator candle may be provisional")
        prices["closed"] = closed
    if isinstance(index, pd.DatetimeIndex):
        prices.index = index.tz_convert("UTC")
    return prices


def _gap_boundaries(index: pd.Index, timeframe: str | None) -> list[int]:
    if timeframe is None:
        return []
    if not isinstance(index, pd.DatetimeIndex):
        raise ValueError("Timeframe gap detection requires timezone-aware candle times")
    match = re.fullmatch(r"([1-9]\d*)([smhdwM])", timeframe)
    if not match:
        raise ValueError("Expected a normalized candle timeframe")
    amount, unit = match.groups()
    step = pd.DateOffset(months=int(amount)) if unit == "M" else pd.Timedelta(int(amount), unit=unit)
    return (np.flatnonzero(index[1:] != index[:-1] + step) + 1).tolist()


def _resolve_breaks(bull_break, bear_break, row, up_source, down_source, buffer, bull_level, bear_level):
    if not bull_break or not bear_break:
        return int(bull_break) - int(bear_break)
    if row.close != row.open:
        return 1 if row.close > row.open else -1
    bull_penetration = up_source - (bull_level + buffer)
    bear_penetration = (bear_level - buffer) - down_source
    return 1 if bull_penetration >= bear_penetration else -1


def _calculate_segment(frame: pd.DataFrame, parameters):
    """Shared Pine state machine for a contiguous snapshot with validated prices/inputs."""
    left, right, buffer_atr, min_range_atr, min_body_atr, min_ratio, min_location = _profile(parameters)
    atr = average_true_range(frame.high, frame.low, frame.close, parameters["mss_atr_length"])
    pivot_high = _pivots(frame.high, left, right, high=True)
    pivot_low = _pivots(frame.low, left, right, high=False)
    confirmed = frame["closed"].eq(True) if "closed" in frame else pd.Series(True, index=frame.index)
    gate = confirmed | (parameters["event_confirmation"] == "Intrabar")
    use_wick = parameters["mss_confirm_with"] == "Wick"
    require_quality = parameters["require_break_quality"]

    flags = {event: np.zeros(len(frame), dtype=bool) for event in EVENTS}
    directions = np.zeros(len(frame), dtype=int)
    high_classes = np.zeros(len(frame), dtype=int)
    low_classes = np.zeros(len(frame), dtype=int)
    protected_highs = np.full(len(frame), np.nan)
    protected_lows = np.full(len(frame), np.nan)
    ready = np.zeros(len(frame), dtype=bool)
    structure_events = []

    direction = high_class = low_class = 0
    high = low = protected_high = protected_low = None
    high_bar = low_bar = protected_high_bar = protected_low_bar = None
    consumed_high = consumed_low = None

    for bar, (row, swing_high, swing_low, atr_value, enabled) in enumerate(
        zip(frame.itertuples(index=False), pivot_high, pivot_low, atr, gate)
    ):
        if pd.notna(swing_high):
            if high is not None:
                high_class = int(swing_high > high) - int(swing_high < high)
            high, high_bar = swing_high, bar - right
        if pd.notna(swing_low):
            if low is not None:
                low_class = int(swing_low > low) - int(swing_low < low)
            low, low_bar = swing_low, bar - right

        ready[bar] = high is not None and low is not None and np.isfinite(atr_value)
        if enabled and ready[bar]:
            buffer = atr_value * buffer_atr
            up_source = row.high if use_wick else row.close
            down_source = row.low if use_wick else row.close
            range_ok = abs(high - low) >= atr_value * min_range_atr

            # In one direction a continuation tests a fresh swing, while a
            # reversal tests the protected opposite swing.
            bull_level, bull_pivot = (protected_high, protected_high_bar) if direction == -1 else (high, high_bar)
            bear_level, bear_pivot = (protected_low, protected_low_bar) if direction == 1 else (low, low_bar)
            bull_available = direction == -1 or (range_ok and high_bar != consumed_high)
            bear_available = direction == 1 or (range_ok and low_bar != consumed_low)
            bull_break = (
                bull_available and bull_pivot is not None and bar > bull_pivot
                and up_source > bull_level + buffer
            )
            bear_break = (
                bear_available and bear_pivot is not None and bar > bear_pivot
                and down_source < bear_level - buffer
            )

            if require_quality and (bull_break or bear_break):
                candle_range = row.high - row.low
                body = abs(row.close - row.open)
                body_ratio = body / candle_range if candle_range > 0 else 0.0
                strong_body = body >= atr_value * min_body_atr and body_ratio >= min_ratio
                bull_location = (row.close - row.low) / candle_range if candle_range > 0 else 0.0
                bear_location = (row.high - row.close) / candle_range if candle_range > 0 else 0.0
                bull_break = bull_break and row.close > row.open and strong_body and bull_location >= min_location
                bear_break = bear_break and row.close < row.open and strong_body and bear_location >= min_location

            resolved = _resolve_breaks(
                bull_break, bear_break, row, up_source, down_source, buffer, bull_level, bear_level
            )
            if resolved:
                is_mss = direction == -resolved
                event = ("bullish_" if resolved == 1 else "bearish_") + ("mss" if is_mss else "bos")
                flags[event][bar] = True
                level, pivot = (bull_level, bull_pivot) if resolved == 1 else (bear_level, bear_pivot)
                if is_mss:
                    structure_events.append({
                        "index": bar,
                        "time": frame.index[bar],
                        "pivot_index": pivot,
                        "pivot_time": frame.index[pivot],
                        "level": level,
                        "direction": resolved,
                        "event": event,
                    })
                direction = resolved
                if resolved == 1:
                    consumed_high = pivot
                    protected_low, protected_low_bar = low, low_bar
                    protected_high = protected_high_bar = None
                else:
                    consumed_low = pivot
                    protected_high, protected_high_bar = high, high_bar
                    protected_low = protected_low_bar = None

        directions[bar] = direction
        high_classes[bar] = high_class
        low_classes[bar] = low_class
        if protected_high is not None:
            protected_highs[bar] = protected_high
        if protected_low is not None:
            protected_lows[bar] = protected_low

    values = pd.DataFrame({
        **flags,
        "structure_dir": directions,
        "protected_high": protected_highs,
        "protected_low": protected_lows,
        "high_class": high_classes,
        "low_class": low_classes,
        "atr": atr,
        "ready": ready,
    }, index=frame.index)
    return values, tuple(structure_events)


def calculate(
    frame: pd.DataFrame, parameters=None, *, timeframe: str | None = None
) -> MarketStructureShiftOutput:
    """Calculate MSS/BOS flags and levels, resetting state at gaps when a timeframe is supplied."""
    supplied = dict(parameters or {})
    unknown = set(supplied) - set(DEFAULTS)
    if unknown:
        raise InvalidIndicatorParametersError(f"Unknown market structure parameters: {sorted(unknown)}")
    validated = {
        parameter.key: parameter.validate(supplied.get(parameter.key, parameter.default_value))
        for parameter in PARAMETERS
    }
    prices = _validated_frame(frame)
    gaps = _gap_boundaries(prices.index, timeframe)
    parts = []
    structure_events = []
    for start, end in zip([0, *gaps], [*gaps, len(prices)]):
        values, events = _calculate_segment(prices.iloc[start:end], validated)
        parts.append(values)
        structure_events.extend({
            **event,
            "index": event["index"] + start,
            "pivot_index": event["pivot_index"] + start,
        } for event in events)
    left, right, *_ = _profile(validated)
    return MarketStructureShiftOutput(
        values=pd.concat(parts) if gaps else parts[0],
        structure_events=tuple(structure_events),
        parameters=validated,
        warmup_bars=max(left + right + 1, validated["mss_atr_length"]),
        gap_count=len(gaps),
    )
