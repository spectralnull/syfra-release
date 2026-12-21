"""Closed Bybit LAST input and parity boundary shared by Factory and Monitor."""
import hashlib
from functools import lru_cache
from pathlib import Path

from research_profile import OCC_PRESET

STEP_MS = 900_000
SOURCE = "quantinsight.registry/" + OCC_PRESET


def context(symbol):
    from quantinsight.exchange_types import Exchange, ExchangeProduct
    from quantinsight.market_data.models import InstrumentIdentity
    from quantinsight.strategies import StrategyMarketContext

    return StrategyMarketContext(instrument=InstrumentIdentity(
        exchange=Exchange.BYBIT, product=ExchangeProduct.PERPETUALS, symbol=symbol), timeframe="15m")


def replay(symbol, n):
    from quantinsight.strategies.open_close_cross_ema import SignalReplay
    return SignalReplay(context(symbol), ema_period=n)


def warmup(n):
    from quantinsight.strategies import build_builtin_strategy_registry
    return build_builtin_strategy_registry().backtest_warmup_bars(*OCC_PRESET.split("@"), {"ema_period": n})


def candle_frame(rows, first, end, received):
    import pandas as pd

    if first % STEP_MS or end % STEP_MS or received < end or not rows:
        raise ValueError("unaligned_or_unconfirmed_last")
    if len(rows) * STEP_MS != end - first or any(
            int(row[0]) != first + i * STEP_MS for i, row in enumerate(rows)):
        raise ValueError("incomplete_contiguous_last_history")
    frame = pd.DataFrame([row[1:6] for row in rows], dtype=float,
                         columns=["open", "high", "low", "close", "volume"],
                         index=pd.date_range(pd.Timestamp(first, unit="ms", tz="UTC"), periods=len(rows), freq="15min"))
    import numpy as np
    if (not np.isfinite(frame.to_numpy()).all() or frame.low.min() <= 0 or frame.volume.min() < 0
            or (frame.low > frame[["open", "close"]].min(axis=1)).any()
            or (frame.high < frame[["open", "close"]].max(axis=1)).any()):
        raise ValueError("invalid_last_ohlcv")
    frame["close_time"] = frame.index + pd.Timedelta(minutes=15)
    frame["is_closed"] = True
    frame.attrs["price_source"] = "LAST"
    return frame


def native_strategy(symbol, n):
    from mm_engine.strategy.ast import IndicatorDecl, RiskConfig, StrategyDef, all_of, cmp_gt, const, ref
    from quantinsight.strategies.open_close_cross_ema.algomaker import register_indicator

    code = register_indicator()
    if code != "QI_OCC_EMA":
        raise ValueError("QI_OCC_EMA unavailable")
    ready = cmp_gt(ref("occ", "valid"), const(0.5))
    return StrategyDef(name=f"{symbol}:occ_ema_v1_0_0_n{n}", long_only=False,
                       indicators=[IndicatorDecl(id="occ", code=code, params={"ema_period": n})],
                       risk=RiskConfig(sizing="all_in"),
                       entry_long=all_of(ready, cmp_gt(ref("occ", "cross_long"), const(0.5))),
                       entry_short=all_of(ready, cmp_gt(ref("occ", "cross_short"), const(0.5))))


def evaluate(symbol, n, frame, start):
    from mm_engine.strategy.evaluator import compute_indicators
    from quantinsight.strategies import StrategySide
    from quantinsight.strategies.open_close_cross_ema import event_id

    strategy = native_strategy(symbol, n)
    native = compute_indicators(frame, strategy.indicators)["occ"]
    if not native.index.equals(frame.index):
        raise ValueError("QI_OCC_EMA output clock mismatch")
    rows, signals = replay(symbol, n).consume(frame)
    expected = iter(signals)
    events = {}
    for stamp, value, row in zip(frame.index, native.itertuples(), rows, strict=True):
        if value.valid != int(row.ready) or (row.ready and value.value != row.cross):
            raise ValueError(f"QI_OCC_EMA first pulse mismatch {stamp}")
        if value.valid and value.value:
            pulse = int(value.value)
            side = StrategySide.LONG if pulse == 1 else StrategySide.SHORT
            ident = event_id(context(symbol), n, stamp, side)
            intent = next(expected, None)
            if not intent or (ident, side) != (intent.event_id, intent.side):
                raise ValueError(f"QI_OCC_EMA first intent mismatch {stamp}")
            opened = stamp.value // 1_000_000
            if opened >= start:
                events[opened] = (pulse, ident)
    if next(expected, None):
        raise ValueError("missing QI_OCC_EMA pulse")
    return strategy, events


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@lru_cache(maxsize=1)
def signal_sources():
    from quantinsight.strategies import foundation, open_close_cross_ema
    from quantinsight.strategies.open_close_cross_ema import adapter, algomaker, engine
    return {m.__name__: digest(m.__file__) for m in (foundation, open_close_cross_ema, adapter, algomaker, engine)} | {
        "occ_signal": digest(__file__)}


def rule_hash():
    from quantinsight.structure_flow.common import canonical_hash
    return canonical_hash(signal_sources())
