"""Bybit LAST inputs for a BingX Monitor protection frozen at the signal bar."""

import re
from decimal import localcontext

from .store import ExecutionError, money


BAR_MS = 15 * 60 * 1000
ATR_PERIOD = 14
# One day of completed true ranges plus the preceding close.
ATR_CANDLES = 97
UNAVAILABLE = "Closed Bybit 15m candles unavailable for BingX Monitor protection."


def _candle(row):
    if (not isinstance(row, list) or len(row) < 5 or type(row[0]) is not str
            or not re.fullmatch(r"[0-9]{1,16}", row[0])):
        raise ExecutionError(UNAVAILABLE)
    try:
        opened, high, low, close = (money(value, positive=True) for value in row[1:5])
    except ExecutionError:
        raise ExecutionError(UNAVAILABLE) from None
    if not low <= min(opened, close) <= max(opened, close) <= high:
        raise ExecutionError(UNAVAILABLE)
    return int(row[0]), high, low, close


def _wilder(candles):
    with localcontext() as context:
        context.prec = 36
        ranges = [
            max(high - low, abs(high - previous[3]), abs(low - previous[3]))
            for previous, (_, high, low, _) in zip(candles, candles[1:])
        ]
        atr = sum(ranges[:ATR_PERIOD]) / ATR_PERIOD
        for change in ranges[ATR_PERIOD:]:
            atr = ((ATR_PERIOD - 1) * atr + change) / ATR_PERIOD
    if atr <= 0:
        raise ExecutionError("Bybit ATR14 is zero at the Monitor signal close.")
    return atr


def signal_levels(venue, signal_symbol, bar_end_ms, *, need_atr, buying):
    """Return the signal wick and, if needed, ATR14 without using a later bar."""
    count = ATR_CANDLES if need_atr else 1
    if (not isinstance(signal_symbol, str) or not re.fullmatch(r"[A-Z0-9]{1,36}USDT", signal_symbol)
            or type(bar_end_ms) is not int or bar_end_ms <= count * BAR_MS
            or bar_end_ms % BAR_MS or bar_end_ms > venue.clock()):
        raise ExecutionError(UNAVAILABLE)
    first = bar_end_ms - count * BAR_MS
    result = venue.bybit_market("kline", {
        "category": "linear", "symbol": signal_symbol, "interval": "15",
        "start": first, "end": bar_end_ms - 1, "limit": count,
    })
    if (not isinstance(result, dict) or result.get("category") != "linear" or result.get("symbol") != signal_symbol
            or not isinstance(rows := result.get("list"), list) or len(rows) != count):
        raise ExecutionError(UNAVAILABLE)
    candles = sorted((_candle(row) for row in rows), key=lambda bar: bar[0])
    if [bar[0] for bar in candles] != list(range(first, bar_end_ms, BAR_MS)):
        raise ExecutionError(UNAVAILABLE)
    _, high, low, _ = candles[-1]
    wick = low if buying else high
    return wick, _wilder(candles) if need_atr else None
