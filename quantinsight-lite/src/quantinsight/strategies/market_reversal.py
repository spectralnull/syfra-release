"""Shared historical projection for target-side intents without brackets."""

import json
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256

import pandas as pd

from quantinsight.backtest.ohlc_bracket import (
    BracketBacktestConfig,
    MarketEntrySetup,
    run_ohlc_bracket_backtest,
)
from quantinsight.strategies.bracket_metadata import BRACKET_EXECUTION_PARAMETERS
from quantinsight.strategies.foundation import (
    InvalidStrategyParametersError,
    StrategyPlotPoint,
    StrategyRunMode,
    StrategyRunResult,
    StrategySide,
    StrategySignal,
    StrategySignalKind,
    StrategyTrade,
)

REVERSAL_EXECUTION_PARAMETERS = tuple(p for p in BRACKET_EXECUTION_PARAMETERS if p.group != "risk")


def _trade(t) -> StrategyTrade:
    def decimal(value):
        return None if value is None else Decimal(str(value))

    return StrategyTrade(
        side=StrategySide(t.side),
        setup_event_id=t.setup_event_id,
        pnl_unit="quote_asset",
        entry_time=t.entry_time.to_pydatetime(),
        entry_price=decimal(t.entry_price),
        quantity=decimal(t.quantity),
        entry_fee=decimal(t.entry_fee),
        exit_fee=decimal(t.exit_fee),
        exit_time=t.exit_time.to_pydatetime() if t.exit_time is not None else None,
        exit_price=decimal(t.exit_price),
        exit_reason=t.exit_reason,
        gross_pnl=decimal(t.gross_pnl),
        pnl=decimal(t.net_pnl),
        pnl_percent=decimal(t.return_percent),
        mark_time=t.mark_time.to_pydatetime() if t.mark_time is not None else None,
        mark_price=decimal(t.mark_price),
        unrealized_pnl=decimal(t.unrealized_pnl),
        unrealized_pnl_percent=decimal(t.unrealized_return_percent),
    )


def _points(series):
    return tuple(StrategyPlotPoint(time=t.to_pydatetime(), value=Decimal(str(v))) for t, v in series.items())


def simulate_reversals(period: pd.DataFrame, intents: StrategyRunResult, execution) -> StrategyRunResult:
    """Execute only in-period entries. Keep position and triggering event identities distinct."""
    if intents.mode is not StrategyRunMode.SIGNALS or any(
        s.kind is not StrategySignalKind.ENTRY_SETUP for s in intents.signals
    ):
        raise ValueError("expected target-side entry intents only")
    setups = tuple(
        MarketEntrySetup(
            bar_time=pd.Timestamp(s.metadata["bar_time"]), event_id=s.event_id, side=s.side.value
        )
        for s in intents.signals
    )
    try:
        config = BracketBacktestConfig(
            **execution,
            execution_timing="next_bar_open",
            allow_reversal=True,
            use_stop_loss=False,
            use_take_profit=False,
            protection_mode="OFF",
        )
    except ValueError as exc:
        raise InvalidStrategyParametersError(str(exc)) from exc
    result = run_ohlc_bracket_backtest(period, setups, config)
    execution_hash = sha256(json.dumps(execution, sort_keys=True).encode()).hexdigest()[:16]
    triggers = {s.bar_time: s.event_id for s in setups}
    signals = list(intents.signals)
    for fill in result.fills:
        entry = fill.kind == "entry"
        time = fill.event_time.tz_convert("UTC")
        trigger = None
        if entry or fill.reason == "reversal":
            previous_bar = period.index[period.index.get_loc(fill.bar_time) - 1]
            trigger = triggers[previous_bar]
        signals.append(
            StrategySignal(
                event_id=f"{fill.setup_event_id}:{execution_hash}:{fill.kind}:{time.isoformat()}",
                time=time.to_pydatetime(),
                side=StrategySide(fill.side),
                kind=StrategySignalKind.ENTRY_FILL if entry else StrategySignalKind.EXIT_FILL,
                price=Decimal(str(fill.price)),
                metadata={
                    "setup_event_id": fill.setup_event_id,
                    "trigger_event_id": trigger,
                    "bar_time": fill.bar_time.tz_convert("UTC").isoformat(),
                    "quantity": fill.quantity,
                    "fee": fill.fee,
                    "reason": fill.reason,
                    "time_basis": fill.time_basis,
                },
            )
        )
    return replace(
        intents,
        mode=StrategyRunMode.BACKTEST,
        signals=tuple(sorted(signals, key=lambda s: s.time)),
        trades=tuple(_trade(t) for t in result.trades),
        metrics=result.metrics,
        equity_curve=_points(result.equity_curve),
        drawdown=_points(result.drawdown),
        execution_metadata={
            **intents.execution_metadata,
            **result.metadata,
            "execution_simulated": True,
            "risk_atr_snapshot": None,
            "breakeven_activation": None,
            "exit_order_first_submission": None,
            "collision_policy": None,
            "r_floor_observation": None,
            "r_floor_fill_model": None,
        },
    )
