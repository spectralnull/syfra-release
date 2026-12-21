"""Deterministic shared OHLC brackets with explicit execution timing.

This is a bar-resolution simulator, not full TradingView broker-emulator
parity. With process_orders_on_close, entry fills at the setup bar's close.
The exit bracket is first submitted at the next bar's close; only subsequent
bars can hit it intrabar. Ambiguous same-bar collisions use stop-first.
An opt-in next-open mode supports signed positions/reversals and a documented
OHLC path heuristic. Confirmed market-exit intents and entry-close risk/bar-close
breakeven are explicit opt-ins; existing modes keep their defaults.
Neither mode simulates Maker queue/chase execution.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal
import math

import numpy as np
import pandas as pd

from quantinsight.backtest.metrics import Numeric
from quantinsight.backtest.results import build_drawdown_series
from quantinsight.risk import position_protection as protection
from quantinsight.risk.trading_fees import TradingFeeConfig


BRACKET_ENGINE_VERSION = "pine-close-bracket-v2"


class InvalidBracketRiskError(ValueError):
    """An enabled exit has an impossible price; never silently drop one side."""


def _fee(quantity, price, config):
    return float(TradingFeeConfig(taker_fee_rate=config.taker_fee_rate).commission(
        Decimal(str(quantity)) * Decimal(str(price)), 'TAKER'))


@dataclass(frozen=True, slots=True, kw_only=True)
class BracketSetup:
    bar_time: pd.Timestamp
    event_id: str
    reference_price: float
    risk_distance: float
    reward_multiple: float
    breakeven_multiple: float | None = None
    side: str = "long"
    atr_at_entry: float | None = None
    atr_length: int = 14
    stop_atr_multiplier: float = 1.0

    def __post_init__(self) -> None:
        if not self.event_id.strip():
            raise ValueError("setup event_id cannot be empty")
        if self.side not in ("long", "short"):
            raise ValueError("setup side must be long or short")
        for value in (self.reference_price, self.risk_distance, self.reward_multiple):
            if not math.isfinite(value) or value <= 0:
                raise ValueError("setup risk and reward must be finite and positive")
        if self.breakeven_multiple is not None and (
            not math.isfinite(self.breakeven_multiple) or self.breakeven_multiple <= 0
        ):
            raise ValueError("breakeven multiple must be finite and positive")
        object.__setattr__(self, "bar_time", pd.Timestamp(self.bar_time))


@dataclass(frozen=True, slots=True, kw_only=True)
class MarketEntrySetup:
    """Directional next-open intent with no bracket or profit protection."""

    bar_time: pd.Timestamp
    event_id: str
    side: str

    def __post_init__(self):
        if not self.event_id.strip() or self.side not in ("long", "short"):
            raise ValueError("invalid market-entry setup")
        object.__setattr__(self, "bar_time", pd.Timestamp(self.bar_time))


@dataclass(frozen=True, slots=True, kw_only=True)
class BracketExitSetup:
    """Confirmed market-exit intent; fills at the next bar open, never a reversal."""

    bar_time: pd.Timestamp
    event_id: str
    side: str = "long"
    reason: str = "strategy_exit"

    def __post_init__(self):
        if not self.event_id.strip() or not self.reason.strip() or self.side not in ("long", "short"):
            raise ValueError("invalid market-exit setup")
        object.__setattr__(self, "bar_time", pd.Timestamp(self.bar_time))


@dataclass(frozen=True, slots=True, kw_only=True)
class BracketBacktestConfig:
    initial_cash: float = 100_000.0
    fee_rate: float = 0.0
    maker_fee_rate: float | None = None
    taker_fee_rate: float | None = None
    fee_source: str = 'simulation_default'
    fee_currency: str = 'QUOTE'
    slippage_bps: float = 0.0
    allocation_fraction: float = 1.0
    leverage: float = 1.0
    force_close_last: bool = False
    execution_timing: str = "signal_bar_close"
    intrabar_path: str = "stop_first"
    allow_reversal: bool = False
    use_stop_loss: bool = True
    use_take_profit: bool = True
    risk_initialization: str = "signal_bar"
    breakeven_update: str = "intrabar_path"
    allow_entry_bar_breakeven: bool = False
    # None preserves existing strategy-specific breakeven and timing.
    protection_mode: str | None = None
    r_floor_arm_at: float = 1.0
    r_floor_floor: float = .25
    r_floor_move_stop_to_be: bool = True
    r_floor_exit_policy: str = 'MAKER_CHASE'

    def __post_init__(self) -> None:
        fees = TradingFeeConfig(maker_fee_rate=self.maker_fee_rate,
            taker_fee_rate=self.fee_rate if self.taker_fee_rate is None else self.taker_fee_rate,
            fee_source=self.fee_source, fee_currency=self.fee_currency)
        object.__setattr__(self, 'taker_fee_rate', float(fees.taker_fee_rate))
        object.__setattr__(self, 'fee_rate', float(fees.taker_fee_rate))
        if self.protection_mode not in (None, 'OFF', 'BREAKEVEN', 'R_FLOOR'):
            raise ValueError('invalid profit protection mode')
        protection.RFloorConfig(self.r_floor_arm_at, self.r_floor_floor,
            self.r_floor_move_stop_to_be, self.r_floor_exit_policy)
        if self.protection_mode == 'R_FLOOR' and (not self.use_stop_loss or self.risk_initialization != 'signal_bar'):
            raise ValueError('R-Floor requires original stop and a causal signal-bar ATR snapshot')
        for name in ("initial_cash", "fee_rate", "slippage_bps", "allocation_fraction", "leverage"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number")
        if self.initial_cash <= 0 or self.fee_rate < 0 or self.slippage_bps < 0:
            raise ValueError("initial_cash must be positive; fee and slippage cannot be negative")
        if self.slippage_bps >= 10_000:
            raise ValueError("slippage_bps must be below 10,000")
        if not 0 < self.allocation_fraction <= 1:
            raise ValueError("allocation_fraction must be in (0, 1]")
        if not 1 <= self.leverage <= 100:
            raise ValueError("leverage must be in [1, 100]")
        if not isinstance(self.force_close_last, bool):
            raise ValueError("force_close_last must be a boolean")
        if self.execution_timing not in ("signal_bar_close", "next_bar_open"):
            raise ValueError("invalid execution timing")
        if self.intrabar_path not in ("stop_first", "tradingview_ohlc_heuristic"):
            raise ValueError("invalid intrabar path")
        if not isinstance(self.allow_reversal, bool):
            raise ValueError("allow_reversal must be boolean")
        if self.risk_initialization not in ("signal_bar", "entry_bar_close"):
            raise ValueError("invalid risk initialization")
        if self.breakeven_update not in ("intrabar_path", "bar_close"):
            raise ValueError("invalid breakeven update")
        if not isinstance(self.allow_entry_bar_breakeven, bool):
            raise ValueError("allow_entry_bar_breakeven must be boolean")
        if self.execution_timing != "next_bar_open" and (
            self.risk_initialization != "signal_bar" or self.breakeven_update != "intrabar_path"
            or self.allow_entry_bar_breakeven):
            raise ValueError("custom next-open risk timing requires next_bar_open execution")
        if not isinstance(self.use_stop_loss, bool) or not isinstance(self.use_take_profit, bool):
            raise ValueError("exit switches must be boolean")
        if self.execution_timing == "signal_bar_close" and not (self.use_stop_loss and self.use_take_profit):
            raise ValueError("optional exits require next_bar_open execution")
        if self.execution_timing == "signal_bar_close" and (self.allow_reversal or self.intrabar_path != "stop_first"):
            raise ValueError("Pine close mode retains long-only stop-first semantics")


@dataclass(frozen=True, slots=True, kw_only=True)
class BracketFill:
    bar_time: pd.Timestamp
    event_time: pd.Timestamp
    kind: str
    price: float
    quantity: float
    fee: float
    setup_event_id: str
    reason: str | None = None
    time_basis: str = "bar_open"
    side: str = "long"


@dataclass(frozen=True, slots=True, kw_only=True)
class BracketTrade:
    entry_time: pd.Timestamp
    entry_price: float
    quantity: float
    entry_fee: float
    setup_event_id: str
    initial_stop: float | None
    take_profit: float | None
    breakeven_trigger: float | None
    exit_time: pd.Timestamp | None = None
    exit_price: float | None = None
    exit_fee: float | None = None
    gross_pnl: float | None = None
    net_pnl: float | None = None
    return_percent: float | None = None
    exit_reason: str | None = None
    unrealized_pnl: float | None = None
    unrealized_return_percent: float | None = None
    mark_price: float | None = None
    mark_time: pd.Timestamp | None = None
    side: str = "long"


@dataclass(frozen=True, slots=True, kw_only=True)
class BracketBacktestResult:
    fills: tuple[BracketFill, ...]
    trades: tuple[BracketTrade, ...]
    equity_curve: pd.Series
    drawdown: pd.Series
    levels: dict[str, pd.Series]
    metrics: dict[str, float | int | None]
    metadata: dict[str, object]


@dataclass(slots=True)
class _Position:
    entry_time: pd.Timestamp
    entry_price: float
    quantity: float
    entry_fee: float
    borrowed_notional: float
    setup: BracketSetup | MarketEntrySetup
    initial_stop: float | None
    effective_stop: float | None
    target: float | None
    be_trigger: float | None
    breakeven_active: bool = False
    order_active: bool = False
    protection: dict | None = None


def _observe_protection(position, config, price, at):
    if config.protection_mode != 'R_FLOOR':
        return None
    if position.protection is None:
        setup = position.setup
        position.protection = protection.initialize(position_id=setup.event_id, side=setup.side.upper(),
            entry_price=position.entry_price, initial_stop=position.initial_stop,
            atr_at_entry=setup.atr_at_entry or setup.risk_distance / setup.stop_atr_multiplier,
            atr_length=setup.atr_length, stop_atr_multiplier=setup.stop_atr_multiplier,
            config=protection.RFloorConfig(config.r_floor_arm_at, config.r_floor_floor,
                config.r_floor_move_stop_to_be, config.r_floor_exit_policy), at=position.entry_time.isoformat())
    position.protection, intent = protection.observe(position.protection, price=price, at=at.isoformat())
    if position.protection['stop_update_requested']:
        position.effective_stop, position.breakeven_active = position.entry_price, True
        position.protection['stop_update_confirmed'] = True
    return intent


def _validate_candles(candles: pd.DataFrame) -> None:
    if not isinstance(candles, pd.DataFrame) or not isinstance(candles.index, pd.DatetimeIndex):
        raise ValueError("OHLC bracket backtest requires a DatetimeIndex DataFrame")
    if candles.empty or candles.index.has_duplicates or not candles.index.is_monotonic_increasing:
        raise ValueError("OHLC candles must be nonempty, unique and chronological")
    if candles.index.tz is None:
        raise ValueError("OHLC bracket backtest requires timezone-aware bar times")
    required = {"open", "high", "low", "close", "close_time", "is_closed"}
    missing = required - set(candles.columns)
    if missing:
        raise ValueError(f"OHLC bracket backtest requires columns: {sorted(missing)}")
    if not candles["is_closed"].map(lambda value: isinstance(value, (bool, np.bool_)) and bool(value)).all():
        raise ValueError("OHLC bracket backtest requires explicitly closed candles")
    if candles["close_time"].isna().any():
        raise ValueError("OHLC bracket backtest requires close_time")
    for bar_time, row in candles.iterrows():
        close_time = pd.Timestamp(row["close_time"])
        if close_time.tzinfo is None or close_time <= bar_time:
            raise ValueError("close_time must be timezone-aware and after bar open")
        values = [row[key] for key in ("open", "high", "low", "close")]
        if any(not isinstance(value, (int, float, np.number)) or not math.isfinite(float(value))
               or value <= 0 for value in values):
            raise ValueError("OHLC prices must be finite and positive")
        opening, high, low, closing = values
        if low > min(opening, closing) or high < max(opening, closing) or low > high:
            raise ValueError("inconsistent OHLC candle")


def run_ohlc_bracket_backtest(
    candles: pd.DataFrame,
    setups: tuple[BracketSetup | MarketEntrySetup, ...],
    config: BracketBacktestConfig | None = None,
    *,
    exits: tuple[BracketExitSetup, ...] = (),
    risk_distances: pd.Series | None = None,
) -> BracketBacktestResult:
    """Simulate one position at a time using confirmed-bar setups.

    Next-open mode supports both sides. MarketEntrySetup requires explicitly
    disabled brackets and protection. The default long-only mode follows.

    Entry: signal bar close plus buy slippage. Exit bracket: first placed at
    the next bar close; then active on later bars. If stop and target are both
    touched while active, stop wins. Breakeven observed on a bar updates the
    order at that bar close, not retroactively. End liquidation is opt-in.
    """
    _validate_candles(candles)
    config = config or BracketBacktestConfig()
    setup_by_time: dict[pd.Timestamp, BracketSetup | MarketEntrySetup] = {}
    setup_ids: set[str] = set()
    for setup in setups:
        if isinstance(setup, MarketEntrySetup):
            if (config.execution_timing != "next_bar_open" or config.use_stop_loss
                    or config.use_take_profit or config.protection_mode not in (None, "OFF")
                    or config.risk_initialization != "signal_bar" or risk_distances is not None):
                raise InvalidBracketRiskError(
                    "market-entry setups require next-open execution without brackets or protection")
        elif config.protection_mode in ('OFF', 'R_FLOOR'):
            setup = replace(setup, breakeven_multiple=None)
        if (setup.bar_time not in candles.index or setup.bar_time in setup_by_time
                or setup.event_id in setup_ids):
            raise ValueError("setup bar and event_id must exist exactly once")
        setup_by_time[setup.bar_time] = setup
        setup_ids.add(setup.event_id)
    if config.execution_timing == "next_bar_open":
        exit_by_time = {}
        for intent in exits:
            if (intent.bar_time not in candles.index or intent.bar_time in exit_by_time
                    or intent.bar_time in setup_by_time or intent.event_id in setup_ids):
                raise ValueError("exit setup must be unique and cannot conflict with an entry")
            exit_by_time[intent.bar_time] = intent
            setup_ids.add(intent.event_id)
        if config.risk_initialization == "entry_bar_close":
            if not isinstance(risk_distances, pd.Series) or not risk_distances.index.equals(candles.index):
                raise ValueError("entry-close risk distances must align exactly with execution candles")
        return _run_next_open(candles, setup_by_time, config, exit_by_time, risk_distances)
    if exits or risk_distances is not None:
        raise ValueError("market exit intents and entry-close risk require next_bar_open")
    if any(s.side != "long" for s in setups):
        raise ValueError("Pine close execution mode supports long setups only")

    cash = float(config.initial_cash)
    position: _Position | None = None
    fills: list[BracketFill] = []
    trades: list[BracketTrade] = []
    protection_states = []
    floor_pending = False
    equity_values: list[float] = []
    level_values: dict[str, list[float | None]] = {
        "entry": [], "active_stop": [], "take_profit": [], "breakeven_trigger": [],
    }
    skipped_setups = 0
    used_setups = 0
    total_fees = 0.0
    slip = config.slippage_bps / 10_000.0
    last_time = candles.index[-1]

    def close_position(
        *, bar_time: pd.Timestamp, event_time: pd.Timestamp,
        exit_price: float, reason: str, time_basis: str,
    ) -> None:
        nonlocal cash, position, total_fees
        assert position is not None
        if position.protection:
            protection_states.append(protection.close(position.protection, event_time.isoformat()))
        exit_fee = _fee(position.quantity, exit_price, config)
        total_fees += exit_fee
        cash += position.quantity * exit_price - position.borrowed_notional - exit_fee
        gross_pnl = position.quantity * (exit_price - position.entry_price)
        net_pnl = gross_pnl - position.entry_fee - exit_fee
        trades.append(BracketTrade(
            entry_time=position.entry_time, entry_price=position.entry_price,
            quantity=position.quantity, entry_fee=position.entry_fee,
            setup_event_id=position.setup.event_id,
            initial_stop=position.initial_stop, take_profit=position.target,
            breakeven_trigger=position.be_trigger,
            exit_time=event_time, exit_price=exit_price, exit_fee=exit_fee,
            gross_pnl=gross_pnl, net_pnl=net_pnl,
            return_percent=100 * net_pnl / (position.quantity * position.entry_price),
            exit_reason=reason,
        ))
        fills.append(BracketFill(
            bar_time=bar_time, event_time=event_time, kind="exit",
            price=exit_price, quantity=position.quantity, fee=exit_fee,
            setup_event_id=position.setup.event_id,
            reason=reason, time_basis=time_basis,
        ))
        position = None

    for bar_time, row in candles.iterrows():
        opening, high, low, closing = (float(row[key]) for key in ("open", "high", "low", "close"))
        close_time = pd.Timestamp(row["close_time"])
        level_snapshot: dict[str, float | None] = dict.fromkeys(level_values)
        if floor_pending:
            if position:
                close_position(bar_time=bar_time, event_time=bar_time, exit_price=opening * (1 - slip),
                    reason='r_floor', time_basis='bar_open')
            floor_pending = False

        # Only orders placed on an earlier bar are eligible for this bar's
        # intrabar range. The newly filled entry has no exit order yet.
        if position is not None and position.order_active:
            exit_price: float | None = None
            reason: str | None = None
            time_basis = "bar_open"
            stop = position.effective_stop
            if opening <= stop:
                exit_price = opening * (1 - slip)
                reason = "breakeven_gap" if position.breakeven_active else "stop_gap"
            elif opening >= position.target:
                exit_price = opening * (1 - slip)
                reason = "take_profit_gap"
            elif low <= stop:
                exit_price = stop * (1 - slip)
                reason = "breakeven" if position.breakeven_active else "stop_loss"
                time_basis = "bar_intrabar_unknown"
            elif high >= position.target:
                exit_price = position.target * (1 - slip)
                reason = "take_profit"
                time_basis = "bar_intrabar_unknown"
            if exit_price is not None:
                close_position(
                    bar_time=bar_time, event_time=bar_time,
                    exit_price=exit_price, reason=reason, time_basis=time_basis,
                )

        # Script calculates at bar close. It sees the position after any
        # intrabar exit, but before a close-processed market order fills.
        script_saw_open = position is not None
        if position is not None and bar_time != position.setup.bar_time:
            if (position.be_trigger is not None and not position.breakeven_active
                    and high >= position.be_trigger):
                position.effective_stop = position.setup.reference_price
                position.breakeven_active = True
            position.order_active = True
            level_snapshot = {
                "entry": position.setup.reference_price,
                "active_stop": position.effective_stop,
                "take_profit": position.target,
                "breakeven_trigger": (
                    position.be_trigger if not position.breakeven_active else None
                ),
            }
            if closing <= position.effective_stop:
                close_position(
                    bar_time=bar_time, event_time=close_time,
                    exit_price=closing * (1 - slip), reason=(
                        "breakeven_close" if position.breakeven_active else "stop_close"
                    ), time_basis="bar_close",
                )
            elif closing >= position.target:
                close_position(
                    bar_time=bar_time, event_time=close_time,
                    exit_price=closing * (1 - slip),
                    reason="take_profit_close", time_basis="bar_close",
                )

        if config.force_close_last and bar_time == last_time and script_saw_open and position is not None:
            close_position(
                bar_time=bar_time, event_time=close_time,
                exit_price=closing * (1 - slip), reason="end_of_data", time_basis="bar_close",
            )

        setup = setup_by_time.get(bar_time)
        if setup is not None:
            if not script_saw_open:
                entry_price = closing * (1 + slip)
                budget = cash * config.allocation_fraction
                # Allocation is margin + entry fee; fees apply to the full
                # leveraged notional. At 1x this is the original sizing rule.
                quantity = budget / (entry_price * (1 / config.leverage + config.fee_rate))
                if quantity <= 0 or not math.isfinite(quantity):
                    skipped_setups += 1
                else:
                    entry_fee = _fee(quantity, entry_price, config)
                    notional = quantity * entry_price
                    margin = notional / config.leverage
                    borrowed_notional = notional - margin
                    cash -= margin + entry_fee
                    total_fees += entry_fee
                    risk_entry = entry_price if config.protection_mode == 'R_FLOOR' else closing
                    position = _Position(
                        entry_time=close_time, entry_price=entry_price,
                        quantity=quantity, entry_fee=entry_fee, setup=setup,
                        borrowed_notional=borrowed_notional,
                        initial_stop=risk_entry - setup.risk_distance,
                        effective_stop=risk_entry - setup.risk_distance,
                        target=risk_entry + setup.risk_distance * setup.reward_multiple,
                        be_trigger=(risk_entry + setup.risk_distance * setup.breakeven_multiple)
                        if setup.breakeven_multiple is not None else None,
                    )
                    fills.append(BracketFill(
                        bar_time=bar_time, event_time=close_time,
                        kind="entry", price=entry_price,
                        quantity=quantity, fee=entry_fee,
                        setup_event_id=setup.event_id, time_basis="bar_close",
                    ))
                    used_setups += 1
            else:
                skipped_setups += 1
        if position and _observe_protection(position, config, closing, close_time):
            floor_pending = True
        if position and config.protection_mode == 'R_FLOOR':
            level_snapshot.update(entry=position.entry_price, active_stop=position.effective_stop,
                                  take_profit=position.target, breakeven_trigger=None)
        equity_values.append(cash + (
            position.quantity * closing - position.borrowed_notional
            if position is not None else 0.0
        ))
        for key, values in level_values.items():
            values.append(level_snapshot[key])

    return _result(candles, config, position, fills, trades, equity_values, level_values,
                   skipped_setups, used_setups, total_fees, protection_states)


def _result(candles, config, position, fills, trades, equity_values, level_values,
            skipped_setups, used_setups, total_fees, protection_states=()):
    sign = -1 if position is not None and position.setup.side == "short" else 1
    unrealized = (
        position.quantity * (float(candles["close"].iloc[-1]) - position.entry_price)
        * sign - position.entry_fee
        if position is not None else 0.0
    )
    if position is not None:
        trades.append(BracketTrade(
            side=position.setup.side,
            entry_time=position.entry_time, entry_price=position.entry_price,
            quantity=position.quantity, entry_fee=position.entry_fee,
            setup_event_id=position.setup.event_id,
            initial_stop=position.initial_stop, take_profit=position.target,
            breakeven_trigger=position.be_trigger,
            unrealized_pnl=unrealized,
            unrealized_return_percent=100 * unrealized / (position.quantity * position.entry_price),
            mark_price=float(candles["close"].iloc[-1]),
            mark_time=pd.Timestamp(candles["close_time"].iloc[-1]),
        ))

    equity = pd.Series(equity_values, index=candles.index, dtype=float, name="equity")
    drawdown = build_drawdown_series(equity)
    levels = {
        key: pd.Series(values, index=candles.index, dtype=float, name=key)
        for key, values in level_values.items()
    }
    closed = [trade for trade in trades if trade.exit_time is not None]
    net_pnls = [trade.net_pnl for trade in closed]
    realized = sum(trade.net_pnl for trade in closed)
    profit_factor = Numeric.calculate_profit_factor(net_pnls)
    equity_returns = equity.pct_change().dropna().tolist()
    metrics: dict[str, float | int | None] = {
        "initial_cash": config.initial_cash,
        "end_equity": float(equity.iloc[-1]),
        "total_return_percent": 100 * (float(equity.iloc[-1]) / config.initial_cash - 1),
        "realized_pnl": realized,
        "gross_pnl": sum(trade.gross_pnl for trade in closed),
        "average_trade": realized / len(closed) if closed else None,
        "unrealized_pnl": unrealized,
        "total_fees": total_fees,
        "total_trades": len(trades),
        "closed_trades": len(closed),
        "open_trades": len(trades) - len(closed),
        "win_rate": Numeric.calculate_win_rate(net_pnls),
        "profit_factor": profit_factor if closed and math.isfinite(profit_factor) else None,
        "sharpe_per_bar": Numeric.calculate_sharpe_ratio(equity_returns, 0.0),
        "max_drawdown_percent": max(0.0, -100 * float(drawdown.min())),
        "best_trade_percent": max((trade.return_percent for trade in closed), default=None),
        "worst_trade_percent": min((trade.return_percent for trade in closed), default=None),
        "skipped_setups": skipped_setups,
        "executed_setups": used_setups,
        "long_trades": sum(trade.side == "long" for trade in trades),
        "short_trades": sum(trade.side == "short" for trade in trades),
    }
    return BracketBacktestResult(
        fills=tuple(fills), trades=tuple(trades), equity_curve=equity,
        drawdown=drawdown, levels=levels, metrics=metrics,
        metadata={
            "backtest_engine_version": BRACKET_ENGINE_VERSION if config.execution_timing == "signal_bar_close" else (
                "ohlc-next-open-bracket-v2" if config.risk_initialization == "entry_bar_close" or config.breakeven_update == "bar_close"
                else "ohlc-next-open-bracket-v1"),
            "signal_execution_delay": 0 if config.execution_timing == "signal_bar_close" else 1,
            "execution_timing": config.execution_timing,
            "exit_order_first_submission": "next_bar_close" if config.execution_timing == "signal_bar_close" else config.risk_initialization if config.risk_initialization == "entry_bar_close" else "entry_bar_open",
            "collision_policy": config.intrabar_path,
            "breakeven_activation": "bar_close_after_trigger" if config.execution_timing == "signal_bar_close" or config.breakeven_update == "bar_close" else "path_after_entry_bar",
            "risk_atr_snapshot": config.risk_initialization,
            "allow_breakeven_on_entry_bar_close": config.allow_entry_bar_breakeven,
            "execution_model": "idealized_market_ohlc",
            "maker_execution_simulated": False,
            "allow_reversal": config.allow_reversal,
            "use_stop_loss": config.use_stop_loss,
            "use_take_profit": config.use_take_profit,
            "intrabar_fill_time_precision": "bar_only",
            "initial_cash": config.initial_cash,
            "fee_rate": config.fee_rate,
            "trading_fees": TradingFeeConfig(maker_fee_rate=config.maker_fee_rate,
                taker_fee_rate=config.taker_fee_rate, fee_source=config.fee_source,
                fee_currency=config.fee_currency).snapshot(),
            "liquidity_assumption": "TAKER: idealized MARKET OHLC fills, including touched brackets; no maker book model",
            "slippage_bps": config.slippage_bps,
            "allocation_fraction": config.allocation_fraction,
            "leverage": config.leverage,
            "position_sizing": "equity_fraction_margin_including_entry_fee",
            "liquidation_model": "not_modeled",
            "funding_model": "not_modeled",
            "force_close_last": config.force_close_last,
            "protection_mode": config.protection_mode,
            "r_floor_observation": "bar_close",
            "r_floor_fill_model": "next_open_idealized_market_not_maker",
            "protection_states": [*protection_states, *([position.protection] if position and position.protection else [])],
        },
    )


def _run_next_open(candles, setup_by_time, config, exit_by_time, risk_distances):
    """Shared signed bracket mode: one position, two fills per reversal, no Maker assumptions."""
    cash, position, pending = float(config.initial_cash), None, None
    pending_exit = None
    fills, trades, equity_values = [], [], []
    protection_states = []
    floor_pending = False
    level_values = {k: [] for k in ("entry", "active_stop", "take_profit", "breakeven_trigger")}
    skipped, used, total_fees = 0, 0, 0.0
    slip = config.slippage_bps / 10000

    def close(bar_time, price, reason, time_basis="bar_intrabar_unknown"):
        nonlocal cash, position, total_fees
        sign = 1 if position.setup.side == "long" else -1
        if position.protection:
            protection_states.append(protection.close(position.protection, bar_time.isoformat()))
        price *= 1 - sign * slip
        fee = _fee(position.quantity, price, config)
        gross = sign * position.quantity * (price - position.entry_price)
        margin = position.quantity * position.entry_price - position.borrowed_notional
        cash += margin + gross - fee
        total_fees += fee
        event_time = pd.Timestamp(candles.loc[bar_time, "close_time"]) if time_basis == "bar_close" else bar_time
        net = gross - position.entry_fee - fee
        trades.append(BracketTrade(side=position.setup.side, entry_time=position.entry_time,
            entry_price=position.entry_price, quantity=position.quantity, entry_fee=position.entry_fee,
            setup_event_id=position.setup.event_id, initial_stop=position.initial_stop,
            take_profit=position.target, breakeven_trigger=position.be_trigger,
            exit_time=event_time, exit_price=price, exit_fee=fee, gross_pnl=gross, net_pnl=net,
            return_percent=100 * net / (position.quantity * position.entry_price), exit_reason=reason))
        fills.append(BracketFill(side=position.setup.side, bar_time=bar_time, event_time=event_time,
            kind="exit", price=price, quantity=position.quantity, fee=fee,
            setup_event_id=position.setup.event_id, reason=reason, time_basis=time_basis))
        position = None

    def initialize_risk(bar_time, price, setup, distance):
        if not math.isfinite(distance) or distance <= 0:
            raise InvalidBracketRiskError("entry-close risk distance must be finite and positive")
        sign = 1 if setup.side == "long" else -1
        stop = price - sign * distance if config.use_stop_loss else None
        target = price + sign * distance * setup.reward_multiple if config.use_take_profit else None
        for name, level in (("Stop Loss", stop), ("Take Profit", target)):
            if level is not None and (not math.isfinite(level) or level <= 0):
                raise InvalidBracketRiskError(
                    f"{setup.side.upper()} {name} price must be positive at {bar_time.isoformat()} "
                    f"(entry={price:g}, calculated={level:g}). Reduce the ATR/R multipliers "
                    f"or explicitly disable {name}; large values do not disable exits."
                )
        trigger = price + sign * distance * setup.breakeven_multiple if config.use_stop_loss and setup.breakeven_multiple else None
        return stop, target, trigger

    for i, (bar_time, row) in enumerate(candles.iterrows()):
        opening, high, low, closing = (float(row[k]) for k in ("open", "high", "low", "close"))
        if floor_pending:
            if position:
                close(bar_time, opening, 'r_floor', 'bar_open')
            pending = None  # Risk exit wins over a same-open directional reversal.
            floor_pending = False
        if pending_exit is not None:
            if position and position.setup.side == pending_exit.side:
                close(bar_time, opening, pending_exit.reason, "bar_open")
            pending_exit = None
        if pending:
            setup = pending
            pending = None
            if position and position.setup.side != setup.side and config.allow_reversal:
                close(bar_time, opening, "reversal", "bar_open")
            if position is None:
                sign = 1 if setup.side == "long" else -1
                price = opening * (1 + sign * slip)
                qty = cash * config.allocation_fraction / (price * (1 / config.leverage + config.fee_rate))
                stop, target, trigger = (initialize_risk(bar_time, price, setup, setup.risk_distance)
                    if not isinstance(setup, MarketEntrySetup) and config.risk_initialization == "signal_bar"
                    else (None, None, None))
                if qty > 0 and math.isfinite(qty):
                    fee = _fee(qty, price, config)
                    cash -= qty * price / config.leverage + fee
                    total_fees += fee
                    position = _Position(entry_time=bar_time, entry_price=price, quantity=qty,
                        entry_fee=fee, borrowed_notional=qty * price * (1 - 1 / config.leverage),
                        setup=setup, initial_stop=stop, effective_stop=stop, target=target,
                        be_trigger=trigger, order_active=config.risk_initialization == "signal_bar")
                    fills.append(BracketFill(side=setup.side, bar_time=bar_time, event_time=bar_time,
                        kind="entry", price=price, quantity=qty, fee=fee, setup_event_id=setup.event_id))
                    used += 1
                else:
                    skipped += 1
            else:
                skipped += 1
        if position and position.order_active:
            sign = 1 if position.setup.side == "long" else -1
            stop, target = position.effective_stop, position.target
            if stop is not None and sign * (opening - stop) <= 0:
                close(bar_time, opening, "breakeven_gap" if position.breakeven_active else "stop_gap", "bar_open")
            elif target is not None and sign * (opening - target) >= 0:
                close(bar_time, opening, "take_profit_gap", "bar_open")
            elif config.intrabar_path == "stop_first":
                adverse, favorable = (low, high) if sign == 1 else (high, low)
                if stop is not None and sign * (adverse - stop) <= 0:
                    close(bar_time, stop, "breakeven" if position.breakeven_active else "stop_loss")
                elif target is not None and sign * (favorable - target) >= 0:
                    close(bar_time, target, "take_profit")
                elif config.breakeven_update == "intrabar_path" and position.be_trigger and bar_time > position.entry_time and sign * (favorable - position.be_trigger) >= 0:
                    position.effective_stop, position.breakeven_active = position.entry_price, True
            else:
                path = (opening, high, low, closing) if abs(opening - high) < abs(opening - low) else (opening, low, high, closing)
                for current, end in zip(path, path[1:]):
                    if position is None:
                        break
                    if sign * (end - current) > 0:
                        if (config.breakeven_update == "intrabar_path" and position.be_trigger is not None and not position.breakeven_active and bar_time > position.entry_time
                                and sign * (current - position.be_trigger) <= 0 <= sign * (end - position.be_trigger)):
                            position.effective_stop, position.breakeven_active = position.entry_price, True
                        if position.target is not None and sign * (current - position.target) <= 0 <= sign * (end - position.target):
                            close(bar_time, position.target, "take_profit")
                    elif (position.effective_stop is not None and sign * (end - current) < 0
                          and sign * (end - position.effective_stop) <= 0 <= sign * (current - position.effective_stop)):
                        close(bar_time, position.effective_stop, "breakeven" if position.breakeven_active else "stop_loss")
        levels = {k: None for k in level_values}
        if position:
            if not position.order_active:
                stop, target, trigger = initialize_risk(bar_time, position.entry_price,
                    position.setup, float(risk_distances.loc[bar_time]))
                position.initial_stop = position.effective_stop = stop
                position.target, position.be_trigger, position.order_active = target, trigger, True
            if (config.breakeven_update == "bar_close" and position.be_trigger is not None
                    and (config.allow_entry_bar_breakeven or bar_time > position.entry_time)):
                sign = 1 if position.setup.side == "long" else -1
                favorable = high if sign == 1 else low
                if sign * (favorable - position.be_trigger) >= 0:
                    position.effective_stop, position.breakeven_active = position.entry_price, True
            levels.update(entry=position.entry_price, active_stop=position.effective_stop,
                take_profit=position.target, breakeven_trigger=position.be_trigger if not position.breakeven_active else None)
            if _observe_protection(position, config, closing, pd.Timestamp(row['close_time'])):
                floor_pending = True
            if config.protection_mode == 'R_FLOOR':
                levels['active_stop'] = position.effective_stop
            if config.force_close_last and i == len(candles) - 1:
                close(bar_time, closing, "end_of_data", "bar_close")
        setup = setup_by_time.get(bar_time)
        if setup:
            pending = setup  # Confirmed close -> future open; last-bar setups never fill.
        pending_exit = exit_by_time.get(bar_time)
        equity = cash
        if position:
            sign = 1 if position.setup.side == "long" else -1
            equity += position.quantity * position.entry_price - position.borrowed_notional + sign * position.quantity * (closing - position.entry_price)
        equity_values.append(equity)
        for key in level_values:
            level_values[key].append(levels[key])
    return _result(candles, config, position, fills, trades, equity_values, level_values, skipped, used, total_fees, protection_states)
