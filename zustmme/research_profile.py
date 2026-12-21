"""Versioned contract for the Bybit sweep worker, usable without the trading engine."""
import native_contract as native
import hashlib
import json
import re
from decimal import Decimal
from uuid import UUID

from sweep_bracket import EXIT_MODE

PRESET = "zustmme.bybit.pivot_sweep.v5"
V6_PRESET = "zustmme.bybit.pivot_sweep.v6"
V6_EXITS = {"all": (8, 16, None), "timed": (8, 16), "T8": (8,), "T16": (16,), "3R": (None,)}
V6_DEFAULTS = {"preset": V6_PRESET, "sweepExits": "all", "observeV6B": False}
FEE_BPS = 5.5
SLIPPAGE_BPS = 2
LIVE_POLICY_VERSION = 2
DEFAULT_MAX_LEVERAGE = 10
MAX_POSITION_LIMIT = 256
SMA_PRESET = "sma_crossover_long_rsima@1.0.0"
SMA_EXIT_MODE = "sma_atr_delayed_v1"
SMA_PARAMETERS = {
    "short_sma_length": 50, "long_sma_length": 100, "rsi_length": 14, "rsi_ma_length": 200,
    "atr_length": 14, "stop_atr_mult": 2.0, "risk_reward": 3.0, "use_breakeven": True,
    "breakeven_value": 1.0,
}
SMA_DEFAULTS = {
    "preset": SMA_PRESET, "timeframe": "2h", "exitMode": SMA_EXIT_MODE, "strategyParameters": SMA_PARAMETERS,
    "feeBps": FEE_BPS, "slippageBps": SLIPPAGE_BPS,
}
MSS_PRESET = "market_structure_shift@1.0.0"
MSS_PARAMETERS = {"mss_profile": "Balanced", "mss_confirm_with": "Close", "require_break_quality": True,
                  "mss_atr_length": 14, "event_confirmation": "Bar Close"}
MSS_DEFAULTS = {"preset": MSS_PRESET, "timeframe": "15m", "strategyParameters": MSS_PARAMETERS,
                "backtestSizing": "available_equity", "initialCapitalUsdt": 100, "entryWindowSeconds": 120,
                "maxPositions": 5}
from position_producers import OCC_PRESET, REVERSAL, catalog, supports, PRODUCERS
OCC_DEFAULTS = {
    "preset": OCC_PRESET, "timeframe": "15m", "strategyParameters": {"ema_period": 726},
    "exitMode": REVERSAL, "backtestSizing": "available_equity", "initialCapitalUsdt": 100,
    "oosDays": 90, "maxDrawdownPctInclusive": 10, "drawdownComparison": "lt",
    "feeBps": FEE_BPS, "slippageBps": SLIPPAGE_BPS, "factoryCpuCores": 4, "maxPositions": 1,
    "paperExecution": {"entryMode": "market", "exitMode": "market", "leverage": 1,
                       "positionSizing": "margin_per_slot", "maxSpreadBps": 15},
}
EMA_SCHEMA = {"type": "integer", "minimum": 1, "maximum": 2000}
SELECTED_UNIVERSE = "selected_crypto_usdt_perpetuals"
SYMBOL_PATTERN = r"^[A-Z0-9][A-Z0-9-]{0,51}USDT$"
FIXED = {
    "intent": "start_research_and_paper",
    "preset": PRESET,
    "venue": "bybit_linear",
    "symbolUniverse": "listed_crypto_usdt_perpetuals",
}
DEFAULT_PROFILE = {
    **FIXED, "fixedQuoteUsdt": 250, "oosDays": 30, "entryWindowSeconds": 30, "initialCapitalUsdt": 1000, "minProfitFactorExclusive": 1.2,
    "maxDrawdownPctInclusive": 20, "factoryCpuCores": 3,
}
LIMITS = {
    "fixedQuoteUsdt": (0.000001, 1_000_000_000),
    "initialCapitalUsdt": (0.000001, 1_000_000_000),
    "minProfitFactorExclusive": (0.000001, 1000),
    "maxDrawdownPctInclusive": (0, 100),
}


PERIODS_SCHEMA = {"type": "array", "uniqueItems": True, "maxItems": 32,
                  "items": {"type": "integer", "minimum": 2, "maximum": 200}}
TECHNICAL_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["emaPeriods", "rsiPeriods", "trainingDays", "compareSweep"],
    "properties": {
        "emaPeriods": PERIODS_SCHEMA, "rsiPeriods": PERIODS_SCHEMA,
        "trainingDays": {"type": "integer", "minimum": 1, "maximum": 365},
        "compareSweep": {"type": "boolean"},
        "nativeEntries": {"type": "array", "maxItems": 32, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["label", "indicators", "entry_long", "entry_short"],
            "properties": {
                "label": {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,31}$"},
                "indicators": {"type": "array", "maxItems": 16, "items": {"type": "object"}},
                "entry_long": {"type": "object"}, "entry_short": {"type": "object"},
            },
        }},
    },
}

PAPER_MODES = ["market", "limit_gtc", "chase_once", "chase_continuous"]
PAPER_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["entryMode", "exitMode"],
    "properties": {
        "entryMode": {"type": "string", "enum": PAPER_MODES},
        "exitMode": {"type": "string", "enum": PAPER_MODES},
        "stopMode": {"type": "string", "enum": PAPER_MODES,
                     "description": "Execução após o gatilho de stop do sweep Paper. Padrão market."},
        "positionSizing": {"type": "string", "enum": ["fixed_notional", "margin_per_slot"]},
        "leverage": {"type": "number", "minimum": 1},
        "maxSpreadBps": {"type": "number", "minimum": 0},
    },
}


def checked_number(value, minimum, *, exclusive=False):
    if type(value) not in (float, int) or not Decimal(str(value)).is_finite():
        raise ValueError("Expected a finite JSON number.")
    if value < minimum or (exclusive and value == minimum):
        raise ValueError("Paper execution value outside its range.")
    return int(value) if value == int(value) else value


def paper_policy(policy):
    if (not isinstance(policy, dict) or not set(PAPER_SCHEMA["required"]) <= policy.keys()
            or not policy.keys() <= PAPER_SCHEMA["properties"].keys()):
        raise ValueError("Invalid Paper order policy.")
    result = dict(policy)
    for key in ("entryMode", "exitMode", "stopMode", "positionSizing"):
        if key in policy and policy[key] not in PAPER_SCHEMA["properties"][key]["enum"]:
            raise ValueError(f"Unsupported Paper {key}.")
    for key in ("leverage", "maxSpreadBps"):
        if key in policy:
            result[key] = checked_number(policy[key], PAPER_SCHEMA["properties"][key]["minimum"])
    return result


TIMEFRAME_MINUTES = {"15m": 15, "2h": 120}


def sweep_minutes(profile):
    timeframe = profile.get("timeframe", "15m")
    if not isinstance(timeframe, str) or timeframe not in TIMEFRAME_MINUTES:
        raise ValueError("Use closed Bybit LAST candles with timeframe 15m or 2h.")
    return TIMEFRAME_MINUTES[timeframe]


def v6_bingx(profile):
    # A historical replay without a journaled live selection must stay offline.
    return (profile.get("preset") == V6_PRESET and "paperExecution" not in profile
            and profile.get("livePolicyVersion") == LIVE_POLICY_VERSION and bool(profile.get("runId"))
            and profile.get("sweepExits") in ("timed", "T8", "T16", "3R")
            and (profile["sweepExits"] == "3R") == (profile.get("exitMode") == EXIT_MODE))


def v6_options(raw):
    if raw.get("preset") != V6_PRESET:
        return {}
    if sweep_minutes(raw) != 15 or "technicalSearch" in raw or "riskRewardMultiple" in raw:
        raise ValueError("V6-A compares pure closed 15m sweeps. Run technical searches separately.")
    exits = raw.pop("sweepExits", "3R" if "exitMode" in raw else "all")
    observe = raw.pop("observeV6B", False)
    if (not isinstance(exits, str) or exits not in V6_EXITS or type(observe) is not bool or
            ("exitMode" in raw and exits != "3R")):
        raise ValueError("Invalid V6-A exits or memory mode.")
    options = dict(sweepExits=exits, observeV6B=observe)
    if "minClosedTrades" in raw:
        floor = raw.pop("minClosedTrades")
        if type(floor) is not int or floor < 1:
            raise ValueError("The optional OOS closed trade floor must be a positive integer.")
        options["minClosedTrades"] = floor
    return options


def research_options(raw):
    options = {}
    minutes = sweep_minutes(raw)
    timeframe = raw.pop("timeframe", None)
    if minutes != 15:
        if "technicalSearch" in raw:
            raise ValueError("O timeframe 2h deste preset usa somente o Liquidity Sweep da QuantInsight.")
        options["timeframe"] = timeframe
    if "paperExecution" in raw:
        options["paperExecution"] = paper_policy(raw.pop("paperExecution"))
    if "riskRewardMultiple" in raw:
        if raw.get("exitMode") != EXIT_MODE or "paperExecution" not in options:
            raise ValueError("A configurable reward multiple requires a Paper sweep bracket.")
        options["riskRewardMultiple"] = checked_number(raw.pop("riskRewardMultiple"), 0, exclusive=True)
    if "exitMode" in raw:
        mode = raw.pop("exitMode")
        if mode != EXIT_MODE or "technicalSearch" in raw:
            raise ValueError("sweep_wick_3r uses only the QuantInsight sweep.")
        options["exitMode"] = mode
    if "maxPositions" in raw:
        positions = raw.pop("maxPositions")
        if type(positions) is not int or not 1 <= positions <= MAX_POSITION_LIMIT:
            raise ValueError(f"maxPositions requires an integer from 1 to {MAX_POSITION_LIMIT}.")
        options["maxPositions"] = positions
    if "drawdownComparison" in raw:
        op = raw.pop("drawdownComparison")
        if op not in ("lt", "lte"):
            raise ValueError("Invalid drawdown comparison.")
        options["drawdownComparison"] = op
    if "requireLeverage10x" in raw:
        exact = raw.pop("requireLeverage10x")
        if type(exact) is not bool:
            raise ValueError("Expected boolean requireLeverage10x.")
        options["requireLeverage10x"] = exact
    if "technicalSearch" in raw:
        plan = raw.pop("technicalSearch")
        required = set(TECHNICAL_SCHEMA["required"])
        if not isinstance(plan, dict) or set(plan) not in (required, required | {"nativeEntries"}):
            raise ValueError("Incomplete technical search.")
        if type(plan["trainingDays"]) is not int or not 1 <= plan["trainingDays"] <= 365:
            raise ValueError("Training requires 1 to 365 completed days.")
        if type(plan["compareSweep"]) is not bool:
            raise ValueError("Expected a boolean sweep comparison.")
        for key in ("emaPeriods", "rsiPeriods"):
            periods = plan[key]
            if (not isinstance(periods, list) or len(periods) > 32 or
                    any(type(i) is not int or not 2 <= i <= 200 for i in periods) or
                    len(set(periods)) != len(periods)):
                raise ValueError("Invalid or repeated native indicator periods.")
        entries = plan.get("nativeEntries", [])
        if not isinstance(entries, list) or len(entries) > 32 or not any((entries, plan["emaPeriods"], plan["rsiPeriods"])):
            raise ValueError("Specify native entry expressions or at least one indicator period.")
        labels = set()
        for item in entries:
            if (not isinstance(item, dict) or set(item) != {"label", "indicators", "entry_long", "entry_short"}
                    or not isinstance(item["label"], str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", item["label"])
                    or item["label"] in labels or not isinstance(item["indicators"], list)
                    or len(item["indicators"]) > 16 or not all(isinstance(v, dict) for v in item["indicators"])
                    or not all(isinstance(item[k], dict) for k in ("entry_long", "entry_short"))):
                raise ValueError("Invalid native entry definition or duplicate label.")
            labels.add(item["label"])
        options["technicalSearch"] = plan
    return options


def sma_options(raw):
    if raw.get("preset") != SMA_PRESET:
        return {}
    fields = {key: raw.pop(key, default) for key, default in SMA_DEFAULTS.items() if key != "preset"}
    params = fields["strategyParameters"]
    if (fields["timeframe"] != "2h" or fields["exitMode"] != SMA_EXIT_MODE or
            not isinstance(params, dict) or params != SMA_PARAMETERS or
            any(isinstance(v, bool) != isinstance(SMA_PARAMETERS[k], bool) for k, v in params.items())):
        raise ValueError("Use the canonical SMA Crossover 1.0.0 parameters, 2h bars and original delayed ATR bracket.")
    fields["strategyParameters"] = dict(SMA_PARAMETERS)
    if raw.keys() & {"technicalSearch", "riskRewardMultiple", "requireLeverage10x"}:
        raise ValueError("The canonical long-only SMA preset requires its registered signal and ATR bracket.")
    policy = raw.get("paperExecution")
    if policy is not None:
        policy = paper_policy(policy)
        if any(policy.get(key, "market") != "market" for key in ("entryMode", "exitMode", "stopMode")):
            raise ValueError("The canonical SMA Paper profile uses market fills and the original protection timing.")
        if policy.get("positionSizing", "fixed_notional") != "fixed_notional" or policy.get("leverage", 1) != 1 or "maxSpreadBps" in policy:
            raise ValueError("Use a fixed USDT notional at 1× for canonical SMA Paper replay.")
    for name in ("feeBps", "slippageBps"):
        fields[name] = checked_number(fields[name], 0)
        if fields[name] >= 10_000:
            raise ValueError(f"{name} must be below 10000 bps.")
    if raw.get("symbolUniverse") == SELECTED_UNIVERSE:
        symbols = raw.pop("symbols", None)
        if (not isinstance(symbols, list) or not 1 <= len(symbols) <= 1024 or
                any(not isinstance(sym, str) or not re.fullmatch(SYMBOL_PATTERN, sym) for sym in symbols) or
                len(set(symbols)) != len(symbols)):
            raise ValueError("Supply distinct Bybit Linear USDT contract symbols for the selected universe.")
        fields["symbols"] = sorted(symbols)
    return fields


def available_equity(profile):
    return profile.get("backtestSizing") == "available_equity"


def native_risk(fixed_quote, hold=None):
    from mm_engine.strategy.ast import RiskConfig
    if fixed_quote is None:
        return RiskConfig(sizing="all_in", exit_after_bars=hold)
    return RiskConfig(sizing="fixed_quote", fixed_quote=fixed_quote, exit_after_bars=hold)


def sizing_evidence(profile):
    if available_equity(profile):
        return {"backtest_sizing": "available_equity"}
    return {"fixed_quote_usdt": profile["fixedQuoteUsdt"]}


def ema_periods(params):
    if not isinstance(params, dict) or set(params) != {"ema_period"}:
        raise ValueError("OCC EMA V1 requires only ema_period.")
    value = params["ema_period"]
    values = value if isinstance(value, list) else [value]
    if not values or any(type(n) is not int or not 1 <= n <= 2000 for n in values):
        raise ValueError("ema_period requires an integer or explicit list of integers from 1 to 2000.")
    return list(dict.fromkeys(values))


def producer_options(raw, defaults):
    if raw.keys() & {"technicalSearch", "sweepExits", "riskRewardMultiple", "requireLeverage10x", "fixedQuoteUsdt"}:
        raise ValueError("This producer uses available equity without filters, timed exits or brackets.")
    result = {}
    if raw["preset"] == native.PRESET:
        native.axes(raw)
        result["nativeStrategy"] = raw.pop("nativeStrategy")
        defaults = dict(defaults,exitMode=raw["exitMode"])
    for key in ("timeframe", "exitMode", "backtestSizing"):
        if raw[key] != defaults[key]:
            raise ValueError(f"This producer requires {key}={defaults[key]}.")
    for key in ("timeframe", "exitMode"):
        result[key] = raw.pop(key)
    parameters = raw.pop("strategyParameters")
    if raw["preset"] == OCC_PRESET:
        periods = ema_periods(parameters)
        parameters = {"ema_period": periods[0] if len(periods) == 1 else periods}
    elif raw["preset"] != native.PRESET and parameters != defaults["strategyParameters"]:
        raise ValueError("Parameters do not match registered producer.")
    result["strategyParameters"] = parameters
    for key in ("feeBps", "slippageBps"):
        result[key] = checked_number(raw.pop(key), 0)
        if result[key] >= 10000:
            raise ValueError(f"{key} must be below 10000 bps.")
    policy = paper_policy(raw["paperExecution"])
    if any(policy.get(k) != v for k, v in defaults["paperExecution"].items() if k != "maxSpreadBps") or "stopMode" in policy:
        raise ValueError("Use the declared Paper leverage and market orders with margin_per_slot.")
    raw["paperExecution"] = {**defaults["paperExecution"], **policy}
    if raw.get("symbolUniverse") == SELECTED_UNIVERSE:
        symbols = raw.pop("symbols", None)
        if (not isinstance(symbols, list) or not 1 <= len(symbols) <= 1024 or
                any(not isinstance(sym, str) or not re.fullmatch(SYMBOL_PATTERN, sym) for sym in symbols) or
                len(set(symbols)) != len(symbols)):
            raise ValueError("Supply distinct Bybit Linear USDT contract symbols for the selected universe.")
        result["symbols"] = sorted(symbols)
    return result


def normalize_profile(raw):
    import parametric
    if isinstance(raw, dict) and raw.get("preset")==native.PRESET and "mining" not in raw:
        raise ValueError("Declare an explicit mining mode for native composition.")
    mining = {}
    if isinstance(raw, dict) and "exitPolicy" in raw:
        import exit_policy
        raw = raw.copy()
        mining["exitPolicy"] = exit_policy.validate(raw.pop("exitPolicy"))
    if isinstance(raw, dict) and "whatIf" in raw:
        import whatif
        raw = raw.copy()
        mining["whatIf"] = whatif.validate(raw.pop("whatIf"))
    if isinstance(raw, dict) and "mining" in raw:
        raw = raw.copy()
        mining["mining"], raw["strategyParameters"] = parametric.normalize(raw)
        raw.pop("mining")
    registered = isinstance(raw, dict) and supports(raw.get("preset"))
    if isinstance(raw, dict) and raw.get("exitMode") == REVERSAL and not supports(raw.get("preset")):
        raise ValueError("Preset has not declared stop_and_reverse.")
    if registered:
        preset = raw["preset"]
        defaults = OCC_DEFAULTS if preset == OCC_PRESET else PRODUCERS[preset].defaults
        if not defaults or defaults.get("exitMode") != REVERSAL:
            raise ValueError("Missing producer defaults.")
        raw = {**defaults, **raw}
        producer_fields = producer_options(raw, defaults)
    is_mss = isinstance(raw, dict) and raw.get("preset") == MSS_PRESET
    equity = isinstance(raw, dict) and not is_mss and available_equity(raw)
    if equity and "fixedQuoteUsdt" in raw:
        raise ValueError("available_equity cannot be combined with fixedQuoteUsdt.")
    if isinstance(raw, dict):
        raw = ({"oosDays": 30, **MSS_DEFAULTS, **raw} if is_mss else
               {"oosDays": 30, "entryWindowSeconds": 30, **raw})
        if not is_mss and not equity:
            raw.setdefault("fixedQuoteUsdt", 250)
    sma = sma_options(raw) if isinstance(raw, dict) else {}
    mss = mss_options(raw) if is_mss else {}
    options = {**sma, **v6_options(raw), **research_options(raw)} if isinstance(raw, dict) else {}
    if registered:
        options.update(producer_fields)
    options.update(mss)
    options.update(mining)
    if "exitPolicy" in options:
        policy = options["exitPolicy"]
        holds = V6_EXITS.get(options.get("sweepExits", "timed"), ())
        if registered:
            holds = (None,)
        if not registered and (options.get("exitMode") or None in holds or sma):
            raise ValueError("ROI requires a fill ledger with replaceable timer exits. Select timed variants.")
        if options.get("paperExecution", {}).get("exitMode", "market") != "market":
            raise ValueError("ROI requires a market reduction after trigger.")
        if registered and policy.get("variants"):
            raise ValueError("Use a single exit policy for the registered signal producer.")
        for selector in policy.get("variants", {}):
            if selector not in {f"t{h}" for h in holds} and ":" not in selector:
                raise ValueError("Unknown exit variant")
        for h in holds:
            exit_policy.select(policy, h)
    if equity:
        options["backtestSizing"] = raw.pop("backtestSizing")
    if isinstance(raw, dict) and "runId" in raw:
        run_id = raw.pop("runId")
        if not isinstance(run_id, str) or str(UUID(run_id)) != run_id:
            raise ValueError("Invalid research run ID.")
        options["runId"] = run_id
    live_policy = {}
    if isinstance(raw, dict) and "livePolicyVersion" in raw:
        version = raw.pop("livePolicyVersion")
        if type(version) is not int or version != LIVE_POLICY_VERSION:
            raise ValueError("Unsupported live policy version.")
        live_policy["livePolicyVersion"] = version
    required = DEFAULT_PROFILE.keys() - ({"fixedQuoteUsdt"} if is_mss or equity else set())
    if not isinstance(raw, dict) or raw.keys() != required:
        raise ValueError("Research profile fields must match the capability manifest.")
    fixed = dict(FIXED)
    if registered:
        fixed["preset"] = preset
        if "symbols" in producer_fields:
            fixed["symbolUniverse"] = SELECTED_UNIVERSE
    if raw["preset"] == V6_PRESET:
        fixed["preset"] = V6_PRESET
    if sma:
        fixed["preset"] = SMA_PRESET
        if "symbols" in sma:
            fixed["symbolUniverse"] = SELECTED_UNIVERSE
    if is_mss:
        fixed["preset"] = MSS_PRESET
        if "symbols" in mss:
            fixed["symbolUniverse"] = SELECTED_UNIVERSE
    if any(raw[k] != v for k, v in fixed.items()):
        raise ValueError("Unsupported research intent, preset, venue or universe.")
    result = dict(fixed)
    for name, (low, high) in LIMITS.items():
        if name not in required:
            continue
        value = raw[name]
        if type(value) not in (float, int):
            raise ValueError(f"{name} requires a JSON number.")
        n = Decimal(str(value))
        if not n.is_finite() or not Decimal(str(low)) <= n <= high or n != n.quantize(Decimal("0.000001")):
            raise ValueError(f"{name} must be in [{low}, {high}] with at most six decimal places.")
        result[name] = int(n) if n == n.to_integral_value() else float(n)
    cores = raw["factoryCpuCores"]
    if type(cores) is not int or not 1 <= cores <= 8:
        raise ValueError("factoryCpuCores requires an integer from 1 to 8.")
    if type(raw["oosDays"]) is not int or not 1 <= raw["oosDays"] <= 365:
        raise ValueError("oosDays requires an integer from 1 to 365.")
    if type(raw["entryWindowSeconds"]) is not int or raw["entryWindowSeconds"] < 1:
        raise ValueError("entryWindowSeconds requires a positive integer.")
    result["oosDays"] = raw["oosDays"]
    result["entryWindowSeconds"] = raw["entryWindowSeconds"]
    # Keeping this field absent on old receipts preserves their campaign digest.
    return {**result, "factoryCpuCores": cores, **live_policy, **options}


def mss_options(raw):
    if raw.keys() & {"fixedQuoteUsdt", "exitMode", "paperExecution", "technicalSearch", "riskRewardMultiple",
                     "requireLeverage10x", "feeBps", "slippageBps"}:
        raise ValueError("MSS uses available equity, the registered signal and the native timer variants.")
    result = {}
    for name, expected in MSS_DEFAULTS.items():
        value = raw[name]
        if value != expected or isinstance(value, bool) != isinstance(expected, bool):
            raise ValueError(f"MSS requires its registered {name}.")
        if name not in {"preset", "initialCapitalUsdt", "entryWindowSeconds"}:
            result[name] = raw.pop(name)
    if type(result["maxPositions"]) is not int:
        raise ValueError("MSS requires five position slots.")
    params = result["strategyParameters"]
    if type(params["require_break_quality"]) is not bool or type(params["mss_atr_length"]) is not int:
        raise ValueError("MSS requires its registered strategy parameter types.")
    result["strategyParameters"] = dict(MSS_PARAMETERS)
    if raw.get("symbolUniverse") == SELECTED_UNIVERSE:
        symbols = raw.pop("symbols", None)
        if (not isinstance(symbols, list) or not 1 <= len(symbols) <= 1024 or
                any(not isinstance(sym, str) or not re.fullmatch(SYMBOL_PATTERN, sym) for sym in symbols) or
                len(set(symbols)) != len(symbols)):
            raise ValueError("Supply distinct Bybit Linear USDT contract symbols for the selected universe.")
        result["symbols"] = sorted(symbols)
    return result


def same_profile(left, right):
    try:
        return normalize_profile(DEFAULT_PROFILE if left is None else left) == normalize_profile(
            DEFAULT_PROFILE if right is None else right)
    except (TypeError, ValueError):
        return False


def campaign_id(catalog_id, profile):
    if not isinstance(catalog_id, str) or not re.fullmatch("[0-9a-f]{64}", catalog_id):
        raise ValueError("Invalid content hash of the pinned Bybit catalog.")
    normalized = normalize_profile(profile)
    if "whatIf" in normalized:
        from whatif import SOURCE
        normalized["whatIfSource"] = SOURCE
    if "exitPolicy" in normalized:
        import exit_policy
        normalized["exitSource"] = exit_policy.SOURCE
    preset_slug = normalized["preset"].replace("@", "-v")
    prefix = f"bybit-{catalog_id[:16]}-{preset_slug}"
    if normalized == DEFAULT_PROFILE:
        return prefix + "-pf12"
    # Retain the historical digest for all profiles with legacy window values.
    for key in ("fixedQuoteUsdt", "oosDays", "entryWindowSeconds"):
        if normalized.get(key) == DEFAULT_PROFILE[key]:
            del normalized[key]
    if "technicalSearch" in normalized:
        normalized["nativeSearchVersion"] = 1
    wire = json.dumps(normalized, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return prefix + "-p" + hashlib.sha256(wire).hexdigest()[:24]


def capabilities():
    defaults = {**DEFAULT_PROFILE, "livePolicyVersion": LIVE_POLICY_VERSION}
    manifest = {
        "version": 1, "executionRoutingVersion": 1, "algoMakerPolicyVersion": 1, "campaignRunVersion": 1,
        "paperExecutionVersion": 1, "positionPolicies": catalog(),
        "defaults": defaults, "presetDefaults": {V6_PRESET: V6_DEFAULTS, SMA_PRESET: SMA_DEFAULTS, MSS_PRESET: MSS_DEFAULTS, OCC_PRESET: OCC_DEFAULTS},
        "registeredStrategies": {OCC_PRESET: {
            "aliases": ["OCC EMA Original", "OCC EMA V1"], "signal": "QI_OCC_EMA",
            "destinations": ["paper"], "directions": ["long", "short"], "direction": "BOTH",
            "priceSource": "LAST", "timeframe": "15m", "universe": "Bybit Linear USDT perpetuals",
            "exitIntent": REVERSAL, "pyramiding": False, "warmupBars": 3630, "warmup": "5 × max(ema_period)",
            "ema_period": {**EMA_SCHEMA, "default": 726}, "selection": "first_requested_period_only",
        }, V6_PRESET: {
            "destinations": ["paper", "bingx"], "directions": ["long", "short"], "warmupBars": 384,
            "executionTape": {"clockMs": 900000, "predicate": "v6a",
                              "exitField": "sweepExits", "timers": {"timed": [8,16], "T8": [8], "T16": [16]}},
            "signal": "Paired v5 and V6-A. Intrinsic directional veto in integer ticks, Bybit LAST 15m.",
            "exits": list(V6_EXITS), "memory": "observeV6B only records diagnostics.",
            "execution": "Paper requires paperExecution. BingX uses timed, T8, T16 or separate 3R with exitMode=sweep_wick_3r. Do not combine with technicalSearch or riskRewardMultiple.",
        }, SMA_PRESET: {
            "destinations": ["paper"], "directions": ["long"], "warmupBars": 1000,
            "signal": "SMA50 crosses above SMA100 with RSI14 above its 200-bar mean; previous RSI mean required.",
            "protection": "2 ATR from signal close; 3R target; breakeven to signal close at 1R. First bracket at next 2h close.",
            "universe": "Bybit Linear USDT catalog or explicit symbols. Funding from recorded settlements.",
        }, MSS_PRESET: {
            "destinations": ["paper", "bingx"], "directions": ["long", "short"], "warmupBars": 384,
            "paperExecutionVersion": 1,
            "signal": "QuantInsight QI_MSS Balanced, valid closed 15m bullish_mss and bearish_mss pulses.",
            "universe": "Bybit Linear USDT catalog or explicit symbols, intersected with BingX for execution.",
            "execution": "Paper can opt into simulated orders on its bound wallet. Live execution uses the bound BingX account.",
        }},
        "positionSizingVersion": 1,
        "positionSizing": {"backtestSizing": "available_equity", "nativeSizing": "all_in",
                           "liveTerms": {"useVenueLeverage": True, "positionSizing": "margin_per_slot",
                                         "leverageSource": {"bingx": "contract_side", "bybit": "one_way_contract"}}},
        "profileSchema": {
            "type": "object", "additionalProperties": False, "required": [key for key in defaults if key != "fixedQuoteUsdt"],
            "allOf": [{"if": {"required": ["backtestSizing"]},
                       "then": {"not": {"required": ["fixedQuoteUsdt"]}},
                       "else": {"required": ["fixedQuoteUsdt"], "not": {"properties": {"preset": {"const": MSS_PRESET}}}}}],
            "properties": {
                **{k: {"type": "string", "const": v} for k, v in FIXED.items()},
                "preset": {"type": "string", "enum": [PRESET, V6_PRESET, SMA_PRESET, MSS_PRESET, OCC_PRESET]},
                "sweepExits": {"type": "string", "enum": list(V6_EXITS)},
                "observeV6B": {"type": "boolean"},
                "minClosedTrades": {"type": "integer", "minimum": 1},
                "symbolUniverse": {"type": "string", "enum": [FIXED["symbolUniverse"], SELECTED_UNIVERSE]},
                "symbols": {"type": "array", "minItems": 1, "maxItems": 1024, "uniqueItems": True,
                            "items": {"type": "string", "pattern": SYMBOL_PATTERN}},
                "strategyParameters": {"type": "object", "oneOf": [
                    {"enum": [SMA_PARAMETERS, MSS_PARAMETERS]},
                    {"type": "object", "required": ["ema_period"], "additionalProperties": False,
                     "properties": {"ema_period": {"oneOf": [EMA_SCHEMA,
                         {"type": "array", "minItems": 1, "items": EMA_SCHEMA}]}}}]},
                "backtestSizing": {"type": "string", "const": "available_equity"},
                "feeBps": {"type": "number", "minimum": 0, "exclusiveMaximum": 10000},
                "slippageBps": {"type": "number", "minimum": 0, "exclusiveMaximum": 10000},
                "livePolicyVersion": {"type": "integer", "const": LIVE_POLICY_VERSION},
                **{k: {"type": "number", "minimum": lo, "maximum": hi, "multipleOf": 0.000001}
                   for k, (lo, hi) in LIMITS.items()},
                "oosDays": {"type": "integer", "minimum": 1, "maximum": 365},
                "entryWindowSeconds": {"type": "integer", "minimum": 1},
                "maxPositions": {"type": "integer", "minimum": 1, "maximum": MAX_POSITION_LIMIT,
                                 "description": "Máximo de posições simultâneas na carteira paper ou conta live selecionada. Em live, o padrão é 1."},
                "drawdownComparison": {"type": "string", "enum": ["lt", "lte"]},
                "technicalSearch": TECHNICAL_SCHEMA,
                "timeframe": {"type": "string", "enum": list(TIMEFRAME_MINUTES),
                              "description": "Candles Bybit LAST fechados. O Sweep usa 15m por padrão e admite 2h em Paper. O preset SMA Crossover exige 2h."},
                "paperExecution": PAPER_SCHEMA,
                "riskRewardMultiple": {"type": "number", "exclusiveMinimum": 0,
                                       "description": "Múltiplo do risco até o alvo fixo do sweep em Paper."},
                "exitMode": {"type": "string", "enum": [EXIT_MODE, SMA_EXIT_MODE, REVERSAL],
                             "description": "sweep_wick_3r usa o pavio do Sweep e o preço do fill. sma_atr_delayed_v1 usa ATR do candle SMA e ativa a proteção no fechamento seguinte."},
                "requireLeverage10x": {"type": "boolean"},
                "factoryCpuCores": {"type": "integer", "minimum": 1, "maximum": 8},
            },
        },
        "universe": "Perpétuos cripto Bybit Linear USDT do catálogo datado. O preset SMA também aceita lista explícita de contratos.",
        "signal": "O preset padrão usa Liquidity Sweep direcional. registeredStrategies descreve as entradas e direções dos outros presets.",
        "zoneSource": "Pivôs de preço confirmados e sobrepostos da QuantInsight, em candles nativos Bybit LAST do timeframe de sinal solicitado.",
        "zonePriority": "Priorizar número de pivôs sobrepostos; desempatar por distância à abertura do candle.",
        "unsupported": ["heatmap de volume monetário de liquidações", "mercados fora de Bybit Linear USDT", "mercados sem dados disponíveis no worker"],
        "inherited": {"priceBasis": "LAST", "timeframe": "15m", "holdBars": [8, 16], "maxLeverage": DEFAULT_MAX_LEVERAGE,
                      "warmupDays": 4, "feeBps": FEE_BPS, "slippageBps": SLIPPAGE_BPS},
        "exits": "Na ausência de exitMode, as variantes saem após 8 ou 16 barras. sweep_wick_3r usa a mínima LAST do candle de sinal para stop da compra ou máxima para venda, alvo fixo de 3R a partir da entrada executada e cancelamento da proteção restante. No replay, gaps usam a abertura e conflito intrabar usa stop primeiro.",
        "sizing": ("backtestSizing=available_equity usa o patrimônio atualizado de cada teste a 1×, "
                   "com reserva para a taxa e lote arredondado para baixo. Omita fixedQuoteUsdt nesse modo. "
                   "No Monitor live, useVenueLeverage usa o contrato e lado da conta, limitado pelo teto autorizado. "
                   "Com nominal fixo, RiskConfig.fixed_quote usa fixedQuoteUsdt por entrada. Em live, com maxPositions maior que 1, "
                   "o Syfra divide a margem dedicada ao Monitor entre as vagas no modo margin_per_slot. "
                   "O orçamento autorizado é limitado pelo saldo disponível na autorização."),
        "workers": "Núcleos físicos disponíveis e tamanho do pool do Factory seguem factoryCpuCores.",
        "screen": "PF líquido estrito, DD estrito com lt ou inclusivo com lte. Bybit LAST e MARK, comissões e slippage em ambas as pontas e funding realizado nos settlements.",
        "technicalSearch": "Componha expressões de entrada do AlgoMaker com o sweep obrigatório por lado. As grades EMA e RSI e nativeEntries usam treino anterior ao OOS. compareSweep calcula uma referência somente sweep por saída. Na ausência de technicalSearch a campanha usa somente o sweep.",
        "leverage": "requireLeverage10x exige leitura de 10x no contrato/lado para entrada. Não muda o nominal nem a conta.",
        "timing": "oosDays conta dias UTC completos. entryWindowSeconds limita a avaliação e a admissão da entrada desde o fechamento, inclusive. Expirado o prazo, descarte a barra.",
        "monitor": "O Factory e o produtor de sinais usam a Bybit. A seleção de execução é do terminal; o capital inicial é por backtest. Em live o Monitor publica sinais e gerencia posições paper anteriores.",
    }
    properties = manifest["profileSchema"]["properties"]
    for preset, adapter in PRODUCERS.items():
        if preset == OCC_PRESET or not supports(preset) or not adapter.defaults:
            continue
        values = adapter.defaults
        manifest["presetDefaults"][preset] = values
        manifest["registeredStrategies"][preset] = dict(signal=adapter.signal, destinations=["paper"],
            directions=["long", "short"], timeframe=values["timeframe"], exitIntent=REVERSAL, pyramiding=False)
        properties["preset"]["enum"].append(preset)
        if preset != native.PRESET:
            properties["strategyParameters"]["oneOf"].append({"const": values["strategyParameters"]})
    import parametric
    manifest["miningModes"] = parametric.MODES
    properties["mining"] = parametric.SCHEMA
    properties["strategyParameters"]["oneOf"][1]["properties"]["ema_period"]["oneOf"].append(parametric.RANGE)
    for preset, contract in parametric.CONTRACTS.items():
        manifest["registeredStrategies"][preset]["mining"] = contract
    native.publish(manifest, parametric.NATIVE_CONTRACT)
    import whatif
    import exit_policy
    properties["exitPolicy"] = exit_policy.SCHEMA
    import destination_replay
    manifest["destinationReplay"] = destination_replay.CAPABILITY
    manifest["exitPolicy"] = exit_policy.CAPABILITY
    properties["whatIf"] = whatif.SCHEMA
    manifest["whatIf"] = whatif.CAPABILITY
    return manifest
