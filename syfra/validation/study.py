"""Offline comparison of two threshold searches over a frozen opportunity panel."""
from decimal import Decimal
from random import Random

from .core import Check, register
from .experiment import Unsupported, estimate
from .sources import ID, digest


def number(x):
    if type(x) not in (int, float) or not Decimal(str(x)).is_finite():
        raise Unsupported("medida ausente ou inválida")
    return Decimal(str(x))


def freeze(grid, validation, budget):
    """Select using only fully settled, pre-holdout observations. Count duplicate trials."""
    if not isinstance(grid, list) or len(grid) != budget:
        raise Unsupported("orçamentos de tentativas diferentes")
    attempts = []
    seen = set()
    for raw in grid:
        threshold = number(raw)
        score = sum((r["net"] for r in validation if r["eligible"] and r["score"] >= threshold), Decimal(0))
        attempts.append(dict(threshold=raw, score=str(score), duplicate=threshold in seen))
        seen.add(threshold)
    winner = min(attempts, key=lambda trial: (-Decimal(trial["score"]), trial["threshold"]))
    for trial in attempts:
        trial["selected"] = trial is winner
    return dict(threshold=winner["threshold"], trials=attempts, distinct=len(seen))


def compare(change, name):
    sides = ("base", "candidate")
    versions = {s: change[s].get(name, {}) for s in sides}
    p = change["protocol"]
    for key in ("budget", "seed", "block", "minimumBlocks", "attempts", "stop"):
        if type(p.get(key)) is not int or p[key] < 1:
            raise Unsupported("protocolo quantitativo incompleto")
    if (p["budget"] > 512 or p["stop"] > 512 or not p.get("hypothesis") or not ID.fullmatch(p.get("unit", ""))
            or p.get("metric") != "mean-paired-net" or p.get("reference") != versions["base"].get("version")
            or not p.get("reference") or p.get("costs") != "per-opportunity"
            or p.get("missing") != "inconclusive" or type(p.get("explored")) is not bool
            or number(p.get("maxLoss")) < 0 or number(p.get("minimumEffect")) < 0):
        raise Unsupported("referência, custos, limites ou protocolo incompatíveis")
    fit, cut, end = (p.get(k) for k in ("fitEnd", "cut", "end"))
    if not all(type(t) is int for t in (fit, cut, end)) or not fit < cut < end:
        raise Unsupported("cortes inválidos")
    for field in ("data", "policy", "destination", "model"):
        if not versions["base"].get(field) or versions["base"][field] != versions["candidate"].get(field):
            raise Unsupported("esperados painel, modelo, custos e destino idênticos")
    panel = versions["base"]["data"]
    if not isinstance(panel, list) or len(panel) > 2048:
        raise Unsupported("painel ausente ou acima do orçamento")
    validation, holdout, ids = [], [], set()
    last = fit - 1
    for row in panel:
        ident = row.get("id")
        if not isinstance(ident, str) or not ident or ident in ids or type(row.get("eligible")) is not bool:
            raise Unsupported("oportunidade incompleta ou duplicada")
        ids.add(ident)
        at, known, settled = (row.get(k) for k in ("at", "known", "settled"))
        if (not all(type(t) is int for t in (known, at, settled)) or known > at or not last < at <= settled
                or settled >= (cut if at < cut else end)):
            raise Unsupported("antecipação, sobreposição ou posição atravessando corte")
        last = settled
        cost = number(row.get("cost"))
        if cost < 0:
            raise Unsupported("custo inválido")
        sample = dict(id=digest(ident), at=at, known=known, settled=settled, eligible=row["eligible"],
                      score=number(row.get("score")), cost=cost, net=number(row.get("gross")) - cost)
        (validation if at < cut else holdout).append(sample)
    if not validation or len(holdout) != p["stop"]:
        raise Unsupported("cobertura incompleta da escolha ou confirmação")
    frozen = {}
    for side, version in versions.items():
        config = version.get("compiled", {})
        fitted = config.get("fittedThrough")
        if type(fitted) is not int or fitted >= fit:
            raise Unsupported("ajuste do modelo usa dados posteriores à formação")
        frozen[side] = freeze(config.get("thresholds"), validation, p["budget"])
    if frozen["base"]["distinct"] != frozen["candidate"]["distinct"]:
        raise Unsupported("orçamentos efetivos diferentes após duplicatas")

    trace = []
    for sample in holdout:
        event = {k: str(v) if isinstance(v, Decimal) else v for k, v in sample.items()}
        for side in sides:
            picked = sample["eligible"] and sample["score"] >= number(frozen[side]["threshold"])
            event[side] = dict(accepted=picked, net=str(sample["net"] if picked else 0))
        trace.append(event)
    first = next((r["id"] for r in trace if r["base"] != r["candidate"]), None)
    return dict(trace=trace, frozen=frozen, firstDifference=first, validationCount=len(validation),
                producer="validation.study.freeze", panel=digest(panel),
                limitation="Resultados potenciais fornecidos, exposição unitária, sem sobreposição. "
                           "A procedência do ajuste depende dos recibos informados.")


def single(context):
    if len(context["subjects"]) != 1:
        raise Unsupported("compare uma busca por vez")
    return next(iter(context["subjects"]))


@register(Check("frozen-filter", 1, ("filter",), (), ("pair", "protocol"), 6,
                ("trace", "producer", "frozen"), axis="quantitative", direct=True))
def filter_trace(change, context):
    return compare(change, single(context))


@register(Check("filter-effect", 1, ("filter",), (), ("pair", "protocol"), 8,
                ("outcome",), axis="economic", direct=True))
def effect(change, context):
    p = change["protocol"]
    try:
        result = filter_trace(change, context)
    except Unsupported as exc:
        return dict(outcome="insufficient", reason=str(exc))
    trace = result["trace"]
    sides = ("base", "candidate")
    measured = estimate(trace, p, field="net")
    # Frequency-matched controls are sampled by identity, without inspecting returns.
    eligible = [r for r in trace if r["eligible"]]
    rng = Random(p["seed"])
    rng.shuffle(eligible)
    counts = {s: sum(r[s]["accepted"] for r in trace) for s in sides}
    matched = {s: str(sum((Decimal(r["net"]) for r in eligible[:counts[s]]), Decimal(0))) for s in sides}
    stressed = {s: sum((Decimal(r[s]["net"]) - Decimal(r["cost"]) for r in trace if r[s]["accepted"]),
                       Decimal(0)) for s in sides}
    measured.update(accepted=counts, eligible=len(eligible), matchedNetTotal=matched,
                    doubleCostDelta=str((stressed["candidate"] - stressed["base"]) / len(trace)),
                    protocol={k: p[k] for k in ("unit", "fitEnd", "cut", "end", "budget", "seed", "block", "minimumEffect",
                                               "maxLoss", "minimumBlocks", "attempts", "stop", "explored")},
                    panel=result["panel"], limitation=result["limitation"])
    if p["explored"]:
        measured.update(outcome="insufficient", reason="período explorado, use uma confirmação nova")
    return measured
