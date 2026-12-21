"""Round down once, after reserving both initial margin and the opening fee."""
from decimal import Decimal, ROUND_FLOOR


def affordable_quantity(budget, price, step, leverage, fee_rate, *, nominal_limit=None):
    leverage = Decimal(str(leverage))
    if min(leverage, price, step) <= 0 or fee_rate < 0:
        raise ValueError("invalid_position_terms")
    cost = price * (1 / leverage + fee_rate)
    qty = max(Decimal(0), budget) / cost
    if nominal_limit is not None:
        qty = min(qty, nominal_limit / price)
    return (qty / step).to_integral_value(rounding=ROUND_FLOOR) * step
