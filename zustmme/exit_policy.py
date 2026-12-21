"""Exit terms shared by Factory, Paper, Shadow and the authorized Live executor."""
from decimal import Decimal as D, localcontext
from fractions import Fraction as F
from hashlib import sha256
import json
from pathlib import Path
import re

VERSION = "initial-margin-roi@1"
SOURCE = sha256(Path(__file__).read_bytes() + (Path(__file__).parent/"factory"/"roi_replay.py").read_bytes()).hexdigest()
TP = dict(type="object", additionalProperties=False, required=["enabled"], properties={
    "enabled": dict(type="boolean"), "type": dict(const="roi_on_initial_margin"),
    "basis": dict(const="gross"), "closePct": dict(const=100),
    "triggerPrice": dict(enum=["last", "mark"]), "roiPct": dict(type="number", exclusiveMinimum=0)})
TIME = dict(type="object", additionalProperties=False, required=["enabled"],
            properties=dict(enabled=dict(type="boolean"), bars=dict(type="integer", minimum=1)))
FIELDS = dict(takeProfit=TP, timeExit=TIME, combination=dict(const="first_trigger"))
RULE = dict(type="object", additionalProperties=False, required=["takeProfit"], properties=FIELDS)
REFERENCE = dict(type="object", additionalProperties=False,
                 required=["leverage", "source", "observedMs", "version"],
                 properties=dict(leverage=dict(type="number", exclusiveMinimum=0), source=dict(type="string"),
                                 observedMs=dict(type="integer", minimum=1), version=dict(type="string")))
HISTORY = dict(type="object", additionalProperties=False, required=["mode"], properties=dict(
    mode=dict(enum=["simulated_margin", "destination_distance"]),
    references=dict(type="object", additionalProperties=REFERENCE)))
SCHEMA = dict(type="object", additionalProperties=False, properties=dict(
    **FIELDS, variants=dict(type="object", additionalProperties=RULE), history=HISTORY))
CAPABILITY = dict(version=VERSION, sourceHash=SOURCE, scope="linear USDT, first_trigger, gross, 100%",
                  history="simulated_margin or destination_distance, references keyed by SYMBOL:long or SYMBOL:short",
                  variants="tN or strategy_id. Unlisted variants retain their timer. No implicit stop.",
                  execution="Paper local. Live native one-way only, separate authorization required.")


def positive(value):
    if type(value) not in (str, D, int, float):
        raise ValueError("Expected a positive decimal")
    try:
        n = D(str(value))
    except ArithmeticError as exc:
        raise ValueError("Invalid decimal") from exc
    if not n.is_finite() or n <= 0 or abs(n.adjusted()) > 100 or len(n.as_tuple().digits) > 50:
        raise ValueError("Invalid positive decimal")
    return n


def fields(obj, allowed, required=()):
    if not isinstance(obj, dict) or obj.keys() - set(allowed) or set(required) - obj.keys():
        raise ValueError("Invalid exitPolicy fields")


def rule(obj):
    fields(obj, FIELDS, ["takeProfit"])
    if obj.get("combination", "first_trigger") != "first_trigger":
        raise ValueError("Expected first_trigger")
    tp = obj["takeProfit"]
    fields(tp, TP["properties"], ["enabled"])
    timer = obj.get("timeExit", {"enabled": True})
    fields(timer, TIME["properties"], ["enabled"])
    if type(tp["enabled"]) is not bool or type(timer["enabled"]) is not bool:
        raise ValueError("Exit flags must be boolean")
    if "bars" in timer and (not timer["enabled"] or type(timer["bars"]) is not int or timer["bars"] < 1):
        raise ValueError("Invalid number of bars")
    if not tp["enabled"] and not timer["enabled"]:
        raise ValueError("Missing exit")
    if tp.get("type", "roi_on_initial_margin") != "roi_on_initial_margin" or tp.get("basis", "gross") != "gross":
        raise ValueError("Only gross ROI on initial margin is supported")
    if tp.get("closePct", 100) != 100 or tp.get("triggerPrice", "last") not in ("last", "mark"):
        raise ValueError("Expected total reduction on LAST or MARK")
    if tp["enabled"] or "roiPct" in tp:
        if type(tp.get("roiPct")) not in (int, float):
            raise ValueError("Specify ROI percentage")
        positive(tp["roiPct"])
    return dict(takeProfit=dict({"type": "roi_on_initial_margin", "basis": "gross",
                                 "closePct": 100, "triggerPrice": "last"}, **tp),
                combination="first_trigger", timeExit=timer.copy())


def validate(obj):
    fields(obj, SCHEMA["properties"])
    base = {k:v for k,v in obj.items() if k in FIELDS}
    out = rule(base) if base else {}
    if "variants" in obj:
        variants = obj["variants"]
        if not isinstance(variants, dict) or not variants:
            raise ValueError("Expected named exit variants")
        out["variants"] = {}
        for name, terms in variants.items():
            if not isinstance(name, str) or not re.fullmatch(r"[\w:./@-]{1,256}", name):
                raise ValueError("Invalid exit selector")
            r = rule(terms)
            if re.fullmatch("t[0-9]+", name) and r["timeExit"].get("bars", int(name[1:])) != int(name[1:]):
                raise ValueError("Exit timer contradicts variant")
            out["variants"][name] = r
    if not out:
        raise ValueError("Empty exitPolicy")
    history = obj.get("history", dict(mode="simulated_margin"))
    fields(history, HISTORY["properties"], ["mode"])
    refs = history.get("references")
    if history["mode"] == "destination_distance":
        if not isinstance(refs, dict) or not refs:
            raise ValueError("Missing per-contract and side leverage references")
        for key, item in refs.items():
            fields(item, REFERENCE["properties"], REFERENCE["required"])
            if not re.fullmatch(r"[A-Z0-9_-]+USDT:(long|short)", key):
                raise ValueError("Expected SYMBOL:side")
            if (type(item["observedMs"]) is not int or item["observedMs"] <= 0
                    or type(item["leverage"]) not in (int, float)
                    or not all(isinstance(item[k], str) and item[k].strip() for k in ("source","version"))):
                raise ValueError("Incomplete leverage provenance")
            positive(item["leverage"])
    elif history["mode"] != "simulated_margin" or "references" in history:
        raise ValueError("Invalid historical ROI mode")
    return dict(out, history=history)


def select(policy, hold, strategy=None):
    if not policy:
        return None
    variants = policy.get("variants", {})
    selected = variants.get(strategy, variants.get(f"t{hold}", policy))
    if not selected.get("takeProfit", {}).get("enabled"):
        return None
    timer = selected["timeExit"]
    if hold is None:
        hold = timer.get("bars")
    if timer["enabled"] and (timer.get("bars", hold) != hold or not hold):
        raise ValueError("Incompatible exit timer")
    return dict(version=VERSION, sourceHash=SOURCE, takeProfit=selected["takeProfit"],
                timeExit=dict(enabled=True, bars=hold) if timer["enabled"] else dict(enabled=False),
                combination="first_trigger")


def revision(terms):
    return sha256(json.dumps(terms, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def decimal(value):
    with localcontext() as ctx:
        ctx.prec = 60
        return format(D(value.numerator) / D(value.denominator), "f")


def target(terms, side, price, qty, leverage, tick, *, margin=None, multiplier=1):
    """Round the rational value directly, including non-power-of-ten ticks."""
    if side not in ("long", "short"):
        raise ValueError("Invalid position side")
    tp = terms["takeProfit"]
    p, q, lev, t, mult, pct = (F(positive(v)) for v in (price, qty, leverage, tick, multiplier, tp["roiPct"]))
    volume = q * mult
    initial = F(positive(margin)) if margin is not None else p * volume / lev
    gain = initial * pct / 100
    raw = p + (gain if side == "long" else -gain) / volume
    ticks = -(-raw // t) if side == "long" else raw // t
    if ticks <= 0:
        raise ValueError("Nonpositive target after tick rounding")
    return dict(exitRevision=revision(terms), side=side, entryPrice=decimal(p), quantity=decimal(q),
                multiplier=decimal(mult), initialMargin=decimal(initial), leverage=decimal(lev),
                marginSource="reported_initial" if margin is not None else "fill_notional/leverage",
                roiPct=decimal(pct), grossTargetUsdt=decimal(gain), theoreticalPrice=decimal(raw),
                targetPrice=decimal(ticks*t), tickSize=decimal(t), triggerPrice=tp["triggerPrice"])


def historical(terms, history, symbol, side, price, quantity, leverage, tick, **kwargs):
    ref = None
    if history["mode"] == "destination_distance":
        ref = history["references"].get(f"{symbol}:{side}")
        if not ref:
            raise ValueError(f"Missing distance reference for {symbol}:{side}")
        kwargs.pop("margin", None)
    result = target(terms, side, price, quantity, ref["leverage"] if ref else leverage, tick, **kwargs)
    return dict(result, mode=history["mode"], simulatedLeverage=str(leverage),
                reference=ref, counterfactual=bool(ref))


def touched(receipt, price):
    trigger = D(receipt["targetPrice"])
    return positive(price) >= trigger if receipt["side"] == "long" else positive(price) <= trigger


def telemetry(receipt, current, *, fees=None, funding=0):
    px = positive(current)
    sign = 1 if receipt["side"] == "long" else -1
    volume = D(receipt["quantity"]) * D(receipt["multiplier"])
    entry, goal = D(receipt["entryPrice"]), D(receipt["targetPrice"])
    return dict(receipt, currentRoiPct=str(sign*(px-entry)*volume*100/D(receipt["initialMargin"])),
                distancePct=str(sign*(goal-px)*100/px),
                estimatedNetUsdt=None if fees is None else str(sign*(goal-entry)*volume-D(fees)+D(funding)))


def statistics(trades):
    count = len(trades)
    net = sum((D(t["net_usdt"]) for t in trades), D(0))
    return dict(takeProfits=sum(t["exit_reason"] == "take_profit" for t in trades),
                timers=sum(t["exit_reason"] == "time" for t in trades),
                winRatePct=str(100*D(sum(D(t["net_usdt"]) > 0 for t in trades))/count) if count else None,
                expectancyUsdt=str(net/count) if count else None, closedNetUsdt=str(net),
                meanDurationMs=sum(t["exit_ms"]-t["entry_ms"] for t in trades)/count if count else None,
                feesUsdt=str(sum((D(t["entry_fee"])+D(t["exit_fee"]) for t in trades), D(0))),
                executionCostUsdt=str(sum((D(t["execution_cost_usdt"]) for t in trades), D(0))),
                ambiguousBars=sum(t["ambiguous_bars"] for t in trades))
