"""Direction and positioning hypotheses for the Bybit OI/CVD windows."""
from __future__ import annotations
from decimal import Decimal
from typing import Literal


FlowState = Literal[
    "longs_opening",
    "longs_closing",
    "shorts_opening",
    "shorts_closing",
    "neutral",
]


Direction = Literal["up", "down", "flat"]


def oi_cvd_hypothesis(oi_direction: Direction, cvd_direction: Direction) -> FlowState:
    """Directional co-movement; the identity or intent of counterparties is unobserved."""
    if oi_direction == "up" and cvd_direction == "up":
        return "longs_opening"
    if oi_direction == "up" and cvd_direction == "down":
        return "shorts_opening"
    if oi_direction == "down" and cvd_direction == "down":
        return "longs_closing"
    if oi_direction == "down" and cvd_direction == "up":
        return "shorts_closing"
    return "neutral"


def flow_direction(value: float | Decimal, *, flat_threshold: float | Decimal) -> Direction:
    magnitude = value.copy_abs() if isinstance(value, Decimal) else abs(value)
    if magnitude < flat_threshold:
        return "flat"
    return "up" if value > 0 else "down"
