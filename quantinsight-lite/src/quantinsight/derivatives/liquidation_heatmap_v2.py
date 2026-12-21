"""Causal, bounded hypothetical inventory model. No transport or persistence I/O.

The base-asset OI stock seeds ONE proxy inventory, partitioned into hypotheses;
this is deliberately not a reconstruction of the exchange's matched positions.
Only positive base-unit ΔOI creates subsequent inventory. Quantities, not prices
or normalized colors, obey the conservation ledger. See docs/liquidation_heatmap_v2.md.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from quantinsight.market_data.normalizers import normalize_timestamp

from .liquidation_heatmap import MAX_COLUMNS, OI_MAX_AGE_MS, PRICE_BINS, STEP_MS

HEATMAP_V2_VERSION = "estimated_liquidation_density.v2"
MAX_COHORTS = 128
MAX_INPUT_ROWS = 500


@dataclass(frozen=True)
class MaintenanceTier:
    """Explicit scenario inputs, NOT publicly discovered Binance account tiers."""

    notional_floor: float = 0
    notional_cap: float = 1e30
    maintenance_rate: float = 0.005
    deduction: float = 0
    max_leverage: float = 125


@dataclass(frozen=True)
class CohortConfig:
    leverage: tuple[float, ...] = (5, 10, 20, 50, 100)
    leverage_weights: tuple[float, ...] = (0.10, 0.25, 0.30, 0.25, 0.10)
    entry_spread: float = 0.002
    seed_entry_spread: float = 0.02
    half_life_hours: float = 48
    aggressor_bias: float = 0.15
    # Aggregated cohort size is NOT an individual's position size for tiering.
    scenario_position_notional: float = 10_000
    tiers: tuple[MaintenanceTier, ...] = (MaintenanceTier(),)
    tier_source: str = "assumed_unverified"
    tier_as_of: str | None = None

    def __post_init__(self) -> None:
        if not 1 <= len(self.leverage) <= 12 or len(self.leverage) != len(
            self.leverage_weights
        ):
            raise ValueError("invalid leverage distribution")
        numbers = (
            *self.leverage,
            *self.leverage_weights,
            self.entry_spread,
            self.seed_entry_spread,
            self.half_life_hours,
            self.aggressor_bias,
            self.scenario_position_notional,
        )
        if not all(math.isfinite(v) for v in numbers):
            raise ValueError("non-finite configuration")
        if any(v < 2 or v > 125 for v in self.leverage) or any(
            w <= 0 for w in self.leverage_weights
        ):
            raise ValueError("invalid leverage or weight")
        if (
            not 0 <= self.entry_spread <= 0.05
            or not 0 <= self.seed_entry_spread <= 0.10
        ):
            raise ValueError("invalid entry dispersion")
        if not 1 <= self.half_life_hours <= 720 or not 0 <= self.aggressor_bias <= 0.25:
            raise ValueError("invalid decay or aggressor bias")
        if (
            not 1 <= self.scenario_position_notional <= 1e12
            or not 1 <= len(self.tiers) <= 20
        ):
            raise ValueError("invalid hypothetical position or tiers")
        previous_cap = 0.0
        for tier in self.tiers:
            values = (
                tier.notional_floor,
                tier.notional_cap,
                tier.maintenance_rate,
                tier.deduction,
                tier.max_leverage,
            )
            if not all(math.isfinite(v) for v in values) or not (
                tier.notional_floor == previous_cap < tier.notional_cap
                and 0 <= tier.maintenance_rate < 0.5
                and tier.deduction >= 0
                and 2 <= tier.max_leverage <= 125
            ):
                raise ValueError("invalid maintenance tier")
            previous_cap = tier.notional_cap


def isolated_liquidation_price(
    entry: float, leverage: float, side: str, config: CohortConfig
) -> float | None:
    """Equity = q*P*MMR - deduction, isolated linear, no fees/extra margin.

    Select a self-consistent tier at the hypothetical position's liquidation
    notional. Unknown real position sizes never use aggregate cohort quantities.
    """
    if entry <= 0 or leverage <= 1 or side not in ("long", "short"):
        raise ValueError("invalid isolated scenario")
    q = config.scenario_position_notional / entry
    for tier in config.tiers:
        if leverage > tier.max_leverage or 1 / leverage <= tier.maintenance_rate:
            continue
        if side == "long":
            price = (entry * (1 - 1 / leverage) - tier.deduction / q) / (
                1 - tier.maintenance_rate
            )
        else:
            price = (entry * (1 + 1 / leverage) + tier.deduction / q) / (
                1 + tier.maintenance_rate
            )
        if price > 0 and tier.notional_floor <= q * price < tier.notional_cap:
            return price
    return None


def _number(value: Any, *, positive: bool = False) -> float:
    result = float(value)
    if (
        not math.isfinite(result)
        or abs(result) > 1e30
        or result < 0
        or (positive and result == 0)
    ):
        raise ValueError("invalid nonnegative finite observation")
    return result


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat()


def _column_close_ms(column: Mapping) -> int:
    parsed = datetime.fromisoformat(column["timestamp"])
    return int(normalize_timestamp(parsed).timestamp() * 1000)


def _bars(rows: Any, now_ms: int) -> dict[int, dict[str, float | int]]:
    result = {}
    for row in list(rows or ())[-MAX_INPUT_ROWS:]:
        try:
            start, end = int(row[0]), int(row[6])
            if start < 0 or end >= now_ms or end - start != STEP_MS - 1:
                continue
            o, h, low, c = (_number(row[i], positive=True) for i in (1, 2, 3, 4))
            if not low <= min(o, c) <= max(o, c) <= h:
                continue
            result[start] = {"open": o, "high": h, "low": low, "close": c, "end": end}
        except (ValueError, TypeError, IndexError, OverflowError):
            continue
    return result


def _oi_points(rows: Any, symbol: str, now_ms: int) -> dict[int, float]:
    points = {}
    for row in list(rows or ())[-MAX_INPUT_ROWS:]:
        try:
            if row.get("symbol", symbol) != symbol:
                continue
            t = int(row.get("timestamp", row.get("time")))
            if 0 <= t < now_ms:
                points[t] = _number(row.get("sumOpenInterest", row.get("oi")))
        except (ValueError, TypeError, AttributeError, OverflowError):
            continue
    return points


def _active(state: dict) -> float:
    return math.fsum(s["quantity"] for c in state["cohorts"] for s in c["scenarios"])


def _retire(state: dict, fraction: float, reason: str) -> None:
    for cohort in state["cohorts"]:
        for scenario in cohort["scenarios"]:
            removed = scenario["quantity"] * min(1.0, max(0.0, fraction))
            scenario["quantity"] -= removed
            state["ledger"][reason] += removed


def _cross(state: dict, low: float, high: float) -> float:
    removed = 0.0
    for cohort in state["cohorts"]:
        for scenario in cohort["scenarios"]:
            if (cohort["side"] == "long" and low <= scenario["liquidation_price"]) or (
                cohort["side"] == "short" and high >= scenario["liquidation_price"]
            ):
                removed += scenario["quantity"]
                scenario["quantity"] = 0.0
    state["ledger"]["mark_crossed"] += removed
    return removed


def _add(
    state: dict,
    quantity: float,
    time: int,
    entry: float,
    long_share: float,
    spread: float,
    config: CohortConfig,
    seed: bool,
) -> None:
    state["ledger"]["seeded" if seed else "added"] += quantity
    for side, share in (("long", long_share), ("short", 1 - long_share)):
        scenarios = []
        # Scenario weights are assumptions, not calibrated liquidation probabilities.
        for offset, ew in ((-1, 0.25), (0, 0.5), (1, 0.25)):
            price = entry * (1 + offset * spread)
            for leverage, lw in zip(config.leverage, config.leverage_weights):
                for multiplier, mw in ((0.9, 0.25), (1, 0.5), (1.1, 0.25)):
                    lev = min(125.0, leverage * multiplier)
                    level = isolated_liquidation_price(price, lev, side, config)
                    amount = (
                        quantity * share * ew * lw / sum(config.leverage_weights) * mw
                    )
                    if level is None:
                        state["ledger"]["unprojectable"] += amount
                    else:
                        scenarios.append(
                            {
                                "entry_price": price,
                                "leverage": lev,
                                "liquidation_price": level,
                                "initial_quantity": amount,
                                "quantity": amount,
                            }
                        )
        if scenarios:
            state["cohorts"].append(
                {
                    "entered_at": time,
                    "side": side,
                    "initial_quantity": quantity * share,
                    "scenarios": scenarios,
                }
            )
        state["created_cohorts"] += 1


def _new_state(symbol: str, fingerprint: str) -> dict:
    return {
        "version": HEATMAP_V2_VERSION,
        "symbol": symbol,
        "venue": "binance",
        "product": "perpetuals",
        "fingerprint": fingerprint,
        "last_processed": None,
        "last_oi": None,
        "last_oi_time": None,
        "seeded": False,
        "needs_baseline": False,
        "cohorts": [],
        "history": [],
        "created_cohorts": 0,
        "gap_count": 0,
        "grid_epoch": 0,
        "price_min": None,
        "price_max": None,
        "reference": 0.0,
        "scale_revision": 0,
        "scale_changed_at": None,
        "ledger": {
            k: 0.0
            for k in (
                "seeded",
                "added",
                "closed",
                "decayed",
                "mark_crossed",
                "censored",
                "capacity_retired",
                "unprojectable",
            )
        },
    }


def _checkpoint(
    previous: Mapping | None, symbol: str, fingerprint: str, now_ms: int
) -> tuple[dict, bool]:
    if previous is None:
        return _new_state(symbol, fingerprint), False
    try:
        state = copy.deepcopy(dict(previous))
        if not _new_state(symbol, fingerprint).keys() <= state.keys():
            raise ValueError("incomplete checkpoint")
        if any(
            state.get(k) != v
            for k, v in (
                ("version", HEATMAP_V2_VERSION),
                ("symbol", symbol),
                ("venue", "binance"),
                ("product", "perpetuals"),
                ("fingerprint", fingerprint),
            )
        ):
            raise ValueError("checkpoint identity/configuration changed")
        if len(state["cohorts"]) > MAX_COHORTS or len(state["history"]) > MAX_COLUMNS:
            raise ValueError("checkpoint bound")
        cursor = state["last_processed"]
        if cursor is not None and (type(cursor) is not int or not 0 <= cursor < now_ms):
            raise ValueError("invalid or future checkpoint cursor")
        if state["history"] and state["history"][-1]["time"] != cursor:
            raise ValueError("checkpoint history/cursor mismatch")
        if state["last_oi"] is not None:
            _number(state["last_oi"])
        if state["price_min"] is not None and not (
            0 < _number(state["price_min"]) < _number(state["price_max"])
        ):
            raise ValueError("invalid checkpoint grid")
        for c in state["cohorts"]:
            if c["side"] not in ("long", "short") or len(c["scenarios"]) > 108:
                raise ValueError("invalid cohort")
            for s in c["scenarios"]:
                for k in (
                    "entry_price",
                    "leverage",
                    "liquidation_price",
                    "quantity",
                    "initial_quantity",
                ):
                    _number(s[k])
                if s["quantity"] > s["initial_quantity"] * (1 + 1e-12):
                    raise ValueError("residual exceeds initial scenario quantity")
        for row in state["history"]:
            for side in ("long_raw", "short_raw"):
                if row[side] is not None:
                    if len(row[side]) != PRICE_BINS:
                        raise ValueError("checkpoint bins")
                    for v in row[side]:
                        _number(v)
        for v in state["ledger"].values():
            _number(v)
        _number(state["reference"])
        balance = state["ledger"]["seeded"] + state["ledger"]["added"]
        retired = sum(
            v for k, v in state["ledger"].items() if k not in ("seeded", "added")
        )
        if not math.isclose(
            balance, _active(state) + retired, rel_tol=1e-9, abs_tol=1e-8
        ):
            raise ValueError("checkpoint conservation")
        return state, False
    except (KeyError, TypeError, ValueError, OverflowError):
        return _new_state(symbol, fingerprint), True


def build_cohort_liquidation_heatmap(
    raw: Mapping[str, Any],
    *,
    asset: str,
    symbol: str,
    now: datetime,
    previous_state: Mapping | None = None,
    config: CohortConfig | None = None,
) -> dict[str, Any]:
    """Return public raster + private ``model_state`` checkpoint, JSON safe.

    Backend persists the checkpoint with the raster and removes it from APIs.
    Repeated overlapping snapshots process only previously unseen closed bars.
    """
    if (
        symbol != f"{asset}USDT"
        or raw.get("symbol", symbol) != symbol
        or raw.get("interval", "15m") != "15m"
    ):
        raise ValueError("V2 requires matching Binance USDT perpetual 15m inputs")
    config = config or CohortConfig()
    fingerprint = hashlib.sha256(
        json.dumps(asdict(config), sort_keys=True).encode()
    ).hexdigest()[:16]
    now = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    now_ms = int(now.timestamp() * 1000)
    state, reset = _checkpoint(previous_state, symbol, fingerprint, now_ms)
    candles = _bars(raw.get("klines"), now_ms)
    marks = _bars(raw.get("mark_price_klines"), now_ms)
    oi = _oi_points(raw.get("oi_hist"), symbol, now_ms)
    oi_times = sorted(oi)
    taker = {}
    for row in list(raw.get("taker_flow_hist") or ())[-MAX_INPUT_ROWS:]:
        try:
            # Period statistics are usable only after their interval has closed.
            t = int(row.get("time", row.get("timestamp"))) + STEP_MS - 1
            buy, sell = (
                _number(row.get("buy", row.get("buyVol"))),
                _number(row.get("sell", row.get("sellVol"))),
            )
            taker[t] = (buy - sell) / (buy + sell) if buy + sell else 0.0
        except (ValueError, TypeError, AttributeError, OverflowError):
            continue
    if candles:
        first, last = min(candles), max(candles)
        cursor = state["last_processed"]
        start = first if cursor is None else cursor + 1
        # A long outage is explicit, with bounded missing-column storage.
        if cursor is not None and start < first:
            _retire(state, 1, "censored")
            state["needs_baseline"] = True
            state["gap_count"] += 1
            start = max(start, first - MAX_COLUMNS * STEP_MS)
        bounded_start = max(start, last - (MAX_INPUT_ROWS - 1) * STEP_MS)
        if bounded_start > start:
            # Sparse input spanning years must not create an unbounded replay loop.
            _retire(state, 1, "censored")
            state["needs_baseline"] = True
            state["gap_count"] += 1
            start = bounded_start
        for opened in range(start, last + 1, STEP_MS):
            end = opened + STEP_MS - 1
            bar, mark = candles.get(opened), marks.get(opened)
            prior = [t for t in oi_times if t <= end]
            ot = prior[-1] if prior and end - prior[-1] <= OI_MAX_AGE_MS else None
            row = {
                "time": end,
                "price": bar["close"] if bar else None,
                "ohlc": {k: bar[k] for k in ("open", "high", "low", "close")}
                if bar
                else None,
                "mark_price": mark["close"] if mark else None,
                "oi_time": ot,
                "long_raw": None,
                "short_raw": None,
            }
            if not bar or not mark or ot is None:
                _retire(state, 1, "censored")
                state["needs_baseline"] = True
                state["gap_count"] += 1
            else:
                if (
                    state["price_min"] is None
                    or not state["price_min"]
                    <= bar["low"]
                    <= bar["high"]
                    <= state["price_max"]
                ):
                    state["price_min"], state["price_max"] = (
                        min(bar["low"] * 0.99, bar["close"] * 0.88),
                        max(bar["high"] * 1.01, bar["close"] * 1.12),
                    )
                    state["grid_epoch"] += 1
                    # No fabricated rebinning of old inventories onto a new grid.
                    for old in state["history"]:
                        old["long_raw"] = old["short_raw"] = None
                        old["peak"] = 0.0
                amount = oi[ot]
                active_before = _active(state)
                _retire(state, 1 - 2 ** (-0.25 / config.half_life_hours), "decayed")
                crossed = _cross(state, mark["low"], mark["high"])
                previous_oi = state["last_oi"]
                delta = (
                    0.0
                    if previous_oi is None or state["needs_baseline"]
                    else amount - previous_oi
                )
                if delta < 0 and previous_oi > 0:
                    # Avoid counting the same contraction twice after mark crossings.
                    target = active_before * min(1, -delta / previous_oi)
                    active_now = _active(state)
                    if active_now:
                        _retire(state, max(0, target - crossed) / active_now, "closed")
                seed = not state["seeded"]
                if seed or delta > 0:
                    flow = taker.get(end, 0.0)
                    share = 0.5 + config.aggressor_bias * flow
                    # Close-centered entries are assumptions; not participant entries.
                    entry = bar["close"]
                    _add(
                        state,
                        amount if seed else delta,
                        end,
                        entry,
                        share,
                        config.seed_entry_spread if seed else config.entry_spread,
                        config,
                        seed,
                    )
                    # New positions are born at close; never use earlier intrabar extremes.
                    _cross(state, mark["close"], mark["close"])
                    state["seeded"] = True
                state["last_oi"], state["last_oi_time"] = amount, ot
                state["needs_baseline"] = False
                state["cohorts"] = [
                    c
                    for c in state["cohorts"]
                    if any(s["quantity"] > 0 for s in c["scenarios"])
                ]
                while len(state["cohorts"]) > MAX_COHORTS:
                    # Retire the smallest residual, not the large bootstrap stock.
                    # This is censored model coverage, never observed liquidation.
                    smallest = min(
                        range(len(state["cohorts"])),
                        key=lambda i: sum(
                            s["quantity"] for s in state["cohorts"][i]["scenarios"]
                        ),
                    )
                    retired = state["cohorts"].pop(smallest)
                    state["ledger"]["capacity_retired"] += sum(
                        s["quantity"] for s in retired["scenarios"]
                    )
                long, short = [0.0] * PRICE_BINS, [0.0] * PRICE_BINS
                width = (state["price_max"] - state["price_min"]) / PRICE_BINS
                for cohort in state["cohorts"]:
                    for scenario in cohort["scenarios"]:
                        i = math.floor(
                            (scenario["liquidation_price"] - state["price_min"]) / width
                        )
                        if 0 <= i < PRICE_BINS:
                            (long if cohort["side"] == "long" else short)[i] += (
                                scenario["quantity"]
                            )
                row["long_raw"], row["short_raw"] = long, short
                row["peak"] = max(a + b for a, b in zip(long, short))
            state["last_processed"] = end
            state["history"] = (state["history"] + [row])[-MAX_COLUMNS:]
            # Source window stays independent of viewport, side and threshold.
            reference = max(r.get("peak", 0.0) for r in state["history"])
            if reference != state["reference"]:
                state["reference"] = reference
                state["scale_revision"] += 1
                state["scale_changed_at"] = end
    history = state["history"]
    ref = state["reference"]
    columns = [
        {
            "timestamp": _iso(r["time"]),
            "price": r["price"],
            "ohlc": r["ohlc"],
            "mark_price": r["mark_price"],
            "oi_observed_at": _iso(r["oi_time"]) if r["oi_time"] is not None else None,
            "long_density": [v / ref if ref else 0.0 for v in r["long_raw"]]
            if r["long_raw"] is not None
            else None,
            "short_density": [v / ref if ref else 0.0 for v in r["short_raw"]]
            if r["short_raw"] is not None
            else None,
        }
        for r in history
    ]
    valid = [r for r in history if r["long_raw"] is not None]
    latest = valid[-1] if valid else None
    ledger = dict(state["ledger"])
    active = _active(state)
    total = ledger["seeded"] + ledger["added"]
    retired = sum(v for k, v in ledger.items() if k not in ("seeded", "added"))
    diagnostics = [
        "Hypothetical isolated-margin proxy inventory; actual leverage, entries and collateral are unknown.",
        "Maintenance tiers are scenario assumptions; Binance leverage brackets require authenticated access.",
    ]
    if reset:
        diagnostics.append(
            "Checkpoint invalid or model configuration changed; explicit cold bootstrap."
        )
    if state["gap_count"]:
        diagnostics.append(
            "Missing mark/OI/candle intervals censor inventory; gaps are never interpolated or re-seeded."
        )
    if state["ledger"]["capacity_retired"] > 0:
        diagnostics.append(
            "Bounded model capacity retired the smallest residual cohorts; coverage is incomplete and retired quantities remain in the conservation ledger."
        )
    if not marks:
        diagnostics.append(
            "Closed historical Mark Price OHLC unavailable; no trade-price liquidation fallback."
        )
    if raw.get("mark_price_error"):
        diagnostics.append(
            "Public Mark Price collection failed; estimates require recovery of valid inputs."
        )
    return {
        "asset": asset,
        "symbol": symbol,
        "venue": "binance",
        "product": "perpetuals",
        "quote_asset": "USDT",
        "estimated": True,
        "unit": "relative_density",
        "calculation_version": HEATMAP_V2_VERSION,
        "available": latest is not None,
        "updated_at": _iso(min(latest["time"], latest["oi_time"])) if latest else None,
        "generated_at": now.isoformat(),
        "interval": "15m",
        "current_price": history[-1]["price"] if history else None,
        "current_mark_price": history[-1]["mark_price"] if history else None,
        "price_min": state["price_min"],
        "price_max": state["price_max"],
        "price_bins": PRICE_BINS,
        "columns": columns,
        "coverage_pct": len(valid) / len(history) * 100 if history else 0.0,
        "normalization": {
            "reference": ref,
            "reference_unit": "modeled_base_quantity",
            "method": "shared_source_window_peak",
            "revision": state["scale_revision"],
            "changed_at": _iso(state["scale_changed_at"])
            if state["scale_changed_at"]
            else None,
            "grid_epoch": state["grid_epoch"],
        },
        "model_quality": {
            "status": "scenario_estimate_unvalidated",
            "tier_source": config.tier_source,
            "collection_failed": bool(raw.get("mark_price_error")),
            "mark_coverage_pct": sum(t in marks for t in candles) / len(candles) * 100
            if candles
            else 0,
            "oi_coverage_pct": sum(
                any(t <= c["end"] and c["end"] - t <= OI_MAX_AGE_MS for t in oi_times)
                for c in candles.values()
            )
            / len(candles)
            * 100
            if candles
            else 0,
            "active_cohorts": len(state["cohorts"]),
            "created_cohorts": state["created_cohorts"],
            "gap_count": state["gap_count"],
            "active_base_quantity": active,
            "outside_grid_base_quantity": max(
                0, active - sum(latest["long_raw"] + latest["short_raw"])
            )
            if latest
            else None,
            "conservation_error": total - retired - active,
            "ledger": ledger,
            "observed_liquidation_validation": "not_available_in_collector",
        },
        "diagnostics": diagnostics,
        "methodology": {
            "model": "Causal hypothetical position cohorts",
            "projection": "isolated_linear_v2",
            "leverage_bands": list(config.leverage),
            "maintenance_margin_assumption": config.tiers[0].maintenance_rate,
            "parameters": asdict(config),
            "max_columns": MAX_COLUMNS,
            "price_bins": PRICE_BINS,
            "sources": [
                "/fapi/v1/klines",
                "/fapi/v1/markPriceKlines",
                "/futures/data/openInterestHist",
                "/futures/data/takerlongshortRatio",
            ],
            "notes": [
                "One-sided OI seeds a proxy budget once; only positive base-unit delta OI adds cohorts.",
                "Long/short shares and scenario weights are hypotheses, not observed positions or probabilities.",
                "Closed Mark Price extremes remove old scenarios; new cohorts enter at candle close.",
                "Negative OI closes residual proportionally, net of mark crossings; inventory decays with age.",
                "Missing essential inputs censor inventory; no restoration from stable OI after a gap.",
                "Shared 24h source-window peak may change on refresh or peak expiry; previous raw densities remain unchanged. Viewport/side/threshold never renormalize.",
                "Grid changes invalidate old raster columns explicitly; no fabricated rebinning.",
                "Cross margin, extra collateral, funding transfers, fees and real risk tiers are unknown.",
                "Density is not actual liquidated volume, USDT exposure, exchange position share or a probability.",
            ],
        },
        "model_state": state,
    }


def validate_observed_liquidations(
    snapshot: Mapping, events: list[Mapping], *, tolerance_bins: int = 1
) -> dict:
    """Partial spatial coverage diagnostic, never an accuracy/backtest score.

    Events must be normalized public observations (time ms, side of liquidated
    position, price, symbol). Compare only a *strictly earlier* model column.
    A forceOrder stream is sampled; absence of events is not a negative label.
    """
    eligible = matched = rejected = 0
    times = []
    bins = snapshot.get("price_bins", PRICE_BINS)
    low, high = snapshot.get("price_min"), snapshot.get("price_max")
    for event in events[:10_000]:
        try:
            if event.get("symbol") != snapshot["symbol"] or event["side"] not in (
                "long",
                "short",
            ):
                raise ValueError("identity")
            t, price = int(event["time"]), _number(event["price"], positive=True)
            past = [
                c
                for c in snapshot["columns"]
                if _column_close_ms(c) < t
            ]
            col = past[-1] if past else None
            if (
                col is None
                or col[event["side"] + "_density"] is None
                or not low <= price < high
            ):
                rejected += 1
                continue
            age = t - _column_close_ms(col)
            if age > STEP_MS:
                rejected += 1
                continue
            eligible += 1
            i = int((price - low) / (high - low) * bins)
            density = col[event["side"] + "_density"]
            matched += any(
                density[j] > 0
                for j in range(
                    max(0, i - tolerance_bins), min(bins, i + tolerance_bins + 1)
                )
            )
            times.append(t)
        except (KeyError, TypeError, ValueError, OverflowError):
            rejected += 1
    return {
        "status": "partial_observed_sample"
        if eligible
        else "insufficient_observed_events",
        "eligible_events": eligible,
        "events_near_prior_nonzero_density": matched,
        "rejected_or_uncovered_events": rejected,
        "first_event": _iso(min(times)) if times else None,
        "last_event": _iso(max(times)) if times else None,
        "notes": "Sampled forceOrder observations; spatial overlap is not calibrated predictive accuracy.",
    }
