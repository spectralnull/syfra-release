"""Shared execution boundary: indicator history is not portfolio history."""
import pandas as pd

from quantinsight.strategies.foundation import InvalidStrategyDataError


def backtest_period_frame(request, data):
    """Call AFTER calculating indicators; start execution from a fresh flat state."""
    if request.backtest_start_time is None:
        return data
    frame = data.loc[data.index >= pd.Timestamp(request.backtest_start_time)]
    if frame.empty:
        raise InvalidStrategyDataError('no candles in the backtest execution period')
    return frame
