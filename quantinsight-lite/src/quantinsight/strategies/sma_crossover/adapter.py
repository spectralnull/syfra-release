"""Public-contract adapter for the Pine-compatible SMA crossover setup engine."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
import hashlib
import json

import pandas as pd

from quantinsight.backtest.ohlc_bracket import (
    BracketBacktestConfig,
    BracketSetup,
    run_ohlc_bracket_backtest,
)
from quantinsight.strategies.bracket_metadata import BRACKET_EXECUTION_PARAMETERS
from quantinsight.strategies.backtest_window import backtest_period_frame
from quantinsight.strategies.foundation import (
    InvalidStrategyDataError,
    InvalidStrategyParametersError,
    StrategyDefinition,
    StrategyExecutionError,
    StrategyParameterDefinition,
    StrategyParameterType,
    StrategyPlotPoint,
    StrategyPlotSeries,
    StrategyRunRequest,
    StrategyRunResult,
    StrategyRunMode,
    StrategySide,
    StrategySignal,
    StrategySignalKind,
    StrategyTrade,
)
from quantinsight.strategies.sma_crossover.engine import (
    STRATEGY_ID,
    STRATEGY_VERSION,
    SmaCrossoverLongRsiMaEngine,
    StrategyContext,
    StrategyParameters,
)


_DEFAULTS = StrategyParameters()


SMA_CROSSOVER_LONG_DEFINITION = StrategyDefinition(
    id=STRATEGY_ID,
    version=STRATEGY_VERSION,
    name="SMA Crossover Long + RSI MA",
    description=(
        "Confirmed short/long SMA crossover with RSI above its SMA and a valid prior RSI SMA; "
        "ATR risk levels are planned, not simulated fills."
    ),
    parameters=(
        StrategyParameterDefinition(
            key="short_sma_length", label="Short SMA length",
            type=StrategyParameterType.INTEGER, default_value=_DEFAULTS.short_sma_length, minimum=1, step=1, group="Moving Averages",
        ),
        StrategyParameterDefinition(
            key="long_sma_length", label="Long SMA length",
            type=StrategyParameterType.INTEGER, default_value=_DEFAULTS.long_sma_length, minimum=1, step=1, group="Moving Averages",
        ),
        StrategyParameterDefinition(
            key="rsi_length", label="RSI length",
            type=StrategyParameterType.INTEGER, default_value=_DEFAULTS.rsi_length, minimum=1, step=1, group="RSI Confirmation",
        ),
        StrategyParameterDefinition(
            key="rsi_ma_length", label="RSI MA length",
            type=StrategyParameterType.INTEGER, default_value=_DEFAULTS.rsi_ma_length, minimum=1, step=1, group="RSI Confirmation",
        ),
        StrategyParameterDefinition(
            key="atr_length", label="ATR length",
            type=StrategyParameterType.INTEGER, default_value=_DEFAULTS.atr_length, minimum=1, step=1, group="ATR",
        ),
        StrategyParameterDefinition(
            key="stop_atr_mult", label="Stop Loss (ATR ×)",
            type=StrategyParameterType.NUMBER, default_value=_DEFAULTS.stop_atr_mult, minimum=0.1, step=0.1, group="risk",
        ),
        StrategyParameterDefinition(
            key="risk_reward", label="Take Profit (R ×)",
            type=StrategyParameterType.NUMBER, default_value=_DEFAULTS.risk_reward, minimum=0.1, step=0.1, group="risk",
        ),
        StrategyParameterDefinition(
            key="use_breakeven", label="Use breakeven",
            type=StrategyParameterType.BOOLEAN, default_value=_DEFAULTS.use_breakeven, group="risk",
        ),
        StrategyParameterDefinition(
            key="breakeven_value", label="Breakeven Trigger (R)",
            type=StrategyParameterType.NUMBER, default_value=_DEFAULTS.breakeven_value, minimum=0.1, step=0.1, group="risk",
        ),
    ),
    execution_parameters=BRACKET_EXECUTION_PARAMETERS,
    fixed_trade_direction=StrategySide.LONG,
    supports_realtime=True,
    backtest_warmup_bars=1000,
    realtime_risk_parameters={key: key for key in (
        "stop_atr_mult", "risk_reward", "use_breakeven", "breakeven_value")},
)

class SmaCrossoverLongExecutor:
    """Expose setup markers and SMA plots without inventing trade fills."""

    def required_backtest_warmup_bars(self, parameters):
        return max(1000, parameters['short_sma_length'] + 1, parameters['long_sma_length'] + 1,
                   parameters['rsi_length'] + parameters['rsi_ma_length'] + 1, parameters['atr_length'])

    def run(self, request: StrategyRunRequest, data: object) -> StrategyRunResult:
        if not isinstance(data, pd.DataFrame):
            raise InvalidStrategyDataError("SMA crossover requires a pandas DataFrame")
        try:
            parameters = StrategyParameters(**request.parameters)
            parameters.validate()
        except (TypeError, ValueError) as exc:
            raise InvalidStrategyParametersError(str(exc)) from exc

        instrument = request.context.instrument
        context = StrategyContext(
            instrument_key=(
                f"{instrument.exchange.value.upper()}:"
                f"{instrument.product.value.upper()}:{instrument.symbol}"
            ),
            timeframe=request.context.timeframe,
            exchange_timezone="UTC",
        )
        try:
            output = SmaCrossoverLongRsiMaEngine().run(
                data, context=context, parameters=parameters,
            )
        except (TypeError, ValueError) as exc:
            raise InvalidStrategyDataError(str(exc)) from exc

        if any(signal.signal_type != "ENTRY_SETUP" or signal.side != "LONG"
               for signal in output.signals):
            raise StrategyExecutionError("SMA engine returned an unsupported signal type")
        plot_ids = {"Short SMA": "short_sma", "Long SMA": "long_sma"}
        if any(plot.name not in plot_ids for plot in output.plots):
            raise StrategyExecutionError("SMA engine returned an unknown plot series")

        period = backtest_period_frame(request, data) if request.mode is StrategyRunMode.BACKTEST else data
        setup_signals = tuple(signal for signal in output.signals
                              if pd.Timestamp(signal.metadata['bar_time']) in period.index)
        signals = tuple(
            StrategySignal(
                event_id=signal.event_id,
                time=signal.timestamp.to_pydatetime(),
                kind=StrategySignalKind.ENTRY_SETUP,
                side=StrategySide.LONG,
                price=Decimal(str(signal.reference_price)),
                metadata={**signal.metadata, "risk_unit_distance": signal.metadata["atr"]},
            )
            for signal in setup_signals
        )
        plots = tuple(
            StrategyPlotSeries(
                id=plot_ids[plot.name],
                name=plot.name,
                placement="overlay",
                points=tuple(
                    StrategyPlotPoint(
                        time=point.timestamp.to_pydatetime(),
                        value=Decimal(str(point.value)),
                    )
                    for point in plot.points if point.value is not None
                ),
            )
            for plot in output.plots
        )
        if request.mode is StrategyRunMode.BACKTEST:
            try:
                backtest_config = BracketBacktestConfig(**request.execution)
                if request.context.instrument.product.value == "spot" and backtest_config.leverage != 1:
                    raise ValueError("spot backtests require leverage = 1")
            except (TypeError, ValueError) as exc:
                raise InvalidStrategyParametersError(str(exc)) from exc
            try:
                setups = tuple(
                    BracketSetup(
                        bar_time=pd.Timestamp(signal.metadata["bar_time"]),
                        event_id=signal.event_id,
                        reference_price=signal.reference_price,
                        risk_distance=float(signal.metadata["risk_distance"]),
                        atr_at_entry=float(signal.metadata['risk_distance']) / parameters.stop_atr_mult,
                        atr_length=parameters.atr_length, stop_atr_multiplier=parameters.stop_atr_mult,
                        reward_multiple=parameters.risk_reward,
                        breakeven_multiple=(parameters.breakeven_value
                                            if parameters.use_breakeven or request.execution.get('protection_mode') == 'BREAKEVEN' else None),
                    )
                    for signal in setup_signals
                )
                backtest = run_ohlc_bracket_backtest(period, setups, backtest_config)
            except (TypeError, ValueError) as exc:
                raise InvalidStrategyDataError(str(exc)) from exc

            execution_hash = hashlib.sha256(
                json.dumps(request.execution, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()[:16]
            fill_signals = tuple(
                StrategySignal(
                    event_id=(f"{fill.setup_event_id}:{execution_hash}:{fill.kind}:"
                              f"{fill.event_time.isoformat()}"),
                    time=fill.event_time.to_pydatetime(),
                    kind=(StrategySignalKind.ENTRY_FILL if fill.kind == "entry"
                          else StrategySignalKind.EXIT_FILL),
                    side=StrategySide.LONG,
                    price=Decimal(str(fill.price)),
                    metadata={
                        "setup_event_id": fill.setup_event_id,
                        "quantity": fill.quantity,
                        "fee": fill.fee,
                        "reason": fill.reason,
                        "time_basis": fill.time_basis,
                    },
                )
                for fill in backtest.fills
            )
            filled_setup_ids = {
                fill.setup_event_id for fill in backtest.fills if fill.kind == "entry"
            }
            actionable_setups = tuple(
                signal for signal in signals if signal.event_id in filled_setup_ids
            )
            trades = tuple(
                StrategyTrade(
                    side=StrategySide.LONG,
                    entry_time=trade.entry_time.to_pydatetime(),
                    entry_price=Decimal(str(trade.entry_price)),
                    exit_time=(trade.exit_time.to_pydatetime()
                               if trade.exit_time is not None else None),
                    exit_price=(Decimal(str(trade.exit_price))
                                if trade.exit_price is not None else None),
                    pnl=(Decimal(str(trade.net_pnl))
                         if trade.net_pnl is not None else None),
                    pnl_percent=(Decimal(str(trade.return_percent))
                                 if trade.return_percent is not None else None),
                    exit_reason=trade.exit_reason,
                    quantity=Decimal(str(trade.quantity)),
                    entry_fee=Decimal(str(trade.entry_fee)),
                    exit_fee=(Decimal(str(trade.exit_fee))
                              if trade.exit_fee is not None else None),
                    pnl_unit="quote_asset",
                    setup_event_id=trade.setup_event_id,
                    gross_pnl=(Decimal(str(trade.gross_pnl))
                               if trade.gross_pnl is not None else None),
                    initial_stop=Decimal(str(trade.initial_stop)),
                    take_profit=Decimal(str(trade.take_profit)),
                    breakeven_trigger=(Decimal(str(trade.breakeven_trigger))
                                       if trade.breakeven_trigger is not None else None),
                    unrealized_pnl=(Decimal(str(trade.unrealized_pnl))
                                    if trade.unrealized_pnl is not None else None),
                    unrealized_pnl_percent=(Decimal(str(trade.unrealized_return_percent))
                                            if trade.unrealized_return_percent is not None else None),
                    mark_price=Decimal(str(trade.mark_price)) if trade.mark_price is not None else None,
                    mark_time=trade.mark_time.to_pydatetime() if trade.mark_time is not None else None,
                )
                for trade in backtest.trades
            )
            level_names = {
                "entry": "Entry",
                "active_stop": "Stop Loss",
                "take_profit": "Take Profit",
                "breakeven_trigger": "Breakeven Trigger",
            }
            level_plots = tuple(
                StrategyPlotSeries(
                    id=series_id, name=level_names[series_id], placement="overlay",
                    points=tuple(
                        StrategyPlotPoint(
                            time=time.to_pydatetime(), value=Decimal(str(value)),
                        )
                        for time, value in series.items() if pd.notna(value)
                    ),
                )
                for series_id, series in backtest.levels.items()
            )
            return StrategyRunResult(
                strategy_id=request.strategy_id,
                strategy_version=request.strategy_version,
                context=request.context,
                parameters=request.parameters,
                generated_at=datetime.now(UTC),
                signals=tuple(sorted((*actionable_setups, *fill_signals), key=lambda item: item.time)),
                trades=trades,
                plots=(*plots, *level_plots),
                metrics=backtest.metrics,
                execution_metadata={**backtest.metadata, "signal_time_source": "close_time"},
                equity_curve=tuple(
                    StrategyPlotPoint(time=time.to_pydatetime(), value=Decimal(str(value)))
                    for time, value in backtest.equity_curve.items()
                ),
                drawdown=tuple(
                    StrategyPlotPoint(time=time.to_pydatetime(), value=Decimal(str(value)))
                    for time, value in backtest.drawdown.items()
                ),
                mode=StrategyRunMode.BACKTEST,
            )
        return StrategyRunResult(
            strategy_id=request.strategy_id,
            strategy_version=request.strategy_version,
            context=request.context,
            parameters=request.parameters,
            generated_at=datetime.now(UTC),
            signals=signals,
            trades=(),
            plots=plots,
            metrics={},
            execution_metadata={
                "engine": "sma_crossover_long_rsima_setup_v1",
                "live_warmup_ready": output.indicators_ready,
                "live_indicators": dict(output.last_indicators),
                "execution_simulated": False,
                "signal_time_source": "close_time",
                "plot_time_source": "bar_open",
                "risk_levels": "planned_only",
            },
            mode=StrategyRunMode.SIGNALS,
        )
