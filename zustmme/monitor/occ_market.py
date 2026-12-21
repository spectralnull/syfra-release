"""Incremental QuantInsight replay over a pinned Factory archive and forward-only LAST cache."""
import occ_signal as occ
from market import CapturePending
from mss_market import factory_seed, verify_listing
from research_profile import OCC_PRESET, REVERSAL, ema_periods
from sma_market import ClosedHistory


def matches_approval(row, research):
    periods = ema_periods(research["strategyParameters"])
    n = periods[0]
    training = 0
    if "mining" in research:
        from parametric import frozen_matches
        if not frozen_matches(row,research):
            return False
        n = row["freeze"]["parameters"]["ema_period"]
        cfg = research["mining"]
        training = cfg["trainDays"]+cfg["validationDays"]*cfg["folds"]
    strategy = occ.native_strategy(row["symbol"], n)
    return (row["rule_version"] == row["preset"] == OCC_PRESET and row["source"] == occ.SOURCE
            and row["zone_source"] is None and row["exit_mode"] == REVERSAL and row["hold_bars"] is None
            and row["timeframe"] == "15m" and row["sweep_minutes"] == 15 and row["paper_eligible"] is True
            and row["strategy_parameters"] == {"ema_period": n} and row["rule_hash"] == occ.rule_hash()
            and row["strategy_id"] == strategy.name and row["strategy_def"] == strategy.model_dump(mode="json")
            and row["fee_bps"] == research["feeBps"] and row["slippage_bps"] == research["slippageBps"]
            and row["history_end_ms"] - row["history_start_ms"] ==
            occ.STEP_MS * (occ.warmup(max(periods)) + (research["oosDays"] + training) * 96))


class OccHistory(ClosedHistory):
    minutes = 15
    step_ms = occ.STEP_MS
    table = "observed_occ_bars_15m"
    validate_frame = staticmethod(occ.candle_frame)

    def __init__(self, db):
        super().__init__(db)
        self.streams = {}

    def observe(self, root, spec, wallet, cursor, end, clock, catalog):
        symbol, anchor, cut = spec["symbol"], spec["history_start_ms"], spec["history_end_ms"]
        if end < cut or not self.ensure(symbol, cut, end):
            raise CapturePending(symbol)
        n = spec["strategy_parameters"]["ema_period"]
        key = wallet, spec["campaign_id"], symbol, n, spec["history_sha256"]
        start = max(cut, cursor)
        if cursor == end and key in self.streams and self.streams[key][0] == end:
            return []
        active = catalog()
        now = clock()
        verify_listing(spec, active, now)
        previous, stream = self.streams.pop(key, (None, None))
        if previous != start:
            path = root / "campaigns" / spec["campaign_id"] / "public_data" / f"{symbol}.json.gz"
            seed, received = factory_seed(path, spec["history_sha256"], symbol, anchor, cut)
            if received > now or spec["rule_hash"] != occ.rule_hash():
                raise ValueError("OCC seed unavailable or rule changed")
            prefix = seed + [row for row, _ in self.rows(symbol, cut, start, now)]
            stream = occ.replay(symbol, n)
            stream.consume(occ.candle_frame(prefix, anchor, start, now), history_only=True)
        if start == end:
            self.streams[key] = end, stream
            return []
        rows = self.rows(symbol, start, end, now)
        frame = occ.candle_frame([r for r, _ in rows], start, end, now)
        _, events = stream.consume(frame)
        self.streams[key] = end, stream
        # Keep every pulse. A recovered page is evidence, not a queue of historical orders.
        pulses = []
        for event in events:
            confirmed = int(event.time.timestamp() * 1000)
            row, received = rows[(confirmed - start) // self.step_ms - 1]
            pulses.append(dict(event=event.event_id, side=event.side.value, bar_end=confirmed,
                               available_ms=received, received_ms=now, reference_price=str(row[4]), version=OCC_PRESET))
        return pulses
