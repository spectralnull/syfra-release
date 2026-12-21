"""BingX Monitor protection priced before submission and from reconciled fills."""
from decimal import ROUND_CEILING, ROUND_FLOOR

from .store import ExecutionError, money


WORKER_CAPABILITY = "bingx_protection_worker"


def _distance(rule, entry_price, atr, leverage):
    multiple = money(rule["multiple"], positive=True)
    if rule["mode"] == "atr":
        return multiple * money(atr, positive=True)
    # Gross directional ROI on initial margin, expressed as a percentage.
    return entry_price * multiple / (100 * money(leverage, positive=True))


def stop_price(config, reference, wick, atr, leverage, tick, buying):
    rule = config["stop"]
    if rule["mode"] == "sweep":
        stop = money(wick, positive=True)
    else:
        if rule["mode"] == "rr":
            distance = _distance(config["target"], reference, atr, leverage) / money(rule["multiple"], positive=True)
        else:
            distance = _distance(rule, reference, atr, leverage)
        stop = reference - distance if buying else reference + distance
    # Tighten toward the entry when aligning to the execution venue's tick.
    rounding = ROUND_CEILING if buying else ROUND_FLOOR
    return (stop / tick).to_integral_value(rounding=rounding) * tick


def target_price(rule, entry, stop, atr, leverage, tick, buying):
    risk = entry - stop if buying else stop - entry
    if stop <= 0 or risk <= 0:
        raise ExecutionError("Stop da BingX inválido para o preço de entrada.")
    distance = (risk * money(rule["multiple"], positive=True) if rule["mode"] == "rr"
                else _distance(rule, entry, atr, leverage))
    target = entry + distance if buying else entry - distance
    rounding = ROUND_CEILING if buying else ROUND_FLOOR
    target = (target / tick).to_integral_value(rounding=rounding) * tick
    if target <= 0:
        raise ExecutionError("Alvo da BingX abaixo do tick mínimo.")
    if (target <= entry if buying else target >= entry):
        raise ExecutionError("Alvo da BingX deve ficar além do preço de entrada.")
    return target


def entry_context(db, entry):
    row = db.execute("SELECT atr,leverage FROM bingx_monitor_protection WHERE entry=?", (entry,)).fetchone()
    if row is None:
        raise ExecutionError("Faltam os parâmetros de proteção registrados na entrada BingX.", 409)
    return row["atr"], money(row["leverage"], positive=True)


def uses_roi(config):
    return any(config[leg]["mode"] == "roi" for leg in ("stop", "target"))
