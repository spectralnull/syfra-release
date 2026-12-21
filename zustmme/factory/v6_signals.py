"""Single pass over immutable Bybit LAST archives with publication simulated at close.

No revisions or intrabar zone updates are possible on this path. Observed /
revised inputs use StructureJournal (Monitor), never this projection.
"""

from collections import Counter
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

from quantinsight.structure_flow.common import book_for, canonical_hash
from quantinsight.structure_flow.feeds import candle_from_ohlcv
from quantinsight.structure_flow.sweep import SweepConfig, SweepDetector
from quantinsight.structure_flow.zones import PivotClusterSource
from strategy_rules import evaluate_pair
from sweep_v6 import SIDES, STEP, project, event_tick


class ClosedTape:
    """The read side of evaluate_pair for just the current immutable close."""

    sweep_minutes = 15

    def __init__(self, symbol, tick):
        self.book = book_for("bybit", symbol)
        self.pivots = PivotClusterSource(self.book, 15, "LAST", swing_length=20)
        self.detector = SweepDetector(self.book, 15, SweepConfig(tick))

    def push(self, candle):
        self.opening = self.pivots.latest
        self.frame = self.detector.push(candle, self.opening, published_at_ms=candle.end_ms)
        self.pivots.push(candle)

    def cutoff(self, stamp, *, perspective):
        if perspective != "reconciled" or stamp not in (self.frame.bar_end_ms, self.frame.bar_end_ms - STEP):
            raise ValueError("immutable close projection only")
        return SimpleNamespace(digest=self.frame.evidence_ids, stamp=stamp)

    def latest(self, lane, end, cut):
        if lane != "sweep" or cut.stamp != end or self.frame.bar_end_ms != end:
            raise ValueError("requested another frame")
        return self.frame

    def zone_source_at(self, start, cut):
        z = self.opening
        if z and z.available_at_ms <= start == cut.stamp:
            return {
                key: getattr(z, key)
                for key in (
                    "effective_ms",
                    "revision",
                    "source_type",
                    "price_basis",
                    "status",
                    "valid_until_ms",
                    "snapshot_id",
                )
            }

    def zone_version(self, stamp, revision):
        if (stamp, revision) != (self.opening.effective_ms, self.opening.revision):
            raise ValueError("requested another revision")
        return self.opening


def signals(symbol, rows, tick, start, cut, window, *, observe=False):
    tape = ClosedTape(symbol, tick)
    memory = None
    if observe:
        from sweep_memory import Memory

        memory = Memory(tape.book, tick)
    stats = {s: dict(eligible=0, reasons=Counter(), source_bars=Counter(), **{"pass": 0}) for s in SIDES}
    events, invalid, previous = [], [], None
    for row in rows:
        raw = row.raw_payload
        source = candle_from_ohlcv(row, available_at_ms=cut, clock_kind="reconciled")
        opened, end = source.start_ms, source.end_ms
        if (
            source.book != tape.book
            or not row.closed
            or end - opened != STEP
            or not end <= row.source_metadata.metadata["response_time_ms"] <= source.received_at_ms
            or (previous is not None and previous != opened)
            or tuple(map(Decimal, raw[1:7]))
            != (row.open, row.high, row.low, row.close, row.volume, row.quote_volume)
        ):
            raise ValueError("invalid or non-consecutive closed Bybit candles")
        previous = end
        candle = replace(
            source,
            received_at_ms=end,
            available_at_ms=end,
            source_event_ms=None,
            clock_kind="simulated",
            source_id=f"{source.source_id}|receipt_ms={source.received_at_ms}|raw={canonical_hash(raw)}",
        )
        tape.push(candle)
        if memory is not None:
            memory.push(candle)
        if opened < start:
            continue
        pair = evaluate_pair(
            tape,
            end_ms=end,
            decision_ms=end,
            close=row.close,
            perspective="reconciled",
            entry_window_seconds=window,
        )
        projected = project(
            pair,
            symbol=symbol,
            opened=opened,
            ohlc=raw[1:5],
            tick=event_tick(symbol, opened, tick),
            events=tape.frame.events,
            memory=memory,
        )
        for side, d in projected.items():
            info = stats[side]
            info["source_bars"][d.features["zone_source"]] += 1
            info["pass"] += int(d.outcome == "PASS")
            info["eligible"] += int(d.outcome != "UNAVAILABLE")
            info["reasons"].update(d.reasons)
            if d.outcome == "UNAVAILABLE":
                invalid.append((opened, side, d.reasons, pair[side].outcome, pair[side].reasons))
            if d.features["wick_clusters"] or any(e.kind == "SWEEP_CONFIRMED" for e in tape.frame.events):
                events.append(
                    dict(
                        **d.features["sweep_v6"],
                        decision_id=d.decision_id,
                        available_at_ms=d.available_at_ms,
                        valid_until_ms=d.valid_until_ms,
                        evidence_ids=d.evidence_ids,
                        raw_ohlc=raw[1:5],
                        received_ms=source.received_at_ms,
                    )
                )
    return dict(events=events, unavailable=invalid, coverage=stats)
