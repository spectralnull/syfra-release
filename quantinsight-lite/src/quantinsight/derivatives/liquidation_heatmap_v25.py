"""Versioned sparse, conserved liquidation-price measure; no I/O or calibrated claims.

V2 remains a frozen challenger. Existing OI is unresolved legacy stock, never
placed at today's price. Only observed positive delta-OI creates localized mass.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
from time import perf_counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Mapping

from quantinsight.market_data.normalizers import normalize_timestamp

from .liquidation_heatmap_v2 import CohortConfig, isolated_liquidation_price

VERSION = "estimated_liquidation_density.v2.5"
BYBIT_VERSION = "estimated_liquidation_density.v2.5.bybit_linear_neutral.v1"
STEP_MS = 900_000
MAX_SOURCE_ROWS = 10_000
SIDES = ("long", "short")
RETIREMENTS = (
    "closed",
    "decayed",
    "mark_crossed",
    "censored",
    "numerical_retired",
    "unprojectable",
)


@dataclass(frozen=True)
class RasterConfig:
    bins: int = 64
    columns: int = 96

    def __post_init__(self):
        if type(self.bins) is not int or not 16 <= self.bins <= 512:
            raise ValueError("raster bins must be 16..512")
        if type(self.columns) is not int or not 4 <= self.columns <= 672:
            raise ValueError("raster columns must be 4..672")


def _parse_iso_utc(value: str) -> datetime:
    return normalize_timestamp(datetime.fromisoformat(value.replace("Z", "+00:00")))


def _ms(value: str) -> int:
    return int(_parse_iso_utc(value).timestamp() * 1000)


def _iso(value):
    return datetime.fromtimestamp(value / 1000, UTC).isoformat()


def _number(value, positive=False):
    value = float(value)
    if (
        not math.isfinite(value)
        or value < 0
        or value > 1e30
        or (positive and value == 0)
    ):
        raise ValueError("invalid observation")
    return value


def normalize_sources(raw: Mapping, symbol: str, now_ms: int, *, include_vwap=False):
    """Canonical interval identity: OI end, taker start, klines open/close.

    Source observation timestamps remain available separately. An exact OI wall
    boundary belongs to the interval just ended, not the next interval.
    """
    bars, marks, oi, flow = {}, {}, {}, {}
    for field, target in (("klines", bars), ("mark_price_klines", marks)):
        for row in list(raw.get(field) or ())[-MAX_SOURCE_ROWS:]:
            try:
                start, end = int(row[0]), int(row[6])
                if (
                    start < 0
                    or start % STEP_MS
                    or end != start + STEP_MS - 1
                    or end >= now_ms
                ):
                    continue
                o, h, low, c = [_number(row[i], True) for i in (1, 2, 3, 4)]
                if not low <= min(o, c) <= max(o, c) <= h:
                    continue
                target[start] = {
                    "open": o,
                    "high": h,
                    "low": low,
                    "close": c,
                    "volume": _number(row[5]),
                    "trade_count": int(row[8]) if len(row) > 8 else None,
                }
                if include_vwap and field == "klines":
                    volume = target[start]["volume"]
                    try:
                        quote = _number(row[7], positive=True)
                        vwap = quote / volume if volume else None
                    except (ValueError, TypeError, IndexError):
                        vwap = None
                    target[start]["vwap"] = vwap if vwap is not None and low <= vwap <= h else None
            except (ValueError, TypeError, IndexError, OverflowError):
                continue
    for row in list(raw.get("oi_hist") or ())[-MAX_SOURCE_ROWS:]:
        try:
            t = int(row.get("timestamp", row.get("time")))
            if row.get("symbol", symbol) != symbol or not 0 < t <= now_ms:
                continue
            opened = (t - 1) // STEP_MS * STEP_MS
            if opened + STEP_MS > now_ms:
                continue
            point = {
                "value": _number(row.get("sumOpenInterest", row.get("oi"))),
                "observed_at": t,
                "semantic_time": "period_end",
            }
            if opened not in oi or t >= oi[opened]["observed_at"]:
                oi[opened] = point
        except (ValueError, TypeError, AttributeError, OverflowError):
            continue
    for row in list(raw.get("taker_flow_hist") or ())[-MAX_SOURCE_ROWS:]:
        try:
            t = int(row.get("timestamp", row.get("time")))
            opened = t // STEP_MS * STEP_MS
            if t < 0 or opened + STEP_MS > now_ms:
                continue
            buy = _number(row.get("buy", row.get("buyVol")))
            sell = _number(row.get("sell", row.get("sellVol")))
            flow[opened] = (buy - sell) / (buy + sell) if buy + sell else 0.0
        except (ValueError, TypeError, AttributeError, OverflowError):
            continue
    return bars, marks, oi, flow


def _active(state):
    return state["unresolved"] + math.fsum(a[2] for a in state["atoms"])


def _retire(state, fraction, reason):
    fraction = min(1.0, max(0.0, fraction))
    removed = _active(state) * fraction
    state["unresolved"] *= 1 - fraction
    for atom in state["atoms"]:
        atom[2] *= 1 - fraction
    if fraction == 1:
        state["atoms"] = []
    state["ledger"][reason] += removed


def _cross(state, low, high):
    surviving, removed = [], []
    for atom in state["atoms"]:
        if (atom[0] == "long" and atom[1] >= low) or (
            atom[0] == "short" and atom[1] <= high
        ):
            removed.append(atom[2])
        else:
            surviving.append(atom)
    state["atoms"] = surviving
    amount = math.fsum(removed)
    state["ledger"]["mark_crossed"] += amount
    return amount


def _smoothed_distance_points(config, side):
    """Preserve the discrete weights in neighboring intervals of distance."""
    weights = {}
    missing = 0.0
    total = math.fsum(config.leverage_weights)
    for leverage, weight in zip(config.leverage, config.leverage_weights):
        for multiplier, spread in ((0.9, 0.25), (1, 0.5), (1.1, 0.25)):
            level = isolated_liquidation_price(1.0, min(125, leverage * multiplier), side, config)
            fraction = weight / total * spread
            if level is None:
                missing += fraction
            else:
                distance = abs(level - 1)
                weights[distance] = weights.get(distance, 0.0) + fraction
    distances = sorted(weights)
    if len(distances) <= 1:
        return list(weights.items()), missing
    edges = [distances[0]]
    edges.extend((lo + hi) / 2 for lo, hi in zip(distances, distances[1:]))
    edges.append(distances[-1])
    points = [
        (lo + (hi - lo) * fraction, weights[distance] / 3)
        for distance, lo, hi in zip(distances, edges, edges[1:])
        for fraction in (1 / 6, 1 / 2, 5 / 6)
    ]
    return points, missing


def _birth(state, amount, entry, share, config, distances=None):
    state["ledger"]["added"] += amount
    atoms = {(a[0], a[1]): a[2] for a in state["atoms"]}
    for side, weight in (("long", share), ("short", 1 - share)):
        for offset, ew in ((-1, 0.25), (0, 0.5), (1, 0.25)):
            if distances is not None:
                points, missing = distances[side]
                state["ledger"]["unprojectable"] += amount * weight * ew * missing
                for distance, fraction in points:
                    level = entry * (1 + offset * config.entry_spread) * (
                        1 - distance if side == "long" else 1 + distance
                    )
                    atoms[(side, level)] = atoms.get((side, level), 0.0) + amount * weight * ew * fraction
                continue
            for leverage, lw in zip(config.leverage, config.leverage_weights):
                for multiplier, mw in ((0.9, 0.25), (1, 0.5), (1.1, 0.25)):
                    level = isolated_liquidation_price(
                        entry * (1 + offset * config.entry_spread),
                        min(125, leverage * multiplier),
                        side,
                        config,
                    )
                    quantity = (
                        amount
                        * weight
                        * ew
                        * lw
                        / math.fsum(config.leverage_weights)
                        * mw
                    )
                    if level is None:
                        state["ledger"]["unprojectable"] += quantity
                    else:
                        atoms[(side, level)] = atoms.get((side, level), 0.0) + quantity
    state["atoms"] = [
        [side, price, quantity]
        for (side, price), quantity in sorted(atoms.items())
        if quantity > 0
    ]
    state["birth_events"] += 1


def _new(symbol, fingerprint, venue="binance", version=VERSION):
    return {
        "version": version,
        "symbol": symbol,
        "venue": venue,
        "product": "perpetuals",
        "fingerprint": fingerprint,
        "last_processed": None,
        "last_oi": None,
        "last_oi_time": None,
        "needs_baseline": False,
        "seeded": False,
        "unresolved": 0.0,
        "atoms": [],
        "history": [],
        "birth_events": 0,
        "gap_count": 0,
        "grid_epoch": 0,
        "price_min": None,
        "price_max": None,
        "grid_bins": None,
        "reference": 0.0,
        "scale_revision": 0,
        "scale_changed_at": None,
        "ledger": {
            k: 0.0 for k in ("seeded", "added", *RETIREMENTS, "capacity_retired")
        },
    }


def rasterize_measure(atoms, minimum: float, maximum: float, bins: int) -> dict:
    """Presentation-only projection; changing resolution cannot retire atoms."""
    if not 0 < minimum < maximum or type(bins) is not int or not 16 <= bins <= 512:
        raise ValueError("invalid raster grid")
    densities = {s: [0.0] * bins for s in SIDES}
    width = (maximum - minimum) / bins
    for side, price, quantity in atoms:
        index = math.floor((price - minimum) / width)
        if 0 <= index < bins:
            densities[side][index] += quantity
    return densities


def _restore(previous, symbol, fingerprint, now_ms, *, venue="binance", version=VERSION):
    if previous is None:
        return _new(symbol, fingerprint, venue, version), False
    try:
        state = copy.deepcopy(dict(previous))
        if not _new(symbol, fingerprint, venue, version).keys() <= state.keys() or any(
            state[k] != v
            for k, v in (
                ("version", version),
                ("symbol", symbol),
                ("venue", venue),
                ("product", "perpetuals"),
                ("fingerprint", fingerprint),
            )
        ):
            raise ValueError("checkpoint version/configuration mismatch")
        if len(state["history"]) > 672:
            raise ValueError("invalid history")
        cursor = state["last_processed"]
        if cursor is not None and (
            type(cursor) is not int
            or cursor >= now_ms
            or cursor % STEP_MS != STEP_MS - 1
        ):
            raise ValueError("invalid cursor")
        if state["history"] and state["history"][-1]["time"] != cursor:
            raise ValueError("history/cursor mismatch")
        if state["last_oi"] is not None:
            _number(state["last_oi"])
            if (
                type(state["last_oi_time"]) is not int
                or cursor is None
                or not 0 <= state["last_oi_time"] <= cursor + 1
            ):
                raise ValueError("invalid checkpoint OI clock")
        times = [r["time"] for r in state["history"]]
        if times != sorted(set(times)) or any(t > cursor for t in times):
            raise ValueError("invalid historical order")
        keys = set()
        for side, price, quantity in state["atoms"]:
            if side not in SIDES or (side, price) in keys:
                raise ValueError("invalid atom")
            keys.add((side, price))
            _number(price, True)
            _number(quantity, True)
        _number(state["unresolved"])
        if state["atoms"] and (
            state["price_min"] is None
            or not 0 < state["price_min"] < state["price_max"]
        ):
            raise ValueError("invalid checkpoint grid")
        for v in state["ledger"].values():
            _number(v)
        for row in state["history"]:
            if row["price_min"] is not None:
                if (
                    not 0 < row["price_min"] < row["price_max"]
                    or not 16 <= row["price_bins"] <= 512
                ):
                    raise ValueError("invalid historical grid")
            for side in SIDES:
                values = row[side + "_raw"]
                if values is not None:
                    if len(values) != row["price_bins"]:
                        raise ValueError("invalid raster")
                    for value in values:
                        _number(value)
        incoming = state["ledger"]["seeded"] + state["ledger"]["added"]
        retired = math.fsum(
            v for k, v in state["ledger"].items() if k not in ("seeded", "added")
        )
        if not math.isclose(
            incoming, retired + _active(state), rel_tol=1e-9, abs_tol=1e-8
        ):
            raise ValueError("checkpoint conservation")
        return state, False
    except (KeyError, TypeError, ValueError, OverflowError):
        return _new(symbol, fingerprint, venue, version), True


def build_sparse_liquidation_heatmap(
    raw: Mapping[str, Any],
    *,
    asset: str,
    symbol: str,
    now: datetime,
    previous_state: Mapping | None = None,
    config: CohortConfig | None = None,
    raster: RasterConfig | None = None,
    timings: dict | None = None,
    _entry_vwap: bool = False,
    _smooth_distance: bool = False,
) -> dict:
    if (
        symbol != f"{asset}USDT"
        or raw.get("symbol", symbol) != symbol
        or raw.get("interval", "15m") != "15m"
    ):
        raise ValueError("matching Binance USDT perpetual 15m inputs required")
    now = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    now_ms = int(now.timestamp() * 1000)
    started = perf_counter() if timings is not None else None
    sources = normalize_sources(raw, symbol, now_ms, include_vwap=_entry_vwap)
    if started is not None:
        timings["normalization_ms"] = (perf_counter() - started) * 1000
    return _build_sparse_from_sources(
        sources, asset=asset, symbol=symbol, now=now, previous_state=previous_state,
        config=config or CohortConfig(), raster=raster or RasterConfig(),
        collection_failed=bool(raw.get("collection_failed")), entry_vwap=_entry_vwap,
        smooth_distance=_smooth_distance,
    )


def _build_sparse_from_sources(
    sources, *, asset, symbol, now, previous_state, config, raster,
    collection_failed=False, entry_vwap=False, smooth_distance=False,
    venue="binance", version=VERSION, venue_metadata_hash=None, price_tick=None,
):
    """Process normalized interval inputs. Venue and economics bind the checkpoint."""
    bars, marks, oi, flow = sources
    now_ms = int(now.timestamp() * 1000)
    fingerprint_parameters = asdict(config)
    if venue_metadata_hash is not None:
        fingerprint_parameters["venue_metadata_hash"] = venue_metadata_hash
    if entry_vwap:
        fingerprint_parameters["research_entry_center"] = "bar_vwap"
    if smooth_distance:
        fingerprint_parameters["research_distance_prior"] = "midpoint_intervals_midpoint_rule_3"
    fingerprint = hashlib.sha256(json.dumps(fingerprint_parameters, sort_keys=True).encode()).hexdigest()[:16]
    state, reset = _restore(previous_state, symbol, fingerprint, now_ms, venue=venue, version=version)
    distances = {side: _smoothed_distance_points(config, side) for side in SIDES} if smooth_distance else None
    complete = set(bars) & set(marks) & set(oi)
    if complete and not collection_failed:
        first, last = min(bars), max(complete)
        # Publication lag at the right edge is pending input, not an observed gap.
        # Proven zero-trade intervals can retain the prior stock explicitly.
        while (
            last + STEP_MS in bars
            and last + STEP_MS in marks
            and bars[last + STEP_MS]["volume"] == 0
            and bars[last + STEP_MS]["trade_count"] == 0
        ):
            last += STEP_MS
        start = (
            first if state["last_processed"] is None else state["last_processed"] + 1
        )
        if start < first:
            _retire(state, 1, "censored")
            state["needs_baseline"] = True
            state["gap_count"] += 1
            start = first
        if last - start > MAX_SOURCE_ROWS * STEP_MS:
            _retire(state, 1, "censored")
            state["needs_baseline"] = True
            state["gap_count"] += 1
            start = last - (MAX_SOURCE_ROWS - 1) * STEP_MS
        for opened in range(start, last + 1, STEP_MS):
            end = opened + STEP_MS - 1
            bar, mark, point = bars.get(opened), marks.get(opened), oi.get(opened)
            carried = False
            if (
                point is None
                and bar
                and bar["volume"] == 0
                and bar["trade_count"] == 0
                and state["last_oi"] is not None
                and not state["needs_baseline"]
            ):
                point = {
                    "value": state["last_oi"],
                    "observed_at": state["last_oi_time"],
                }
                carried = True
            row = {
                "time": end,
                "price": bar["close"] if bar else None,
                "ohlc": (
                    {k: bar[k] for k in ("open", "high", "low", "close")}
                    if bar
                    else None
                ),
                "mark_price": mark["close"] if mark else None,
                "oi_time": point["observed_at"] if point else None,
                "oi_policy": (
                    "proven_zero_trade_carry"
                    if carried
                    else "period_end" if point else "missing"
                ),
                "grid_epoch": state["grid_epoch"],
                "price_min": state["price_min"],
                "price_max": state["price_max"],
                "price_bins": raster.bins,
                "long_raw": None,
                "short_raw": None,
                "peak": 0.0,
            }
            if not bar or not mark or point is None:
                _retire(state, 1, "censored")
                state["needs_baseline"] = True
                state["gap_count"] += 1
            else:
                # Closed-bar range is a causal volatility proxy. A coarse tick
                # places a lower bound on price resolution for illiquid books.
                required_span = (max(price_tick * raster.bins, 2 * (bar["high"] - bar["low"]))
                                 if price_tick is not None else 0)
                if (
                    state["price_min"] is None
                    or not state["price_min"]
                    <= bar["low"]
                    <= bar["high"]
                    <= state["price_max"]
                    or state["grid_bins"] != raster.bins
                    or (price_tick is not None and state["price_max"] - state["price_min"] < required_span * (1 - 1e-12))
                ):
                    state["price_min"], state["price_max"] = min(
                        bar["low"] * 0.99, bar["close"] * 0.88
                    ), max(bar["high"] * 1.01, bar["close"] * 1.12)
                    if state["price_max"] - state["price_min"] < required_span:
                        floor = min(price_tick, bar["low"] / 2)
                        lower = max(floor, min(state["price_min"], bar["close"] - required_span / 2))
                        state["price_min"] = lower
                        state["price_max"] = max(state["price_max"], lower + required_span)
                    state["grid_epoch"] += 1
                    state["grid_bins"] = raster.bins
                row.update(
                    grid_epoch=state["grid_epoch"],
                    price_min=state["price_min"],
                    price_max=state["price_max"],
                )
                before = _active(state)
                _retire(state, 1 - 2 ** (-0.25 / config.half_life_hours), "decayed")
                crossed = _cross(state, mark["low"], mark["high"])
                amount = point["value"]
                delta = (
                    0
                    if state["last_oi"] is None or state["needs_baseline"]
                    else amount - state["last_oi"]
                )
                if delta < 0 and state["last_oi"] > 0 and _active(state):
                    target = before * min(1, -delta / state["last_oi"])
                    _retire(state, max(0, target - crossed) / _active(state), "closed")
                if not state["seeded"]:
                    state["unresolved"] += amount
                    state["ledger"]["seeded"] += amount
                    state["seeded"] = True
                elif delta > 0:
                    entry = bar["vwap"] if entry_vwap else bar["close"]
                    if entry is None:
                        raise ValueError("missing_causal_entry_vwap")
                    _birth(
                        state,
                        delta,
                        entry,
                        0.5 + config.aggressor_bias * flow.get(opened, 0),
                        config,
                        distances,
                    )
                    _cross(state, mark["close"], mark["close"])
                state["last_oi"], state["last_oi_time"] = amount, point["observed_at"]
                state["needs_baseline"] = False
                surviving = []
                for atom in state["atoms"]:
                    if atom[2] < 1e-12:
                        state["ledger"]["numerical_retired"] += atom[2]
                    else:
                        surviving.append(atom)
                state["atoms"] = surviving
                if price_tick is not None and surviving:
                    # A low native leverage cap can put both sides outside the
                    # usual display band. Preserve the observed modeled mass.
                    lo, hi = state["price_min"], state["price_max"]
                    outside = math.fsum(q for _, p, q in surviving if not lo <= p < hi)
                    if 2 * outside > math.fsum(q for _, _, q in surviving):
                        low_level = min(p for _, p, _ in surviving)
                        high_level = max(p for _, p, _ in surviving)
                        padding = max(price_tick, (hi - lo) / raster.bins)
                        state["price_min"] = min(lo, max(low_level / 2, low_level - padding))
                        state["price_max"] = max(hi, high_level + padding)
                        state["grid_epoch"] += 1
                        row.update(price_min=state["price_min"], price_max=state["price_max"],
                                   grid_epoch=state["grid_epoch"])
                densities = rasterize_measure(
                    state["atoms"], state["price_min"], state["price_max"], raster.bins
                )
                for side in SIDES:
                    row[side + "_raw"] = densities[side]
                row["peak"] = max(
                    a + b for a, b in zip(densities["long"], densities["short"])
                )
            state["last_processed"] = end
            state["history"] = (state["history"] + [row])[-raster.columns :]
            reference = max(r["peak"] for r in state["history"])
            if reference != state["reference"]:
                state.update(
                    reference=reference,
                    scale_revision=state["scale_revision"] + 1,
                    scale_changed_at=end,
                )
    history, ref = state["history"], state["reference"]
    columns = [
        {
            "timestamp": _iso(r["time"]),
            "price": r["price"],
            "ohlc": r["ohlc"],
            "mark_price": r["mark_price"],
            "oi_observed_at": _iso(r["oi_time"]) if r["oi_time"] is not None else None,
            "oi_policy": r["oi_policy"],
            "grid_epoch": r["grid_epoch"],
            "price_min": r["price_min"],
            "price_max": r["price_max"],
            "price_bins": r["price_bins"],
            **{
                s
                + "_density": (
                    [v / ref if ref else 0.0 for v in r[s + "_raw"]]
                    if r[s + "_raw"] is not None
                    else None
                )
                for s in SIDES
            },
        }
        for r in history
    ]
    for opened, bar in sorted(bars.items()):
        if state["last_processed"] is None or opened > state["last_processed"]:
            columns.append(
                {
                    "timestamp": _iso(opened + STEP_MS - 1),
                    "price": bar["close"],
                    "ohlc": {k: bar[k] for k in ("open", "high", "low", "close")},
                    "mark_price": marks.get(opened, {}).get("close"),
                    "oi_observed_at": None,
                    "long_density": None,
                    "short_density": None,
                    "density_status": "awaiting_sources",
                    "grid_epoch": state["grid_epoch"],
                    "price_min": state["price_min"],
                    "price_max": state["price_max"],
                    "price_bins": raster.bins,
                }
            )
    columns = columns[-raster.columns :]
    valid = [r for r in history if r["long_raw"] is not None]
    latest = valid[-1] if valid else None
    active = _active(state)
    localized = math.fsum(a[2] for a in state["atoms"])
    retired = math.fsum(
        v for k, v in state["ledger"].items() if k not in ("seeded", "added")
    )
    effective = _iso(latest["time"]) if latest else None
    return {
        "asset": asset,
        "symbol": symbol,
        "venue": venue,
        "product": "perpetuals",
        "quote_asset": "USDT",
        "estimated": True,
        "unit": "relative_density",
        "calculation_version": version,
        "available": latest is not None,
        "updated_at": effective,
        "model_effective_at": effective,
        "generated_at": now.isoformat(),
        "interval": "15m",
        "current_price": columns[-1]["price"] if columns else None,
        "current_mark_price": history[-1]["mark_price"] if history else None,
        "price_min": min((r["price_min"] for r in valid), default=None),
        "price_max": max((r["price_max"] for r in valid), default=None),
        "price_bins": raster.bins,
        "columns": columns,
        "coverage_pct": len(valid) / len(history) * 100 if history else 0,
        "normalization": {
            "reference": ref,
            "reference_unit": "modeled_base_quantity",
            "method": "shared_source_window_peak",
            "revision": state["scale_revision"],
            "changed_at": (
                _iso(state["scale_changed_at"]) if state["scale_changed_at"] else None
            ),
            "grid_epoch": state["grid_epoch"],
        },
        "inventory_quality": {
            "historical_bootstrap_pct": localized / active * 100 if active else None,
            "unresolved_legacy_pct": (
                state["unresolved"] / active * 100 if active else None
            ),
            "unresolved_legacy_quantity": state["unresolved"],
            "capacity_loss_pct": 0,
            "outside_grid_quantity": math.fsum(
                a[2]
                for a in state["atoms"]
                if not state["price_min"] <= a[1] < state["price_max"]
            ),
        },
        "model_quality": {
            "status": "scenario_estimate_unvalidated",
            "tier_source": config.tier_source,
            "active_atoms": len(state["atoms"]),
            "active_cohorts": 0,
            "created_cohorts": state["birth_events"] * 2,
            "gap_count": state["gap_count"],
            "active_base_quantity": active,
            "localized_base_quantity": localized,
            "conservation_error": state["ledger"]["seeded"]
            + state["ledger"]["added"]
            - retired
            - active,
            "ledger": dict(state["ledger"]),
            "mark_coverage_pct": (
                len(set(bars) & set(marks)) / len(bars) * 100 if bars else 0
            ),
            "observed_liquidation_validation": "research_dataset_required",
            "collection_failed": bool(collection_failed),
        },
        "calibration": {
            "status": "uncalibrated",
            "sample_target": "sampled_public_liquidation_events",
            "eligible_events": 0,
        },
        "uncertainty": {
            "method": "unresolved_inventory_disclosure",
            "global_score": None,
        },
        "freshness": {
            "model_effective_at": effective,
            "generated_at": now.isoformat(),
            "committed_interval_closed": True,
        },
        "diagnostics": [
            "Unlocalized legacy OI is excluded from the density surface; positive delta-OI is historically reconstructed.",
            "Sparse exact-price mass; no cohort-capacity retirement. Isolated-margin scenario assumptions remain uncalibrated.",
        ]
        + (
            [
                "Checkpoint version/configuration changed: explicit historical cold replay."
            ]
            if reset
            else []
        )
        + (
            [
                "Missing essential intervals censored inventory; no positive-volume OI interpolation."
            ]
            if state["gap_count"]
            else []
        ),
        "methodology": {
            "model": "Sparse liquidation-price measure",
            "projection": "isolated_linear_v2",
            "leverage_bands": list(config.leverage),
            "maintenance_margin_assumption": config.tiers[0].maintenance_rate,
            "parameters": asdict(config),
            "price_bins": raster.bins,
            "max_columns": raster.columns,
            "notes": [
                "OI uses period-end identity; taker flow uses period-start identity.",
                "Trade OHLC describes traded prices; closed Mark extrema retire inventory.",
                "Historical columns retain their own grid epochs and raw quantities.",
                "Stable OI does not reveal offsetting turnover; unresolved legacy stock is not localized.",
            ],
        },
        "model_state": state,
    }


def provisional_mark_preview(
    snapshot: Mapping,
    *,
    mark_price: float,
    observed_at: str,
    low: float | None = None,
    high: float | None = None,
    path_start: str | None = None,
) -> dict:
    """Pure preview of raster bins, never a mutation or finalized liquidation volume."""
    price = _number(mark_price, True)
    observed = _parse_iso_utc(observed_at)
    effective_at = snapshot.get("model_effective_at") or snapshot.get("updated_at")
    if not effective_at:
        raise ValueError("Mark must follow committed state")
    effective = _parse_iso_utc(effective_at)
    effective_ms = int(effective.timestamp() * 1000)
    if int(observed.timestamp() * 1000) <= effective_ms:
        raise ValueError("Mark must follow committed state")
    path = _parse_iso_utc(path_start) if path_start else None
    low, high = min(price, _number(low, True)) if low is not None else price, (
        max(price, _number(high, True)) if high is not None else price
    )
    column = next(
        (c for c in reversed(snapshot["columns"]) if c.get("long_density") is not None),
        None,
    )
    if column is None:
        raise ValueError("committed density unavailable")
    minimum, maximum = column.get("price_min", snapshot["price_min"]), column.get(
        "price_max", snapshot["price_max"]
    )
    bins = len(column["long_density"])
    width = (maximum - minimum) / bins
    # Only whole bins known to be crossed are dimmed; edge bins remain ambiguous.
    long = [i for i in range(bins) if minimum + i * width >= low]
    short = [i for i in range(bins) if minimum + (i + 1) * width <= high]
    return {
        "provisional": True,
        "method": "conservative_raster_mask",
        "effective_at": effective.isoformat(),
        "mark_price": price,
        "mark_observed_at": observed.isoformat(),
        "path_start": (path or observed).isoformat(),
        "path_complete_since_commit": bool(
            path is not None and int(path.timestamp() * 1000) <= effective_ms + 1000
        ),
        "low_since_observation": low,
        "high_since_observation": high,
        "long_crossed_bins": long,
        "short_crossed_bins": short,
        "long_crossed_relative_density": math.fsum(
            column["long_density"][i] for i in long
        ),
        "short_crossed_relative_density": math.fsum(
            column["short_density"][i] for i in short
        ),
    }
