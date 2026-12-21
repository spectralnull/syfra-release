"""Proposal sources and point-in-time entry adapters. No executable imports from a study."""
from dataclasses import replace
from random import Random

from .sources import digest
from .sweep_archive import require


def imported(definition):
    """Accept a declarative native AST only. Execution/risk are supplied by the experiment."""
    from mm_engine.strategy.ast import StrategyDef
    return StrategyDef.model_validate(definition)


def external(events, start, end, step):
    """Read timestamped, closed-bar events. Never silently backdate late signals."""
    signals = {}
    for row in events:
        t = row["open"]
        if start <= t < end:
            require(t % step == 0 and row["known"] == t+step and row["side"] in (-1, 1)
                    and t not in signals, "sinal antecipado, atrasado ou repetido")
            signals[t] = row["side"]
    return signals


def compile_rule(spec):
    """Normalize the hypothesis and exposure while retaining the Generator's sampled period."""
    from mm_engine.generator.vocabulary import (IndicatorDecl, SeriesNode, RefNode, ConstNode, CmpNode,
                                                 ArithNode, RiskConfig, StrategyDef)
    code, level = spec["code"], spec["level"]
    decl = IndicatorDecl(id="signal", code=code, params={"period": spec["period"]})
    channel = code in ("DONCHIAN", "KELTNER")
    ref = RefNode(id="signal", output="upper" if channel else "value", shift=int(code == "DONCHIAN"))
    if code in ("RSI", "ROC"):
        entry = CmpNode(op="<" if code == "RSI" else ">", left=ref, right=ConstNode(value=level))
    else:
        band = ArithNode(op="*", left=ref, right=ConstNode(value=1 + level/10000))
        entry = CmpNode(op=">", left=SeriesNode(field="close"), right=band)
    return StrategyDef(name="family-lab", indicators=[decl], entry=entry, exit=None, long_only=True,
                       risk=RiskConfig(sizing="fixed_quote", fixed_quote=spec["quote"], exit_after_bars=spec["hold"]))


def propose(p):
    """Attempts have permanent identities. Duplicates consume budget even across methods."""
    from mm_engine.generator.vocabulary import DEFAULT_VOCAB, random_strategy

    templates = {t.code: t for t in DEFAULT_VOCAB}
    catalog, first = [], {}
    for family, domain in sorted(p["families"].items()):
        for method in p["methods"]:
            seen = set()
            for i in range(p["attempts"]):
                seed = digest([p["seed"], family, method, i])
                rng = Random(seed)
                code, bounds = domain["code"], domain["period"]
                levels = domain["level"]
                row = dict(family=family, method=method, attempt=i+1, seed=seed, raw=None)
                catalog.append(row)
                level = rng.choice(levels) if method == "sample" else levels[i % len(levels)]
                if bounds and code not in templates:
                    row.update(status="unavailable", reason="missing-template")
                    continue
                period = None
                if bounds:
                    lo, hi = bounds
                    if method == "sample":
                        template = replace(templates[code], param_ranges={"period": (lo, hi)})
                        native = random_strategy(rng, [template], name="sample", use_sl_tp=False,
                                                 sizing_mode="fixed_quote", fixed_quote=p["quote"])
                        row["raw"] = native.model_dump(mode="json", exclude_none=True)
                        period = native.indicators[0].params["period"]
                    else:
                        period = round(lo + (hi-lo)*i/(p["attempts"]-1))
                    if not lo <= period <= hi:
                        row.update(status="discarded", reason="outside-domain")
                        continue
                spec = dict(code=code, period=period, level=level)
                identity = digest(spec)
                row.update(spec=spec, identity=identity, status="duplicate" if identity in seen else "ready",
                           repeats=first.get(identity),
                           source="external" if not bounds else ("generator" if method == "sample" else "declarative"))
                first.setdefault(identity, dict(family=family, method=method, attempt=i+1))
                seen.add(identity)
    return catalog


def perturb(spec, domain, recipe):
    """A dimension is either perturbed in its own units or explicitly out of scope."""
    for dimension, offsets in recipe.items():
        for offset in offsets:
            trial = dict(spec)
            if dimension == "period":
                if spec["period"] is None:
                    continue
                trial["period"] += offset
                if not domain["period"][0] <= trial["period"] <= domain["period"][1]:
                    continue
            elif dimension == "threshold":
                trial["level"] = round(spec["level"] + offset*domain["step"], 8)
                if spec["code"] == "V6A" and not 0 <= trial["level"] <= 100:
                    continue
            elif dimension == "entryDelay":
                trial["delay"] = offset
            elif dimension == "exit":
                trial["hold"] += offset
                require(trial["hold"] > 0, "prazo inválido")
            elif dimension == "riskPercent":
                trial["quote"] = spec["quote"] * offset / 100
                require(trial["quote"] > 0, "exposição inválida")
            else:
                raise ValueError("dimensão desconhecida")
            yield dimension, offset, trial


def native_entries(strategy, frame):
    from mm_engine.strategy.evaluator import evaluate_strategy

    values = evaluate_strategy(strategy, frame)["entry_long"].fillna(False).astype(bool)
    require(len(values) == len(frame), "saída nativa incompleta")
    # Trigger on the transition into a condition, not on every bar in the same regime.
    return (values & ~values.shift(1, fill_value=False)).to_numpy()


def entries(spec, frame, signals, step, check_prefix=False):
    if spec["code"] == "V6A":
        result = []
        for stamp, direction in signals.items():
            if direction != 1:
                continue
            bar = frame.loc[stamp]
            width = bar.high-bar.low
            if width and 100*abs(bar.close-bar.open) >= spec["level"]*width:
                result.append(stamp)
        return sorted(result)
    ast = compile_rule(spec)
    if spec.get("source") == "declarative":
        ast = imported(ast.model_dump(mode="json"))
    values = native_entries(ast, frame)
    if check_prefix:
        length = len(frame)//2
        require((native_entries(ast, frame.iloc[:length]) == values[:length]).all(),
                "indicador dependente do futuro")
    return frame.index[values].tolist()
