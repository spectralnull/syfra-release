"""Closed LAST 15m veto. Never infer a tick from a binary floating-point price."""

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from research_profile import PRESET, V6_PRESET

STEP = 900_000
SIDES = ("long", "short")
CONFIG = dict(
    rule_id=V6_PRESET,
    base=PRESET,
    variant="A",
    timeframe="15m",
    veto="opposing_body_and_adverse_half_in_ticks",
    version=1,
)
TELEMETRY = (
    "overshoot_atr",
    "cluster_distance_atr",
    "approach_rate_atr_per_bar",
    "cluster_observed_age_seconds",
    "cluster_width",
    "atr_ref",
    "atr_end_ms",
    "eps_pen",
    "eps_reclaim",
    "first_touch_ms",
)


def exact(value, reason):
    if isinstance(value, (float, bool)) or value is None:
        raise ValueError(reason)
    try:
        number = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(reason) from None
    if not number.is_finite() or number <= 0:
        raise ValueError(reason)
    return number


def ticks(ohlc, tick):
    tn, td = exact(tick, "tick_unavailable").as_integer_ratio()
    result = []
    if not isinstance(ohlc, (tuple, list)) or len(ohlc) != 4:
        raise ValueError("invalid_ohlc")
    for price in ohlc:
        pn, pd = exact(price, "invalid_ohlc").as_integer_ratio()
        n, rem = divmod(pn * td, pd * tn)
        if rem:
            raise ValueError("off_tick_grid")
        result.append(n)
    o, h, l, c = result
    if not l <= min(o, c) <= max(o, c) <= h:
        raise ValueError("invalid_ohlc")
    return tuple(result)


def keep(side, values):
    o, h, l, c = values
    if side == "long":
        return c >= o or 2 * c >= h + l
    if side == "short":
        return c <= o or 2 * c <= h + l
    raise ValueError("invalid_side")


def event_key(symbol, opened, side):
    # One eligible decision per contract, interval and side, even on tied zones.
    return f"bybit:LAST:{symbol}:15m:{opened}:{side}"


def telemetry(side, values, event, zone, tick):
    data = {k: str(event[k]) if isinstance(event.get(k), Decimal) else event.get(k) for k in TELEMETRY}
    missing = {}
    if values:
        o, h, l, c = values
        wick = min(o, c) - l if side == "long" else h - max(o, c)
        if h > l:
            data.update(close_location=(c - l) / (h - l), wick_fraction=wick / (h - l))
        else:
            missing["close_location"] = missing["wick_fraction"] = "zero_range"
        try:
            atr = exact(data["atr_ref"], "atr_unavailable")
            price = Decimal(tick) * c
            recovery = price - Decimal(zone["upper"]) if side == "long" else Decimal(zone["lower"]) - price
            data["recovery_atr"] = str(recovery / atr)
        except (ValueError, KeyError, ArithmeticError, TypeError):
            missing["recovery_atr"] = "atr_or_edge_unavailable"
    for k in ("close_location", "wick_fraction", "recovery_atr"):
        data.setdefault(k, None)
    data["missing"] = {k: missing.get(k, "unavailable") for k, v in data.items() if v is None}
    return data


def project(pair, *, symbol, opened, ohlc, tick, events=(), memory=None):
    """Intersect the final v5 pair once, before any optional execution/exit logic."""
    from quantinsight.structure_flow.common import canonical_hash

    values, issue = None, None
    try:
        values = ticks(ohlc, tick)
    except ValueError as exc:
        issue = str(exc)
    result = {}
    for side, base in pair.items():
        zones = base.features.get("wick_clusters", [])
        passed = base.outcome == "PASS"
        if base.outcome == "UNAVAILABLE" or issue:
            status, reasons, label = "UNAVAILABLE", ((issue,) if issue else base.reasons), "unavailable"
        elif not passed:
            status, reasons, label = "FAIL", base.reasons, "ineligible"
        elif not keep(side, values):
            status, reasons, label = "FAIL", ("directional_veto",), "vetoed"
        else:
            status, reasons, label = "PASS", (), "preserved"
        key = event_key(symbol, opened, side)
        audit = dict(
            event_id=key,
            base_rule=PRESET,
            base_id=base.decision_id,
            symbol=symbol,
            side=side,
            timeframe="15m",
            open_ms=opened,
            close_utc=datetime.fromtimestamp((opened + STEP) / 1000, timezone.utc).isoformat(),
            v5=passed,
            v5_outcome=base.outcome,
            v5_reasons=list(base.reasons),
            v6a=status == "PASS",
            classification=label,
            veto=label == "vetoed",
            valid=status != "UNAVAILABLE",
            reasons=list(reasons),
            tick_size=str(tick) if tick is not None else None,
            ohlc_ticks=values,
            zone_ids=[z["cluster_id"] for z in zones],
        )
        if zones:
            by_zone = {
                e.values["cluster_id"]: e
                for e in events
                if e.kind == "SWEEP_CONFIRMED" and e.event_id in base.evidence_ids
            }
            observations = []
            for zone in zones:
                event = by_zone.get(zone["cluster_id"])
                info = telemetry(side, values, event.values if event else {}, zone, tick)
                observations.append(
                    dict(zone_id=zone["cluster_id"], source_id=event.event_id if event else None, **info)
                )
            audit["observations"] = observations
            if memory is not None:
                audit["memory"] = memory.observe(side, observations[0]["atr_ref"])
        if events:
            direction = "UP" if side == "long" else "DOWN"
            audit["detected"] = [
                {"source_id": e.event_id, "zone_id": e.values.get("cluster_id")}
                for e in events
                if e.kind == "SWEEP_CONFIRMED" and e.values.get("reclaim_direction") == direction
            ]
        signature = canonical_hash((CONFIG, base.decision_id, key, values, str(tick), status, reasons))
        result[side] = replace(
            base,
            outcome=status,
            reasons=reasons,
            decision_id=signature,
            features={**base.features, "sweep_v6": audit},
        )
    return result


# Bybit USDT perpetual changes. A pinned catalogue is still required. Never
# estimate tick size from the decimal scale of the kline or round an old fill.
TICK_SOURCE = "https://announcements.bybit.com/en/article/change-tick-size-for-usdt-perpetual-contract-nov-20-2026--art2a243e629ca8/"
CHANGE = int(datetime(2026, 11, 20, 7, 30, tzinfo=timezone.utc).timestamp() * 1000)
CHANGES = {
    code + "USDT": (Decimal(old), Decimal(new))
    for old, new, codes in [
        (".001", ".0001", "RIVER"),
        (".0001", ".00001", "1000000MOG KGEN CFG PRL CYS UAI APR AXIS DATA 1000TOSHI STONK"),
        (".00001", ".000001", "ESPORTS HUMA BILL ROBO US PLAYSOUT LRC CP 10000NEX"),
        (".0001", ".001", "FOLKS FLUID CVX ORCA LPT"),
        (".00001", ".0001", "BR BTW LIGHT GRVT OPG SOMI ARK DIA RED ALICE"),
    ]
    for code in codes.split()
}


def event_tick(symbol, opened, catalogue_tick):
    change = CHANGES.get(symbol)
    if change and opened < CHANGE:
        try:
            if exact(catalogue_tick, "tick_unavailable") == change[1]:
                return change[0]
        except ValueError:
            return None
    return catalogue_tick


def rule_hash():
    from quantinsight.structure_flow.common import canonical_hash
    from strategy_rules import RULE_HASH

    return canonical_hash((RULE_HASH, CONFIG, CHANGE, CHANGES))


def column(side):
    if side not in SIDES:
        raise ValueError("invalid side")
    return "zustmme_pivot_sweep_v6a_" + side


def register():
    from quantinsight.structure_flow.algomaker import _column_reader, _register_specs

    _register_specs(
        [(column(s).upper(), _column_reader(column(s), rule_hash()), []) for s in SIDES],
        "QuantInsight V6-A directional veto after v5 eligibility",
    )


def strategy(symbol, hold, nominal):
    from factory.candidates import sweep_risk
    from mm_engine.strategy.ast import IndicatorDecl, StrategyDef, all_of, cmp_gt, const, ref

    register()

    def entry(side):
        return all_of(*(cmp_gt(ref(column(side), k), const(0.5)) for k in ("valid", "value")))

    label = "3r" if hold is None else f"t{hold}"
    return StrategyDef(
        name=f"{symbol}:wick_sweep_v6a_{label}",
        long_only=False,
        indicators=[IndicatorDecl(id=column(s), code=column(s).upper()) for s in SIDES],
        entry_long=entry("long"),
        entry_short=entry("short"),
        risk=sweep_risk(nominal, hold),
    )
