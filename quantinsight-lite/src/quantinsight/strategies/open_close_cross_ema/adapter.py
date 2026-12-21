"""Registry, signal identity and forward-only replay for OCC EMA Original."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256

import pandas as pd

from quantinsight.exchange_types import ExchangeProduct
from quantinsight.strategies.backtest_window import backtest_period_frame
from quantinsight.strategies.foundation import (
    InvalidStrategyDataError,
    StrategyDefinition,
    StrategyMarketContext,
    StrategyPlotPoint,
    StrategyPlotSeries,
    StrategyRunMode,
    StrategyRunRequest,
    StrategyRunResult,
    StrategySide,
    StrategySignal,
    StrategySignalKind,
)
from quantinsight.strategies.market_reversal import (
    REVERSAL_EXECUTION_PARAMETERS,
    simulate_reversals,
)

from .engine import (
    DEFAULT_PERIOD,
    DURATION,
    EMA_PERIOD,
    STRATEGY_ID,
    STRATEGY_VERSION,
    Observation,
    _scan,
    calculate,
    warmup_bars,
)

OPEN_CLOSE_CROSS_EMA_DEFINITION = StrategyDefinition(
    id=STRATEGY_ID,
    version=STRATEGY_VERSION,
    name="OCC EMA Original",
    description="15m LAST Close/Open EMA crosses, both sides. Historical next-open reversal only.",
    parameters=(EMA_PERIOD,),
    execution_parameters=REVERSAL_EXECUTION_PARAMETERS,
    supported_products=frozenset((ExchangeProduct.PERPETUALS, ExchangeProduct.FUTURES)),
    supported_timeframes=frozenset(("15m",)),
    backtest_warmup_bars=warmup_bars(1),
    # The existing realtime bot requires ATR protection. SIGNALS remains available.
    supports_realtime=False,
    supports_reversal=False,
)


def event_id(context: StrategyMarketContext, ema_period: int, bar_time, side: StrategySide) -> str:
    """Recover the exact registry identity from a confirmed adapter pulse."""
    OPEN_CLOSE_CROSS_EMA_DEFINITION.validate_context(context)
    instrument = context.instrument
    confirmed = pd.Timestamp(bar_time).tz_convert("UTC") + DURATION
    identity = [
        STRATEGY_ID,
        STRATEGY_VERSION,
        instrument.exchange.value,
        instrument.product.value,
        instrument.symbol,
        context.timeframe,
        "LAST",
        EMA_PERIOD.validate(ema_period),
        confirmed.isoformat(),
        StrategySignalKind.ENTRY_SETUP.value,
        side.value,
    ]
    key = json.dumps(identity, separators=(",", ":")).encode()
    return f"{STRATEGY_ID}:{STRATEGY_VERSION}:{sha256(key).hexdigest()[:32]}"


def _require_contiguous(rows):
    for row in rows:
        if not row.samples:
            raise InvalidStrategyDataError(f"{row.bar_time.isoformat()}: {row.reason}")


def _diagnostic(row: Observation) -> dict:
    return {
        "bar_time": row.bar_time.isoformat(),
        "available_at": row.available_at.isoformat() if row.available_at is not None else None,
        "ready": row.ready,
        "reason": row.reason,
        "ema_open": row.ema_open,
        "ema_close": row.ema_close,
        "spread": row.spread,
        "cross": row.cross,
        "direction": row.direction,
        "direction_changed": row.direction_changed,
    }


def _signals(context, period, rows):
    for row in rows:
        if row.ready and row.cross:
            side = StrategySide.LONG if row.cross == 1 else StrategySide.SHORT
            yield StrategySignal(
                event_id=event_id(context, period, row.bar_time, side),
                time=row.available_at.to_pydatetime(),
                kind=StrategySignalKind.ENTRY_SETUP,
                side=side,
                price=Decimal(str(row.close)),
                metadata={**_diagnostic(row), "ema_period": period, "price_source": "LAST"},
            )


class SignalReplay:
    """One instrument and configuration per stream. Restore by replaying the fixed prefix."""

    def __init__(self, context: StrategyMarketContext, *, ema_period: int = DEFAULT_PERIOD):
        OPEN_CLOSE_CROSS_EMA_DEFINITION.validate_context(context)
        self._context = context
        self._period = EMA_PERIOD.validate(ema_period)
        self._last = None

    def consume(self, data: pd.DataFrame, *, history_only: bool = False):
        """Validate a whole block before advancing. A rejected block can be retried."""
        if not isinstance(history_only, bool):
            raise TypeError("history_only must be boolean")
        rows = _scan(data, self._period, self._last)
        _require_contiguous(rows)
        signals = () if history_only else tuple(_signals(self._context, self._period, rows))
        self._last = rows[-1]
        return rows, signals


class OpenCloseCrossEmaExecutor:
    def required_backtest_warmup_bars(self, parameters):
        return warmup_bars(parameters["ema_period"])

    def run(self, request: StrategyRunRequest, data: pd.DataFrame) -> StrategyRunResult:
        n = request.parameters["ema_period"]
        rows = calculate(data, ema_period=n)
        if request.mode is StrategyRunMode.BACKTEST:
            _require_contiguous(rows)
            period = backtest_period_frame(request, data)
            rows = rows[-len(period) :]
        plots = tuple(
            StrategyPlotSeries(
                id=key,
                name=name,
                placement="overlay",
                points=tuple(
                    StrategyPlotPoint(time=r.bar_time.to_pydatetime(), value=Decimal(str(getattr(r, key))))
                    for r in rows
                    if r.samples
                ),
            )
            for key, name in (("ema_open", "Open EMA"), ("ema_close", "Close EMA"))
        )
        result = StrategyRunResult(
            strategy_id=STRATEGY_ID,
            strategy_version=STRATEGY_VERSION,
            context=request.context,
            parameters=request.parameters,
            generated_at=datetime.now(UTC),
            signals=tuple(_signals(request.context, n, rows)),
            plots=plots,
            execution_metadata={
                "price_source": "LAST",
                "signal_time_source": "bar_end_utc",
                "plot_time_source": "bar_open",
                "lookahead": False,
                "seed_bar_time": data.index[0].tz_convert("UTC").isoformat(),
                "warmup_bars": warmup_bars(n),
                "warmup_ready": rows[-1].ready,
                "diagnostics": [_diagnostic(row) for row in rows],
                "execution_simulated": False,
            },
        )
        if request.mode is StrategyRunMode.SIGNALS:
            return result
        return simulate_reversals(period, result, request.execution)
