"""Versioned, data-free parameter contract shared by the controller and workers."""
from hashlib import sha256
from itertools import product
import json
from decimal import Decimal
import native_contract as native
from math import prod, isfinite
from position_producers import OCC_PRESET

DAY = 86_400_000
VERSION = "parametric@1"
MODES = {"backtest": "Backtest", "optimization": "Otimização", "robustness": "Robustez", "full_mining": "Mineração completa"}
# These defaults belong to this hypothesis only. New adapters declare their own protocol.
CONTRACTS = {
    OCC_PRESET: dict(version=VERSION, parameters={"ema_period": dict(type="integer", minimum=1, maximum=2000)},
                     constraints=[], inputs=["Bybit Linear USDT", "LAST 15m", "MARK 15m", "settlements"],
                     warmup="5 × maximum EMA", execution="Factory.stop_and_reverse@1.0.0",
                     modes=MODES, signal="AlgoMaker.compute_indicators", indicator="QI_OCC_EMA",
                     defaults=dict(trainDays=90, validationDays=30, folds=3, seed=127, simulations=200,
                                   blockDays=3, minTrainTrades=1, minTrades=3, minPositive=2,
                                   feeStressBps=2, slippageStressBps=2, delayBars=1,
                                   requireStress=False, maxMcDrawdownPct=100, maxContracts=510))
}
NATIVE_CONTRACT = dict(version=VERSION, modes=MODES, parameters={}, dynamicAxes=True, constraints=[],
    inputs=["Bybit Linear USDT","LAST 15m","MARK 15m","settlements"], signal="AlgoMaker.compute_indicators + evaluate",
    execution="Factory.stop_and_reverse@1.0.0", warmup="closed rolling history", indicator="nativeStrategy",
    defaults=dict(trainDays=90,validationDays=30,folds=3,seed=127,simulations=200,blockDays=3,
        minTrainTrades=1,minTrades=3,minPositive=2,feeStressBps=2,slippageStressBps=2,
        delayBars=1,requireStress=False,maxMcDrawdownPct=100,maxContracts=510))


def contract_for(profile):
    if profile["preset"] == native.PRESET:
        return dict(NATIVE_CONTRACT, parameters=native.axes(profile))
    return CONTRACTS.get(profile["preset"])


BOUNDS = dict(trainDays=(1, 730), validationDays=(1, 365), folds=(1, 12), seed=(0, 2**32-1),
              simulations=(10, 2000), blockDays=(1, 90), minTrainTrades=(1, 100000), minTrades=(1, 100000),
              minPositive=(0, 12), feeStressBps=(1, 1000), slippageStressBps=(1, 1000),
              delayBars=(1, 96), maxMcDrawdownPct=(1, 100), maxContracts=(1, 1024))
SCHEMA = dict(type="object", additionalProperties=False, required=["mode"], properties=dict(
    mode=dict(type="string", enum=list(MODES)), requireStress=dict(type="boolean"),
    **{k:dict(type="integer",minimum=a,maximum=b) for k,(a,b) in BOUNDS.items()}))
RANGE = dict(type="object", required=["min","max","step"], additionalProperties=False, properties=dict(
    min=dict(type="integer"), max=dict(type="integer"), step=dict(type="integer",minimum=1),
    extra=dict(type="array", items=dict(type="integer"))))


def digest(x):
    return sha256(json.dumps(x, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def domain(value, spec):
    if spec["type"] == "number":
        if isinstance(value,dict):
            if not {"min","max","step"} <= value.keys() <= RANGE["properties"].keys():
                raise ValueError("invalid_parameter_range")
            args = [value[k] for k in ("min","max","step")]
            extra = value.get("extra",[])
            if not isinstance(extra,list) or any(type(x) not in (int,float) or not isfinite(x) for x in args):
                raise ValueError("invalid_numeric_range")
            a,b,s = map(Decimal,map(str,args))
            if s<=0 or a>b or (b-a)>1999*s or (b-a)%s:
                raise ValueError("invalid_inclusive_range")
            value = [float(a+i*s) for i in range(int((b-a)/s)+1)] + extra
        items = value if isinstance(value,list) else [value]
        if not items or any(type(x) not in (int,float) or not isfinite(x) for x in items):
            raise ValueError("invalid_numeric_axis")
        return sorted({int(x) if int(x)==x else x for x in items})
    if isinstance(value, dict):
        if not {"min","max","step"} <= value.keys() <= RANGE["properties"].keys():
            raise ValueError("invalid_parameter_range")
        a,b,s = value["min"], value["max"], value["step"]
        extras = value.get("extra", [])
        if (any(type(n) is not int for n in (a,b,s)) or not spec["minimum"] <= a <= b <= spec["maximum"]
                or s <= 0 or (b-a) % s or not isinstance(extras, list)):
            raise ValueError("invalid_inclusive_range")
        value = [*range(a,b+1,s), *extras]
    values = value if isinstance(value, list) else [value]
    if not values or any(type(n) is not int or not spec["minimum"] <= n <= spec["maximum"] for n in values):
        raise ValueError("parameter_out_of_domain")
    return sorted(set(values))


def grid(contract, params):
    fields = contract["parameters"]
    if not isinstance(params, dict) or params.keys() != fields.keys():
        raise ValueError("missing_or_unknown_parameter")
    axes = {k: domain(params[k], fields[k]) for k in sorted(fields)}
    if prod(map(len, axes.values())) > 2000:
        raise ValueError("candidate_budget_exceeded")
    points = [dict(zip(axes, p)) for p in product(*axes.values())]
    if any(p[left] >= p[right] for left,right in contract["constraints"] for p in points):
        raise ValueError("incompatible_parameter_combination")
    return points


def normalize(raw):
    contract = contract_for(raw)
    requested = raw["mining"]
    if (not contract or not isinstance(requested, dict) or not isinstance(requested.get("mode"),str)
            or requested["mode"] not in contract["modes"] or "strategyParameters" not in raw):
        raise ValueError("unsupported_mining_mode")
    cfg = {**contract["defaults"], **requested}
    if cfg.keys() != SCHEMA["properties"].keys() or type(cfg["requireStress"]) is not bool:
        raise ValueError("unknown_mining_field")
    for k,(low,high) in BOUNDS.items():
        if type(cfg[k]) is not int or not low <= cfg[k] <= high:
            raise ValueError("invalid_mining_field:" + k)
    if cfg["minPositive"] > cfg["folds"] or cfg["blockDays"] > cfg["validationDays"] * cfg["folds"]:
        raise ValueError("invalid_sample_or_block")
    if not isinstance(raw.get("symbols", []),list) or len(raw.get("symbols", [])) > cfg["maxContracts"]:
        raise ValueError("contract_budget_exceeded")
    for field, extra in (("feeBps","feeStressBps"), ("slippageBps","slippageStressBps")):
        if cfg["mode"] in ("robustness","full_mining") and raw.get(field,0)+cfg[extra] >= 10000:
            raise ValueError("invalid_stress_cost")
    points = grid(contract, raw["strategyParameters"])
    if cfg["mode"] == "robustness" and len(points) != 1:
        raise ValueError("robustness_requires_one_frozen_configuration")
    if len(points)<2 and (cfg["mode"]=="optimization" or
                           cfg["mode"]=="full_mining" and not contract.get("dynamicAxes")):
        raise ValueError("optimization_requires_multiple_configurations")
    if cfg["mode"] not in ("robustness","full_mining") and (cfg["requireStress"] or cfg["maxMcDrawdownPct"] < 100):
        raise ValueError("mandatory_test_not_in_mode")
    return cfg, {key: v[0] if len(v)==1 else v for key,spec in contract["parameters"].items()
                 for v in [domain(raw["strategyParameters"][key],spec)]}


def protocol(p, contract):
    cfg = p["mining"]
    mode = cfg["mode"]
    points = grid(contract, p["strategyParameters"])
    robust = mode in ("robustness","full_mining")
    search = mode in ("optimization","full_mining")
    n, count = len(points), len(p.get("symbols", [])) or cfg["maxContracts"]
    k = cfg["folds"] if mode != "backtest" else 0
    trials = n * count
    stages = dict(signals=contract["signal"], indicator=contract["indicator"], execution=contract["execution"],
                  generator=None, optimizer="Factory.grid" if search and n>1 else None,
                  walkforward="Factory.expanding" if k else None, robustness="Factory.stress" if robust else None,
                  sensitivity="Factory.adjacent" if robust and n>1 else None,
                  montecarlo="Factory.compound_blocks" if robust else None,
                  dailyDiagnostic="AlgoMaker.mc_from_daily_blocks" if robust else None,
                  final="Factory.campaign_screen" if mode != "robustness" else None)
    return dict(version=VERSION, mode=mode, grid=points, criteria=cfg, stages=stages,
                engineRequest="AlgoMaker+Factory", fallbackReason="native_reversal_misses_opposite_leg",
                data=contract["inputs"], warmup=contract["warmup"], sizing=p["backtestSizing"],
                initial=p["initialCapitalUsdt"], feeBps=p["feeBps"], slippageBps=p["slippageBps"],
                finalFilter=[p["minProfitFactorExclusive"],p["drawdownComparison"],p["maxDrawdownPctInclusive"]],
                finalDays=p["oosDays"], trainingDays=cfg["trainDays"] + k*cfg["validationDays"] if k else 0,
                ranking=["median_validation_net_return_desc","worst_validation_dd_asc","parameters_asc"],
                cuts="flat_each_slice_mark_open_at_end_keep_indicator_history",
                paper=mode=="full_mining", budget=dict(contracts=count, candidates=trials,
                    training=k*trials, validation=k*trials, stresses=3*k*trials if robust else 0,
                    simulations=cfg["simulations"]*trials if robust else 0,
                    diagnosticSimulations=cfg["simulations"]*trials if robust else 0,
                    final=0 if mode=="robustness" else trials if mode=="backtest" else count))


def pin(path, value):
    """Publish once, without replacing a prior selection, even after concurrent retries."""
    import os
    import tempfile
    path.parent.mkdir(exist_ok=True,parents=True)
    with tempfile.NamedTemporaryFile(mode="w",dir=path.parent,delete=False) as stream:
        try:
            json.dump(value, stream, allow_nan=False, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
            try:
                os.link(stream.name,path)
            except FileExistsError:
                if path.is_symlink() or json.loads(path.read_bytes()) != value:
                    raise ValueError("different_frozen_evidence")
        finally:
            os.unlink(stream.name)


def plan_for(profile):
    plan = profile["model"]["provenance"]["mining"]
    end = profile["history_end_ms"]
    cut = end - DAY*plan["finalDays"]
    begin = cut - DAY*plan["trainingDays"]
    cfg = plan["criteria"]
    size = cfg["validationDays"]*DAY
    windows = [[begin, cut-i*size, cut-(i-1)*size] for i in range(cfg["folds"],0,-1)] if plan["trainingDays"] else []
    return dict(**plan, windows=windows, final=[cut,end], anchor=profile["history_start_ms"],
                campaign=profile["campaign_id"], model=profile["model"]["modelsHash"], catalog=profile["catalog_id"])


def frozen_matches(row, research):
    freeze = row["freeze"]
    return (research["mining"]["mode"] == "full_mining" and freeze["status"] == "selected"
            and freeze["hash"] == digest({k:v for k,v in freeze.items() if k != "hash"})
            and freeze["symbol"] == row["symbol"] and freeze["planHash"] == row["plan_hash"]
            and freeze["parameters"] == row["strategy_parameters"]
            and freeze["parameters"] in grid(contract_for(research), research["strategyParameters"]))


def verified_selections(root, profile, rows):
    """Match the original pre-OOS decision, including on Monitor restart."""
    from collections import Counter
    from pathlib import Path
    folder = root/"campaigns"/profile["campaign_id"]
    plan = plan_for(profile)
    if json.loads((folder/"mining-plan.json").read_bytes()) != plan:
        return []
    proof = profile["model"]["provenance"]
    import position_producers
    adapter = position_producers.PRODUCERS[profile["rule_version"]]
    keys = ("parametric.py", "monitor/"+adapter.monitor+".py")
    versions = [{k:sha256((Path(__file__).resolve().parent/k).read_bytes()).hexdigest() for k in keys}]
    if profile["rule_version"]==OCC_PRESET:
        from composition_compat import compatible_sources
        versions.extend(compatible_sources(versions[0],True))
    if {k:proof["sources"][k] for k in keys} not in versions:
        return []
    counts = Counter(r["symbol"] for r in rows)
    valid = []
    for row in rows:
        name = row["symbol"]
        if counts[name]!=1 or Path(name).name!=name or row["plan_hash"]!=digest(plan):
            continue
        try:
            stored = json.loads((folder/"selection"/(name+".json")).read_bytes())
        except (OSError,ValueError):
            continue
        if stored == row["freeze"]:
            valid.append(row)
    return valid
