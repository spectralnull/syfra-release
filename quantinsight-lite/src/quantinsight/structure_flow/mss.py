"""Closed-bar, protected-swing market structure for independent 2h/4h series."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from decimal import Context, Decimal, ROUND_CEILING, localcontext

from quantinsight.indicators.core import rightmost_pivot
from quantinsight.trade_flow.domain import _decimal

from .atr import ATR_VERSION, ATRPoint, RollingATR
from .common import Book, Candle, DetectorFrame, Event, canonical_hash, clock, require_book, require_tick, stable_id, wire

MSS_VERSION = "protected_close_mss.v1"
_MATH = Context(prec=128)
_UP = "BULLISH"
_DOWN = "BEARISH"


@dataclass(frozen=True, slots=True)
class MSSConfig:
    tick_size: Decimal
    left: int = 2
    right: int = 2
    break_ticks: int = 1
    break_atr: Decimal = Decimal(0)
    atr_period: int = 14
    failure_ticks: int = 1
    failure_closes: int = 2
    known_at_ms: int = 0

    def __post_init__(self):
        for name, low, high in (("left", 1, 64), ("right", 1, 64), ("atr_period", 1, 512),
                                ("break_ticks", 0, 10_000), ("failure_ticks", 0, 10_000),
                                ("failure_closes", 1, 64)):
            n = getattr(self, name)
            if type(n) is not int or not low <= n <= high:
                raise ValueError(f"{name} must be an integer in [{low},{high}]")
        tick = _decimal(self.tick_size, "tick_size")
        atr = _decimal(self.break_atr, "break_atr")
        if tick <= 0 or not 0 <= atr <= 100:
            raise ValueError("tick_size must be positive and break_atr must be in [0,100]")
        clock(self.known_at_ms)
        object.__setattr__(self, "tick_size", tick)
        object.__setattr__(self, "break_atr", atr)

    @property
    def config_hash(self):
        return canonical_hash((MSS_VERSION, ATR_VERSION, self))


@dataclass(frozen=True, slots=True)
class Swing:
    swing_id: str
    revision: str
    side: str
    price: Decimal
    pivot_start_ms: int
    confirmed_at_ms: int
    available_at_ms: int
    evidence_ids: tuple[str, ...]

    def to_dict(self):
        return wire(self)


class MSSDetector:
    """One fixed book, basis and timeframe per instance. Feed closed bars in economic order.

    Replaying an identical last bar returns its receipt. A changed or historical bar
    requires replay from the vintage-selected input prefix. Open updates never commit.
    """
    def __init__(self, book: Book, timeframe_minutes: int, config: MSSConfig, *, price_basis: str = "LAST"):
        if type(timeframe_minutes) is not int or timeframe_minutes not in (120, 240):
            raise ValueError("MSS timeframe must be 120 or 240 minutes")
        if price_basis not in ("LAST", "MARK", "INDEX") or not isinstance(config, MSSConfig):
            raise ValueError("invalid MSS configuration or price basis")
        self.book = require_book(book)
        require_tick(book, config.tick_size)
        self.timeframe_minutes = timeframe_minutes
        self.price_basis = price_basis
        self.config = config
        self.config_hash = config.config_hash
        self._bars = deque(maxlen=config.left + 1 + config.right)
        self._atr = RollingATR(config.atr_period)
        self._last: Candle | None = None
        self._frame: DetectorFrame | None = None
        self._clock = config.known_at_ms
        self._reset()

    def _reset(self):
        self._bars.clear()
        self._atr.reset()
        self._latest: dict[str, Swing | None] = {_UP: None, _DOWN: None}
        self._consumed = {_UP: -1, _DOWN: -1}
        self._protected: Swing | None = None
        self._direction = "UNKNOWN"
        self._since = None
        self._last_break: Event | None = None
        self._last_mss: Event | None = None
        self._failure: Event | None = None
        self._adverse: list[Candle] = []
        self._bars_seen = 0

    def _swings(self, candle, available):
        self._bars.append(candle)
        self._bars_seen += 1
        if len(self._bars) != self._bars.maxlen:
            return
        focus = self._bars[self.config.left]
        for direction, side in ((_UP, "high"), (_DOWN, "low")):
            prices = [getattr(b, side) for b in self._bars]
            price = rightmost_pivot(prices, self.config.left, high=direction == _UP)
            if price is None:
                continue
            key = stable_id(MSS_VERSION, self.config_hash, self.book, self.price_basis, self.timeframe_minutes,
                            "swing", side, focus.start_ms)
            evidence = tuple(b.evidence_id for b in self._bars)
            self._latest[direction] = Swing(key, stable_id(key, price, evidence, available), side.upper(),
                                            price, focus.start_ms, candle.end_ms, available, evidence)

    def _margin(self, atr):
        cfg = self.config
        ticks = cfg.break_ticks
        if cfg.break_atr:
            if atr is None or atr.value <= 0:
                return None
            dynamic = (cfg.break_atr * atr.value / cfg.tick_size).to_integral_value(rounding=ROUND_CEILING)
            ticks = max(ticks, dynamic)
        return ticks * cfg.tick_size

    @staticmethod
    def _beyond(distance, margin):
        # Zero buffer still requires a strict crossing of the level.
        return distance > 0 and distance >= margin

    def _levels(self):
        if self._direction == _UP:
            return self._latest[_UP], self._protected
        if self._direction == _DOWN:
            return self._protected, self._latest[_DOWN]
        return self._latest[_UP], self._latest[_DOWN]

    def _breaks(self, candle, prior, levels, margin):
        crossed, candidates = [], []
        for direction, swing in zip((_UP, _DOWN), levels):
            if swing is None or swing.pivot_start_ms <= self._consumed[direction]:
                continue
            polarity = 1 if direction == _UP else -1
            if self._beyond(polarity * (prior.close - swing.price), margin):
                continue
            close_distance = polarity * (candle.close - swing.price)
            if self._beyond(close_distance, margin):
                crossed.append((direction, swing, close_distance))
                continue
            wick = candle.high if direction == _UP else candle.low
            if self._beyond(polarity * (wick - swing.price), margin):
                kind = "BOS" if self._direction in ("UNKNOWN", direction) else "MSS"
                candidates.append((direction, kind, swing.swing_id))
        return crossed, tuple(candidates)

    def _choose_protected(self):
        opposite = _DOWN if self._direction == _UP else _UP
        swing = self._latest[opposite]
        return swing if swing is not None and swing.pivot_start_ms > self._consumed[opposite] else None

    def _event(self, candle, kind, entity, evidence, values, available, *, start=None):
        return Event.make(candle, kind=kind, entity_id=entity, detector_version=MSS_VERSION,
                          config_hash=self.config_hash, available_at_ms=available, evidence_ids=evidence,
                          values=values, start_ms=start)

    def _break_event(self, candle, prior, direction, swing, distance, margin, atr, available):
        before = self._direction
        is_mss = before != "UNKNOWN" and before != direction
        prior_break = self._last_break
        self._consumed[direction] = swing.pivot_start_ms
        self._direction = direction
        self._protected = self._choose_protected()
        if direction != before:
            self._since = available
        proven_atr = atr is not None and atr.value > 0
        with localcontext(_MATH) as output_context:
            output_context.prec = 34
            distance_atr = distance / atr.value if proven_atr else None
        values = {
            "direction": direction, "previous_direction": before, "broken_swing": swing.to_dict(),
            "protected_swing": self._protected.to_dict() if self._protected is not None else None,
            "break_buffer_price": margin, "break_distance_price": distance,
            "break_distance_atr": distance_atr,
            "atr_ref": atr.value if atr is not None else None, "atr_version": ATR_VERSION,
            "atr_end_ms": atr.end_ms if atr is not None else None,
            "atr_available_at_ms": atr.available_at_ms if atr is not None else None,
            "atr_status": "VALID" if proven_atr else "ATR_MISSING_OR_ZERO",
            "source_id": candle.source_id, "clock_kind": candle.clock_kind, "ordering": "closed_bar_interval",
        }
        evidence = [prior.evidence_id, candle.evidence_id, swing.revision, *swing.evidence_ids]
        if self._protected is not None:
            evidence.append(self._protected.revision)
        if prior_break is not None:
            evidence.append(prior_break.revision)
        if atr is not None:
            evidence.append(atr.evidence_id)
        event = self._event(candle, "MSS_CONFIRMED" if is_mss else "BOS_CONFIRMED",
                            swing.swing_id, evidence, values, available)
        self._last_break = event
        if is_mss:
            self._last_mss = event
            self._failure = None
            self._adverse.clear()
        return event

    def _failed(self, candle, available):
        original = self._last_mss
        if original is None or self._failure is not None:
            return None
        level = Decimal(original.values["broken_swing"]["price"])
        distance = level - candle.close if original.values["direction"] == _UP else candle.close - level
        margin = self.config.tick_size * self.config.failure_ticks
        if not self._beyond(distance, margin):
            self._adverse.clear()
            return None
        self._adverse.append(candle)
        if len(self._adverse) < self.config.failure_closes:
            return None
        evidence = (original.revision, *(b.evidence_id for b in self._adverse))
        self._failure = self._event(
            candle, "MSS_FAILED", original.event_id, evidence,
            {"mss_event_id": original.event_id, "mss_revision": original.revision,
             "direction": original.values["direction"], "level": level, "failure_buffer_price": margin,
             "consecutive_closes": len(self._adverse), "ordering": "closed_bar_interval"},
            available, start=self._adverse[0].start_ms,
        )
        self._adverse.clear()
        return self._failure

    def _output(self, candle, available, status, reasons, events=(), candidates=()):
        latest_break, mss, failure = self._last_break, self._last_mss, self._failure
        swings = tuple(s for s in (*self._latest.values(), self._protected) if s is not None)
        features = {
            "structure_direction": self._direction, "structure_since_ms": self._since,
            "last_mss": mss.to_dict() if mss is not None else None,
            "mss_failed": failure is not None if mss is not None else None,
            "mss_failure_event": failure.to_dict() if failure is not None else None,
            "last_break": latest_break.to_dict() if latest_break is not None else None,
            "break_distance_atr": latest_break.values["break_distance_atr"] if latest_break is not None else None,
            "swing_high": self._latest[_UP].to_dict() if self._latest[_UP] else None,
            "swing_low": self._latest[_DOWN].to_dict() if self._latest[_DOWN] else None,
            "protected_swing": self._protected.to_dict() if self._protected else None,
            "candidates": tuple({"direction": d, "kind": k, "swing_id": sid} for d, k, sid in candidates),
            "swing_window_bars": self._bars.maxlen, "bars_in_segment": self._bars_seen,
            "clock_kind": candle.clock_kind, "failure_streak": len(self._adverse),
            "protected_level_available": self._protected is not None,
        }
        evidence = [candle.evidence_id, *(s.revision for s in swings)]
        evidence.extend(e.revision for e in (latest_break, mss, failure) if e is not None)
        evidence.extend(b.evidence_id for b in self._adverse)
        return DetectorFrame(self.book, self.timeframe_minutes, self.price_basis, MSS_VERSION, self.config_hash,
                             candle.start_ms, candle.end_ms, available, status, tuple(reasons), features,
                             tuple(events), tuple(dict.fromkeys(evidence)))

    def push(self, candle: Candle, *, published_at_ms: int | None = None) -> DetectorFrame:
        if (candle.book, candle.timeframe_minutes, candle.price_basis) != (
                self.book, self.timeframe_minutes, self.price_basis):
            raise ValueError("MSS candle book, timeframe or price basis mismatch")
        if self._last is not None and candle.clock_kind != self._last.clock_kind:
            raise ValueError("cannot mix candle clock provenance within an MSS stream")
        due = max(self._clock, candle.available_at_ms)
        available = due if published_at_ms is None else clock(published_at_ms)
        if available < due:
            raise ValueError("publication precedes MSS inputs or prior publication")
        if not candle.closed:
            return self._output(candle, available, "PARTIAL", ("unclosed_candle",))
        prior = self._last
        if prior is not None and candle.start_ms <= prior.start_ms:
            if candle == prior:
                return self._frame
            raise ValueError("out-of-order candle or correction requires journal replay")
        gap = prior is not None and candle.start_ms != prior.end_ms
        if gap:
            self._reset()
            prior = None
        levels = self._levels()  # Only levels already confirmed on a previous bar can break on this one.
        self._swings(candle, available)
        atr: ATRPoint | None = self._atr.prior(available)
        if atr is not None and atr.end_ms != candle.start_ms:
            atr = None
        with localcontext(_MATH):
            margin = self._margin(atr)
            events = []
            candidates = ()
            failed = self._failed(candle, available)
            if failed is not None:
                events.append(failed)
            if gap:
                status, reasons = "UNAVAILABLE", ("missing_candles_reset_structure",)
            elif self._direction == "UNKNOWN" and None in levels:
                status, reasons = "WARMUP", ("awaiting_confirmed_swing_pair",)
            elif margin is None:
                status, reasons = "UNAVAILABLE", ("atr_missing_or_zero",)
            else:
                crossed, candidates = self._breaks(candle, prior, levels, margin)
                status, reasons = "VALID", ()
                if len(crossed) > 1:
                    status, reasons = "AMBIGUOUS", ("conflicting_structural_levels",)
                elif crossed:
                    events.append(self._break_event(candle, prior, *crossed[0], margin, atr, available))
            if self._direction != "UNKNOWN" and self._protected is None:
                self._protected = self._choose_protected()
        self._atr.push(candle, published_at_ms=available)
        self._clock = available
        self._last = candle
        self._frame = self._output(candle, available, status, reasons, events, candidates)
        return self._frame

    def state_sizes(self) -> dict[str, int]:
        return {"pivot_candles": len(self._bars), "max_pivot_candles": self._bars.maxlen,
                "max_true_ranges": self.config.atr_period, "failure_candles": len(self._adverse),
                "max_failure_candles": self.config.failure_closes, "max_swing_references": 3}
