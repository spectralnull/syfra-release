"""Offline fixture, optional native indicator evaluation and simulated reversal ledger."""

import argparse
import json
from dataclasses import replace

import pandas as pd

from quantinsight.exchange_types import Exchange, ExchangeProduct
from quantinsight.market_data.models import InstrumentIdentity
from quantinsight.strategies import (
    StrategyMarketContext,
    StrategyRunMode,
    StrategyRunRequest,
    StrategySide,
    build_builtin_strategy_registry,
)
from quantinsight.strategies.open_close_cross_ema import (
    OPEN_CLOSE_CROSS_EMA_DEFINITION,
    STRATEGY_ID,
    STRATEGY_VERSION,
    SignalReplay,
    event_id,
    warmup_bars,
)


def fixture():
    # N=3, alpha=1/2. Spread after the 15 neutral bars: +1, 0, +1, -1, +1, -1.
    n = 3
    prefix = warmup_bars(n)
    pairs = [(100, 100)] * prefix + [
        (100, 102),
        (110, 109),
        (100, 102),
        (100, 97),
        (90, 93),
        (100, 97),
    ]
    index = pd.date_range("2026-01-01", periods=len(pairs), freq="15min", tz="UTC")
    bars = pd.DataFrame(pairs, index=index, columns=["open", "close"], dtype=float)
    bars["high"] = bars.max(axis=1)
    bars["low"] = bars[["open", "close"]].min(axis=1)
    bars["volume"] = 1.0
    bars["is_closed"] = True
    bars["close_time"] = index + pd.Timedelta(minutes=15) - pd.Timedelta(milliseconds=1)
    bars.attrs["price_source"] = "LAST"
    context = StrategyMarketContext(
        instrument=InstrumentIdentity(
            exchange=Exchange.BYBIT,
            product=ExchangeProduct.PERPETUALS,
            symbol="BTCUSDT",
        ),
        timeframe="15m",
    )
    request = StrategyRunRequest(
        strategy_id=STRATEGY_ID,
        strategy_version=STRATEGY_VERSION,
        context=context,
        parameters={"ema_period": n},
    )
    return request, bars


def declaration(request):
    from mm_engine.strategy.ast import IndicatorDecl

    from quantinsight.strategies.open_close_cross_ema.algomaker import (
        register_indicator,
    )

    params = OPEN_CLOSE_CROSS_EMA_DEFINITION.validate_parameters(request.parameters)
    return IndicatorDecl(id="occ", code=register_indicator(), params=params)


def algomaker_events(request, bars):
    from mm_engine.strategy.evaluator import compute_indicators

    decl = declaration(request)
    values = compute_indicators(bars, [decl])["occ"]
    openings = bars.index
    if "timestamp" in bars and pd.api.types.is_integer_dtype(bars.timestamp.dtype):
        openings = pd.to_datetime(bars["timestamp"], unit="ms", utc=True)
    elif "timestamp" in bars:
        openings = bars["timestamp"]
    for t, row in zip(openings, values.itertuples(), strict=True):
        if row.valid == 1 and row.value in (-1, 1):
            side = StrategySide.LONG if row.value == 1 else StrategySide.SHORT
            yield event_id(request.context, decl.params["ema_period"], t, side)


def compare_native_entries(request, bars):
    """Separate diagnostic, with zero costs on BOTH paths to isolate the entry clock."""
    from itertools import zip_longest

    import mm_engine
    from mm_engine.backtest.api import run_backtest
    from mm_engine.backtest.engine_v2 import CostsCfg, RunCfgV2
    from mm_engine.strategy.ast import StrategyDef, all_of, cmp_gt, const, ref

    ready = cmp_gt(ref("occ", "valid"), const(0.5))
    long = all_of(ready, cmp_gt(ref("occ", "cross_long"), const(0.5)))
    short = all_of(ready, cmp_gt(ref("occ", "cross_short"), const(0.5)))
    strategy = StrategyDef(
        indicators=[declaration(request)],
        long_only=False,
        entry_long=long,
        entry_short=short,
        exit_long=short,
        exit_short=long,
    )
    config = RunCfgV2(
        main_tf="15m",
        contract_size=1,
        initial_equity=1000,
        costs=CostsCfg(taker_fee=0, maker_fee=0, slippage_bps=0),
    )
    frame = bars.reset_index(names="datetime")
    frame["timestamp"] = bars.index.as_unit("ms").asi8
    native = run_backtest(frame, strategy, config)
    reference = build_builtin_strategy_registry().run(
        replace(
            request,
            mode=StrategyRunMode.BACKTEST,
            execution={"initial_cash": 1000},
        ),
        bars,
    )
    expected = [(t.entry_time.isoformat(), t.side.value) for t in reference.trades]
    actual = [(t.entry_time.isoformat(), t.side) for t in native.trades.itertuples()]
    return {
        "engine": mm_engine.__version__,
        "fees_and_slippage": 0,
        "quantinsight_entries": expected,
        "native_entries": actual,
        "first_different_entry": next(
            (i for i, (a, b) in enumerate(zip_longest(expected, actual), 1) if a != b), None
        ),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--algomaker", action="store_true")
    args = parser.parse_args()
    request, bars = fixture()
    registry = build_builtin_strategy_registry()
    prefix = warmup_bars(**request.parameters)
    intents = registry.run(request, bars)
    stream = SignalReplay(request.context, **request.parameters)
    stream.consume(bars.iloc[:prefix], history_only=True)
    _, fresh = stream.consume(bars.iloc[prefix:])
    assert fresh == intents.signals
    if args.algomaker:
        assert list(algomaker_events(request, bars)) == [s.event_id for s in fresh]
    history = registry.run(
        replace(
            request,
            mode=StrategyRunMode.BACKTEST,
            backtest_start_time=bars.index[prefix],
            execution={"initial_cash": 1000, "taker_fee_rate": 0.001, "fee_currency": "USDT"},
        ),
        bars,
    )
    print(
        json.dumps(
            {
                "fixture": "synthetic",
                "algomaker_compared": args.algomaker,
                "entry_diagnostic": compare_native_entries(request, bars) if args.algomaker else None,
                "events": intents.to_dict()["signals"],
                "fills": [s for s in history.to_dict()["signals"] if s["kind"].endswith("_fill")],
                "metrics": history.metrics,
            },
            indent=2,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
