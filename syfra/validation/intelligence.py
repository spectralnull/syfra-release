"""Selection experiments over point-in-time feature cards and separate, delayed labels."""
from collections import defaultdict
from decimal import Decimal as D
from itertools import combinations
from math import ceil, sqrt
from random import Random

from .experiment import Unsupported
from .panels import MEASURES, summarize
from .sources import digest
from .sweep_archive import require


def ranks(values):
    """Zero-based midranks, including ties that span quantile boundaries."""
    order = sorted(range(len(values)), key=values.__getitem__)
    result = [None] * len(values)
    start = 0
    while start < len(order):
        stop = start + 1
        while stop < len(order) and values[order[start]] == values[order[stop]]:
            stop += 1
        for i in order[start:stop]:
            result[i] = (start + stop - 1) / 2
        start = stop
    return result


def spearman(x, y):
    require(len(x) == len(y), "pares divergentes")
    center = (len(x)-1) / 2
    a, b = ([v-center for v in ranks(values)] for values in (x, y))
    scale = sqrt(sum(v*v for v in a) * sum(v*v for v in b))
    return sum(i*j for i, j in zip(a, b)) / scale if scale else None


def prepare(cards, p):
    """Only this projection may reach the selectors. No label or arbitrary sort callback."""
    groups, dates, seen = defaultdict(list), {}, set()
    for card in cards:
        w = card["window"]
        clock = card["available"], card["end"]
        require(card["start"] < clock[0] < clock[1] and dates.setdefault(w, clock) == clock
                and type(card["approved"]) is bool, "corte ou decisão divergente")
        group = tuple(card[k] for k in p["strata"])
        ident = card["strategy"]
        require((w, ident) not in seen, "unidade repetida")
        seen.add((w, ident))
        features = {}
        for key, direction in p["directions"].items():
            value = card["metrics"].get(key)
            if value is not None:
                x = D(str(value))
                require(x.is_finite() and direction in (-1, 1), "métrica de formação inválida")
                features[key] = x * direction
        groups[group].append(dict(strategy=ident, contract=card["contract"], approved=card["approved"],
                                  features=features, tie=digest([p["seed"], w, ident])))
    windows = p["windows"]
    require(sorted(dates) == windows and all(dates[a][1] <= dates[b][0] for a, b in zip(windows, windows[1:])),
            "janelas ausentes, fora de ordem ou sobrepostas")
    for cohort in groups.values():
        cohort.sort(key=lambda x: x["strategy"])
        require(len({r["contract"] for r in cohort}) == len(cohort), "controle com cluster ambíguo")
    return dict(sorted(groups.items())), dates


def choose(cohort, policy, pct=None):
    if policy == "factory":
        return {r["strategy"] for r in cohort if r["approved"]}
    keys = [policy] if pct is None else ["expectancy", "drawdown"]
    valid = [r for r in cohort if all(k in r["features"] for k in keys)]
    fixed = {r["strategy"] for r in cohort if r["approved"] and any(k not in r["features"] for k in keys)}
    quota = sum(r["approved"] for r in valid)
    def ranking(key):
        return lambda row: (-row["features"][key], row["tie"])
    valid.sort(key=ranking(keys[0]))
    if pct is not None:
        valid = sorted(valid[:max(ceil(len(valid)*pct/100), quota)], key=ranking(keys[1]))
    return fixed | {r["strategy"] for r in valid[:quota]}


def join_labels(cohorts, labels, dates):
    outcomes = {}
    for group, cohort in cohorts.items():
        cut, end = dates[group[0]]
        for row in cohort:
            ident = row["strategy"]
            item = labels.get((group[0], ident))
            if not item or "missing" in item:
                raise Unsupported("rótulo posterior ausente, sem remoção ou substituição")
            require(item["start"] == cut and item["end"] == end and item["known"] >= end,
                    "intervalo do rótulo divergente")
            r = {k: D(str(item[k])) for k in MEASURES}
            require(all(v.is_finite() for v in r.values()) and r["fees"] >= 0 and
                    r["gross"]-r["fees"]+r["funding"] == r["net"] == r["closed"]+r["mark"],
                    "resultado sem reconciliação")
            outcomes[group, ident] = r
    return outcomes


def walk(groups, dates, labels, p, write):
    """Choose before joining the current labels. Include only fully matured earlier folds."""
    grid = {f"combo-{pct}": pct for pct in p["grid"]}
    policies = ["factory", *sorted(p["directions"]), *grid]
    selections = {name: {} for name in [*policies, "walk"]}
    history, attempts, outcomes = [], [], {}
    for w in p["windows"]:
        cut, end = dates[w]
        ready = [h for h in history if h["known"] <= cut]
        prior = {key: sum(h["hits"][key] for h in ready) for key in grid}
        winner = max(grid, key=prior.get)
        current = {g: rows for g, rows in groups.items() if g[0] == w}
        for group, cohort in current.items():
            for name in policies:
                selections[name][group] = choose(cohort, name, grid.get(name))
            selections["walk"][group] = selections[winner][group]
            quota = len(selections["factory"][group])
            for name, selected in selections.items():
                require(len(selected[group]) == quota, "orçamento de seleção divergente")
                write(dict(stratum=group, policy=name, slots=quota, ids=sorted(selected[group]), cut=cut))
        # Log the pre-outcome choice separately from its realized scores.
        choices = {name: digest([[g, sorted(s[g])] for g in current]) for name, s in selections.items()}
        attempts.append(dict(window=w, cut=cut, end=end, trainWindows=[h["window"] for h in ready],
                             priorPositive=prior, chosen=winner, decisions=choices))
        results = join_labels(current, labels, dates)
        outcomes.update(results)
        history.append(dict(window=w, known=max(labels[g[0], i]["known"] for g, i in results),
                            hits={name: sum(results[g, i]["net"] > 0 for g in current
                                            for i in selections[name][g]) for name in grid}))
    require(len(outcomes) == len(labels), "rótulos fora do universo")
    return selections, outcomes, attempts


def controls(groups, results, p):
    """One common null per family. A cluster's random stream never depends on future membership."""
    streams = {r["contract"]: Random(digest([p["seed"], r["contract"]]))
               for rows in groups.values() for r in rows}
    populations = []
    for g, rows in groups.items():
        populations.append((sum(r["approved"] for r in rows),
                            [(r["contract"], results[g, r["strategy"]]["net"]) for r in rows]))
    hits, totals = [], []
    for _ in range(p["draws"]):
        priority = {key: rng.random() for key, rng in streams.items()}
        sample = [v for k, pop in populations for _, v in sorted(pop, key=lambda t: priority[t[0]])[:k]]
        hits.append(sum(v > 0 for v in sample))
        totals.append(sum(sample, D(0)))
    return sorted(hits), sorted(totals)


def compare(groups, selected, outcomes):
    score = summarize(groups, selected, outcomes, "strategy")
    n = score["selected"]
    if not n:
        raise Unsupported("sem vagas para comparar seleções")
    control = D(0)
    exposure = defaultdict(D)
    hits, total = 0, D(0)
    for g, rows in groups.items():
        weight = D(len(selected[g])) / len(rows)
        for r in rows:
            identity = r["strategy"]
            net = outcomes[g, identity]["net"]
            chosen = identity in selected[g]
            control += weight * (net > 0)
            hits += chosen and net > 0
            total += net if chosen else 0
            exposure[r["contract"]] += (int(chosen)-weight)*net
    mass = sum(map(abs, exposure.values()))
    score.update(hitRate=hits/n, baseHitRate=float(control/n), hitLift=float((hits-control)/n),
                 largestAbsoluteShare=float(max(map(abs, exposure.values()))/mass) if mass else None)
    return score, hits, total


def assess(groups, selections, outcomes, p):
    hits, totals = controls(groups, outcomes, p)
    def tail(sample, v):
        unadjusted = (1 + sum(x >= v for x in sample)) / (1 + len(sample))
        return dict(upper=unadjusted, adjusted=min(1, p["comparisons"]*unadjusted))
    report = {}
    for name, selected in selections.items():
        score, h, t = compare(groups, selected, outcomes)
        score.update(hitTail=tail(hits, h), netTail=tail(totals, t))
        windows = []
        for w in p["windows"]:
            fold = {g: rows for g, rows in groups.items() if g[0] == w}
            part, _, _ = compare(fold, selected, outcomes)
            windows.append(dict(window=w, slots=part["selected"], hitRate=part["hitRate"], hitLift=part["hitLift"],
                                meanNet=part["candidate"]["expectation"], difference=part["difference"]))
        score["windows"] = windows
        score["passesExploration"] = (all(x["adjusted"] < p["familyAlpha"] for x in
                                          (score["hitTail"], score["netTail"])) and
                                      all(f["hitLift"] > p["minimumHitLift"] and
                                          f["difference"] > p["minimumNetLift"] for f in windows))
        report[name] = score
    n = report["factory"]["selected"]
    def interval(sample):
        return [float(sample[int(q*len(sample))]/n) for q in (.025, .975)]
    return report, dict(meanNet=report["factory"]["base"]["expectation"],
                        hitRate=report["factory"]["baseHitRate"], slots=n, trials=p["draws"],
                        hitRange95=interval(hits), netRange95=interval(totals))


def weighted(pairs):
    usable = [(n, v) for n, v in pairs if v is not None]
    count = sum(n for n, _ in usable)
    return sum(n*v for n, v in usable)/count if count else None


def associations(groups, outcomes, p):
    """Spearman is computed inside each stratum. Aggregate by number of usable pairs."""
    metrics = {}
    names = sorted(p["directions"])
    for name in names:
        windows = []
        for w in p["windows"]:
            bins = [[] for _ in range(p["quantiles"])]
            pairs, coverage = [], 0
            for g, rows in groups.items():
                if g[0] != w:
                    continue
                valid = [r for r in rows if name in r["features"]]
                x = [r["features"][name] for r in valid]
                y = [outcomes[g, r["strategy"]]["net"] for r in valid]
                coverage += len(valid)
                pairs.append((len(x), spearman(x, y), spearman(x, [v > 0 for v in y])))
                for rank, value in zip(ranks(x), y):
                    bins[int((rank+.5)*len(bins)/len(x))].append(value)
            quantiles = [dict(count=len(b), hitRate=sum(v > 0 for v in b)/len(b) if b else None,
                              meanNet=float(sum(b)/len(b)) if b else None) for b in bins]
            windows.append(dict(window=w, count=coverage, quantiles=quantiles,
                                netRho=weighted((n, r) for n, r, _ in pairs),
                                hitRho=weighted((n, r) for n, _, r in pairs)))
        hits = [s["hitRho"] for s in windows]
        metrics[name] = dict(windows=windows, count=sum(s["count"] for s in windows),
                             positiveThroughout=all(v is not None and v > 0 for v in hits),
                             deteriorated=all(v is not None for v in hits) and hits[0] > 0 >= hits[-1])
    correlations = []
    for a, b in combinations(names, 2):
        values = []
        for w in p["windows"]:
            pairs = []
            for g, rows in groups.items():
                if g[0] == w:
                    both = [r["features"] for r in rows if {a, b} <= r["features"].keys()]
                    pairs.append((len(both), spearman([v[a] for v in both], [v[b] for v in both])))
            values.append(weighted(pairs))
        correlations.append(dict(pair=[a, b], rho=values,
                                 redundant=all(v is not None and abs(v) >= p["redundantAbsRho"] for v in values)))
    return metrics, correlations


def investigate(cards, labels, p, write=lambda row: None):
    if p["phase"] != "exploration" or p["confirmation"] != "reserved" or p["explored"] is not True:
        raise Unsupported("não reutilizar janelas de desenvolvimento como confirmação")
    directions = p["directions"]
    require(p["comparisons"] == 2*(len(directions)+len(p["grid"])+2)
            and len(p["grid"]) == len(set(p["grid"])) > 0 and all(0 < i <= 100 for i in p["grid"])
            and p["draws"] > 0 and p["quantiles"] >= 2 and p["windows"]
            and not set(directions).intersection({"walk", "factory", *(f"combo-{i}" for i in p["grid"])}),
            "família ou orçamento inválido")
    groups, dates = prepare(cards, p)
    selections, outcomes, attempts = walk(groups, dates, labels, p, write)
    report, random = assess(groups, selections, outcomes, p)
    metrics, correlations = associations(groups, outcomes, p)
    for key, item in metrics.items():
        item["evidence"] = ("exploratory" if item["positiveThroughout"] and report[key]["passesExploration"]
                            else "inconclusive")
    return dict(policies=report, control=random, metrics=metrics, correlations=correlations, walk=attempts,
                decisions=len(report)*len(dates), confirmation="reserved", recommended=[])
