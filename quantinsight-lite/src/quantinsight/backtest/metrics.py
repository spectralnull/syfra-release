from __future__ import annotations

import math
from collections.abc import Sequence

import pandas as pd


class Numeric:
    @staticmethod
    def return_percent(exits: float, entries: float) -> float:
        return (exits - entries) / entries

    @staticmethod
    def calculate_mean(values: Sequence[float]) -> float:
        return sum(values) / len(values) if values else 0.0

    @staticmethod
    def calculate_st_deviation(values: Sequence[float]) -> float:
        if len(values) < 2:
            return 0.0
        mean = Numeric.calculate_mean(values)
        variance = sum((value - mean) ** 2 for value in values) / (len(values) - 1)
        return variance**0.5

    @staticmethod
    def win_trades(trades_profit_loss: Sequence[float]) -> list[float]:
        return [trade for trade in trades_profit_loss if trade > 0]

    @staticmethod
    def loss_trades(trades_profit_loss: Sequence[float]) -> list[float]:
        return [trade for trade in trades_profit_loss if trade < 0]

    @classmethod
    def best_trade(cls, trades_profit_loss: Sequence[float]) -> float:
        return max(trades_profit_loss) if trades_profit_loss else 0.0

    @classmethod
    def worst_trade(cls, trades_profit_loss: Sequence[float]) -> float:
        return min(trades_profit_loss) if trades_profit_loss else 0.0

    @classmethod
    def calculate_profit_factor(cls, trades: Sequence[float]) -> float:
        losses = abs(sum(cls.loss_trades(trades)))
        if losses == 0:
            return math.inf if cls.win_trades(trades) else 0.0
        return sum(cls.win_trades(trades)) / losses

    @staticmethod
    def _calculate_streak(trades_profit_loss: Sequence[float], winning: bool) -> int:
        count = 0
        sequence = 0
        for trade in trades_profit_loss:
            matched = trade > 0 if winning else trade < 0
            if matched:
                count += 1
                sequence = max(sequence, count)
            else:
                count = 0
        return sequence

    @classmethod
    def calculate_loss_streak(cls, trades_profit_loss: Sequence[float]) -> int:
        return cls._calculate_streak(trades_profit_loss, winning=False)

    @classmethod
    def calculate_win_streak(cls, trades_profit_loss: Sequence[float]) -> int:
        return cls._calculate_streak(trades_profit_loss, winning=True)

    @classmethod
    def calculate_avg_win_trade(cls, trades_profit_loss: Sequence[float]) -> float:
        wins = cls.win_trades(trades_profit_loss)
        return sum(wins) / len(wins) if wins else 0.0

    @classmethod
    def calculate_avg_loss_trade(cls, trades_profit_loss: Sequence[float]) -> float:
        losses = cls.loss_trades(trades_profit_loss)
        return sum(losses) / len(losses) if losses else 0.0

    @classmethod
    def calculate_win_rate(cls, trades_profit_loss: Sequence[float]) -> float:
        return len(cls.win_trades(trades_profit_loss)) / len(trades_profit_loss) if trades_profit_loss else 0.0

    @classmethod
    def drawdown(cls, close: pd.Series, entries: pd.Series, exits: pd.Series) -> float:
        drawdowns = []
        for entry_index in entries.index:
            exit_index = exits.index[exits.index > entry_index].min()
            if pd.isnull(exit_index):
                exit_index = close.index[-1]
            prices = close.loc[entry_index:exit_index].dropna()
            if prices.empty:
                continue
            max_price = prices.max(skipna=True)
            index_after_peak = prices.index[prices == max_price][0]
            prices_after_peak = close.loc[index_after_peak:exit_index].dropna()
            if prices_after_peak.empty or max_price == 0:
                continue
            drawdowns.append((max_price - prices_after_peak.min()) / max_price)
        return max(drawdowns) if drawdowns else 0.0

    @classmethod
    def calculate_sharpe_ratio(cls, returns: Sequence[float], risk_free: float) -> float:
        st_deviation = cls.calculate_st_deviation(returns)
        if st_deviation == 0:
            return 0.0
        return (cls.calculate_mean(returns) - risk_free) / st_deviation
