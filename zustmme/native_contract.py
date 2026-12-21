"""Data-only boundary. The controller runs without importing the AlgoMaker environment."""
import json
import re

PRESET = "algomaker.native@1.0.0"
SIGNAL_EXIT = "signal_exit"
SIDES = ("long", "short")
RULES = tuple(action + "_" + side for action in ("entry", "exit") for side in SIDES)
NAME = r"[a-z][a-z0-9_]{0,31}"
SCHEMA = dict(type="object", additionalProperties=False, required=["indicators"], properties={
    "indicators": dict(type="array", maxItems=16, items=dict(type="object", required=["id", "code"],
        additionalProperties=False, properties=dict(id=dict(type="string", pattern="^"+NAME+"$"),
        code=dict(type="string"), params=dict(type="object")))),
    "warmupBars": dict(type="integer", minimum=2, maximum=10000),
    **{field: dict(type="object") for field in RULES},
})
AXES = dict(type="object", maxProperties=32, propertyNames={"pattern": "^"+NAME+r"\.[a-zA-Z][a-zA-Z0-9_]*$"},
            additionalProperties={"oneOf":[{"type":"number"},{"type":"array","minItems":1,"items":{"type":"number"}},
                                            {"type":"object","required":["min","max","step"]}]})


def check(spec, mode):
    if (not isinstance(spec,dict) or not spec.keys() <= SCHEMA["properties"].keys()
            or len(json.dumps(spec, allow_nan=False)) > 24000):
        raise ValueError("Invalid nativeStrategy fields or size.")
    indicators = spec.get("indicators")
    if not isinstance(indicators,list) or len(indicators)>16:
        raise ValueError("Expected up to 16 native indicator declarations.")
    ids = set()
    for decl in indicators:
        if (not isinstance(decl,dict) or not {"id","code"} <= decl.keys() <= {"id","code","params"}
                or not isinstance(decl["id"],str) or not re.fullmatch(NAME,decl["id"]) or decl["id"] in ids
                or not isinstance(decl["code"],str) or not isinstance(decl.get("params",{}),dict)):
            raise ValueError("Duplicate or malformed indicator declaration.")
        ids.add(decl["id"])
    entries = {side for side in SIDES if "entry_"+side in spec}
    exits = {side for side in SIDES if "exit_"+side in spec}
    if mode == SIGNAL_EXIT:
        if not entries or entries != exits:
            raise ValueError("signal_exit requires a matching exit predicate for each entry side.")
    elif mode != "stop_and_reverse" or entries != set(SIDES) or exits:
        raise ValueError("stop_and_reverse requires two entries and no separate exits.")
    warmup = spec.get("warmupBars",384)
    if type(warmup) is not int or not 2 <= warmup <= 10000:
        raise ValueError("Invalid native warmupBars.")
    return ids


def axes(profile):
    ids = check(profile.get("nativeStrategy"), profile.get("exitMode"))
    fields = profile.get("strategyParameters")
    if (not isinstance(fields,dict) or len(fields)>32 or
        any(not re.fullmatch(AXES["propertyNames"]["pattern"],k) or k.split(".")[0] not in ids for k in fields)):
        raise ValueError("An axis must reference a declared indicator as id.parameter.")
    # Bounds and integer/decimal types come from the real registry at compile time.
    return {k:dict(type="number") for k in fields}


def publish(manifest, contract):
    properties = manifest["profileSchema"]["properties"]
    properties["nativeStrategy"] = SCHEMA
    properties["strategyParameters"]["oneOf"].append(AXES)
    properties["exitMode"]["enum"].append(SIGNAL_EXIT)
    strategy = manifest["registeredStrategies"][PRESET]
    strategy.update(composition="grammar", exitModes=["stop_and_reverse",SIGNAL_EXIT],
                    mining=contract, parameterKeys="id.parameter", directions=["long","short","both"],
                    warmup="Rolling closed bars before each decision. Default 384, configurable 2..10000.")
    manifest["nativeComposition"] = dict(preset=PRESET, version=1, catalog="explorar_mineracao grammar=true",
        instructions="Compose nativeStrategy using the catalog. No implicit filter. Supply numeric axes in strategyParameters. "
        "Use entry_long and entry_short for reversals. For signal_exit pair entry and exit by side. "
        "Use mining.mode=backtest for diagnostics, full_mining for Paper eligibility after validation.")
