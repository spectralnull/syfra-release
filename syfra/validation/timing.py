"""Incremental observation adapter. Checkpoints contain only the visible vintage."""
import json

from .core import Check, register
from .experiment import Unsupported
from .sources import canonical, digest


def consume(rows, cut, step, precision, checkpoint=None):
    """Resume a stream at the same decision clock, never replay a later vintage into it."""
    if type(step) is not int or step < 1 or type(cut) is not int:
        raise Unsupported("relógio sem corte ou cadência")
    contract = digest([cut, step, precision])
    if checkpoint and checkpoint["contract"] != contract:
        raise Unsupported("estado de outro relógio ou precisão")
    state = checkpoint or dict(contract=contract, previous=None, visible={}, seen=[], issues=[])
    seen, issues = set(state["seen"]), set(state["issues"])
    visible = state["visible"]
    for obs in rows:
        available = obs["available"]
        if type(available) is not int:
            raise ValueError("horário de disponibilidade inválido")
        if available > cut:
            continue
        event, revision = obs["event"], obs["revision"]
        if type(event) is not int or type(revision) is not int or available < event:
            raise ValueError("relógio impossível")
        identity = f"{event}/{revision}"
        if identity in seen:
            issues.add("duplicate")
        seen.add(identity)
        if state["previous"] is not None and event < state["previous"]:
            issues.add("out-of-order")
        state["previous"] = event
        if obs["precision"] != precision:
            issues.add("specification")
        if obs.get("value") is None:
            issues.add("missing")
        if available > event + step:
            issues.add("late")
        old = visible.get(str(event))
        if not old or revision > old["revision"]:
            visible[str(event)] = obs
    state.update(issues=sorted(issues), seen=sorted(seen))
    return state


def summarize(state, cut, step, warmup=0):
    if type(warmup) is not int or warmup < 0:
        raise Unsupported("aquecimento inválido")
    visible = state["visible"]
    issues = set(state["issues"])
    stamps = sorted(map(int, visible))
    if not stamps or cut - stamps[-1] >= step or any(b - a != step for a, b in zip(stamps, stamps[1:])):
        issues.add("gap")
    if len(stamps) < warmup:
        issues.add("warmup")
    return dict(count=len(stamps), vintage=digest(visible), issues=sorted(issues))


def as_known(observations, cut, step, precision, warmup=0):
    if not observations:
        raise Unsupported("relógio sem série")
    return summarize(consume(observations, cut, step, precision), cut, step, warmup)


@register(Check("as-known", 2, ("timing",), (), ("pair",), 3, ("trace", "producer"),
                axis="quantitative", direct=True))
def timeline(change, context):
    trace = []
    for name in context["subjects"]:
        event = {"component": name}
        for side in ("base", "candidate"):
            stream = change[side].get(name, {})
            spec = stream.get("compiled", {})
            if not {"cut", "step", "precision", "unit", "origin"} <= spec.keys():
                raise Unsupported("contrato de observações incompleto")
            rows = stream["data"]
            cut, step, precision = spec["cut"], spec["step"], spec["precision"]
            warmup = spec.get("warmup", 0)
            result = as_known(rows, cut, step, precision, warmup)
            split = len(rows) // 2
            state = consume(rows[:split], cut, step, precision)
            restored = consume(rows[split:], cut, step, precision, json.loads(canonical(state)))
            if result != summarize(restored, cut, step, warmup):
                raise ValueError("resultado mudou após retomada")
            event[side] = dict(**result, resumed=True, cut=cut, step=step, warmup=warmup,
                               source=digest(spec["origin"]), unit=digest(spec["unit"]))
        trace.append(event)
    return dict(trace=trace, producer="validation.timing.as_known",
                firstDifference=next((r["component"] for r in trace if r["base"] != r["candidate"]), None),
                status="fail" if any(row["candidate"]["issues"] for row in trace) else "pass")
