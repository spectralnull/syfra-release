"""Process-local AlgoMaker adapter for the closed-candle MSS indicator."""

from threading import Lock

import numpy as np
import pandas as pd

from quantinsight.indicators.foundation import IndicatorParameterType

from .config import COMPUTATION_PARAMETERS, EVENTS, ID, VERSION
from .engine import calculate


CODE = "QI_MSS"
_IDENTITY = f"{ID}@{VERSION}"
_OUTPUTS = ("value", "valid", *EVENTS, "structure_dir", "protected_high", "protected_low", "mss_level")
_REGISTER_LOCK = Lock()


def _compute(frame: pd.DataFrame, *, timeframe: str = "", **parameters) -> pd.DataFrame:
    if not isinstance(timeframe, str):
        raise ValueError("MSS timeframe must be a string")

    bars = frame
    if "timestamp" in frame:
        timestamp = frame["timestamp"]
        if pd.api.types.is_integer_dtype(timestamp.dtype):
            times = pd.DatetimeIndex(pd.to_datetime(timestamp, unit="ms", utc=True))
        elif isinstance(timestamp.dtype, pd.DatetimeTZDtype):
            times = pd.DatetimeIndex(timestamp).tz_convert("UTC")
        else:
            raise ValueError("MSS timestamp must be epoch milliseconds or timezone-aware datetimes")
        if isinstance(frame.index, pd.DatetimeIndex) and (
            frame.index.tz is None or not frame.index.tz_convert("UTC").equals(times)
        ):
            raise ValueError("MSS timestamp differs from the candle index")
        bars = frame.set_index(times)

    result = calculate(
        bars, {**parameters, "event_confirmation": "Bar Close"}, timeframe=timeframe or None
    )
    values = result.values
    valid = values["ready"]
    if "closed" in bars:
        valid = valid & bars["closed"].eq(True)

    output = values[[*EVENTS, "structure_dir", "protected_high", "protected_low"]].astype(float)
    output.insert(0, "valid", valid.astype(float))
    output.insert(0, "value", output["bullish_mss"] - output["bearish_mss"])
    levels = np.full(len(bars), np.nan)
    for event in result.structure_events:
        levels[event["index"]] = event["level"]
    output["mss_level"] = levels
    output.loc[~valid, output.columns != "valid"] = np.nan
    output.index = frame.index
    return output


_compute.qi_market_structure_shift = _IDENTITY


def register_indicator() -> str:
    """Register QI_MSS in the current AlgoMaker process and return its code."""
    from mm_engine.indicators.registry import IndicatorParam, IndicatorSpec, get, register

    with _REGISTER_LOCK:
        try:
            existing = get(CODE)
        except KeyError:
            existing = None
        if existing is not None:
            if getattr(existing.func, "qi_market_structure_shift", None) != _IDENTITY:
                raise ValueError(f"indicator code already registered by another plugin: {CODE}")
            return CODE

        types = {
            IndicatorParameterType.INTEGER: "int",
            IndicatorParameterType.NUMBER: "float",
            IndicatorParameterType.SELECT: "string",
            IndicatorParameterType.BOOLEAN: "bool",
        }
        params = [
            IndicatorParam(
                parameter.key, types[parameter.type], parameter.default_value,
                min=parameter.minimum, max=parameter.maximum,
                description=(
                    f"{parameter.label} ({', '.join(map(str, parameter.options))})"
                    if parameter.options else parameter.label
                ),
            )
            for parameter in COMPUTATION_PARAMETERS if parameter.key != "event_confirmation"
        ]
        params.append(IndicatorParam(
            "timeframe", "string", "",
            description="Candle interval, e.g. 15m or 2h. Supply it to reset MSS state across data gaps.",
        ))
        register(IndicatorSpec(
            code=CODE, name="QuantInsight Market Structure Shift", category="custom",
            description="Confirmed MSS and BOS events from QuantInsight protected price structure.",
            params=params, outputs=list(_OUTPUTS), builtin=False, func=_compute,
        ))
    return CODE
