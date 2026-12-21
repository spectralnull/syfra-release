"""Bybit USDT research cohort, directional entry binding and unrounded OOS acceptance."""
from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from quantinsight.market_data.bybit_universe import UniverseUnavailable, bybit_universe_at
from quantinsight.derivatives.liquidation_heatmap_v25 import BYBIT_VERSION
from .common import canonical_hash, clock
from .bybit_factory_prices import sweep_step_ms, validate_price_bars
from .projection import FilterPolicy, project

STEP_MS = 900_000
DAY_MS = 86_400_000
CAPITAL = 1000
VERSION = "bybit_usdt_sweep_mss_factory.v1"
_DEFAULT_DELAY_MS = FilterPolicy().decision_delay_ms
_GATES = {"long": "qi_bybit_sweep_mss_long", "short": "qi_bybit_sweep_mss_short"}
_PRESET_GATES = {
    ("pivot", True): _GATES,
    ("heatmap", True): {side: f"qi_bybit_heatmap_sweep_mss_{side}" for side in _GATES},
    ("pivot", False): {side: f"qi_bybit_sweep_{side}" for side in _GATES},
    ("heatmap", False): {side: f"qi_bybit_heatmap_sweep_{side}" for side in _GATES},
}


def _gate_columns(liquidity_source, require_mss, decision_delay_ms=None, sweep_minutes=15):
    if liquidity_source not in ("pivot", "heatmap"):
        raise ValueError("liquidity_source must be pivot or heatmap")
    if type(require_mss) is not bool:
        raise ValueError("require_mss must be boolean")
    sweep_step_ms(sweep_minutes)
    gates = _PRESET_GATES[(liquidity_source, require_mss)]
    if sweep_minutes == 120:
        if liquidity_source != "pivot":
            raise ValueError("2h sweeps require confirmed price pivots")
        gates = {side: column + "_2h" for side, column in gates.items()}
    if decision_delay_ms is None:
        return gates
    if liquidity_source != "heatmap" or type(decision_delay_ms) is not int or not 0 <= decision_delay_ms < STEP_MS:
        raise ValueError("decision_delay_ms requires heatmap and an integer in [0, 900000)")
    if decision_delay_ms == _DEFAULT_DELAY_MS:
        return gates
    return {side: f"{column}_d{decision_delay_ms}ms" for side, column in gates.items()}


def entry_policy(side, *, liquidity_source="pivot", require_mss=True, decision_delay_ms=None, sweep_minutes=15):
    """An explicit directional source with the same 8h event window on each book."""
    _gate_columns(liquidity_source, require_mss, decision_delay_ms, sweep_minutes)
    if side not in _GATES:
        raise ValueError("expected long or short")
    return FilterPolicy(profile="SWEEP_MSS" if require_mss else "SWEEP_ONLY", require_mss_2h=require_mss,
                        decision_delay_ms=_DEFAULT_DELAY_MS if decision_delay_ms is None else decision_delay_ms,
                        source_policy="HEATMAP_ONLY" if liquidity_source == "heatmap" else "PIVOT_ONLY",
                        direction="BULLISH" if side == "long" else "BEARISH")


def factory_settings(*, liquidity_source="pivot", require_mss=True, decision_delay_ms=None, sweep_minutes=15):
    """Common capital, exact OOS screen and economic entry rules for every universe plan."""
    filters = [{"metric": "profit_factor", "op": ">", "value": 1.3, "sample": "oos"},
               {"metric": "max_drawdown_pct", "op": "<=", "value": 20, "sample": "oos"}]
    gates = _gate_columns(liquidity_source, require_mss, decision_delay_ms, sweep_minutes)
    policies = {side: entry_policy(side, liquidity_source=liquidity_source, require_mss=require_mss,
                                   decision_delay_ms=decision_delay_ms, sweep_minutes=sweep_minutes) for side in gates}
    settings = {
        "schema_version": VERSION,
        "capital_basis": "USDT_per_independent_strategy_and_contract",
        # AlgoMaker rounds PF before its native filters and may omit funding from per-trade PnL.
        # Candidate acceptance therefore runs on the complete, unrounded OOS ledger before ranking.
        "factory": {"destino": "bybit_api", "initial_equity": CAPITAL, "filters": []},
        "acceptance": {"method": "screen_oos", "filters": filters, "basis": "complete_net_oos_ledger",
                       "undefined_profit_factor": "UNAVAILABLE"},
        "entries": {"profile": "SWEEP_MSS" if require_mss else "SWEEP_ONLY", "source": "LAST_confirmed_price_pivots", "sweep_minutes": sweep_minutes,
                    "mss_minutes": 120 if require_mss else None, "event_window_ms": policies["long"].event_window_ms,
                    "rules": {side: policy.rule_hash for side, policy in policies.items()}},
    }
    if liquidity_source == "heatmap":
        settings["entries"].update(source="native_estimated_liquidation_heatmap", liquidity_source="heatmap",
                                   source_policy="HEATMAP_ONLY", sweep_price_basis="MARK", mss_price_basis="LAST" if require_mss else None,
                                   required_evidence="catalog_bound_native_snapshot_and_closed_MARK_sweep",
                                   columns=dict(gates), unavailable_action="block_entry",
                                   decision_delay_ms=policies["long"].decision_delay_ms, decision_ttl_ms=policies["long"].ttl_ms,
                                   cutoff_source="decision_times_or_bar_close",
                                   execution_requirement="timestamped_price_after_decision_before_expiry",
                                   native_next_open_with_post_close_decision="UNAVAILABLE",
                                   native_delayed_fills="integration_pending")
    if not require_mss:
        settings["entries"].update(require_mss=False, columns=dict(gates))
    return settings


def research_input(snapshot, *, decision_at_ms, max_age_ms=DAY_MS, liquidity_source="pivot", require_mss=True,
                   decision_delay_ms=None, sweep_minutes=15):
    """Partition one pinned universe into independent one-contract research jobs."""
    members = snapshot.members_at(decision_at_ms, max_age_ms=max_age_ms)
    result = {
        **factory_settings(liquidity_source=liquidity_source, require_mss=require_mss, decision_delay_ms=decision_delay_ms, sweep_minutes=sweep_minutes),
        "catalog": snapshot.summary(), "decision_at_ms": decision_at_ms,
        "universe_max_age_ms": max_age_ms, "universe_mode": "point_in_time",
        "jobs": [{"book": m.book_key, "tick_size": str(m.tick_size),
                  "quantity_step": str(m.quantity_step), "minimum_quantity": str(m.minimum_quantity),
                  "minimum_notional_usdt": str(m.minimum_notional),
                  "data": {"source": "bybit", "category": "linear", "symbol": m.symbol, "interval": "2h" if sweep_minutes == 120 else "15m"}}
                 for m in members],
    }
    result["plan_hash"] = canonical_hash(result)
    return result


def _check_zone_admission(zone, member, catalogs, max_age_ms):
    if not zone or zone["source_type"] != "heatmap" or zone["status"] != "valid":
        raise UniverseUnavailable("frozen_heatmap_publication_missing")
    if zone["model_version"] != BYBIT_VERSION or zone["price_basis"] != "MARK":
        raise UniverseUnavailable("unverified_native_heatmap_model_or_basis")
    origin = catalogs.get(zone.get("universe_snapshot_id"))
    if origin is None:
        raise UniverseUnavailable("heatmap_catalog_archive_missing")
    original = origin.contract_at(member.symbol, decision_at_ms=zone["available_at_ms"], max_age_ms=max_age_ms)
    if (tuple(zone.get("bybit_listing_identity") or ()) != (member.launch_time_ms, member.symbol_id)
            or original != member):
        raise UniverseUnavailable("heatmap_listing_or_tick_mismatch")


def structure_frame(journal, bars, *, bars_book, catalogs, universe_mode="point_in_time",
                    cohort_at_ms=None, max_age_ms=DAY_MS, perspective="as_known",
                    observed_prices=None, max_rows=4096, liquidity_source="pivot", decision_times=None, require_mss=True,
                    decision_delay_ms=None, sweep_minutes=15):
    """Project both directional receipts at each real bar close, retaining admission and evidence IDs.

    snapshot_cohort explicitly studies today's observed survivors with simulated/reconciled prices.
    A late publication waits for a subsequent decision. No forward-filling of native gates.
    """
    import pandas as pd
    from .algomaker import _with_price_bars

    gates = _gate_columns(liquidity_source, require_mss, decision_delay_ms, sweep_minutes)
    sweep_basis = "MARK" if liquidity_source == "heatmap" else "LAST"
    if (journal.book.venue != "bybit" or journal.book.market != "linear" or bars_book != journal.book.book
            or journal.sweep_minutes != sweep_minutes or journal.sweep_basis != sweep_basis
            or require_mss and journal.mss_basis != "LAST"):
        raise ValueError(f"expected the same Bybit linear book, {sweep_minutes}m {sweep_basis} sweeps and LAST structure")
    if type(max_rows) is not int or not 1 <= max_rows <= 65536 or not 1 <= len(bars) <= max_rows:
        raise ValueError("partition price bars into bounded, nonempty batches")
    if universe_mode not in ("point_in_time", "snapshot_cohort") or perspective not in ("as_known", "reconciled"):
        raise ValueError("unknown universe mode or price perspective")
    if universe_mode == "snapshot_cohort" and (perspective != "reconciled" or cohort_at_ms is None):
        raise ValueError("a survivor cohort requires reconciled research and an explicit catalog cutoff")
    if universe_mode == "point_in_time" and cohort_at_ms is not None:
        raise ValueError("point-in-time membership uses each decision cutoff")
    if perspective == "as_known" and journal.history_kind != "observed":
        raise ValueError("as_known needs observed price receipts")
    validate_price_bars(bars, bars_book=bars_book, perspective=perspective, observed_prices=observed_prices,
                        decision_times=decision_times, sweep_minutes=sweep_minutes)
    catalogs = tuple(catalogs)
    by_id = {snapshot.snapshot_id: snapshot for snapshot in catalogs}
    clock(max_age_ms)
    rows = []
    policies = {side: entry_policy(side, liquidity_source=liquidity_source, require_mss=require_mss,
                                   decision_delay_ms=decision_delay_ms, sweep_minutes=sweep_minutes) for side in gates}
    step = sweep_step_ms(sweep_minutes)
    for opened in bars["timestamp"].tolist():
        end = opened + step
        decision = end if decision_times is None else clock(decision_times[opened])
        cut = decision if universe_mode == "point_in_time" else clock(cohort_at_ms)
        if cut < decision:
            raise ValueError("a retrospective cohort requires an analysis cutoff after the evaluated close")
        row = {"timestamp": opened, "qi_decision_at_ms": decision, "qi_universe_mode": universe_mode,
               "qi_catalog_id": None, "qi_universe_reason": None, "qi_price_history": journal.history_kind,
               "qi_perspective": perspective, "qi_book": bars_book, "qi_segment": journal.segment}
        if decision_delay_ms not in (None, _DEFAULT_DELAY_MS):
            row["qi_decision_deadline_ms"] = end + decision_delay_ms
        try:
            scope = "stock_perpetuals" if journal.book.metadata_version.startswith("trade_flow.bybit_stock_usdt.") else "crypto"
            snapshot = bybit_universe_at(catalogs, decision_at_ms=cut, max_age_ms=max_age_ms, asset_class=scope)
            row["qi_catalog_id"] = snapshot.snapshot_id
            member = snapshot.contract_at(journal.book.symbol, decision_at_ms=cut, max_age_ms=max_age_ms)
            if (member.book_key != bars_book or
                    journal.bybit_listing_identity != (member.launch_time_ms, member.symbol_id)):
                raise UniverseUnavailable("journal_listing_unverified_or_changed")
            if opened < member.launch_time_ms or member.delivery_time_ms is not None and decision >= member.delivery_time_ms:
                raise UniverseUnavailable("outside_contract_lifetime")
            if (journal.sweep_config.tick_size != member.tick_size or
                    require_mss and journal.mss_config.tick_size != member.tick_size):
                raise UniverseUnavailable("detector_tick_size_differs_from_catalog")
        except UniverseUnavailable as exc:
            row["qi_universe_reason"] = str(exc)
        vintage = None if row["qi_universe_reason"] else journal.cutoff(decision, perspective=perspective)
        reason = row["qi_universe_reason"]
        if liquidity_source == "heatmap":
            zone = journal.zone_source_at(end, vintage) if vintage else None
            row["qi_heatmap_catalog_id"] = zone.get("universe_snapshot_id") if zone else None
            row["qi_heatmap_snapshot_id"] = zone.get("snapshot_id") if zone else None
            if vintage and zone and zone["source_type"] == "heatmap" and zone["status"] == "valid":
                try:
                    _check_zone_admission(zone, member, by_id, max_age_ms)
                except UniverseUnavailable as exc:
                    reason = str(exc)
                    vintage = None
        for side, column in gates.items():
            receipt = None if vintage is None else project(journal, evaluation_end_ms=end, decision_at_ms=decision,
                                                           perspective=perspective, receipt=vintage, policy=policies[side])
            gate_reason = reason
            origin_zone = None
            matched = receipt.features.get("matched_sweep") if receipt and liquidity_source == "heatmap" else None
            if matched:
                event_zone = matched["values"]
                origin_zone = journal.zone_source_at(
                    event_zone["origin_bar_ms"], vintage, snapshot_id=event_zone["snapshot_id"],
                    available_from_ms=event_zone["cluster_available_at_ms"],
                )
                try:
                    _check_zone_admission(origin_zone, member, by_id, max_age_ms)
                except UniverseUnavailable as exc:
                    gate_reason = str(exc)
                    receipt = None
            outcome = "UNAVAILABLE" if receipt is None else receipt.outcome
            row[column] = {"PASS": 1., "FAIL": 0., "UNAVAILABLE": None}[outcome]
            row[column + "_valid"] = outcome != "UNAVAILABLE"
            row[column + "_receipt"] = None if receipt is None else receipt.decision_id
            row[column + "_reasons"] = receipt.reasons if receipt else (gate_reason,)
            row[column + "_evidence"] = receipt.evidence_ids if receipt else ()
            if liquidity_source == "heatmap":
                row[column + "_frozen_snapshot_id"] = matched["values"]["snapshot_id"] if matched else None
                row[column + "_frozen_catalog_id"] = origin_zone.get("universe_snapshot_id") if origin_zone else None
                row[column + "_rule_hash"] = policies[side].rule_hash
                row[column + "_valid_until_ms"] = receipt.valid_until_ms if receipt else None
                row[column + "_admission_id"] = canonical_hash((
                    bars_book, journal.segment, decision, row["qi_catalog_id"], row["qi_heatmap_catalog_id"],
                    row["qi_heatmap_snapshot_id"], row[column+"_frozen_snapshot_id"], row[column+"_frozen_catalog_id"],
                    perspective, universe_mode, policies[side].rule_hash, gate_reason,
                ))
        rows.append(row)
    return _with_price_bars(pd.DataFrame(rows), bars)


def register_entry_filters(*, liquidity_source="pivot", require_mss=True, decision_delay_ms=None, sweep_minutes=15):
    from .algomaker import _column_reader, _register_specs
    gates = _gate_columns(liquidity_source, require_mss, decision_delay_ms, sweep_minutes)
    _register_specs([(column.upper(), _column_reader(column, VERSION), []) for column in gates.values()],
                    "QuantInsight Bybit directional liquidity sweep" + (" and 2h MSS" if require_mss else ""))


def bind_entries(strategy, *, liquidity_source="pivot", require_mss=True, decision_delay_ms=None, sweep_minutes=15):
    """Apply the selected directional gate before scoring a native StrategyDef."""
    from mm_engine.strategy.ast import IndicatorDecl, all_of, cmp_gt, const, ref

    gates = _gate_columns(liquidity_source, require_mss, decision_delay_ms, sweep_minutes)
    register_entry_filters(liquidity_source=liquidity_source, require_mss=require_mss,
                           decision_delay_ms=decision_delay_ms, sweep_minutes=sweep_minutes)
    fields = {"entry": "long", "entry_long": "long", "entry_short": "short"}
    entries = {field: side for field, side in fields.items() if getattr(strategy, field) is not None}
    if not entries:
        raise ValueError("strategy needs an existing entry")
    reserved = {name for preset in _PRESET_GATES.values() for name in preset.values()}
    for mss in (False, True):
        reserved.update(_gate_columns("pivot", mss, sweep_minutes=120).values())
    if any(decl.id in reserved or decl.id.rpartition("_d")[0] in reserved for decl in strategy.indicators):
        raise ValueError("strategy already bound or reserved entry filter alias in use")
    columns = sorted({gates[side] for side in entries.values()})
    changes = {"indicators": [*strategy.indicators, *(IndicatorDecl(id=c, code=c.upper()) for c in columns)]}
    for field, side in entries.items():
        column = gates[side]
        changes[field] = all_of(getattr(strategy, field), cmp_gt(ref(column, "valid"), const(.5)),
                                cmp_gt(ref(column, "value"), const(.5)))
    return strategy.model_copy(update=changes)


def screen_oos(net_closed_pnls, mark_to_market_equity, *, complete, initial_capital=CAPITAL,
               min_profit_factor="1.3", max_drawdown_pct=20):
    """Screen an independent OOS ledger with exact PF (exclusive) and drawdown (inclusive) thresholds.

    PnLs must include fills, fees and allocated funding. Equity includes unrealized PnL and all costs.
    Display ratios are secondary to the exact cross-products used to decide the gates.
    """
    if type(complete) is not bool:
        raise TypeError("complete must attest OOS price, trade, cost and equity coverage")

    def amounts(series):
        if isinstance(series, (str, bytes, Mapping)):
            raise ValueError("expected a numeric series")
        try:
            return [Fraction(Decimal(str(x))) for x in series]
        except (TypeError, ValueError, ZeroDivisionError, OverflowError, InvalidOperation) as exc:
            raise ValueError("OOS evidence requires finite numeric values") from exc

    def display(number):
        return str(Decimal(number.numerator) / Decimal(number.denominator))

    report = {"outcome": "UNAVAILABLE", "reasons": [], "profit_factor": None, "max_drawdown_pct": None}
    capital, threshold, ceiling = amounts((initial_capital, min_profit_factor, max_drawdown_pct))
    if capital <= 0 or threshold <= 0 or not 0 <= ceiling <= 100:
        raise ValueError("Invalid initial capital, profit factor threshold or drawdown ceiling")
    if not complete:
        report["reasons"].append("incomplete_oos_ledger")
        return report
    pnl, equity = amounts(net_closed_pnls), amounts(mark_to_market_equity)
    if len(equity) < 2 or equity[0] != capital:
        report["reasons"].append("missing_equity_path_or_wrong_initial_capital")
    else:
        peak, dd = equity[0], Fraction(0)
        for amount in equity:
            peak = max(peak, amount)
            dd = max(dd, (peak - amount) / peak)
        report["max_drawdown_pct"] = display(dd * 100)
    gains, losses = sum((x for x in pnl if x > 0), Fraction(0)), -sum((x for x in pnl if x < 0), Fraction(0))
    if not losses:
        report["reasons"].append("no_closed_trades" if not pnl else "no_losing_trades_for_finite_pf")
    else:
        report["profit_factor"] = display(gains / losses)
    if report["reasons"]:
        return report
    if gains <= threshold * losses:
        report["reasons"].append(f"profit_factor_not_above_{display(threshold)}")
    if 100 * dd > ceiling:
        report["reasons"].append(f"max_drawdown_exceeds_{display(ceiling)}_pct")
    report["outcome"] = "FAIL" if report["reasons"] else "PASS"
    return report
