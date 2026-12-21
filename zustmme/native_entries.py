"""Discover and compile native AlgoMaker entry predicates for closed 15m Bybit bars."""
import json
import math
import sys
from functools import lru_cache

from mm_engine.indicators.registry import list_indicators
from mm_engine.strategy.ast import StrategyDef

PRICE_FIELDS = {"open", "high", "low", "close", "volume"}
BOOLEAN_NODES = {"and", "or", "not", "cmp", "crossover", "crossunder", "ichimoku_kijun_cross"}


@lru_cache(maxsize=1)
def catalog():
    return {item["code"]: item for item in list_indicators() if item["builtin"]}


def grammar(codes):
    builtins = catalog()
    if not isinstance(codes, list) or not all(isinstance(c, str) and c in builtins for c in codes):
        raise ValueError("Unknown native indicator code. Discover the available codes first.")
    definitions = StrategyDef.model_json_schema()["$defs"]
    nodes = {}
    for definition in definitions.values():
        properties = definition.get("properties", {})
        kind = properties.get("kind", {}).get("const")
        if kind and kind != "series_higher_tf":
            nodes[kind] = {k: v.get("enum", v.get("type", "node")) for k, v in properties.items() if k != "kind"}
    rsi = {"kind": "ref", "id": "rsi", "output": "value"}
    mid = {"kind": "const", "value": 50}
    return {
        "codes": sorted(builtins), "nodes": nodes, "indicators": [builtins[c] for c in codes],
        "example": {"label": "rsi_mid", "indicators": [{"id": "rsi", "code": "RSI", "params": {"period": 14}}],
                    "entry_long": {"kind": "cmp", "op": ">", "left": rsi, "right": mid},
                    "entry_short": {"kind": "cmp", "op": "<", "left": rsi, "right": mid}},
    }


def validate_declarations(declarations):
    outputs = {}
    for decl in declarations:
        spec = catalog().get(decl.code)
        if not spec or decl.id in outputs:
            raise ValueError(f"Unknown native indicator or duplicate declaration: {decl.id}")
        outputs[decl.id] = spec["outputs"]
        params = {p["name"]: p for p in spec["params"]}
        for key, value in decl.params.items():
            p = params.get(key)
            if p is None:
                raise ValueError(f"Unknown parameter for {decl.code}: {key}")
            kind = p["type"]
            if kind == "string":
                if key != "source" or not isinstance(value, str) or value not in PRICE_FIELDS:
                    raise ValueError(f"Indicator {decl.code} requires a native OHLCV source.")
            elif ((kind == "int" and type(value) is not int) or type(value) not in (float, int)
                  or not math.isfinite(value) or (p["min"] is not None and value < p["min"])
                  or (p["max"] is not None and value > p["max"])):
                raise ValueError(f"Invalid native parameter {key} for {decl.code}.")
    return outputs


def validate_node(node, outputs):
    kind = node["kind"]
    if kind == "series_higher_tf" or not 0 <= node.get("shift", 0) < 384:
        raise ValueError("Entry needs data outside its closed 15m observation window.")
    if kind == "ref" and node["output"] not in outputs.get(node["id"], ()):
        raise ValueError("Entry references an unknown native indicator output.")
    if kind == "ichimoku_kijun_cross" and ("kijun" not in outputs.get(node["ref_id"], ())
                                          or not 1 <= node["lookback_bars"] < 384):
        raise ValueError("Kijun cross requires a native Kijun series within the 15m history.")
    if kind in ("and", "or") and not node["children"]:
        raise ValueError("Expected a nonempty native predicate.")
    observed = kind in ("series", "time", "ref", "ichimoku_kijun_cross")
    for value in node.values():
        for child in (value if isinstance(value, list) else [value]):
            if isinstance(child, dict):
                observed = validate_node(child, outputs) or observed
    return observed


def build_native_entry(spec, name, risk):
    from strategy_rules import bind_entries
    strategy = StrategyDef(name=name, risk=risk, indicators=spec["indicators"], long_only=False,
                           entry_long=spec["entry_long"], entry_short=spec["entry_short"])
    outputs = validate_declarations(strategy.indicators)
    for entry in (strategy.entry_long, strategy.entry_short):
        node = entry.model_dump(mode="json")
        if node["kind"] not in BOOLEAN_NODES or not validate_node(node, outputs):
            raise ValueError("Each side requires a native boolean entry using observed data.")
    return bind_entries(strategy)


if __name__ == "__main__":
    try:
        payload = json.load(sys.stdin)
        result = {"status": 200, "body": grammar(payload.get("codes", []))}
    except (TypeError, AttributeError, ValueError) as exc:
        result = {"status": 422, "body": {"error": str(exc)}}
    print(json.dumps(result, allow_nan=False))
