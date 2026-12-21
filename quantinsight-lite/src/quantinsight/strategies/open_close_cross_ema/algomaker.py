"""Optional, process-local AlgoMaker binding. No registry writes on import."""

from threading import Lock

import numpy as np
import pandas as pd

from .adapter import OPEN_CLOSE_CROSS_EMA_DEFINITION
from .engine import DURATION, EMA_PERIOD, calculate

CODE = "QI_OCC_EMA"
_OUTPUTS = ("value", "valid", "ema_open", "ema_close", "spread", "cross_long", "cross_short", "direction")
_REGISTER_LOCK = Lock()


def _times(column):
    if pd.api.types.is_integer_dtype(column.dtype):
        return pd.DatetimeIndex(pd.to_datetime(column, unit="ms", utc=True))
    if isinstance(column.dtype, pd.DatetimeTZDtype):
        return pd.DatetimeIndex(column).tz_convert("UTC")
    raise ValueError("expected epoch milliseconds or timezone-aware timestamps")


def _candles(frame):
    bars = frame.copy(deep=False)
    if "timestamp" in bars:
        times = _times(bars["timestamp"])
        if isinstance(frame.index, pd.DatetimeIndex) and (
            frame.index.tz is None or not (frame.index.tz_convert("UTC") == times).all()
        ):
            raise ValueError("timestamp differs from candle index")
        bars.index = times
    if not isinstance(bars.index, pd.DatetimeIndex) or bars.index.tz is None:
        raise ValueError("provide timestamp or a timezone-aware DatetimeIndex")
    if "closed" in bars and "is_closed" in bars and not bars["closed"].equals(bars["is_closed"]):
        raise ValueError("conflicting candle confirmation flags")
    # Native historical frames are closed by contract. Honor explicit flags.
    if "is_closed" not in bars:
        bars["is_closed"] = bars.get("closed", True)
    if "close_time" in bars:
        bars["close_time"] = _times(bars["close_time"])
    else:
        bars["close_time"] = bars.index + DURATION
    return bars


def _compute(frame: pd.DataFrame, **parameters) -> pd.DataFrame:
    params = OPEN_CLOSE_CROSS_EMA_DEFINITION.validate_parameters(parameters)
    rows = calculate(_candles(frame), **params)
    values = np.full((len(rows), len(_OUTPUTS)), np.nan)
    for i, row in enumerate(rows):
        values[i, 1] = float(row.ready)
        if row.samples:
            values[i, 2:5] = row.ema_open, row.ema_close, row.spread
            values[i, 7] = row.direction
        if row.ready:
            values[i, 0] = row.cross
            values[i, 5:7] = row.cross == 1, row.cross == -1
    return pd.DataFrame(values, index=frame.index, columns=_OUTPUTS)


def register_indicator() -> str:
    """Call once per worker before declaring indicators. Reject foreign owners."""
    from mm_engine.indicators.registry import (
        IndicatorParam,
        IndicatorSpec,
        get,
        register,
    )

    with _REGISTER_LOCK:
        try:
            existing = get(CODE)
        except KeyError:
            existing = None
        if existing is not None:
            if existing.func is not _compute:
                raise ValueError(f"indicator code already registered by another plugin: {CODE}")
            return CODE
        register(
            IndicatorSpec(
                code=CODE,
                name="QuantInsight OCC EMA Original",
                category="custom",
                description="Confirmed 15m LAST Close/Open EMA crossing pulses and theoretical direction.",
                params=[
                    IndicatorParam(
                        EMA_PERIOD.key,
                        "int",
                        EMA_PERIOD.default_value,
                        min=EMA_PERIOD.minimum,
                        max=EMA_PERIOD.maximum,
                        description=EMA_PERIOD.label,
                    )
                ],
                outputs=list(_OUTPUTS),
                builtin=False,
                func=_compute,
            )
        )
    return CODE
