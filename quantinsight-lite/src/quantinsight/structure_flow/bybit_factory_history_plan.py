"""Enumerate all Bybit research jobs observed across a half-open UTC decision interval."""
from __future__ import annotations

from quantinsight.market_data.bybit_universe import BybitStockSnapshot, UniverseUnavailable, bybit_universe_at
from .bybit_factory import DAY_MS, factory_settings, research_input
from .common import clock, canonical_hash


def historical_research_input(catalogs, *, start_ms, end_ms, max_age_ms=DAY_MS, liquidity_source="pivot", require_mss=True,
                              decision_delay_ms=None, sweep_minutes=15, asset_class="crypto"):
    """Union jobs over [start_ms,end_ms); each admission carries its own contract specification.

    The union is a retrospective scheduling aid. Strategy eligibility at each decision
    requires the corresponding admission interval and a fresh quantitative data receipt.
    """
    start, end, ttl = clock(start_ms), clock(end_ms), clock(max_age_ms)
    preset = dict(liquidity_source=liquidity_source, require_mss=require_mss,
                  decision_delay_ms=decision_delay_ms, sweep_minutes=sweep_minutes)
    settings = factory_settings(**preset)
    if end <= start:
        raise ValueError("expected nonempty half-open decision interval")
    # Exclude later evidence from the plan hash; deduplicate identical archived receipts.
    if asset_class not in ("crypto", "stock_perpetuals"):
        raise ValueError("unknown Bybit asset class")
    inputs = {s.snapshot_id: s for s in catalogs if s.available_at_ms < end
              and isinstance(s, BybitStockSnapshot) == (asset_class == "stock_perpetuals")}
    ordered = sorted(inputs.values(), key=lambda s: (s.available_at_ms, s.snapshot_id))
    cuts = {start, end}
    for snapshot in ordered:
        for t in (snapshot.available_at_ms, snapshot.observed_from_ms + ttl + 1):
            if start < t < end:
                cuts.add(t)
    boundaries = sorted(cuts)
    epochs, winners = [], {}
    current_rank = None
    next_catalog = 0
    for left, right in zip(boundaries, boundaries[1:]):
        while next_catalog < len(ordered) and ordered[next_catalog].available_at_ms <= left:
            new = ordered[next_catalog]
            rank = new.observation_rank
            if current_rank is None or rank > current_rank:
                current_rank, winners = rank, {}
            if rank == current_rank:
                winners[new.snapshot_id] = new
            next_catalog += 1
        try:
            selected = bybit_universe_at(winners.values(), decision_at_ms=left, max_age_ms=ttl, asset_class=asset_class)
            identifier, reason = selected.snapshot_id, None
        except UniverseUnavailable as exc:
            identifier, reason = None, str(exc)
        if epochs and (epochs[-1]["catalog_id"], epochs[-1]["reason"]) == (identifier, reason):
            epochs[-1]["end_ms"] = right
        else:
            epochs.append({"start_ms": left, "end_ms": right, "catalog_id": identifier, "reason": reason})

    jobs, summaries = {}, {}
    for epoch in epochs:
        identifier = epoch["catalog_id"]
        if identifier is None:
            continue
        selected = inputs[identifier]
        left, right = epoch["start_ms"], epoch["end_ms"]
        plan = research_input(selected, decision_at_ms=left, max_age_ms=ttl, **preset)
        summaries[identifier] = plan["catalog"]
        for job in plan["jobs"]:
            symbol = job["data"]["symbol"]
            contract = selected.contract_at(symbol, decision_at_ms=left, max_age_ms=ttl)
            # Future native delisting schedules, when known, expire the admission inside the epoch.
            admitted_until = min(right, contract.delivery_time_ms) if contract.delivery_time_ms is not None else right
            entry = jobs.setdefault(job["book"], {"book": job["book"], "data": job["data"], "admissions": []})
            spec = {key: value for key, value in job.items() if key not in ("book", "data")}
            entry["admissions"].append({"start_ms": left, "end_ms": admitted_until, "catalog_id": identifier,
                                        "launch_time_ms": contract.launch_time_ms, "delivery_time_ms": contract.delivery_time_ms,
                                        "symbol_id": contract.symbol_id, **spec})

    result = {**settings, "universe_mode": "point_in_time", "universe_max_age_ms": ttl,
              "start_ms": start, "end_ms": end, "intervals": epochs,
              "input_catalog_ids": sorted(inputs), "catalogs": [summaries[key] for key in sorted(summaries)],
              "jobs": [jobs[key] for key in sorted(jobs)]}
    if asset_class == "stock_perpetuals":
        result["assetClass"] = asset_class
    result["plan_hash"] = canonical_hash(result)
    return result
