"""Analysis of candidate cards. The source of the rules is deliberately absent here."""
from collections import Counter, defaultdict
from decimal import Decimal as D
from math import ceil, fsum

from .family_ledger import COLUMNS
from .intelligence import associations, prepare
from .panels import matched
from .sweep_archive import require


def mean(values):
    values = list(values)
    return fsum(map(float, values))/len(values) if values else None


def diagnose(training, reference, net, supported, selective=False):
    if not supported:
        return "insufficient"
    if net > 0:
        return "preliminary" if selective else "positive-unselected"
    if training > 0:
        return "not-persistent"
    return "no-gross" if reference <= 0 else "costs"


def economics(rows, stage):
    values = [r[stage] for r in rows]
    means = {k: mean(r[k] for r in values) for k in COLUMNS}
    running = means["reference"]
    bridge = {"reference": running}
    for k in ("spread", "slippage", "rounding", "fees", "funding"):
        running += means[k] if k == "funding" else -means[k]
        bridge[k] = running
    require(abs(running - means["net"]) < 1e-9, "custo duplicado ou ausente")
    return dict(**means, stages=bridge, count=len(rows), active=sum(bool(v["trades"]) for v in values),
                trades=sum(v["trades"] for v in values), positive=sum(D(v["net"]) > 0 for v in values),
                grossPositive=sum(D(v["reference"]) > 0 for v in values),
                consumed=sum(D(v["reference"]) > 0 >= D(v["net"]) for v in values),
                doubleFeeNet=means["net"]-means["fees"])


def conditional_tail(rows, controls, key, p):
    column = ("reference", "net").index(key)
    observed = mean(r["result"][key] for r in rows)
    samples = sorted(fsum(values)/len(rows) for values in zip(*(
        [pair[column] for pair in c["samples"]] for c in controls), strict=True))
    require(len(samples) == p["draws"], "número de controles divergente")
    # Null paths are accumulated in float64. Treat sub-nanounit discrepancies as ties.
    upper = (1 + sum(v >= observed-1e-9 for v in samples))/(len(samples)+1)
    return dict(control=mean(samples), lift=observed-mean(samples), upper=upper,
                adjusted=min(1, upper*p["comparisons"]),
                range95=[samples[int(q*len(samples))] for q in (.025, .975)])


def selection(groups, outcomes, name, p):
    signals, results = [], {}
    for group, cohort in groups.items():
        for row in cohort:
            if name != "factory" and name not in row["features"]:
                continue
            signals.append(dict(row, **dict(zip(p["strata"], group))))
            results[group, row["strategy"]] = outcomes[group, row["strategy"]]
    def choose(cohort):
        if name == "factory":
            return [r["strategy"] for r in cohort if r["approved"]]
        ordered = sorted(cohort, key=lambda r: (-r["features"][name], r["tie"]))
        return [r["strategy"] for r in ordered[:ceil(len(ordered)/3)]]
    score = matched(signals, results, key="strategy", cluster="contract", choose=choose,
                    strata=p["strata"], seed=p["seed"], draws=p["draws"], comparisons=p["comparisons"])
    if not score["selected"]:
        return dict(selected=0, net=None, control=None, lift=None, adjusted=None, passes=False)
    by_window = [v["difference"] for v in score["windows"]]
    passes = (score["random"]["adjustedTail"] < p["familyAlpha"] and
              len(by_window) == len(p["windows"]) and
              all(d is not None and d > p["minimumLift"] for d in by_window))
    return dict(selected=score["selected"], net=score["candidate"]["expectation"],
                control=score["base"]["expectation"], lift=score["difference"], windows=by_window,
                doubledFees=score["doubleFeeDelta"], concentration=score["concentration"]["largestAbsoluteShare"],
                selectionHash=score["selectionHash"], adjusted=score["random"]["adjustedTail"],
                upper=score["random"]["upperTail"], passes=passes)


def metric_study(rows, p, write):
    # Cluster repeated configurations across assets, exits and windows in the matched selector.
    cards, outcomes = [], {}
    for r in rows:
        ident = f'{r["identity"]}/{r["asset"]}/{r["exit"]}'
        card = {k:r[k] for k in ("start","available","end","window","asset","exit","metrics","approved")}
        cards.append(dict(card, strategy=ident, contract=r["identity"]))
        v = r["result"]
        outcomes[tuple(r[k] for k in p["strata"]), ident] = dict(
            net=D(v["net"]), closed=D(v["net"]), mark=0, fees=v["fees"], funding=v["funding"],
            gross=D(v["net"])+D(v["fees"])-D(v["funding"]), trades=v["trades"], opened=0)
    groups, _ = prepare(cards, p)
    metrics, correlations = associations(groups, outcomes, p)
    for group, cohort in groups.items():
        detail, _ = associations({group:cohort}, outcomes, dict(p, windows=[group[0]]))
        write(dict(family=rows[0]["family"], **dict(zip(p["strata"], group)),
                   metrics={k:v["windows"][0] for k,v in detail.items()}))
    summary = {k:dict(count=v["count"], net=[w["netRho"] for w in v["windows"]],
                      hit=[w["hitRho"] for w in v["windows"]]) for k,v in metrics.items()}
    comparisons = {key:selection(groups, outcomes, key, p) for key in ("factory","stability","sensitivity")}
    for k in ("stability","sensitivity"):
        comparisons[k]["recurring"] = (comparisons[k]["passes"] and all(
            v is not None and v > 0 for v in summary[k]["net"]))
    return summary, comparisons, [r["pair"] for r in correlations if r["redundant"]]


def search_summary(locks, index, p, write):
    groups = defaultdict(list)
    for row in locks:
        test = None
        if "winner" in row:
            chosen = index[row["asset"], row["window"], row["exit"], row["winner"]]
            require(chosen["freeze"] == row["freeze"] and chosen["training"]["net"] == row["training"],
                    "escolha de parâmetro divergente")
            test = float(chosen["result"]["net"])
        write(dict(**row, testNet=test))
        groups[row["method"], row["attempts"]].append(dict(row, test=test))
    result = []
    for method in p["methods"]:
        for limit in p["prefixes"]:
            bucket = groups[method, limit]
            require(len(bucket) == len(p["assets"])*len(p["windows"])*len(p["exits"]),
                    "orçamento de busca incompleto")
            valid = [r for r in bucket if r["test"] is not None]
            result.append(dict(method=method, attempts=limit, distinct=mean(r["distinct"] for r in bucket),
                               covered=len(valid), expected=len(bucket), formation=mean(r["training"] for r in valid),
                               nullBest=mean(r["nullBest"] for r in valid), test=mean(r["test"] for r in valid),
                               exceedsNull95=sum(float(r["training"])>r["null95"]+1e-9 for r in valid)))
    return result


def analyze(rows, controls, locks, catalog, p, writers):
    index = {(r["asset"],r["window"],r["exit"],r["identity"]):r for r in rows}
    require(len(index)==len(rows), "unidade experimental repetida")
    results = []
    for family in sorted(p["families"]):
        cohort = [r for r in rows if r["family"] == family]
        design = [r for r in catalog if r["family"] == family]
        identities = {r["identity"] for r in design if r["status"]=="ready"}
        attempts = {method: dict(Counter(r["status"] for r in design if r["method"]==method))
                    for method in p["methods"]}
        require(all(sum(v.values()) == p["attempts"] for v in attempts.values()), "tentativas omitidas")
        if not identities:
            results.append(dict(family=family, attempts=attempts, distinct=0, diagnosis="insufficient"))
            continue
        expected = {(a,w,h,key) for a in p["assets"] for w in p["windows"] for h in p["exits"] for key in identities}
        require(expected == {k for k,r in index.items() if r["family"] == family}, "coorte incompleta")
        samples = [c for c in controls if c["family"]==family]
        require(Counter((c["window"],c["asset"]) for c in samples) ==
                Counter((w,a) for w in p["windows"] for a in p["assets"]), "controle incompleto")
        summary, comparisons, redundant = metric_study(cohort, p, writers["strata"])
        train, test = economics(cohort, "training"), economics(cohort, "result")
        windows = []
        for w in p["windows"]:
            current = [r for r in cohort if r["window"] == w]
            windows.append(dict(window=w, **economics(current, "result")))
        timing = {k:conditional_tail(cohort, samples, k, p) for k in ("reference","net")}
        sufficient = (len(identities) >= p["minimumTraded"] and len(windows) >= p["minimumFolds"]
                      and all(w["active"] >= p["minimumTraded"] for w in windows))
        selective = (comparisons["factory"]["passes"] and comparisons["factory"]["net"] > 0
                     and all(t["adjusted"] < p["familyAlpha"] for t in timing.values())
                     and all(w["net"] > 0 for w in windows))
        diagnosis = diagnose(train["net"], test["reference"], test["net"], sufficient, selective)
        search = search_summary([r for r in locks if r["family"] == family], index, p, writers["incumbents"])
        for row in cohort:
            a, b = row["training"], row["result"]
            writers["diagnoses"](dict(family=family, identity=row["identity"], asset=row["asset"],
                window=row["window"], exit=row["exit"], approved=row["approved"], result=b,
                diagnosis=diagnose(D(a["net"]), D(b["reference"]), D(b["net"]),
                                   min(a["trades"], b["trades"]) >= p["minimumTraded"])))
        results.append(dict(family=family, diagnosis=diagnosis, attempts=attempts, distinct=len(identities),
                            formation=train, test=test, windows=windows, timing=timing, metrics=summary,
                            policies=comparisons, redundant=redundant, search=search,
                            factoryDecisions=dict(Counter(r["factory"] for r in cohort))))
    return dict(families=results, attempts=len(catalog), units=len(rows), controls=p["draws"],
                unique=sum(r["distinct"] for r in results), tests=p["comparisons"],
                perturbations=sum(len(r["variants"]) for r in rows), confirmation="reserved", recommended=[])
