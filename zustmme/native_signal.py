"""Compile data against the installed registry. Only the current closed prefix reaches the engine."""
from functools import lru_cache
import math
import numpy as np
import pandas as pd

from mm_engine.strategy.ast import RiskConfig, StrategyDef
from mm_engine.strategy.evaluator import compute_indicators, evaluate
from native_contract import RULES, SIGNAL_EXIT, check
from native_entries import BOOLEAN_NODES, catalog, grammar, validate_declarations, validate_node
from parametric import digest
from strategy_rules import _required_inputs

SOURCE = "AlgoMaker.native@1"
STEP = 900000


@lru_cache(maxsize=1)
def nodes():
    return grammar([])["nodes"]


def inspect_rule(node, boolean, used, depth=0):
    if not isinstance(node,dict) or depth>20 or not isinstance(node.get("kind"),str):
        raise ValueError("Malformed native predicate or excessive nesting.")
    kind = node["kind"]
    if kind not in nodes() or boolean != (kind in BOOLEAN_NODES):
        raise ValueError("Unsupported or incorrectly typed expression: "+kind)
    fields = nodes()[kind]
    if node.keys()-{"kind"}-fields.keys():
        raise ValueError("Unknown expression field in "+kind)
    for key, expected in fields.items():
        if key not in node and key in ("shift","output","lookback_bars"):
            continue
        value = node.get(key)
        if expected == "node":
            inspect_rule(value,kind=="not",used,depth+1)
        elif expected == "array":
            if not isinstance(value,list) or not value:
                raise ValueError("Expected nonempty boolean children.")
            for child in value:
                inspect_rule(child,True,used,depth+1)
        elif ((isinstance(expected,list) and value not in expected)
              or (expected=="string" and not isinstance(value,str))
              or (expected=="integer" and (type(value) is not int or value<0))
              or (expected=="number" and (type(value) not in (float,int) or not math.isfinite(value)))):
            raise ValueError("Invalid expression value: "+kind+"."+key)
    if kind in ("ref","ichimoku_kijun_cross"):
        used.add(node.get("id",node.get("ref_id")))


def strategy(symbol, spec, mode, point):
    ids = check(spec,mode)
    declarations = []
    bound = set()
    for decl in spec["indicators"]:
        code, key = decl["code"], decl["id"]
        info = catalog().get(code)
        if not info:
            raise ValueError("Indicator absent from the installed AlgoMaker catalog: "+code)
        params = {p["name"]:p["default"] for p in info["params"]}
        fixed = decl.get("params",{})
        if fixed.keys()-params.keys():
            raise ValueError("Unsupported fixed parameter for "+key)
        params.update(fixed)
        for name in params:
            axis = key+"."+name
            if axis in point:
                if name in fixed:
                    raise ValueError("Ambiguous fixed and searched parameter: "+axis)
                params[name] = point[axis]
                bound.add(axis)
        declarations.append(dict(id=key,code=code,params=params))
    if bound != point.keys():
        raise ValueError("Unknown axis: "+str(sorted(point.keys()-bound)))
    predicates = {field:spec[field] for field in RULES if field in spec}
    used = set()
    for rule in predicates.values():
        inspect_rule(rule,True,used)
    if ids != used:
        raise ValueError("Each declaration must be referenced. Check the indicator IDs.")
    name = symbol+":native_"+digest([spec,mode,point])[:24]
    model = StrategyDef(name=name, indicators=declarations, risk=RiskConfig(sizing="all_in"),
                        long_only="entry_short" not in predicates, **predicates)
    outputs = validate_declarations(model.indicators)
    for key in predicates:
        node = getattr(model,key).model_dump(mode="json")
        if not validate_node(node,outputs):
            raise ValueError("A predicate needs an observed series.")
    return model


def prepared_frame(frame):
    result = frame[["open","high","low","close","volume"]].copy()
    result["timestamp"] = frame.index.as_unit("ms").asi8
    result["datetime"] = frame.index
    return result.reset_index(drop=True)


def operands(model):
    return [(getattr(model,k),k,list(_required_inputs(getattr(model,k).model_dump())))
            for k in RULES if getattr(model,k) is not None]


def pulse(window, model, rules, mode):
    indicators = compute_indicators(window,model.indicators)
    active = []
    for node, key, inputs in rules:
        for operand,lag in inputs:
            source = (window[operand["field"]] if operand["kind"]=="series" else
                      indicators[operand["id"]][operand["output"]])
            if len(source)!=len(window) or lag>=len(source) or not np.isfinite(source.iloc[-1-lag]):
                raise ValueError("Insufficient native history or non-finite input for "+key)
        evaluated = evaluate(node,window,indicators)
        if len(evaluated)!=len(window) or not np.isfinite(evaluated.iloc[-1]):
            raise ValueError("Invalid native evaluation: "+key)
        if bool(evaluated.iloc[-1]):
            active.append(key)
    if not active:
        return None
    if "entry_long" in active and "entry_short" in active:
        raise ValueError("Conflicting simultaneous entry signals.")
    if mode == SIGNAL_EXIT:
        return active
    return 1 if active==["entry_long"] else -1


def evaluate_signal(symbol, point, frame, start, profile):
    spec, mode = profile["nativeStrategy"],profile["exitMode"]
    model = strategy(symbol,spec,mode,point)
    rules = operands(model)
    bars = prepared_frame(frame)
    warm = spec.get("warmupBars",384)
    offset = int(bars.timestamp.searchsorted(start))
    if offset < warm or offset>=len(bars) or bars.timestamp.iat[offset]!=start:
        raise ValueError("Insufficient closed history for native strategy.")
    events = {}
    for i in range(offset,len(bars)):
        # Identical input in replay and Paper, including for indicators which revise past values.
        window = bars.iloc[i-warm:i+1].reset_index(drop=True)
        action = pulse(window,model,rules,mode)
        if action is not None:
            at = int(bars.timestamp.iat[i])
            events[at] = action,digest([model.name,at+STEP,action])
    return model,events


def probe(model, spec, mode):
    """No market data at preparation. Detect absent outputs or incompatible warmup early."""
    n = spec.get("warmupBars",384)+1
    i = np.arange(n)
    close = 100+np.sin(i*.5)+i*.001
    df = pd.DataFrame(dict(timestamp=1704067200000+i*STEP,open=close-.1,high=close+.2,
                           low=close-.3,close=close,volume=1+i%9))
    df["datetime"] = pd.to_datetime(df.timestamp,unit="ms",utc=True)
    # Constant overlap of opposing rules in this artificial series need not occur on actual data.
    for rule in operands(model):
        pulse(df,model,[rule],mode)
