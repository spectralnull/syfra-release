"""V6-B observations only. Nothing in this module can admit or veto a trade."""

from collections import deque
from dataclasses import replace

from quantinsight.structure_flow.zones import PivotClusterSource
from sweep_v6 import STEP, event_tick, exact, ticks

SWING = 5
TTL = 192


class Memory:
    def __init__(self, book, tick):
        self.tick = tick
        # Request only the *new* confirmations from QI. Its retention, zone
        # cap and close-based invalidation never manage the memory below.
        self.source = PivotClusterSource(book, 15, "LAST", swing_length=SWING, max_per_side=1, ttl_bars=1)
        self.history = deque(maxlen=2 * SWING + 1)
        self.active = {}
        self.count = 0
        self.last = None
        self.choice = {}

    def push(self, candle):
        if self.last == candle:
            return
        if self.last and candle.start_ms < self.last.end_ms:
            raise ValueError("replay corrected bars from bounded warmup")
        if self.last and candle.start_ms != self.last.end_ms:
            self.active.clear()
            self.history.clear()
            self.count = 0
        self.last = candle
        self.history.append(candle)
        self.count += 1
        opened = candle.start_ms
        self.active = {
            key: p
            for key, p in self.active.items()
            if opened < p["confirmed_ms"] + TTL * STEP
            and (candle.high <= p["price"] if p["side"] == "short" else candle.low >= p["price"])
        }
        self.choice = {}
        for p in self.active.values():
            side = p["side"]
            if p["available_ms"] > opened:
                continue
            distance = p["price"] - candle.high if side == "short" else candle.low - p["price"]
            if distance > 0 and (side not in self.choice or distance < self.choice[side][0]):
                self.choice[side] = distance, p
        # Discover geometry on consecutive closed bars, including delayed
        # backfills. The last receipt among all 11 inputs gates publication.
        geometry = replace(
            candle,
            received_at_ms=candle.end_ms,
            available_at_ms=candle.end_ms,
            source_event_ms=None,
            clock_kind="simulated",
        )
        frame = self.source.push(geometry)
        for z in frame.clusters:
            pivot = self.history[SWING]
            short = z.source_side == "pivot_high"
            price = z.upper if short else z.lower
            tick = event_tick(candle.book.symbol, pivot.start_ms, self.tick)
            try:
                value = ticks((price,) * 4, tick)[0]
            except ValueError:
                value = None
            self.active[z.cluster_id] = dict(
                id=z.cluster_id,
                side="short" if short else "long",
                price=price,
                price_ticks=value,
                tick_size=str(tick),
                pivot_ms=pivot.start_ms,
                confirmed_ms=candle.end_ms,
                available_ms=max(c.available_at_ms for c in self.history),
            )

    def observe(self, side, atr):
        if self.count < 2 * SWING + 2:
            return dict(reason="insufficient_history")
        if side not in self.choice:
            return dict(
                reason="no_competing_extreme" if self.count >= TTL + 2 * SWING + 1 else "insufficient_history"
            )
        distance, p = self.choice[side]
        info = {
            **p,
            "price": str(p["price"]),
            "age_bars": (self.last.end_ms - p["confirmed_ms"]) // STEP,
            "full_history": self.count >= TTL + 2 * SWING + 1,
            "distance_ticks": None,
            "distance_atr": None,
            "below_075": None,
        }
        tick = event_tick(self.last.book.symbol, self.last.start_ms, self.tick)
        try:
            if p["price_ticks"] is None:
                raise ValueError("off_tick_grid")
            info["distance_ticks"] = ticks((distance,) * 4, tick)[0]
            reference = exact(atr, "invalid_atr")
        except ValueError as exc:
            return dict(info, reason=str(exc))
        return dict(
            info, reason=None, distance_atr=str(distance / reference), below_075=distance * 4 < reference * 3
        )
