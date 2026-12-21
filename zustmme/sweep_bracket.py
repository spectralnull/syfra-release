"""Fixed QuantInsight sweep-wick bracket shared by the Factory and Monitor."""
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

EXIT_MODE = "sweep_wick_3r"


def levels(side, entry, wick, tick):
    """Return fixed (stop, target) in tick units, rounding a fractional target away from entry."""
    entry, wick, tick = (Decimal(str(x)) for x in (entry, wick, tick))
    if (side not in ("long", "short") or not all(x.is_finite() and x > 0 for x in (entry, wick, tick))
            or wick % tick != 0):
        raise ValueError("Invalid sweep bracket side, price or tick.")
    risk = entry - wick if side == "long" else wick - entry
    if risk <= 0:
        raise ValueError("The executed entry is on the wrong side of the sweep wick.")
    target = entry + 3 * risk if side == "long" else entry - 3 * risk
    rounding = ROUND_CEILING if side == "long" else ROUND_FLOOR
    target = (target / tick).to_integral_value(rounding=rounding) * tick
    if target <= 0:
        raise ValueError("The 3R target is outside the instrument's positive price range.")
    return wick, target


def exit_touch(side, bar_open, high, low, stop, target):
    """Resolve LAST-price triggers in a closed bar. Its opening print precedes the two extremes."""
    if side == "long":
        if bar_open <= stop:
            return "stop_loss", bar_open
        if bar_open >= target:
            return "take_profit", bar_open
        stop_hit, target_hit = low <= stop, high >= target
    elif side == "short":
        if bar_open >= stop:
            return "stop_loss", bar_open
        if bar_open <= target:
            return "take_profit", bar_open
        stop_hit, target_hit = high >= stop, low <= target
    else:
        raise ValueError("Unknown bracket side.")
    if stop_hit:
        return "stop_loss", stop
    if target_hit:
        return "take_profit", target
    return None


def paper_levels(side, entry, wick, tick, multiple=3):
    """Return fixed (stop, target) in tick units, rounding a fractional target away from entry."""
    entry, wick, tick = (Decimal(str(x)) for x in (entry, wick, tick))
    if (side not in ("long", "short") or not all(x.is_finite() and x > 0 for x in (entry, wick, tick))
            or wick % tick != 0):
        raise ValueError("Invalid sweep bracket side, price or tick.")
    risk = entry - wick if side == "long" else wick - entry
    if risk <= 0:
        raise ValueError("The executed entry is on the wrong side of the sweep wick.")
    multiple = Decimal(str(multiple))
    if not multiple.is_finite() or multiple <= 0:
        raise ValueError("Expected a positive reward multiple.")
    target = entry + multiple * risk if side == "long" else entry - multiple * risk
    rounding = ROUND_CEILING if side == "long" else ROUND_FLOOR
    target = (target / tick).to_integral_value(rounding=rounding) * tick
    if target <= 0:
        raise ValueError("The target is outside the instrument's positive price range.")
    return wick, target
