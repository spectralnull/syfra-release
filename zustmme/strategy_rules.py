"""Point-in-time entry policy shared by the native Factory evaluator and the paper process."""
from dataclasses import dataclass
from decimal import Decimal

from research_profile import TIMEFRAME_MINUTES

from quantinsight.structure_flow.common import canonical_hash

RULE_ID = "zustmme.bybit.pivot_sweep.v5"
SOURCE = "quantinsight.structure_flow/pivot_wick_sweep"
ZONE_SOURCE = "pivot_proxy"
RULE_CONFIG = {
    "rule_id": RULE_ID, "sweep_minutes": 15,
    "zone_sources": {"all": ZONE_SOURCE}, "price_basis": "LAST",
    "pivot_priority": ["most_overlapping_confirmed_pivots", "nearest_to_open"],
    "trigger": "single_bar_wick_traversal_and_reclaim",
    "decision_delay_ms": 30_000, "ttl_ms": 60_000,
}
RULE_DESCRIPTION = (
    "Liquidity Sweep da QuantInsight em candles de 15m do último preço negociado (LAST). "
    "Em cada lado, prioriza a zona com mais pivôs confirmados sobrepostos e desempata pela "
    "distância à abertura. Para compra, o pavio atravessa a zona inferior e o corpo retorna "
    "acima dela. Para venda, o pavio atravessa a zona superior e o corpo retorna abaixo dela. "
    "O prazo após o fechamento segue o perfil da campanha."
)
STEP = 900_000
RULE_HASH = canonical_hash(RULE_CONFIG)
SIDES = ("long", "short")


@dataclass(frozen=True)
class Decision:
    outcome: str
    reasons: tuple
    decision_id: str
    available_at_ms: int
    valid_until_ms: int
    evidence_ids: tuple
    features: dict


def rule_config(minutes):
    if type(minutes) is not int or minutes not in TIMEFRAME_MINUTES.values():
        raise ValueError("Unsupported sweep timeframe")
    return {**RULE_CONFIG, "sweep_minutes": minutes}


def rule_hash(minutes):
    return RULE_HASH if minutes == 15 else canonical_hash(rule_config(minutes))


def column(side, minutes=15):
    if side not in SIDES:
        raise ValueError(f"invalid side {side}")
    return ("zustmme_pivot_sweep_v5_" if minutes == 15 else f"zustmme_pivot_sweep_v5_{minutes}m_") + side


def register_entry_filters(minutes=15):
    from quantinsight.structure_flow.algomaker import _column_reader, _register_specs
    config_hash = rule_hash(minutes)
    names = [column(s, minutes) for s in SIDES]
    _register_specs([(name.upper(), _column_reader(name, config_hash), []) for name in names],
                    "QuantInsight liquidity sweep and wick rejection of confirmed native price pivots")


def bind_entries(strategy, minutes=15):
    from mm_engine.strategy.ast import IndicatorDecl, all_of, cmp_gt, const, ref
    register_entry_filters(minutes)
    pairs = [(attr, column(side, minutes)) for attr, side in
             (("entry", "long"), ("entry_long", "long"), ("entry_short", "short"))
             if getattr(strategy, attr) is not None]
    names = sorted({name for _, name in pairs})
    if not names or any(item.id in names for item in strategy.indicators):
        raise ValueError("an unbound strategy with existing entries is required")
    changes = {"indicators": [*strategy.indicators, *(IndicatorDecl(id=n, code=n.upper()) for n in names)]}
    for attr, name in pairs:
        changes[attr] = all_of(getattr(strategy, attr), cmp_gt(ref(name, "valid"), const(.5)),
                               cmp_gt(ref(name, "value"), const(.5)))
    return strategy.model_copy(update=changes)


# Both live and historical evaluation use the same finite seed for recursive indicators.
NATIVE_HISTORY_BARS = 384


class NativeHistoryUnavailable(ValueError):
    pass


def _required_inputs(node, lag=0):
    """Indicator/series operands used by this closed-bar decision and its crossings."""
    kind = node["kind"]
    if kind in ("series", "ref"):
        yield node, lag + node.get("shift", 0)
    elif kind in ("crossover", "crossunder"):
        for child in (node["left"], node["right"]):
            yield from _required_inputs(child, lag)
            yield from _required_inputs(child, lag + 1)
    else:
        for value in node.values():
            if isinstance(value, dict) and "kind" in value:
                yield from _required_inputs(value, lag)
            elif isinstance(value, list):
                for child in value:
                    if isinstance(child, dict) and "kind" in child:
                        yield from _required_inputs(child, lag)


def native_confirmation(strategy, frame):
    """Evaluate a bound native candidate on the last 384 consecutive closed 15m bars."""
    from mm_engine.strategy.evaluator import compute_indicators, evaluate
    from mm_engine.strategy.poda import decls_usadas
    import numpy as np

    frame = frame.tail(NATIVE_HISTORY_BARS).reset_index(drop=True)
    if (len(frame) != NATIVE_HISTORY_BARS or not frame.timestamp.diff().iloc[1:].eq(STEP).all()
            or not np.isfinite(frame[["open", "high", "low", "close", "volume"]].to_numpy()).all()):
        raise NativeHistoryUnavailable("native_indicator_history_unavailable")
    register_entry_filters()
    indicators = compute_indicators(frame, decls_usadas(strategy))
    flags = []
    for side in SIDES:
        col = column(side)
        node = getattr(strategy, "entry_" + side)
        if node is None or not frame[col + "_valid"].iloc[-1] or frame[col].iloc[-1] != 1:
            flags.append(False)
            continue
        for operand, lag in _required_inputs(node.model_dump()):
            series = (frame[operand["field"]] if operand["kind"] == "series" else
                      indicators[operand["id"]][operand["output"]])
            if not 0 <= lag < len(series) or not np.isfinite(series.iloc[-1-lag]):
                raise NativeHistoryUnavailable("native_indicator_history_unavailable")
        result = evaluate(node, frame, indicators).iloc[-1]
        if not np.isfinite(result):
            raise NativeHistoryUnavailable("native_indicator_history_unavailable")
        flags.append(bool(result))
    return tuple(flags)


def required_source(symbol):
    return ZONE_SOURCE


def _ranked_zones(frame, opened, side, start, end):
    source_side = "pivot_low" if side == "long" else "pivot_high"
    candidates = {}
    for z in frame.clusters:
        if (z.source_type != "pivot" or z.source_side != source_side
                or z.available_at_ms > start or z.valid_until_ms < end):
            continue
        gap = opened - z.upper if side == "long" else z.lower - opened
        if gap > 0:
            candidates[z.cluster_id] = z, gap
    ranked = {}
    for cid, (zone, gap) in candidates.items():
        item = {"cluster_id": cid, "lower": str(zone.lower), "upper": str(zone.upper),
                "distance_from_open": str(gap)}
        overlap = sum(other.lower <= zone.upper and other.upper >= zone.lower for other, _ in candidates.values())
        rank = (-overlap, gap)
        item["overlapping_pivots"] = overlap
        ranked[cid] = rank, item
    best = min((rank for rank, _ in ranked.values()), default=None)
    return {cid: item for cid, (rank, item) in ranked.items() if rank == best}


def _wick(event, close, zones, start, end):
    v = event.values
    if (event.kind != "SWEEP_CONFIRMED" or v["source_type"] != zones.source_type
            or event.confirmed_at_ms != end or v["breach_bar_start_ms"] != start):
        return None
    op, hi, lo, cl = [Decimal(str(v["candle_" + k])) for k in ("open", "high", "low", "close")]
    lower, upper = Decimal(str(v["lower"])), Decimal(str(v["upper"]))
    if cl != close:
        raise ValueError("OHLC close differs from QuantInsight event")
    if v["reclaim_direction"] == "UP" and lo < lower and min(op, cl) > upper:
        side = "long"
    elif v["reclaim_direction"] == "DOWN" and hi > upper and max(op, cl) < lower:
        side = "short"
    else:
        return None
    selected = _ranked_zones(zones, op, side, start, end).get(v["cluster_id"])
    if selected and Decimal(selected["lower"]) == lower and Decimal(selected["upper"]) == upper:
        return side, selected
    return None


def evaluate_pair(tape, *, end_ms, decision_ms, close, perspective, entry_window_seconds=None):
    minutes = tape.sweep_minutes
    config_hash = rule_hash(minutes)
    step = minutes * 60_000
    if end_ms % step or decision_ms < end_ms or perspective not in ("as_known", "reconciled"):
        raise ValueError("invalid sweep decision boundary or perspective")
    close = Decimal(str(close))
    if not close.is_finite() or close <= 0:
        raise ValueError("invalid decision price")
    start = end_ms - step
    source = required_source(tape.book.symbol)
    missing, ids = [], []
    delay = RULE_CONFIG["decision_delay_ms"] if entry_window_seconds is None else 1000 * entry_window_seconds
    deadline = end_ms + delay
    if decision_ms > deadline:
        missing.append("decision_deadline_missed")
    cut = tape.cutoff(decision_ms, perspective=perspective)
    zones = None
    zone_ready = False
    sweep = tape.latest("sweep", end_ms, cut)
    meta = tape.zone_source_at(start, tape.cutoff(start, perspective=perspective))
    if (meta and meta["source_type"] == "pivot" and meta["price_basis"] == "LAST" and meta["status"] == "valid"
            and meta["valid_until_ms"] is not None and meta["valid_until_ms"] >= end_ms):
        zone_ready = True
        if meta.get("snapshot_id"):
            ids.append(meta["snapshot_id"])
        if sweep and any(event.kind == "SWEEP_CONFIRMED" for event in sweep.events):
            zones = tape.zone_version(meta["effective_ms"], meta["revision"])
    else:
        missing.append("opening_pivot_zones_unavailable")

    if zones is not None:
        ids.append(zones.evidence_id)
    diagnostics = None
    if sweep is None:
        missing.append("sweep_frame_missing")
    elif sweep.bar_end_ms != end_ms:
        missing.append("sweep_frame_wrong_close")
    elif sweep.available_at_ms > decision_ms:
        missing.append("sweep_frame_published_late")
    else:
        ids.extend(sweep.evidence_ids)
        source_status = sweep.features.get("source_status")
        search_status = sweep.features.get("search_status")
        if sweep.status != "VALID" or source_status != "VALID" or search_status != "VALID":
            fallback = "sweep_search_incomplete" if source_status == "VALID" else "sweep_context_unavailable"
            missing.extend(sweep.reasons or (fallback,))
            diagnostics = {"status": sweep.status, "source_status": source_status, "search_status": search_status,
                           "bar_end_ms": sweep.bar_end_ms, "published_ms": sweep.available_at_ms}
    hits = {side: [] for side in SIDES}
    if not missing:
        for event in sweep.events:
            if event.kind == "SWEEP_CONFIRMED" and event.available_at_ms <= decision_ms:
                hit = _wick(event, close, zones, start, end_ms)
                if hit:
                    side, info = hit
                    hits[side].append((event.event_id, info))
    outputs = {}
    for side, active in hits.items():
        features = {"required_zone_source": source, "zone_source": source if zone_ready else "unavailable",
                    "price_basis": "LAST",
                    "wick_clusters": [item for _, item in active]}
        if diagnostics is not None:
            features["sweep_frame"] = diagnostics
        if missing:
            status, reasons = "UNAVAILABLE", tuple(dict.fromkeys(missing))
        elif all(hits.values()):
            status, reasons = "FAIL", ("opposing_wick_rejections",)
        elif not active:
            status, reasons = "FAIL", ("no_ranked_wick_rejection",)
        else:
            status, reasons = "PASS", ()
        evidence = tuple(dict.fromkeys([*ids, *(event for event, _ in active)]))
        signature_rule = config_hash if entry_window_seconds is None else (config_hash, entry_window_seconds)
        signature = canonical_hash((signature_rule, tape.book.book, perspective, cut.digest, end_ms, decision_ms,
                                    str(close), side, status, reasons, evidence, features))
        # Explicit campaign deadlines are inclusive at millisecond precision.
        expiry = deadline + 1 if entry_window_seconds is not None else decision_ms + RULE_CONFIG["ttl_ms"]
        outputs[side] = Decision(status, reasons, signature, decision_ms, expiry,
                                 evidence, features)
    return outputs
