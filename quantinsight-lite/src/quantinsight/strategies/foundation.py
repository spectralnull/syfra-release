"""Versioned, transport-neutral strategy catalog and execution contracts.

An executor owns market calculations. The registry only validates discovery,
parameters and dispatch; it neither fetches market data nor runs orders.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
import math
import re
from hashlib import sha256
import json
from typing import Mapping, Protocol

from quantinsight.exchange_types import ExchangeProduct
from quantinsight.market_data.models import InstrumentIdentity, JSONValue
from quantinsight.risk.trading_fees import fill_record, fee_analytics, liquidity_summary


STRATEGY_CONTRACT_VERSION = "1"
StrategyParameterValue = str | int | float | bool


class StrategyError(RuntimeError):
    """Base error for the public strategy foundation."""


class StrategyNotFoundError(StrategyError):
    pass


class DuplicateStrategyError(StrategyError):
    pass


class InvalidStrategyParametersError(StrategyError, ValueError):
    pass


class InvalidStrategyDataError(StrategyError, ValueError):
    pass


class UnsupportedStrategyContextError(StrategyError):
    pass


class StrategyExecutorUnavailableError(StrategyError):
    pass


class StrategyExecutionError(StrategyError):
    pass


class StrategyParameterType(str, Enum):
    STRING = "string"
    INTEGER = "integer"
    NUMBER = "number"
    BOOLEAN = "boolean"
    SELECT = "select"


class StrategySignalKind(str, Enum):
    ENTRY_SETUP = "entry_setup"
    EXIT_SETUP = "exit_setup"  # Intent, not an already-executed backtest fill.
    SIGNAL_INVALIDATION = "signal_invalidation"  # metadata: invalidates_event_id.
    ENTRY_FILL = "entry_fill"
    EXIT_FILL = "exit_fill"


class StrategySide(str, Enum):
    LONG = "long"
    SHORT = "short"


class StrategyRunMode(str, Enum):
    SIGNALS = "signals"
    BACKTEST = "backtest"


@dataclass(frozen=True, slots=True, kw_only=True)
class StrategyParameterDefinition:
    key: str
    label: str
    type: StrategyParameterType
    default_value: StrategyParameterValue | None = None
    required: bool = False
    minimum: float | None = None
    maximum: float | None = None
    options: tuple[StrategyParameterValue, ...] = ()
    step: float | None = None
    group: str = "indicators"
    ui_visible: bool = True
    option_labels: Mapping[str, str] = field(default_factory=dict)
    display_scale: float = 1.0

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", self.key):
            raise ValueError("strategy parameter key must be snake_case")
        if not self.label.strip():
            raise ValueError("strategy parameter label cannot be empty")
        if not self.group.strip():
            raise ValueError("strategy parameter group cannot be empty")
        if self.step is not None and (not math.isfinite(self.step) or self.step <= 0):
            raise ValueError("strategy parameter UI step must be positive and finite")
        if not math.isfinite(self.display_scale) or self.display_scale <= 0:
            raise ValueError("strategy parameter display_scale must be positive and finite")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("strategy parameter minimum cannot exceed maximum")
        if self.type is StrategyParameterType.SELECT and not self.options:
            raise ValueError("select strategy parameter requires options")
        if self.type is not StrategyParameterType.SELECT and self.options:
            raise ValueError("options require select strategy parameter")
        object.__setattr__(self, "options", tuple(self.options))
        if self.default_value is not None:
            self.validate(self.default_value)

    def validate(self, value: StrategyParameterValue) -> StrategyParameterValue:
        if self.type is StrategyParameterType.STRING:
            valid = isinstance(value, str) and bool(value.strip())
        elif self.type is StrategyParameterType.INTEGER:
            valid = isinstance(value, int) and not isinstance(value, bool)
        elif self.type is StrategyParameterType.NUMBER:
            valid = isinstance(value, (int, float)) and not isinstance(value, bool)
        elif self.type is StrategyParameterType.BOOLEAN:
            valid = isinstance(value, bool)
        else:
            valid = any(type(value) is type(option) and value == option for option in self.options)
        if not valid:
            raise InvalidStrategyParametersError(f"invalid value for {self.key}")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if not math.isfinite(float(value)):
                raise InvalidStrategyParametersError(f"{self.key} must be finite")
            if self.minimum is not None and value < self.minimum:
                raise InvalidStrategyParametersError(f"{self.key} must be >= {self.minimum}")
            if self.maximum is not None and value > self.maximum:
                raise InvalidStrategyParametersError(f"{self.key} must be <= {self.maximum}")
        return value

    def to_dict(self) -> dict[str, JSONValue]:
        return {
            "key": self.key,
            "label": self.label,
            "type": self.type.value,
            "default_value": self.default_value,
            "required": self.required,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "options": list(self.options),
            "step": self.step,
            "group": self.group,
            "ui_visible": self.ui_visible,
            "option_labels": dict(self.option_labels),
            "display_scale": self.display_scale,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class StrategyMarketContext:
    instrument: InstrumentIdentity
    timeframe: str

    def __post_init__(self) -> None:
        if not self.timeframe.strip():
            raise ValueError("strategy timeframe cannot be empty")
        object.__setattr__(self, "timeframe", self.timeframe.strip())


@dataclass(frozen=True, slots=True, kw_only=True)
class StrategyDefinition:
    id: str
    version: str
    name: str
    description: str
    parameters: tuple[StrategyParameterDefinition, ...] = ()
    execution_parameters: tuple[StrategyParameterDefinition, ...] = ()
    requirements: frozenset[str] = frozenset({"ohlcv"})
    supported_products: frozenset[ExchangeProduct] = frozenset()
    supported_timeframes: frozenset[str] = frozenset()
    fixed_trade_direction: StrategySide | None = None
    supports_realtime: bool = False
    realtime_warmup_bars: int = 1000
    realtime_risk_parameters: Mapping[str, str] = field(default_factory=dict)
    supports_backtest: bool = True
    supports_reversal: bool = False
    backtest_warmup_bars: int = 0

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", self.id.strip()):
            raise ValueError("strategy id must be stable snake_case")
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,2}", self.version.strip()):
            raise ValueError("strategy version must be numeric, e.g. 1 or 1.2.0")
        if not self.name.strip() or not self.description.strip():
            raise ValueError("strategy name and description cannot be empty")
        if not isinstance(self.supports_realtime, bool) or not 2 <= self.realtime_warmup_bars <= 10000:
            raise ValueError("invalid realtime capability/warmup")
        if not isinstance(self.supports_backtest, bool) or not isinstance(self.supports_reversal, bool):
            raise ValueError("strategy capabilities must be boolean")
        if (isinstance(self.backtest_warmup_bars, bool) or not isinstance(self.backtest_warmup_bars, int)
                or not 0 <= self.backtest_warmup_bars <= 10000):
            raise ValueError("backtest warmup must be between 0 and 10000 candles")
        if self.supports_reversal and (not self.supports_realtime or self.fixed_trade_direction is not None):
            raise ValueError("reversal capability requires bidirectional realtime signals")
        parameters = tuple(self.parameters)
        if len({item.key for item in parameters}) != len(parameters):
            raise ValueError("strategy parameter keys must be unique")
        if not set(self.realtime_risk_parameters.values()).issubset({item.key for item in parameters}):
            raise ValueError("realtime risk bindings must refer to declared strategy parameters")
        execution_parameters = tuple(self.execution_parameters)
        if len({item.key for item in execution_parameters}) != len(execution_parameters):
            raise ValueError("strategy execution parameter keys must be unique")
        object.__setattr__(self, "id", self.id.strip())
        object.__setattr__(self, "version", self.version.strip())
        object.__setattr__(self, "name", self.name.strip())
        object.__setattr__(self, "description", self.description.strip())
        object.__setattr__(self, "parameters", parameters)
        object.__setattr__(self, "execution_parameters", execution_parameters)
        object.__setattr__(self, "requirements", frozenset(self.requirements))
        object.__setattr__(self, "supported_products", frozenset(self.supported_products))
        object.__setattr__(self, "supported_timeframes", frozenset(self.supported_timeframes))

    def validate_context(self, context: StrategyMarketContext) -> None:
        if self.supported_products and context.instrument.product not in self.supported_products:
            raise UnsupportedStrategyContextError(
                f"strategy {self.id!r} does not support {context.instrument.product.value}"
            )
        if self.supported_timeframes and context.timeframe not in self.supported_timeframes:
            raise UnsupportedStrategyContextError(
                f"strategy {self.id!r} does not support timeframe {context.timeframe!r}"
            )

    def validate_parameters(
        self, values: Mapping[str, StrategyParameterValue] | None = None
    ) -> dict[str, StrategyParameterValue]:
        supplied = dict(values or {})
        known = {item.key for item in self.parameters}
        unknown = sorted(set(supplied) - known)
        if unknown:
            raise InvalidStrategyParametersError(f"unknown parameters: {', '.join(unknown)}")
        normalized: dict[str, StrategyParameterValue] = {}
        for item in self.parameters:
            if item.key in supplied:
                normalized[item.key] = item.validate(supplied[item.key])
            elif item.default_value is not None:
                normalized[item.key] = item.default_value
            elif item.required:
                raise InvalidStrategyParametersError(f"missing required parameter: {item.key}")
        return normalized

    def validate_execution(
        self, values: Mapping[str, StrategyParameterValue] | None = None
    ) -> dict[str, StrategyParameterValue]:
        supplied = dict(values or {})
        known = {item.key for item in self.execution_parameters}
        unknown = sorted(set(supplied) - known)
        if unknown:
            raise InvalidStrategyParametersError(f"unknown execution parameters: {', '.join(unknown)}")
        normalized: dict[str, StrategyParameterValue] = {}
        for item in self.execution_parameters:
            if item.key in supplied:
                normalized[item.key] = item.validate(supplied[item.key])
            elif item.default_value is not None:
                normalized[item.key] = item.default_value
            elif item.required:
                raise InvalidStrategyParametersError(f"missing execution parameter: {item.key}")
        return normalized

    def to_dict(self) -> dict[str, JSONValue]:
        """JSON-safe definition for catalog/API adapters."""
        return {
            "contract_version": STRATEGY_CONTRACT_VERSION,
            "id": self.id,
            "version": self.version,
            "name": self.name,
            "description": self.description,
            "parameters": [item.to_dict() for item in self.parameters],
            "execution_parameters": [item.to_dict() for item in self.execution_parameters],
            "requirements": sorted(self.requirements),
            "supported_products": sorted(item.value for item in self.supported_products),
            "supported_timeframes": sorted(self.supported_timeframes),
            "fixed_trade_direction": self.fixed_trade_direction.value if self.fixed_trade_direction else None,
            "supports_realtime": self.supports_realtime,
            "realtime_warmup_bars": self.realtime_warmup_bars,
            "realtime_risk_parameters": dict(self.realtime_risk_parameters),
            "supports_backtest": self.supports_backtest,
            "supports_long": self.fixed_trade_direction is not StrategySide.SHORT,
            "supports_short": self.fixed_trade_direction is not StrategySide.LONG,
            "supports_reversal": self.supports_reversal,
            "backtest_warmup_bars": self.backtest_warmup_bars,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class StrategyRunRequest:
    strategy_id: str
    strategy_version: str
    context: StrategyMarketContext
    parameters: Mapping[str, StrategyParameterValue] = field(default_factory=dict)
    mode: StrategyRunMode = StrategyRunMode.SIGNALS
    execution: Mapping[str, StrategyParameterValue] = field(default_factory=dict)
    # Input data may contain older candles for indicators, never for execution.
    # Transport orchestration owns acquisition; this boundary is not a risk parameter.
    backtest_start_time: datetime | None = None

    def __post_init__(self) -> None:
        if not self.strategy_id.strip() or not self.strategy_version.strip():
            raise ValueError("strategy id and version cannot be empty")
        object.__setattr__(self, "strategy_id", self.strategy_id.strip())
        object.__setattr__(self, "strategy_version", self.strategy_version.strip())
        object.__setattr__(self, "parameters", dict(self.parameters))
        object.__setattr__(self, "execution", dict(self.execution))
        if not isinstance(self.mode, StrategyRunMode):
            raise ValueError("strategy mode must be signals or backtest")
        if self.mode is StrategyRunMode.SIGNALS and self.execution:
            raise ValueError("execution settings require backtest mode")
        if self.backtest_start_time is not None:
            if self.mode is not StrategyRunMode.BACKTEST:
                raise ValueError("backtest_start_time requires backtest mode")
            if not isinstance(self.backtest_start_time, datetime) or self.backtest_start_time.tzinfo is None:
                raise ValueError("backtest_start_time must be a timezone-aware datetime")
            object.__setattr__(self, "backtest_start_time", self.backtest_start_time.astimezone(UTC))


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


@dataclass(frozen=True, slots=True, kw_only=True)
class StrategySignal:
    event_id: str
    time: datetime
    kind: StrategySignalKind
    side: StrategySide
    price: Decimal | None = None
    metadata: Mapping[str, JSONValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.event_id.strip():
            raise ValueError("strategy signal event_id cannot be empty")
        object.__setattr__(self, "event_id", self.event_id.strip())
        object.__setattr__(self, "time", _utc(self.time))
        object.__setattr__(self, "metadata", dict(self.metadata))
        if self.price is not None and not self.price.is_finite():
            raise ValueError("signal price must be finite")


@dataclass(frozen=True, slots=True, kw_only=True)
class StrategyTrade:
    side: StrategySide
    entry_time: datetime
    entry_price: Decimal
    exit_time: datetime | None = None
    exit_price: Decimal | None = None
    pnl: Decimal | None = None
    pnl_percent: Decimal | None = None
    exit_reason: str | None = None
    quantity: Decimal | None = None
    entry_fee: Decimal | None = None
    exit_fee: Decimal | None = None
    pnl_unit: str | None = None
    setup_event_id: str | None = None
    gross_pnl: Decimal | None = None
    initial_stop: Decimal | None = None
    take_profit: Decimal | None = None
    breakeven_trigger: Decimal | None = None
    unrealized_pnl: Decimal | None = None
    unrealized_pnl_percent: Decimal | None = None
    mark_price: Decimal | None = None
    mark_time: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "entry_time", _utc(self.entry_time))
        for price in (self.entry_price, self.exit_price, self.pnl, self.pnl_percent,
                      self.quantity, self.entry_fee, self.exit_fee, self.gross_pnl,
                      self.initial_stop, self.take_profit, self.breakeven_trigger,
                      self.unrealized_pnl, self.unrealized_pnl_percent, self.mark_price):
            if price is not None and not price.is_finite():
                raise ValueError("trade values must be finite")
        if self.exit_time is not None:
            object.__setattr__(self, "exit_time", _utc(self.exit_time))
            if self.exit_time < self.entry_time:
                raise ValueError("trade exit cannot precede entry")
        if self.mark_time is not None:
            object.__setattr__(self, "mark_time", _utc(self.mark_time))


@dataclass(frozen=True, slots=True, kw_only=True)
class StrategyPlotPoint:
    time: datetime
    value: Decimal

    def __post_init__(self) -> None:
        object.__setattr__(self, "time", _utc(self.time))
        if not self.value.is_finite():
            raise ValueError("plot point value must be finite")


@dataclass(frozen=True, slots=True, kw_only=True)
class StrategyPlotSeries:
    id: str
    name: str
    placement: str
    points: tuple[StrategyPlotPoint, ...] = ()
    offset_bars: int = 0  # Drawing only; never shifts signal/fill timestamps.

    def __post_init__(self) -> None:
        if not self.id.strip() or not self.name.strip() or self.placement not in {"overlay", "pane"}:
            raise ValueError("invalid strategy plot series")
        object.__setattr__(self, "points", tuple(self.points))
        if isinstance(self.offset_bars, bool) or not isinstance(self.offset_bars, int) or abs(self.offset_bars) > 1000:
            raise ValueError("plot offset must be an integer between -1000 and 1000")


@dataclass(frozen=True, slots=True, kw_only=True)
class StrategyRunResult:
    strategy_id: str
    strategy_version: str
    context: StrategyMarketContext
    parameters: Mapping[str, StrategyParameterValue]
    generated_at: datetime
    signals: tuple[StrategySignal, ...] = ()
    trades: tuple[StrategyTrade, ...] = ()
    plots: tuple[StrategyPlotSeries, ...] = ()
    metrics: Mapping[str, JSONValue] = field(default_factory=dict)
    execution_metadata: Mapping[str, JSONValue] = field(default_factory=dict)
    equity_curve: tuple[StrategyPlotPoint, ...] = ()
    drawdown: tuple[StrategyPlotPoint, ...] = ()
    mode: StrategyRunMode = StrategyRunMode.SIGNALS
    contract_version: str = STRATEGY_CONTRACT_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "generated_at", _utc(self.generated_at))
        for key in ("parameters", "metrics", "execution_metadata"):
            object.__setattr__(self, key, dict(getattr(self, key)))
        for key in ("signals", "trades", "plots", "equity_curve", "drawdown"):
            object.__setattr__(self, key, tuple(getattr(self, key)))
        if self.contract_version != STRATEGY_CONTRACT_VERSION:
            raise ValueError("unsupported strategy contract version")

    def to_dict(self) -> dict[str, JSONValue]:
        """JSON-safe public envelope; decimals remain exact strings."""
        result = {
            "contract_version": self.contract_version,
            "strategy_id": self.strategy_id,
            "strategy_version": self.strategy_version,
            "mode": self.mode.value,
            "instrument": {
                "exchange": self.context.instrument.exchange.value,
                "product": self.context.instrument.product.value,
                "symbol": self.context.instrument.symbol,
            },
            "timeframe": self.context.timeframe,
            "parameters": dict(self.parameters),
            "generated_at": self.generated_at.isoformat(),
            "signals": [
                {"event_id": s.event_id, "time": s.time.isoformat(), "kind": s.kind.value, "side": s.side.value,
                 "price": str(s.price) if s.price is not None else None, "metadata": dict(s.metadata)}
                for s in self.signals
            ],
            "trades": [
                {"side": t.side.value, "entry_time": t.entry_time.isoformat(),
                 "entry_price": str(t.entry_price),
                 "exit_time": t.exit_time.isoformat() if t.exit_time else None,
                 "exit_price": str(t.exit_price) if t.exit_price is not None else None,
                 "pnl": str(t.pnl) if t.pnl is not None else None,
                 "pnl_percent": str(t.pnl_percent) if t.pnl_percent is not None else None,
                 "exit_reason": t.exit_reason,
                 "quantity": str(t.quantity) if t.quantity is not None else None,
                 "entry_fee": str(t.entry_fee) if t.entry_fee is not None else None,
                 "exit_fee": str(t.exit_fee) if t.exit_fee is not None else None,
                 "pnl_unit": t.pnl_unit,
                 "setup_event_id": t.setup_event_id,
                 "gross_pnl": str(t.gross_pnl) if t.gross_pnl is not None else None,
                 "initial_stop": str(t.initial_stop) if t.initial_stop is not None else None,
                 "take_profit": str(t.take_profit) if t.take_profit is not None else None,
                 "breakeven_trigger": (str(t.breakeven_trigger)
                                       if t.breakeven_trigger is not None else None),
                 "unrealized_pnl": str(t.unrealized_pnl) if t.unrealized_pnl is not None else None,
                 "unrealized_pnl_percent": str(t.unrealized_pnl_percent) if t.unrealized_pnl_percent is not None else None,
                 "mark_price": str(t.mark_price) if t.mark_price is not None else None,
                 "mark_time": t.mark_time.isoformat() if t.mark_time is not None else None}
                for t in self.trades
            ],
            "plots": [
                {"id": p.id, "name": p.name, "placement": p.placement, "offset_bars": p.offset_bars,
                 "points": [{"time": point.time.isoformat(), "value": str(point.value)}
                            for point in p.points]}
                for p in self.plots
            ],
            "metrics": dict(self.metrics),
            "execution_metadata": dict(self.execution_metadata),
            "equity_curve": [
                {"time": point.time.isoformat(), "value": str(point.value)}
                for point in self.equity_curve
            ],
            "drawdown": [
                {"time": point.time.isoformat(), "value": str(point.value)}
                for point in self.drawdown
            ],
        }
        snapshot = self.execution_metadata.get('trading_fees')
        if snapshot is not None:
            currency = snapshot['fee_currency']
            backtest_id = sha256(json.dumps([self.strategy_id, self.strategy_version,
                result['instrument'], self.context.timeframe, dict(self.parameters), snapshot,
                [s.event_id for s in self.signals]], sort_keys=True).encode()).hexdigest()[:24]
            fills = []
            for signal in self.signals:
                if signal.kind not in (StrategySignalKind.ENTRY_FILL, StrategySignalKind.EXIT_FILL):
                    continue
                meta = signal.metadata
                fills.append(fill_record(fill_id=f'{backtest_id}:{signal.event_id}', order_id=meta.get('order_id', signal.event_id),
                    execution_id=meta.get('setup_event_id'), position_id=meta.get('setup_event_id'),
                    instrument=result['instrument'], side=signal.side.value, quantity=meta['quantity'],
                    price=signal.price, role=meta.get('liquidity_role', 'TAKER'),
                    fee_rate=meta.get('fee_rate', snapshot['taker_fee_rate']), fee_amount=meta.get('fee'),
                    fee_currency=currency, executed_at=signal.time.isoformat(), fee_source=snapshot['fee_source'],
                    taker_fee_rate=snapshot['taker_fee_rate'], backtest_id=backtest_id,
                    kind='ENTRY' if signal.kind is StrategySignalKind.ENTRY_FILL else 'EXIT'))
            gross = sum((t.gross_pnl for t in self.trades if t.gross_pnl is not None), Decimal(0))
            unrealized = sum(((t.mark_price - t.entry_price) * t.quantity * (1 if t.side is StrategySide.LONG else -1)
                for t in self.trades if t.exit_time is None and t.mark_price is not None and t.quantity is not None), Decimal(0))
            result['fee_analytics'] = fee_analytics(fills, gross_pnl={currency: gross},
                unrealized_pnl={currency: unrealized}, scope='backtest', model='historical_simulated_fees')
            result['execution_metadata']['backtest_id'] = backtest_id
            for trade, serialized in zip(self.trades, result['trades']):
                rows = [f for f in fills if f['position_id'] == trade.setup_event_id]
                serialized.update(entry_liquidity=liquidity_summary([f for f in rows if f['kind'] == 'ENTRY']),
                    exit_liquidity=liquidity_summary([f for f in rows if f['kind'] == 'EXIT']),
                    maker_fees=str(sum((Decimal(f['fee_amount']) for f in rows if f['liquidity_role'] == 'MAKER' and f['fee_amount'] is not None), Decimal(0))),
                    taker_fees=str(sum((Decimal(f['fee_amount']) for f in rows if f['liquidity_role'] == 'TAKER' and f['fee_amount'] is not None), Decimal(0))),
                    fills=rows)
        return result


class StrategyExecutor(Protocol):
    def run(self, request: StrategyRunRequest, data: object) -> StrategyRunResult: ...


class StrategyRegistry:
    """Catalog keyed by (strategy id, version) for reproducible historical runs."""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], tuple[StrategyDefinition, StrategyExecutor | None]] = {}

    def register(self, definition: StrategyDefinition, executor: StrategyExecutor | None = None) -> None:
        key = (definition.id, definition.version)
        if key in self._entries:
            raise DuplicateStrategyError(f"strategy {key!r} is already registered")
        self._entries[key] = (definition, executor)

    def definitions(self) -> tuple[StrategyDefinition, ...]:
        return tuple(self._entries[key][0] for key in sorted(self._entries))

    def definition(self, strategy_id: str, version: str) -> StrategyDefinition:
        try:
            return self._entries[(strategy_id, version)][0]
        except KeyError as exc:
            raise StrategyNotFoundError(f"strategy {(strategy_id, version)!r} was not found") from exc

    def realtime_warmup_bars(
        self, strategy_id: str, strategy_version: str,
        parameters: Mapping[str, StrategyParameterValue] | None = None,
    ) -> int:
        """Resolve a parameter-aware warmup without strategy IDs in consumers.

        Executors may provide a lightweight required_warmup_bars hook. Existing
        executors keep the definition's static bound. No market data is fetched.
        """
        definition = self.definition(strategy_id, strategy_version)
        if not definition.supports_realtime:
            raise UnsupportedStrategyContextError('strategy does not support realtime')
        normalized = definition.validate_parameters(parameters)
        executor = self._entries[(strategy_id, strategy_version)][1]
        resolver = getattr(executor, 'required_warmup_bars', None)
        value = resolver(normalized) if resolver is not None else definition.realtime_warmup_bars
        if isinstance(value, bool) or not isinstance(value, int) or not 2 <= value <= 10000:
            raise InvalidStrategyParametersError('realtime warmup must be between 2 and 10000 candles')
        return max(definition.realtime_warmup_bars, value)

    def backtest_warmup_bars(
        self, strategy_id: str, strategy_version: str,
        parameters: Mapping[str, StrategyParameterValue] | None = None,
    ) -> int:
        """Optional, bounded pre-period lookback declared by the strategy.

        A positive definition opts into the backtest_start_time contract. Custom
        executors keep zero until they separate indicators from trading state.
        This does not require realtime capability or change Bot initialization.
        """
        definition = self.definition(strategy_id, strategy_version)
        if not definition.supports_backtest:
            raise UnsupportedStrategyContextError('strategy does not support backtest')
        normalized = definition.validate_parameters(parameters)
        if definition.backtest_warmup_bars == 0:
            return 0
        executor = self._entries[(strategy_id, strategy_version)][1]
        resolver = getattr(executor, 'required_backtest_warmup_bars', None)
        value = resolver(normalized) if resolver is not None else definition.backtest_warmup_bars
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10000:
            raise InvalidStrategyParametersError('backtest warmup must be between 1 and 10000 candles')
        return max(definition.backtest_warmup_bars, value)

    def run(self, request: StrategyRunRequest, data: object) -> StrategyRunResult:
        definition, executor = self._entries.get(
            (request.strategy_id, request.strategy_version), (None, None)
        )
        if definition is None:
            raise StrategyNotFoundError(
                f"strategy {(request.strategy_id, request.strategy_version)!r} was not found"
            )
        definition.validate_context(request.context)
        if request.mode is StrategyRunMode.BACKTEST and not definition.supports_backtest:
            raise UnsupportedStrategyContextError(f"strategy {definition.id!r} does not support backtest")
        if request.backtest_start_time is not None and definition.backtest_warmup_bars == 0:
            raise UnsupportedStrategyContextError('executor does not support pre-period backtest warmup')
        parameters = definition.validate_parameters(request.parameters)
        execution = (
            definition.validate_execution(request.execution)
            if request.mode is StrategyRunMode.BACKTEST else {}
        )
        if executor is None:
            raise StrategyExecutorUnavailableError(f"strategy {definition.id!r} has no executor")
        normalized = StrategyRunRequest(
            strategy_id=definition.id, strategy_version=definition.version,
            context=request.context, parameters=parameters,
            mode=request.mode, execution=execution,
            backtest_start_time=request.backtest_start_time,
        )
        try:
            result = executor.run(normalized, data)
        except StrategyError:
            raise
        except Exception as exc:
            raise StrategyExecutionError(f"strategy {definition.id!r} execution failed") from exc
        if not isinstance(result, StrategyRunResult):
            raise StrategyExecutionError("executor must return StrategyRunResult")
        if (result.strategy_id, result.strategy_version, result.context,
            dict(result.parameters), result.mode) != (
            definition.id, definition.version, request.context, parameters, request.mode
        ):
            raise StrategyExecutionError("executor returned a mismatched strategy result")
        if request.backtest_start_time is not None:
            start = request.backtest_start_time
            if (any(trade.entry_time < start for trade in result.trades)
                    or any(point.time < start for point in (*result.equity_curve, *result.drawdown))):
                # Never hide warmup portfolio effects by merely trimming results.
                raise StrategyExecutionError('executor traded or valued portfolio during backtest warmup')
            result = replace(result,
                signals=tuple(signal for signal in result.signals if signal.time >= start),
                plots=tuple(replace(plot, points=tuple(point for point in plot.points if point.time >= start))
                            for plot in result.plots))
        return result
