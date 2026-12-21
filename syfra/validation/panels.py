"""Matched allocation on predecision attributes. Results are joined only after selection."""
from collections import defaultdict
from decimal import Decimal as D
from fractions import Fraction
from random import Random

from .experiment import Unsupported
from .sources import digest

MEASURES = ("net", "gross", "fees", "funding", "closed", "mark", "trades", "opened")


def allocate(groups, choose, key):
    """The selection function has no access to outcome columns."""
    selected = {}
    for group, signals in groups.items():
        ids = set(choose(tuple(signals)))
        if ids - {s[key] for s in signals}:
            raise ValueError("selection outside the risk set")
        selected[group] = ids
    return selected


def summarize(groups, selected, outcomes, key):
    count, sums, control = 0, defaultdict(D), defaultdict(D)
    for group, signals in groups.items():
        chosen = selected[group]
        count += len(chosen)
        for measure in MEASURES:
            values = [(s[key], D(str(outcomes[group, s[key]][measure]))) for s in signals]
            sums[measure] += sum(v for identity, v in values if identity in chosen)
            control[measure] += sum(v for _, v in values) * len(chosen) / len(values)
    if not count:
        return dict(selected=0, difference=None)
    def scores(totals):
        return dict(**{k: float(v) for k, v in totals.items()}, expectation=float(totals["net"] / count),
                    grossExpectation=float(totals["gross"] / count),
                    closedPerTrade=float(totals["closed"] / totals["trades"]) if totals["trades"] else None)
    return dict(selected=count, base=scores(control), candidate=scores(sums),
                difference=float((sums["net"] - control["net"]) / count),
                doubleFeeDelta=float((sums["net"] - control["net"] - sums["fees"] + control["fees"]) / count))


def matched(signals, outcomes, *, strata, key, cluster, choose, seed, draws, comparisons):
    """Equal-count draws within each stratum. Shared priorities preserve repeated contract identity."""
    groups = defaultdict(list)
    seen = set()
    for s in signals:
        group = tuple(s[k] for k in strata)
        if (group, s[key]) in seen:
            raise ValueError("duplicate unit")
        groups[group].append(s)
        seen.add((group, s[key]))
    for group in groups:
        groups[group].sort(key=lambda s: s[key])
    selected = allocate(groups, choose, key)
    if set(outcomes) != seen or any(v is None or "missing" in v for v in outcomes.values()):
        raise Unsupported("cobertura posterior incompleta, sem substituição ou exclusão")
    result = summarize(groups, selected, outcomes, key)
    if not result["selected"]:
        return result
    result["selectionHash"] = digest([[g, sorted(v)] for g, v in sorted(selected.items())])
    result["windows"] = [dict(window=w, **summarize({g: s for g, s in groups.items() if g[0] == w},
                                                     selected, outcomes, key)) for w in sorted({g[0] for g in groups})]
    # Contribution relative to the matched expectation, summed by identity
    # across simultaneous alternatives and all windows before taking magnitudes.
    contribution = defaultdict(D)
    for g, cohort in sorted(groups.items()):
        weight = D(len(selected[g])) / len(cohort)
        for s in cohort:
            exposure = int(s[key] in selected[g]) - weight
            contribution[s[cluster]] += exposure * D(str(outcomes[g, s[key]]["net"]))
    mass = sum(map(abs, contribution.values()))
    result["concentration"] = dict(cluster=cluster, count=len(contribution),
                                   largestAbsoluteShare=float(max(map(abs, contribution.values())) / mass) if mass else None)
    if not draws:
        return result
    identities = sorted({s[cluster] for s in signals})
    populations = []
    for g, cohort in sorted(groups.items()):
        if len({s[cluster] for s in cohort}) != len(cohort):
            raise Unsupported("agrupamento do controle ambíguo")
        populations.append((len(selected[g]), [(s[cluster], D(str(outcomes[g, s[key]]["net"]))) for s in cohort]))
    rng = Random(seed)
    samples = []
    for _ in range(draws):
        priority = {c: rng.random() for c in identities}
        total = sum(sum(v for _, v in sorted(rows, key=lambda x: priority[x[0]])[:k]) for k, rows in populations)
        samples.append(total / result["selected"])
    samples.sort()
    # sum(float) depends on the Python runtime. Keep both sides and the tail
    # comparison decimal through the last aggregation, including exact ties.
    observed = sum(D(str(outcomes[g, ident]["net"])) for g in selected for ident in sorted(selected[g])) / result["selected"]
    tail = (1 + sum(x >= observed for x in samples)) / (draws + 1)
    result["random"] = dict(draws=draws, seed=seed, cluster=cluster,
                            range95=[float(samples[int(.025 * draws)]), float(samples[int(.975 * draws)])],
                            mean=float(sum(samples) / draws), upperTail=tail, adjustedTail=min(1, comparisons * tail))
    return result


def factory_study(panel, p):
    """A frozen exploratory family. Do not choose a specification by its forward results."""
    floors = p["sensitivityMinTrades"]
    known, outcomes, unselected = [], {}, []
    trace = []
    for row in panel:
        if not row["eligible"]:
            continue
        info = {k: row[k] for k in ("window", "contract", "strategy", "exit", "approved", "available",
                                    "trainingTrades", "gains", "losses")}
        known.append(info)
        outcomes[(info["window"], info["exit"]), info["strategy"]] = row["result"]
        if not info["approved"]:
            unselected.append(row)
    def admitted(rows, floor=0):
        return [r["strategy"] for r in rows if r["approved"] and r["trainingTrades"] >= floor]
    def high_pf(rows):
        sorted_rows = sorted(rows, key=lambda r: (-Fraction(r["gains"]) / Fraction(r["losses"]), r["strategy"]))
        return [r["strategy"] for r in sorted_rows[:(len(rows) + 1) // 2]]
    def compare(cohort, rule, draws=0):
        subset = {((s["window"], s["exit"]), s["strategy"]): outcomes[(s["window"], s["exit"]), s["strategy"]]
                  for s in cohort}
        return matched(cohort, subset, strata=p["strata"], key="strategy", cluster="contract", choose=rule,
                       seed=p["seed"], draws=draws, comparisons=p["comparisons"])
    primary = compare(known, admitted, p["draws"])
    if not primary["selected"]:
        raise Unsupported("sem aprovações")
    sensitivity = [dict(minimumTrades=floor, **compare(known, lambda rows: admitted(rows, floor))) for floor in floors]
    approved = [r for r in known if r["approved"]]
    pf = compare(approved, high_pf, p["draws"])
    for w in primary["windows"]:
        trace.append(dict(id="window-" + str(w["window"]), **w))
    return dict(primary=primary, sensitivity=sensitivity, highPF=pf, trace=trace,
                rejected=dict(count=len(unselected), meanNet=(float(sum(D(r["result"]["net"]) for r in unselected)
                                                             / len(unselected)) if unselected else None)))
