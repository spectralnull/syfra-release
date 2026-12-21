"""The independent QuantInsight MSS rule shared by the Factory and the Monitor."""
import hashlib
import inspect
from decimal import Decimal
from functools import lru_cache

from research_profile import MSS_PARAMETERS, MSS_PRESET

STEP_MS = 900_000
WARMUP_BARS = 384
HOLDS = (8, 16)
SOURCE = "quantinsight.registry/" + MSS_PRESET


def native_strategy(symbol, hold):
    from mm_engine.strategy.ast import IndicatorDecl, RiskConfig, StrategyDef, all_of, cmp_gt, const, ref
    from quantinsight.indicators.market_structure_shift.algomaker import register_indicator

    parameters = {name: value for name, value in MSS_PARAMETERS.items() if name != "event_confirmation"}
    indicator = IndicatorDecl(id="mss", code=register_indicator(), params={"timeframe": "15m", **parameters})
    ready = cmp_gt(ref("mss", "valid"), const(0.5))
    return StrategyDef(name=f"{symbol}:market_structure_shift_v1_0_0_t{hold}", long_only=False,
                       indicators=[indicator], risk=RiskConfig(sizing="all_in", exit_after_bars=hold),
                       entry_long=all_of(ready, cmp_gt(ref("mss", "bullish_mss"), const(0.5))),
                       entry_short=all_of(ready, cmp_gt(ref("mss", "bearish_mss"), const(0.5))))


def candle_frame(rows, first, end, now):
    """Validate the consistent, closed Bybit LAST history used by both processes."""
    import pandas as pd

    columns = ["timestamp", "open", "high", "low", "close", "volume", "closed"]
    data = []
    if first % STEP_MS or end % STEP_MS or now < end:
        raise ValueError("mss_candle_still_open_or_unaligned")
    for row in rows:
        opened = int(row[0])
        prices = [Decimal(str(value)) for value in row[1:6]]
        op, high, low, close, volume = prices
        if (not all(value.is_finite() for value in prices) or low <= 0 or volume < 0
                or not low <= min(op, close) <= max(op, close) <= high):
            raise ValueError("invalid_mss_ohlcv")
        data.append([opened, *map(float, prices), True])
    if len(data) != (end - first) // STEP_MS or any(
            row[0] != first + index * STEP_MS for index, row in enumerate(data)):
        raise ValueError("incomplete_contiguous_mss_last_history")
    return pd.DataFrame(data, columns=columns)


def evaluate(strategy, frame):
    """Use the native indicator's exact flags, including its explicit validity bit."""
    from mm_engine.strategy.evaluator import compute_indicators
    from quantinsight.indicators.market_structure_shift.algomaker import register_indicator

    register_indicator()
    values = compute_indicators(frame, strategy.indicators)["mss"]
    valid = values["valid"].eq(1)
    bullish = valid & values["bullish_mss"].eq(1)
    bearish = valid & values["bearish_mss"].eq(1)
    if (bullish & bearish).any():
        raise ValueError("conflicting_mss_pulses")
    return values.assign(direction=bullish.astype(int) - bearish.astype(int))


@lru_cache(maxsize=1)
def rule_hash():
    from quantinsight.indicators.market_structure_shift import algomaker, config, engine

    sources = (algomaker, config, engine, native_strategy, candle_frame, evaluate)
    return hashlib.sha256("\n".join(inspect.getsource(source) for source in sources).encode()).hexdigest()
