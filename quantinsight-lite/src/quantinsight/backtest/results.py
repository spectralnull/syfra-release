"""Drawdown for the OHLC bracket ledger."""
from __future__ import annotations
import pandas as pd


def build_drawdown_series(equity_curve: pd.Series) -> pd.Series:
    if equity_curve.empty:
        return pd.Series(dtype=float)
    running_peak = equity_curve.cummax().replace(0, pd.NA)
    return ((equity_curve - running_peak) / running_peak).fillna(0.0).astype(float)
