"""Native Bybit V5 candle and open-interest periods."""

from datetime import datetime, timedelta

from quantinsight.exchange_types import ExchangeProduct
from quantinsight.market_data.errors import UnsupportedTimeframeError
from quantinsight.market_data.models import MarketTimeframe, TimeframeUnit

from .products import bybit_category


def _timeframe(
    identifier: str, native: str, value: int, unit: TimeframeUnit, seconds: int | None
) -> MarketTimeframe:
    return MarketTimeframe(
        id=identifier, exchange_value=native, value=value, unit=unit, duration_seconds=seconds
    )


_KLINE_TIMEFRAMES = (
    *(_timeframe(f"{minutes}m", str(minutes), minutes, TimeframeUnit.MINUTE, minutes * 60)
      for minutes in (1, 3, 5, 15, 30)),
    *(_timeframe(f"{hours}h", str(hours * 60), hours, TimeframeUnit.HOUR, hours * 3600)
      for hours in (1, 2, 4, 6, 12)),
    _timeframe("1d", "D", 1, TimeframeUnit.DAY, 86_400),
    _timeframe("1w", "W", 1, TimeframeUnit.WEEK, 604_800),
    _timeframe("1M", "M", 1, TimeframeUnit.MONTH, None),
)
_CALENDAR_ALIASES = {
    "d": "D", "1d": "D", "day": "D", "1day": "D",
    "w": "W", "1w": "W", "week": "W", "1week": "W",
    "1mo": "M", "1mon": "M", "month": "M", "1month": "M",
}
_OPEN_INTEREST_TIMEFRAMES = (
    *(_timeframe(f"{minutes}m", f"{minutes}min", minutes, TimeframeUnit.MINUTE, minutes * 60)
      for minutes in (5, 15, 30)),
    _timeframe("1h", "1h", 1, TimeframeUnit.HOUR, 3_600),
    _timeframe("4h", "4h", 4, TimeframeUnit.HOUR, 14_400),
    _timeframe("1d", "1d", 1, TimeframeUnit.DAY, 86_400),
)


def bybit_supported_timeframes(product: ExchangeProduct) -> tuple[MarketTimeframe, ...]:
    bybit_category(product)
    return _KLINE_TIMEFRAMES


def bybit_timeframe(product: ExchangeProduct, value: str) -> MarketTimeframe:
    if not isinstance(value, str):
        raise TypeError("interval must be a string")
    raw = value.strip()
    timeframes = bybit_supported_timeframes(product)
    normalized = raw.lower()
    if raw in {"M", "1M"}:
        normalized = "M"
    elif normalized in _CALENDAR_ALIASES:
        normalized = _CALENDAR_ALIASES[normalized]
    elif normalized.endswith("min"):
        normalized = normalized[:-3]
    elif normalized.endswith("m"):
        normalized = normalized[:-1]
    elif normalized.endswith("h") and (not normalized[:-1] or normalized[:-1].isdecimal()):
        normalized = str(int(normalized[:-1] or "1") * 60)
    for timeframe in timeframes:
        if normalized == timeframe.exchange_value:
            return timeframe
    raise UnsupportedTimeframeError(f"unsupported Bybit {product.value} timeframe {value!r}")


def bybit_candle_close_time(open_time: datetime, timeframe: MarketTimeframe) -> datetime:
    """Return the inclusive closing timestamp of a native candle."""
    if timeframe.unit is TimeframeUnit.MONTH:
        year = open_time.year + (open_time.month == 12)
        month = open_time.month % 12 + 1
        next_open = open_time.replace(
            year=year, month=month, day=1, hour=0, minute=0, second=0, microsecond=0
        )
    else:
        assert timeframe.duration_seconds is not None
        next_open = open_time + timedelta(seconds=timeframe.duration_seconds)
    return next_open - timedelta(milliseconds=1)


def bybit_open_interest_timeframes(product: ExchangeProduct) -> tuple[MarketTimeframe, ...]:
    if bybit_category(product) != "linear":
        raise UnsupportedTimeframeError("Bybit historical open interest requires linear derivatives")
    return _OPEN_INTEREST_TIMEFRAMES


def bybit_open_interest_timeframe(product: ExchangeProduct, value: str) -> MarketTimeframe:
    if not isinstance(value, str):
        raise TypeError("interval must be a string")
    normalized = value.strip().lower()
    for timeframe in bybit_open_interest_timeframes(product):
        if normalized in {timeframe.id, timeframe.exchange_value}:
            return timeframe
    raise UnsupportedTimeframeError(f"unsupported Bybit {product.value} open-interest timeframe {value!r}")
