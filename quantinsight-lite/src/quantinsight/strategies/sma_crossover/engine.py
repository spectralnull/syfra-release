
"""SMA crossover signal and risk-level calculations."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from hashlib import sha256
import json
import math
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd


STRATEGY_ID = "sma_crossover_long_rsima"
STRATEGY_VERSION = "1.0.0"

DEFAULT_ATR_LENGTH = 14


@dataclass(frozen=True, slots=True)
class StrategyParameters:
   short_sma_length: int = 50
   long_sma_length: int = 100
   rsi_length: int = 14
   rsi_ma_length: int = 200
   atr_length: int = DEFAULT_ATR_LENGTH
   stop_atr_mult: float = 2.0
   risk_reward: float = 3.0
   use_breakeven: bool = True
   breakeven_value: float = 1.0

   def validate(self) -> None:
      if self.short_sma_length < 1:
            raise ValueError("short_sma_length must be >= 1")
      if self.long_sma_length < 1:
            raise ValueError("long_sma_length must be >= 1")
      if self.rsi_length < 1:
            raise ValueError("rsi_length must be >= 1")
      if self.rsi_ma_length < 1:
            raise ValueError("rsi_ma_length must be >= 1")
      if self.atr_length < 1:
            raise ValueError("atr_length must be >= 1")
      if self.stop_atr_mult < 0.1:
            raise ValueError("stop_atr_mult must be >= 0.1")
      if self.risk_reward < 0.1:
            raise ValueError("risk_reward must be >= 0.1")
      if self.breakeven_value < 0.1:
            raise ValueError("breakeven_value must be >= 0.1")

   def to_dict(self) -> dict[str, Any]:
      return {
            "short_sma_length": self.short_sma_length,
            "long_sma_length": self.long_sma_length,
            "rsi_length": self.rsi_length,
            "rsi_ma_length": self.rsi_ma_length,
            "atr_length": self.atr_length,
            "stop_atr_mult": self.stop_atr_mult,
            "risk_reward": self.risk_reward,
            "use_breakeven": self.use_breakeven,
            "breakeven_value": self.breakeven_value,
      }


@dataclass(frozen=True, slots=True)
class StrategyContext:
   """
   Minimal context required by the core engine.

   instrument_key should be stable and fully identify the market, for example:
      BINANCE:PERPETUALS:BTCUSDT
   """
   instrument_key: str
   timeframe: str
   exchange_timezone: str = "UTC"


@dataclass(frozen=True, slots=True)
class SetupSignal:
   event_id: str
   timestamp: pd.Timestamp
   signal_type: str
   side: str
   reference_price: float
   metadata: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class PlotPoint:
   """
   Plot timestamps intentionally use the candle's bar/open time, matching the
   TradingView bar to which plot() belongs. Signal timestamps use close_time.
   """
   timestamp: pd.Timestamp
   value: float | None


@dataclass(frozen=True, slots=True)
class PlotSeries:
   name: str
   points: Sequence[PlotPoint]


@dataclass(frozen=True, slots=True)
class EngineResult:
   signals: Sequence[SetupSignal]
   plots: Sequence[PlotSeries]
   trades: Sequence[Any] = ()
   metrics: Mapping[str, Any] | None = None
   indicators_ready: bool = False
   last_indicators: Mapping[str, float | None] = field(default_factory=dict)


def _is_na(value: float) -> bool:
   return math.isnan(value)


def _pine_sma(values: np.ndarray, length: int) -> np.ndarray:
   """
   TradingView-like ta.sma().

   Pine TA moving averages ignore na values in the source and calculate over
   the requested number of non-na observations. With normal OHLCV data this
   is equivalent to a conventional rolling SMA, while this implementation also
   preserves the useful na behavior for sparse series such as RSI warm-up.
   """
   out = np.full(values.shape[0], np.nan, dtype=np.float64)
   window: deque[float] = deque()
   running_sum = 0.0

   for i, raw in enumerate(values):
      value = float(raw)
      if not _is_na(value):
            window.append(value)
            running_sum += value
            if len(window) > length:
               running_sum -= window.popleft()

      if len(window) == length:
            out[i] = running_sum / length

   return out


def _pine_rma(values: np.ndarray, length: int) -> np.ndarray:
   """
   TradingView-like Wilder RMA used by ta.atr() and ta.rsi().

   Seed: arithmetic mean of the first `length` non-na observations.
   Recurrence: (previous * (length - 1) + current) / length.
   """
   out = np.full(values.shape[0], np.nan, dtype=np.float64)

   seed: list[float] = []
   accumulator = math.nan

   for i, raw in enumerate(values):
      value = float(raw)

      if _is_na(value):
            if not _is_na(accumulator):
               out[i] = accumulator
            continue

      if _is_na(accumulator):
            seed.append(value)
            if len(seed) == length:
               accumulator = math.fsum(seed) / length
               out[i] = accumulator
            continue

      accumulator = ((length - 1) * accumulator + value) / length
      out[i] = accumulator

   return out


def _pine_true_range(
   high: np.ndarray,
   low: np.ndarray,
   close: np.ndarray,
) -> np.ndarray:
   """
   Equivalent to ta.tr(true), which is the source used by ta.atr().
   If the previous close is na, Pine falls back to high - low.
   """
   out = np.full(close.shape[0], np.nan, dtype=np.float64)

   for i in range(close.shape[0]):
      h = float(high[i])
      l = float(low[i])

      if _is_na(h) or _is_na(l):
            continue

      previous_close = math.nan if i == 0 else float(close[i - 1])

      if _is_na(previous_close):
            out[i] = h - l
      else:
            out[i] = max(
               h - l,
               abs(h - previous_close),
               abs(l - previous_close),
            )

   return out


def _pine_atr(
   high: np.ndarray,
   low: np.ndarray,
   close: np.ndarray,
   length: int,
) -> np.ndarray:
   return _pine_rma(_pine_true_range(high, low, close), length)


def _pine_rsi(close: np.ndarray, length: int) -> np.ndarray:
   """
   Equivalent construction for ta.rsi(close, length):
      change = close - close[1]
      up     = rma(max(change, 0), length)
      down   = rma(max(-change, 0), length)
   """
   change = np.full(close.shape[0], np.nan, dtype=np.float64)

   for i in range(1, close.shape[0]):
      current = float(close[i])
      previous = float(close[i - 1])

      if not _is_na(current) and not _is_na(previous):
            change[i] = current - previous

   upward = np.where(
      np.isnan(change),
      np.nan,
      np.maximum(change, 0.0),
   )
   downward = np.where(
      np.isnan(change),
      np.nan,
      np.maximum(-change, 0.0),
   )

   average_up = _pine_rma(upward, length)
   average_down = _pine_rma(downward, length)

   out = np.full(close.shape[0], np.nan, dtype=np.float64)

   for i in range(close.shape[0]):
      up = float(average_up[i])
      down = float(average_down[i])

      if _is_na(up) or _is_na(down):
            continue

      # Preserve Pine's conventional RSI branch order.
      if down == 0.0:
            out[i] = 100.0
      elif up == 0.0:
            out[i] = 0.0
      else:
            out[i] = 100.0 - (100.0 / (1.0 + up / down))

   return out


def _pine_crossover(left: np.ndarray, right: np.ndarray) -> np.ndarray:
   """
   ta.crossover(left, right):
      left > right on the current bar and
      left[1] <= right[1] on the previous bar.
   """
   out = np.zeros(left.shape[0], dtype=np.bool_)

   for i in range(1, left.shape[0]):
      current_left = float(left[i])
      current_right = float(right[i])
      previous_left = float(left[i - 1])
      previous_right = float(right[i - 1])

      if any(
            _is_na(v)
            for v in (
               current_left,
               current_right,
               previous_left,
               previous_right,
            )
      ):
            continue

      out[i] = (
            current_left > current_right
            and previous_left <= previous_right
      )

   return out


def _as_exchange_time(
   timestamp: pd.Timestamp,
   exchange_timezone: str,
) -> pd.Timestamp:
   timestamp = pd.Timestamp(timestamp)

   if timestamp.tzinfo is None:
      return timestamp.tz_localize(exchange_timezone)

   return timestamp.tz_convert(exchange_timezone)


def _as_utc(timestamp: pd.Timestamp, exchange_timezone: str) -> pd.Timestamp:
   return _as_exchange_time(timestamp, exchange_timezone).tz_convert("UTC")


def _stable_event_id(
   *,
   context: StrategyContext,
   parameters: StrategyParameters,
   close_time: pd.Timestamp,
   strategy_version: str = STRATEGY_VERSION,
) -> str:
   """
   Stable across identical reprocessing.

   generated_at, dataframe row number and process-specific data are deliberately
   excluded. Effective parameters are included so two configurations do not
   collide merely because they fire on the same candle.
   """
   payload = {
      "strategy_id": STRATEGY_ID,
      "strategy_version": strategy_version,
      "instrument": context.instrument_key,
      "timeframe": context.timeframe,
      "signal_type": "ENTRY_SETUP",
      "side": "LONG",
      "close_time": _as_utc(
            close_time,
            context.exchange_timezone,
      ).isoformat(),
      "parameters": parameters.to_dict(),
   }

   canonical = json.dumps(
      payload,
      sort_keys=True,
      separators=(",", ":"),
      ensure_ascii=True,
   ).encode("utf-8")

   digest = sha256(canonical).hexdigest()
   return f"{STRATEGY_ID}:{strategy_version}:{digest[:32]}"


def _validate_candles(data: pd.DataFrame) -> None:
   required_columns = {"open", "high", "low", "close", "close_time"}
   missing = required_columns.difference(data.columns)

   if missing:
      raise ValueError(
            f"Missing required candle columns: {sorted(missing)}"
      )

   if not isinstance(data.index, pd.DatetimeIndex):
      raise TypeError(
            "Candles must use a DatetimeIndex containing Pine's bar `time` "
            "(the candle open timestamp)."
      )

   if not data.index.is_monotonic_increasing:
      raise ValueError(
            "Candles must be chronological. Do not sort inside the strategy "
            "because execution order is part of strategy semantics."
      )

   if data.index.has_duplicates:
      raise ValueError("Candle index must not contain duplicate bar times.")

   if data["close_time"].isna().any():
      raise ValueError(
            "close_time is mandatory because ENTRY_SETUP is confirmed at "
            "candle close and must be timestamped with close_time."
      )

   if "is_closed" in data.columns:
      closed = data["is_closed"]
      invalid = ~closed.map(lambda value: isinstance(value, (bool, np.bool_)) and bool(value))
      if invalid.any():
            raise ValueError(
               "Strategy input contains candles not explicitly closed."
            )


def _build_plot(
   name: str,
   bar_times: pd.DatetimeIndex,
   values: np.ndarray,
   exchange_timezone: str,
) -> PlotSeries:
   points: list[PlotPoint] = []

   for timestamp, raw in zip(bar_times, values, strict=True):
      value = float(raw)
      points.append(
            PlotPoint(
               timestamp=_as_utc(
                  pd.Timestamp(timestamp),
                  exchange_timezone,
               ),
               value=None if _is_na(value) else value,
            )
      )

   return PlotSeries(name=name, points=tuple(points))


class SmaCrossoverLongRsiMaEngine:
   """
   Pine v6 -> Python core for:
      "SMA Crossover LONG Strategy 1:3"

   v1 intentionally models the confirmed ENTRY_SETUP condition and indicator
   plots only. It does not emulate TradingView's broker, so it does not publish
   fills, StrategyTrade objects, position-dependent stop plots or performance
   metrics.

   That distinction is intentional: `strategy.position_size`, order timing,
   stop/limit fills and breakeven activation belong to an execution simulator,
   not to the setup detector.
   """

   strategy_id = STRATEGY_ID
   strategy_version = STRATEGY_VERSION

   def run(
      self,
      data: pd.DataFrame,
      *,
      context: StrategyContext,
      parameters: StrategyParameters | None = None,
   ) -> EngineResult:
      parameters = parameters or StrategyParameters()
      parameters.validate()
      _validate_candles(data)

      high = data["high"].to_numpy(dtype=np.float64, copy=True)
      low = data["low"].to_numpy(dtype=np.float64, copy=True)
      close = data["close"].to_numpy(dtype=np.float64, copy=True)

      short_sma = _pine_sma(close, parameters.short_sma_length)
      long_sma = _pine_sma(close, parameters.long_sma_length)
      rsi = _pine_rsi(close, parameters.rsi_length)
      rsi_ma = _pine_sma(rsi, parameters.rsi_ma_length)
      rsi_ma_previous = np.full_like(rsi_ma, np.nan)
      rsi_ma_previous[1:] = rsi_ma[:-1]
      atr = _pine_atr(high, low, close, parameters.atr_length)

      indicators_ready = (
            ~np.isnan(short_sma)
            & ~np.isnan(long_sma)
            & ~np.isnan(rsi)
            & ~np.isnan(rsi_ma)
            & ~np.isnan(rsi_ma_previous)
            & ~np.isnan(atr)
      )

      sma_cross_long = _pine_crossover(short_sma, long_sma)
      rsi_confirmation = (
            ~np.isnan(rsi)
            & ~np.isnan(rsi_ma)
            & (rsi > rsi_ma)
      )

      # Updated Pine requires a valid rsiMa[1], but does NOT filter on its
      # slope. Flat/falling RSI averages can confirm RSI > RSI MA too.
      # Exact Pine longSignal, deliberately excluding strategy.position_size.
      long_setup = (
            indicators_ready
            & sma_cross_long
            & rsi_confirmation
      )

      signals: list[SetupSignal] = []

      close_times = data["close_time"]

      for i in np.flatnonzero(long_setup):
            entry_reference = float(close[i])
            entry_atr = float(atr[i])
            risk_distance = entry_atr * parameters.stop_atr_mult

            initial_stop = entry_reference - risk_distance
            take_profit = (
               entry_reference
               + risk_distance * parameters.risk_reward
            )
            breakeven_trigger = (
               entry_reference
               + risk_distance * parameters.breakeven_value
            )

            close_time = _as_utc(
               pd.Timestamp(close_times.iloc[i]),
               context.exchange_timezone,
            )

            signals.append(
               SetupSignal(
                  event_id=_stable_event_id(
                        context=context,
                        parameters=parameters,
                        close_time=close_time,
                  ),
                  timestamp=close_time,
                  signal_type="ENTRY_SETUP",
                  side="LONG",
                  reference_price=entry_reference,
                  metadata={
                        "short_sma": float(short_sma[i]),
                        "long_sma": float(long_sma[i]),
                        "rsi": float(rsi[i]),
                        "rsi_ma": float(rsi_ma[i]),
                        "rsi_ma_previous": float(rsi_ma_previous[i]),
                        "rsi_ma_slope": float(rsi_ma[i] - rsi_ma_previous[i]),
                        "atr": entry_atr,
                        "atr_length": parameters.atr_length,
                        "risk_distance": risk_distance,
                        "planned_initial_stop": initial_stop,
                        "planned_take_profit": take_profit,
                        "planned_breakeven_trigger": (
                           breakeven_trigger
                           if parameters.use_breakeven
                           else None
                        ),
                        "use_breakeven": parameters.use_breakeven,
                        "bar_time": _as_utc(
                           pd.Timestamp(data.index[i]),
                           context.exchange_timezone,
                        ).isoformat(),
                        "execution_simulated": False,
                  },
               )
            )

      plots = (
            _build_plot(
               "Short SMA",
               data.index,
               short_sma,
               context.exchange_timezone,
            ),
            _build_plot(
               "Long SMA",
               data.index,
               long_sma,
               context.exchange_timezone,
            ),
      )

      return EngineResult(
            signals=tuple(signals),
            plots=plots,
            trades=(),
            metrics=None,
            indicators_ready=bool(indicators_ready[-1]) if len(indicators_ready) else False,
            last_indicators={key: float(values[-1]) if len(values) and np.isfinite(values[-1]) else None
                             for key, values in (("short_sma", short_sma), ("long_sma", long_sma), ("rsi", rsi),
                                                 ("rsi_ma", rsi_ma), ("rsi_ma_previous", rsi_ma_previous), ("atr", atr))},
      )
