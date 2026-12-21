"""Bounded prior simple-mean true range for structure/sweep profiles."""
from collections import deque
from dataclasses import dataclass
from decimal import Context, Decimal, localcontext

from .common import Candle, clock, stable_id

ATR_VERSION = "prior_sma_true_range.v1"
MATH = Context(prec=96)


@dataclass(frozen=True, slots=True)
class ATRPoint:
    value: Decimal
    end_ms: int
    available_at_ms: int
    evidence_id: str


class RollingATR:
    """Arithmetic mean of N true ranges. N+1 consecutive closed bars are necessary."""

    def __init__(self, period: int):
        if type(period) is not int or not 1 <= period <= 512:
            raise ValueError("atr_period must be an integer in [1,512]")
        self.period = period
        self._ranges = deque(maxlen=period)
        self._points = deque(maxlen=2)
        self._previous = None

    def reset(self):
        self._previous = None
        self._ranges.clear()
        self._points.clear()

    def prior(self, time_ms: int) -> ATRPoint | None:
        return next((p for p in reversed(self._points) if p.available_at_ms <= time_ms), None)

    def push(self, candle: Candle, *, published_at_ms: int | None = None) -> ATRPoint | None:
        if not candle.closed:
            return None
        ready = candle.available_at_ms if published_at_ms is None else clock(published_at_ms)
        if ready < candle.available_at_ms:
            raise ValueError("ATR publication precedes its candle")
        previous = self._previous
        if previous is not None and (previous.end_ms, previous.book, previous.price_basis, previous.timeframe_minutes) != (
                candle.start_ms, candle.book, candle.price_basis, candle.timeframe_minutes):
            self.reset()
            previous = None
        self._previous = candle
        if previous is None:
            return None
        with localcontext(MATH):
            tr = max(candle.high, previous.close) - min(candle.low, previous.close)
            self._ranges.append((tr, max(previous.available_at_ms, ready),
                                 stable_id(previous.evidence_id, candle.evidence_id)))
            if len(self._ranges) < self.period:
                return None
            point = ATRPoint(sum(r[0] for r in self._ranges) / self.period, candle.end_ms,
                             max(r[1] for r in self._ranges),
                             stable_id(ATR_VERSION, self.period, *(r[2] for r in self._ranges)))
        self._points.append(point)
        return point
