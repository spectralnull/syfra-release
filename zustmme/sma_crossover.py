"""Shared QuantInsight/AlgoMaker contract for the canonical 2h paper SMA crossover."""
from decimal import Decimal
from functools import lru_cache
import hashlib
import json
import math
import time


from research_profile import SMA_EXIT_MODE as EXIT_POLICY, SMA_PARAMETERS, SMA_PRESET

STRATEGY_ID, VERSION = SMA_PRESET.split("@")
STEP_MS = 2 * 60 * 60_000
COLUMN = "qi_sma_crossover_long_rsima_v1_2h"
OHLC = ("open", "high", "low", "close")


@lru_cache(maxsize=1)
def _registry():
    from quantinsight.strategies import build_builtin_strategy_registry
    return build_builtin_strategy_registry()


def parameters():
    registered = _registry().definition(STRATEGY_ID, VERSION).validate_parameters()
    if registered != SMA_PARAMETERS:
        raise ValueError("Installed QuantInsight SMA defaults differ from the pinned campaign profile")
    return registered


@lru_cache(maxsize=1)
def warmup_bars():
    return _registry().backtest_warmup_bars(STRATEGY_ID, VERSION, parameters())


@lru_cache(maxsize=1)
def rule_hash():
    payload = {"strategy": STRATEGY_ID, "version": VERSION, "parameters": parameters(),
               "exitPolicy": EXIT_POLICY, "timeframe": "2h", "priceBasis": "LAST", "side": "long",
               "warmupBars": warmup_bars()}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def native_strategy(symbol, nominal):
    from research_profile import native_risk
    from mm_engine.strategy.ast import IndicatorDecl, StrategyDef, all_of, cmp_gt, const, ref
    from quantinsight.structure_flow.algomaker import _column_reader, _register_specs

    _register_specs([(COLUMN.upper(), _column_reader(COLUMN, rule_hash()), [])],
                    "Confirmed long setup from QuantInsight SMA crossover 1.0.0")
    return StrategyDef(
        name=f"{symbol}:{STRATEGY_ID}@{VERSION}", long_only=True,
        indicators=[IndicatorDecl(id=COLUMN, code=COLUMN.upper())],
        entry_long=all_of(cmp_gt(ref(COLUMN, "valid"), const(.5)), cmp_gt(ref(COLUMN), const(.5))),
        risk=native_risk(nominal),
    )


class CandleError(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def candle_frame(rows, *, now_ms=None, expected_start_ms=None, expected_end_ms=None):
    """Decode chronological native Bybit LAST rows; exclusive ends use the UTC exchange clock."""
    import pandas as pd

    marks, prices = [], []
    observed = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    for row in rows:
        try:
            stamp = int(str(row[0]))
            values = [float(n) for n in row[1:6]]
            op, hi, lo, cl, vol = values
        except (TypeError, KeyError, IndexError, ValueError, OverflowError):
            raise CandleError("missing_or_invalid_ohlcv") from None
        if (not all(map(math.isfinite, values)) or min(op, cl) < lo or max(op, cl) > hi
                or lo <= 0 or vol < 0):
            raise CandleError("missing_or_invalid_ohlcv")
        if stamp % STEP_MS or (marks and stamp != marks[-1] + STEP_MS):
            raise CandleError("incomplete_contiguous_2h_history")
        if stamp + STEP_MS > observed:
            raise CandleError("candle_still_open")
        marks.append(stamp)
        prices.append(values)
    if (not marks or (expected_start_ms is not None and marks[0] != expected_start_ms) or
            (expected_end_ms is not None and marks[-1] + STEP_MS != expected_end_ms)):
        raise CandleError("incomplete_contiguous_2h_history")
    index = pd.to_datetime(marks, unit="ms", utc=True)
    frame = pd.DataFrame(prices, index=index, columns=(*OHLC, "volume"))
    frame["close_time"] = index + pd.Timedelta(milliseconds=STEP_MS - 1)
    frame["is_closed"] = True
    return frame


def _request(symbol, **kwargs):
    from quantinsight.exchange_types import Exchange, ExchangeProduct
    from quantinsight.market_data.models import InstrumentIdentity
    from quantinsight.strategies import StrategyMarketContext, StrategyRunRequest

    context = StrategyMarketContext(
        instrument=InstrumentIdentity(exchange=Exchange.BYBIT, product=ExchangeProduct.PERPETUALS, symbol=symbol),
        timeframe="2h",
    )
    return StrategyRunRequest(strategy_id=STRATEGY_ID, strategy_version=VERSION,
                              parameters=parameters(), context=context, **kwargs)


def _millis(stamp):
    from pandas import Timestamp
    # Timestamp.value is in nanoseconds independent of the DatetimeIndex's resolution.
    return Timestamp(stamp).value // 1_000_000


def evaluate(symbol, frame, start_ms, *, available_at_ms=None, nominal=250):
    """Evaluate every eligible 2h bar from the same fixed indicator seed used in training.

    The registry supplies the setup event, indicator metadata and planned risk. AlgoMaker
    consumes its explicit validity and event columns. No fills are generated here.
    """
    from mm_engine.strategy.evaluator import evaluate_strategy
    from quantinsight.strategies import StrategyRunMode

    out = _registry().run(_request(symbol, mode=StrategyRunMode.SIGNALS), frame)
    opened = [_millis(stamp) for stamp in frame.index]
    events = {_millis(signal.time) + 1 - STEP_MS: signal for signal in out.signals}
    native = frame[[*OHLC, "volume"]].reset_index(drop=True)
    native["timestamp"] = opened
    native[COLUMN] = [int(stamp in events) for stamp in opened]
    required = warmup_bars()
    native[COLUMN + "_valid"] = [i >= required for i in range(len(frame))]
    flags = evaluate_strategy(native_strategy(symbol, nominal), native)["entry_long"]
    plotted = {plot.id: {_millis(point.time):
                         float(point.value) for point in plot.points} for plot in out.plots}
    receipts = {}
    for i, stamp in enumerate(opened):
        if stamp < start_ms:
            continue
        end = stamp + STEP_MS
        ready = bool(native[COLUMN + "_valid"].iat[i])
        event = events.get(stamp) if ready else None
        confirmed = bool(flags.iloc[i])
        if confirmed != (event is not None):
            raise RuntimeError("SMA registry receipt diverges from the native AlgoMaker entry")
        features = {k: points[stamp] for k, points in plotted.items() if stamp in points}
        if i:
            for key, points in plotted.items():
                if opened[i-1] in points:
                    features[key + "_previous"] = points[opened[i-1]]
        if i == len(opened) - 1:
            features.update(out.execution_metadata["live_indicators"])
        if event:
            features.update(event.metadata)
        features["reference_price"] = str(event.price) if event else str(native.close.iat[i])
        features["confirmed_at_ms"] = end - 1
        receipts[stamp] = {
            "outcome": "PASS" if confirmed else "FAIL" if ready else "UNAVAILABLE",
            "event_id": event.event_id if event else None,
            "reasons": [] if confirmed else ["sma_long_setup_absent" if ready else "insufficient_sma_warmup"],
            "bar_end": end, "confirmed_at_ms": end - 1,
            "available_at": available_at_ms if available_at_ms is not None else end,
            "features": features,
        }
    return receipts


def backtest(symbol, frame, start_ms, execution):
    """Public QuantInsight oracle: execution starts flat after the canonical warmup."""
    import pandas as pd
    from quantinsight.strategies import StrategyRunMode

    start = pd.to_datetime(start_ms, utc=True, unit="ms")
    if len(frame.loc[frame.index < start]) < warmup_bars():
        raise CandleError("insufficient_sma_warmup")
    return _registry().run(_request(symbol, mode=StrategyRunMode.BACKTEST, execution=execution,
                                    backtest_start_time=start.to_pydatetime()), frame)


def new_bracket(receipt):
    if receipt["outcome"] != "PASS" or not receipt["event_id"]:
        raise ValueError("A confirmed SMA setup is required")
    f = receipt["features"]
    return {"version": EXIT_POLICY, "event_id": receipt["event_id"],
            "last_bar_open_ms": receipt["bar_end"] - STEP_MS, "armed": False, "breakeven_active": False,
            "reference_price": str(f["reference_price"]), "initial_stop": str(f["planned_initial_stop"]),
            "active_stop": str(f["planned_initial_stop"]), "take_profit": str(f["planned_take_profit"]),
            "breakeven_trigger": str(f["planned_breakeven_trigger"])}


def advance_bracket(state, open_ms, opening, high, low, close):
    """Apply one closed candle to a persisted long bracket; emit an unslipped exit."""
    if state["version"] != EXIT_POLICY:
        raise ValueError("Unknown SMA protection policy")
    previous = state["last_bar_open_ms"]
    if open_ms <= previous or state.get("closed"):
        return state, None
    if open_ms != previous + STEP_MS:
        raise CandleError("missing_sma_protection_bar")
    op, hi, lo, cl = (Decimal(str(x)) for x in (opening, high, low, close))
    if not all(x.is_finite() and x > 0 for x in (op, hi, lo, cl)) or lo > min(op, cl) or hi < max(op, cl):
        raise CandleError("missing_or_invalid_ohlcv")
    next_state = {**state, "last_bar_open_ms": open_ms}
    stop, target = Decimal(state["active_stop"]), Decimal(state["take_profit"])
    be = state["breakeven_active"]

    def exit_at(price, reason, basis):
        return {**next_state, "closed": True}, {"price": str(price), "reason": reason, "time_basis": basis,
                "at_ms": open_ms + STEP_MS - 1 if basis == "bar_close" else open_ms}

    if state["armed"]:
        if op <= stop:
            return exit_at(op, "breakeven_gap" if be else "stop_gap", "bar_open")
        if op >= target:
            return exit_at(op, "take_profit_gap", "bar_open")
        if lo <= stop:
            return exit_at(stop, "breakeven" if be else "stop_loss", "bar_intrabar_unknown")
        if hi >= target:
            return exit_at(target, "take_profit", "bar_intrabar_unknown")
    if not be and hi >= Decimal(state["breakeven_trigger"]):
        next_state.update(breakeven_active=True, active_stop=state["reference_price"])
    next_state["armed"] = True
    if cl <= Decimal(next_state["active_stop"]):
        return exit_at(cl, "breakeven_close" if next_state["breakeven_active"] else "stop_close", "bar_close")
    if cl >= target:
        return exit_at(cl, "take_profit_close", "bar_close")
    return next_state, None
