"""Shared calculations for MSS and confirmed pivots."""
from __future__ import annotations
from numbers import Integral
import numpy as np
import pandas as pd


def _validate_window(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, Integral) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1")
    return int(value)


def wilder_moving_average(source: pd.Series, length: int) -> pd.Series:
    length = _validate_window(length, "length")

    src = pd.to_numeric(source, errors="coerce").astype(float)
    out = np.full(len(src), np.nan, dtype=float)

    alpha = 1.0 / length
    seed_values: list[float] = []
    previous = np.nan
    initialized = False

    for i, value in enumerate(src.to_numpy(dtype=float)):
        if pd.isna(value):
            if initialized:
                out[i] = previous
            continue

        value = float(value)

        if not initialized:
            seed_values.append(value)
            if len(seed_values) == length:
                previous = float(np.mean(seed_values))
                out[i] = previous
                initialized = True
            continue

        previous = alpha * value + (1.0 - alpha) * previous
        out[i] = previous

    return pd.Series(out, index=src.index)


def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    h = pd.to_numeric(high, errors="coerce").astype(float)
    l = pd.to_numeric(low, errors="coerce").astype(float)
    c = pd.to_numeric(close, errors="coerce").astype(float)
    prev_close = c.shift(1)

    tr = pd.concat(
        [
            h - l,
            (h - prev_close).abs(),
            (l - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    tr[h.isna() | l.isna()] = np.nan
    return tr


def average_true_range(high: pd.Series, low: pd.Series, close: pd.Series, length: int) -> pd.Series:
    return wilder_moving_average(true_range(high, low, close), length)


def rightmost_pivot(window, left: int, *, high: bool):
    """Strict on the right, inclusive on the left. Preserve the input number type.

    The caller supplies L+1+R past/closed observations in chronological order.
    Return the candidate at L only if its whole confirmation window qualifies.
    """
    if type(left) is not int or not 0 < left < len(window)-1:
        raise ValueError("a pivot requires at least one observation on each side")
    candidate = window[left]
    if high:
        qualifies = all(candidate >= x for x in window[:left]) and all(candidate > x for x in window[left+1:])
    else:
        qualifies = all(candidate <= x for x in window[:left]) and all(candidate < x for x in window[left+1:])
    return candidate if qualifies else None
