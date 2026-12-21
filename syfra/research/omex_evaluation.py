"""Evaluate the historical OMEX preset over a frozen calibration and OOS split."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from itertools import product
from typing import TYPE_CHECKING

from .journal import ResearchError, digest
from .omex_data import OmexDataError, tunnel_origin
from .omex_reactions import (
    BAR_MS, STRUCTURE_MS, FUNDING_MAX_AGE_MS, FAMILIES, TIMINGS, VARIANTS, Candidate, Observation,
    compare_variants, evaluate_reactions, execution_evidence,
)
from .omex_study import ENTRY_WINDOW_SECONDS, EXIT_HORIZON_BARS, SPREAD_LIMIT_BPS, timestamp

if TYPE_CHECKING:
    from .omex_history import FlowCut
    from .omex_tunnel_market import ReconciledFunding


WARMUP_MS = 2 * 24 * 60 * 60 * 1000
AGE_GRID = (4, 8, 16, 32)
FUNDING_GRID = tuple(Decimal(value) for value in ("-0.0001", "0", "0.0001", "0.0003"))
FLOW_GRID = tuple(Decimal(value) for value in ("0", "1", "3", "5"))
FEE_BPS = Decimal("5.5")


def json_values(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: json_values(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [json_values(item) for item in value]
    return value


def mark_outcome(row, marks, period_end):
    horizon = row.candidate.authorized_at_ms + EXIT_HORIZON_BARS * BAR_MS
    mark = marks.get(horizon)
    if mark is None or mark.available_at_ms >= period_end:
        return None
    result = {"mark": mark.close, "horizonMs": horizon, "markEvidence": mark.evidence_id}
    boundary = marks.get(row.candidate.authorized_at_ms)
    if boundary is not None:
        side = 1 if row.candidate.side == "long" else -1
        result.update(authorizationClose=boundary.close, authorizationMarkEvidence=boundary.evidence_id,
                      directionalReturnBps=(mark.close / boundary.close - 1) * (side * 10_000))
    return result


def execution_outcome(row, mark):
    long = row.candidate.side == "long"
    entry = row.quote.ask if long else row.quote.bid
    ratio = mark["mark"] / entry
    net = (ratio - 1) * (10_000 if long else -10_000) - FEE_BPS * (1 + ratio)
    return {"mark": mark["mark"], "horizonMs": mark["horizonMs"], "entry": entry,
            "netReturnBps": net, "markEvidence": mark["markEvidence"]}


def operation(symbol, row, result, reference, cutoff_spread, cutoff_flow):
    candidate = row.candidate
    return json_values({
        "id": digest([symbol, candidate.identity]), "symbol": symbol,
        "family": candidate.family, "timing": candidate.timing, "side": candidate.side,
        "firstTouchOpenMs": candidate.touch.open_ms, "firstTouchEvidence": candidate.touch.evidence_id,
        "reactionEndMs": candidate.reaction.end_ms, "reactionEvidence": candidate.reaction.evidence_id,
        "authorizedAtMs": candidate.authorized_at_ms, "expiresAtMs": candidate.expires_at_ms,
        "zone": asdict(candidate.zone), "frozenPivot": candidate.pivot,
        "frozenStructure": asdict(candidate.frozen_structure), "authorizationContext": asdict(candidate.context),
        "spreadStatus": row.status, "spreadBps": row.spread_bps,
        "quote": asdict(row.quote) if row.quote else None,
        "funding": asdict(row.funding) if row.funding else None,
        "positionFlow": asdict(row.position_flow) if row.position_flow else None,
        "outcome": result, "reference": reference,
        "cutoffSpread": asdict(cutoff_spread) if cutoff_spread else None,
        "cutoffSpreadStatus": cutoff_spread_status(cutoff_spread),
        "cutoffPositionFlow": asdict(cutoff_flow) if cutoff_flow else None,
    })


def record_reconciled_market(entry, row, receipts, settled):
    candidate = row.candidate
    entry["marketHistoryPerspective"] = "reconciled"
    entry["marketClocks"] = {
        "firstTouchReceivedAtMs": receipts.get(candidate.touch.open_ms),
        "reactionReceivedAtMs": receipts.get(candidate.reaction.open_ms),
        "availabilityAtDecisionVerified": False,
    }
    for name in ("frozenStructure", "authorizationContext"):
        frame = entry[name]
        frame["available_at_ms"] = None
        frame["evaluation_cutoff_ms"] = frame["end_ms"]
    entry["settledFundingHistory"] = json_values(asdict(settled)) if settled is not None else None


def complete_window(window, counts):
    return (window["candlesObserved"] == window["candlesExpected"] and
            window["structuresObserved"] == window["structuresExpected"] and
            counts.get("candidates", 0) == counts.get("comparable", 0) + counts.get("spread_exceeds_limit", 0))


def comparison_rows(rows, observed, training_start, oos_start, oos_end, *, variants=VARIANTS, cohort=None):
    def score(entries, start_ms, end_ms):
        values = [observed[id(row)][1] for row in entries if start_ms <= row.candidate.touch.open_ms < end_ms]
        return sum(values) / len(values) if values else None

    comparisons = compare_variants(rows, oos_start_ms=oos_start, oos_end_ms=oos_end,
                                   training_start_ms=training_start, max_age_grid=AGE_GRID, funding_grid=FUNDING_GRID,
                                   flow_grid=FLOW_GRID, score=score, variants=variants, cohort=cohort)
    return [{
        "family": row.family, "timing": row.timing, "filter": row.variant, "lifetimeBars": row.max_age_bars,
        "fundingThreshold": row.funding_threshold, "flowThresholdPct": row.flow_threshold,
        "trainingMeanBps": row.training_score, "oosMeanBps": row.oos_score,
        "observations": len(row.entries), "operationIds": [observed[id(entry)][0] for entry in row.entries],
    } for row in comparisons]


@dataclass(frozen=True)
class ReconciledSignal:
    candidate: Candidate
    funding: Observation | ReconciledFunding | None
    position_flow: FlowCut | None


def historical_funding_at(rows, cutoffs, cutoff):
    index = bisect_right(cutoffs, cutoff) - 1
    if index >= 0 and cutoff - cutoffs[index] <= FUNDING_MAX_AGE_MS:
        return rows[index]
    return None


def cutoff_spread_status(spread):
    if spread is None or spread.within_15bps is None:
        return "missing_bbo"
    return "eligible" if spread.within_15bps else "spread_exceeds_limit"


def historical_inputs(origin, symbol, cutoffs, *, progress=None):
    quotes, flows, errors = {}, {}, {}
    if not origin or not cutoffs:
        return quotes, flows, errors
    from .omex_history import OmexHistoryError, read_cutoffs
    # Keep the snapshot evidence that succeeded if the other endpoint is unavailable.
    for field, storage in (("spread", quotes), ("flow", flows)):
        if progress:
            progress("Consultando spread no corte" if field == "spread" else "Consultando Position Flow histórico")
        try:
            cuts = read_cutoffs(origin, symbol, cutoffs, include_spread=field == "spread", include_flow=field == "flow")
        except OmexDataError as exc:
            errors[field] = str(exc)
            cuts = exc.partial if isinstance(exc, OmexHistoryError) else ()
        for cut in cuts:
            if cut.symbol == symbol and cut.cutoff_ms in cutoffs:
                storage[cut.cutoff_ms] = getattr(cut, field)
    return quotes, flows, errors


def evaluate_study(profile, training_start, oos_start, oos_end, *, progress=None):
    from .omex_tunnel_clusters import cluster_symbols, read_clusters
    from .omex_tunnel_market import derive_structures, read_market

    def report(message):
        if progress:
            progress(message)

    report("Consultando os ativos do OMEX.")
    try:
        origin = tunnel_origin()
        if not origin:
            raise OmexDataError("Configure SYFRA_OMEX_URL com o endereço local do túnel OMEX.")
        universe = profile.get("symbols") or cluster_symbols(origin)
    except OmexDataError as exc:
        raise ResearchError(str(exc), 503) from exc
    if not universe:
        raise ResearchError("O túnel OMEX ainda não disponibiliza ativos para o replay histórico.", 409)

    warmup_start = max(0, training_start - WARMUP_MS)
    cutoff_counts = Counter()
    flow_perspectives = set()
    market_perspectives = set()
    # Paired filters share the same observed quote and mark for a causal cut.
    coverage, operations = [], {}
    comparable, outcomes, references, reference_outcomes = [], {}, [], {}
    retrospective, retrospective_outcomes = [], {}
    retrospective_funding, retrospective_funding_outcomes = [], {}
    for ordinal, symbol in enumerate(universe, 1):
        label = f"{symbol} ({ordinal}/{len(universe)})"

        def phase(message):
            report(f"{label} · {message}")

        def cluster_progress(done, total, requests):
            phase(f"Clusters OMEX · {done}/{total} janelas concluídas · {requests} consultas enviadas.")

        try:
            phase("Consultando candles e funding da Bybit.")
            market = read_market(origin, symbol, warmup_start, oos_end)
            candles = tuple(candle for candle in market.candles if candle.minutes == 15)
            if not candles:
                raise OmexDataError("O túnel OMEX não retornou candles fechados da Bybit para o período solicitado.")
            phase("Consultando clusters históricos.")
            clusters = read_clusters(origin, symbol, warmup_start, oos_end,
                                     progress=cluster_progress if progress else None)
        except OmexDataError as exc:
            coverage.append({"symbol": symbol, "eligible": 0, "spreadUnverified": 0, "unavailable": str(exc)})
            continue
        structures = market.structures
        reconciled_market = market.candle_perspective == "reconciled"
        market_perspectives.add(market.candle_perspective)
        settled_cutoffs = tuple(rate.effective_ms for rate in market.reconciled_funding)
        if reconciled_market:
            # The reference uses the observed market values on their economic bar grid.
            # A REST download clock cannot establish when the candle became knowable.
            bar_clock = tuple(replace(candle, available_at_ms=candle.end_ms) for candle in market.candles)
            candles = tuple(candle for candle in bar_clock if candle.minutes == 15)
            structures = derive_structures(bar_clock)
        marks = {candle.end_ms: candle for candle in candles}
        analysis = evaluate_reactions(candles, clusters.zones, structures, max_age_bars=max(AGE_GRID))
        candidates = tuple(candidate for candidate in analysis.candidates
                           if (training_start <= candidate.touch.open_ms and candidate.authorized_at_ms < oos_start)
                           or (oos_start <= candidate.touch.open_ms and candidate.authorized_at_ms < oos_end))
        cutoffs = {candidate.authorized_at_ms for candidate in candidates}
        cutoff_quotes, cutoff_flow, history_errors = historical_inputs(origin, symbol, cutoffs, progress=phase)
        admission_inputs = ((), (), ()) if reconciled_market else (market.quotes, market.funding, market.position_flow)
        rows = execution_evidence(candidates, *admission_inputs, max_spread_bps=SPREAD_LIMIT_BPS)
        counts = Counter()
        clock_coverage = {"training": Counter(), "oos": Counter()}
        seen_cutoffs = {"training": set(), "oos": set()}
        for row in rows:
            touch = row.candidate.touch.open_ms
            authorized = row.candidate.authorized_at_ms
            if training_start <= touch and authorized < oos_start:
                split, end = "training", oos_start
            elif oos_start <= touch and authorized < oos_end:
                split, end = "oos", oos_end
            else:
                continue
            observed = clock_coverage[split]
            observed["candidates"] += 1
            observed[row.status] += 1
            if row.funding is None:
                observed["missingFunding"] += 1
            settled = historical_funding_at(market.reconciled_funding, settled_cutoffs, authorized)
            if settled is not None:
                observed["reconciledFunding"] += 1
            if row.position_flow is not None:
                flow_perspectives.add("as_known")
            else:
                observed["missingPositionFlow"] += 1
            cut_quote, cut_flow = cutoff_quotes.get(authorized), cutoff_flow.get(authorized)
            cut_status = cutoff_spread_status(cut_quote)
            if authorized not in seen_cutoffs[split]:
                seen_cutoffs[split].add(authorized)
                spread_observed = cut_status != "missing_bbo"
                observed["cutoffSpreadObserved" if spread_observed else "cutoffSpreadUnverified"] += 1
                if split == "oos":
                    cutoff_counts["observed" if spread_observed else "unverified"] += 1
                if cut_status == "spread_exceeds_limit":
                    observed["cutoffSpreadExceedsLimit"] += 1
                if cut_flow is not None and cut_flow.value is not None:
                    observed["reconciledPositionFlow"] += 1
                    flow_perspectives.add("reconciled")
                else:
                    observed["missingReconciledPositionFlow"] += 1
            mark = mark_outcome(row, marks, end)
            reference_spread = row.status if cut_status == "missing_bbo" else cut_status
            reference = (mark if mark and "directionalReturnBps" in mark
                         and reference_spread != "spread_exceeds_limit" else None)
            result = execution_outcome(row, mark) if row.paired and mark else None
            if row.paired and result is None:
                observed["missingOutcome"] += 1
            if result is not None:
                comparable.append(row)
                observed["comparable"] += 1
            if split == "oos":
                counts["eligible"] += result is not None
                counts["spreadUnverified"] += row.status == "missing_bbo"
            entry = operation(symbol, row, result, reference, cut_quote, cut_flow)
            entry["split"] = split
            if reconciled_market:
                record_reconciled_market(entry, row, market.candle_receipts, settled)
            operations[entry["id"]] = entry
            if result is not None:
                outcomes[id(row)] = (entry["id"], result["netReturnBps"])
            if reference is not None:
                observed["referenceCuts"] += 1
                reference_score = (entry["id"], reference["directionalReturnBps"])
                if reconciled_market:
                    signal = ReconciledSignal(row.candidate, settled, None)
                    retrospective_funding.append(signal)
                    retrospective_funding_outcomes[id(signal)] = reference_score
                else:
                    references.append(row)
                    reference_outcomes[id(row)] = reference_score
                if cut_flow is not None and cut_flow.value is not None:
                    signal = ReconciledSignal(row.candidate, row.funding or settled, cut_flow)
                    retrospective.append(signal)
                    retrospective_outcomes[id(signal)] = reference_score
        available = {
            "candles15m": len(candles), "structures2h": len(structures), "zones": len(clusters.zones),
            "bybitQuotes": len(market.quotes), "funding": len(market.funding),
            "reconciledFunding": len(market.reconciled_funding), "positionFlow": len(market.position_flow),
        }
        coverage_windows = {}
        for split, start, end in (("training", training_start, oos_start), ("oos", oos_start, oos_end)):
            closed = sum(start <= candle.open_ms < end for candle in candles)
            structure = {frame.end_ms for frame in structures if frame.valid and start <= frame.end_ms < end}
            coverage_windows[split] = {"candlesObserved": closed, "candlesExpected": (end - start) // BAR_MS,
                                       "structuresObserved": len(structure), "structuresExpected": (end - start) // STRUCTURE_MS}
        item = {"symbol": symbol, "eligible": counts["eligible"], "spreadUnverified": counts["spreadUnverified"],
                "sourceHash": digest([market.source_hash, clusters.source_hash]), "inputRows": available,
                "marketCoverage": market.coverage, "marketHistoryPerspective": market.candle_perspective,
                "clusterPublications": len(clusters.publications),
                "reactions": analysis.coverage,
                "training": dict(clock_coverage["training"]), "oos": dict(clock_coverage["oos"]),
                "calendarCoverage": coverage_windows}
        if clusters.errors:
            item["clusterHistoryErrors"] = clusters.errors
        if history_errors:
            item["historyErrors"] = history_errors
        coverage.append(item)

    if all("unavailable" in row for row in coverage):
        raise ResearchError(coverage[0]["unavailable"], 503)

    report("Comparando variantes e calculando a cobertura do estudo OMEX.")
    market_perspective = "mixed" if len(market_perspectives) == 2 else next(iter(market_perspectives))
    periods = (training_start, oos_start, oos_end)
    variants = comparison_rows(comparable, outcomes, *periods)
    reference_groups = [
        {"filters": "funding_and_position_flow", "variants": comparison_rows(
            references, reference_outcomes, *periods, cohort=lambda row: True)},
        {"filters": "funding", "variants": comparison_rows(
            references, reference_outcomes, *periods, variants=("base", "funding"), cohort=lambda row: True)},
        {"filters": "funding_and_reconciled_position_flow", "positionFlowPerspective": "reconciled",
         "marketHistoryPerspective": market_perspective,
         "variants": comparison_rows(retrospective, retrospective_outcomes, *periods, cohort=lambda row: True)},
    ]
    if "reconciled" in market_perspectives:
        reference_groups.append({
            "filters": "reconciled_funding", "marketHistoryPerspective": "reconciled",
            "variants": comparison_rows(retrospective_funding, retrospective_funding_outcomes, *periods,
                                        variants=("base", "funding"), cohort=lambda row: True),
        })
    scored = sum(item["oosMeanBps"] is not None for item in variants)
    reference_scored = {(item["family"], item["timing"], item["filter"]) for group in reference_groups
                        for item in group["variants"] if item["oosMeanBps"] is not None}
    expected = len(FAMILIES) * len(TIMINGS) * len(VARIANTS)
    full_coverage = all(item["eligible"] and all(complete_window(window, item[split])
                        for split, window in item["calendarCoverage"].items()) for item in coverage)
    flow_perspective = "mixed" if len(flow_perspectives) == 2 else next(iter(flow_perspectives), "unavailable")
    summary = {
        "trainingStart": timestamp(training_start), "oosStart": timestamp(oos_start), "oosEnd": timestamp(oos_end),
        "spreadLimitBps": SPREAD_LIMIT_BPS, "variants": len(variants), "symbols": len(coverage),
        "referenceVariants": len(reference_scored), "positionFlowPerspective": flow_perspective,
        "marketHistoryPerspective": market_perspective,
        "cohortStatus": "insufficient" if not scored else "complete" if scored == expected and full_coverage else "partial",
        "coverage": [{field: row[field] for field in ("symbol", "eligible", "spreadUnverified")} for row in coverage],
        "cutoffSpreadCoverage": {key: cutoff_counts[key] for key in ("observed", "unverified")},
    }
    return json_values({
        "schemaVersion": 1, "kind": "syfra.omex-study", "summary": summary, "coverage": coverage,
        "method": {
            "source": "OMEX pelo túnel",
            "reactionFrame": "Bybit 15m LAST", "structureFrame": "Bybit 2h", "entryWindowSeconds": ENTRY_WINDOW_SECONDS,
            "spreadBps": SPREAD_LIMIT_BPS, "ageGridBars": AGE_GRID, "fundingGrid": FUNDING_GRID, "flowGridPct": FLOW_GRID,
            "exitHorizonBars": EXIT_HORIZON_BARS, "feeBpsPerSide": FEE_BPS,
            "score": "Média do retorno direcional em 8 candles de 15m, com entrada no BBO e saída marcada no fechamento.",
            "funding": "Taxa como filtro. A série REST de liquidações serve à comparação retrospectiva pela hora do evento.",
            "spreadEvidence": "Primeiro bid/ask Bybit observado após disponibilidade dos insumos de admissão e antes de expirar.",
        },
        "cohorts": [
            {"family": family, "timing": timing,
             "trainingCuts": sum(row.candidate.authorized_at_ms < oos_start for row in comparable
                                 if (row.candidate.family, row.candidate.timing) == (family, timing)),
             "oosCuts": sum(row.candidate.authorized_at_ms >= oos_start for row in comparable
                            if (row.candidate.family, row.candidate.timing) == (family, timing))}
            for family, timing in product(FAMILIES, TIMINGS)
        ],
        "variants": variants, "operations": list(operations.values()),
        "referenceComparisons": {
            "measure": "Variação direcional a partir do fechamento autorizador em oito candles de 15m, em bps.",
            "spread": "O bid/ask histórico valida o spread imediatamente antes do corte. Se o corte não foi capturado, "
                      "use a evidência pós-autorização quando disponível ou marque ausência de validação.",
            "groups": reference_groups,
        },
    })
