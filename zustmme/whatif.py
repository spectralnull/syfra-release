"""Post-trade sensitivity for any ordered, closed, net Factory ledger. No resimulation."""
from decimal import Decimal, localcontext
from fractions import Fraction
from hashlib import sha256
import json
from math import ceil
from pathlib import Path

VERSION = "whatif@1"
ENGINE = "Factory.closed_net"
SOURCE = sha256(Path(__file__).read_bytes()).hexdigest()
RULE = dict(type="object", additionalProperties=False, required=["mode"],
            oneOf=[dict(required=["removePct"]), dict(required=["removeCount"])],
            properties=dict(removePct=dict(type="number", exclusiveMinimum=0, maximum=100),
                            removeCount=dict(type="integer", minimum=1, maximum=2**53-1),
                            minProfitFactor=dict(type="number", minimum=0),
                            comparison=dict(type="string", enum=["gte","gt"]),
                            mode=dict(type="string", enum=["eliminatory","informative"])))
SCHEMA = dict(type="object", additionalProperties=False, required=["tests"],
              properties=dict(tests=dict(type="array", minItems=1, maxItems=32, items=RULE)))
CAPABILITY = dict(version=VERSION, executor=ENGINE, sourceHash=SOURCE, native="whatif.run",
    reason="native_requires_strategy_id_and_reruns_backtest", net="net_usdt", rounding="ceil",
    order="net_desc_then_original_index", scope="final_oos_or_pooled_validation_for_robustness",
    policy="Independent tests on original closed trades. Mandatory tests require minProfitFactor. Default gte.")


def digest(data):
    return sha256(json.dumps(data, sort_keys=True, separators=(",",":"), allow_nan=False).encode()).hexdigest()


def validate(config):
    if not isinstance(config, dict) or set(config) != {"tests"} or not isinstance(config["tests"], list) or not 1 <= len(config["tests"]) <= 32:
        raise ValueError("whatIf.tests requires 1 to 32 tests.")
    for rule in config["tests"]:
        if (not isinstance(rule, dict) or rule.keys() - RULE["properties"].keys()
                or rule.get("mode") not in ("informative","eliminatory")
                or ("removePct" in rule) == ("removeCount" in rule)
                or rule.get("comparison","gte") not in ("gte","gt")
                or ("minProfitFactor" not in rule and ("comparison" in rule or rule["mode"] == "eliminatory"))):
            raise ValueError("Use exactly one removal and provide a PF threshold for each mandatory test.")
        if "removeCount" in rule and (type(rule["removeCount"]) is not int or not 1 <= rule["removeCount"] < 2**53):
            raise ValueError("removeCount must be a positive integer.")
        for field in ("removePct","minProfitFactor"):
            if field in rule:
                value = rule[field]
                if type(value) not in (float,int) or not 0 <= value <= 2**53-1 or (
                        field == "removePct" and not 0 < value <= 100):
                    raise ValueError("Invalid WhatIf " + field)
    return config


def number(value):
    with localcontext() as ctx:
        ctx.prec = max(34, len(str(abs(value.numerator))) + len(str(value.denominator))*4 + 2)
        return str(Decimal(value.numerator) / Decimal(value.denominator))


def ratio(gains, losses):
    # Presentation only. Admission compares exact products.
    with localcontext() as ctx:
        ctx.prec = 34
        value = gains / losses
        return str(Decimal(value.numerator) / Decimal(value.denominator))


def requested(rule, size):
    return rule["removeCount"] if "removeCount" in rule else ceil(size * Fraction(str(rule["removePct"])) / 100)


def decide(rule, gains, losses):
    if "minProfitFactor" not in rule:
        return "INFO"
    target = losses * Fraction(str(rule["minProfitFactor"]))
    passed = gains > target if rule.get("comparison") == "gt" else gains >= target
    return "PASS" if passed else "FAIL"


def evaluate(net_closed_pnls, config, *, complete=True, scope="final_oos"):
    rules = validate(config)["tests"]
    values = [Fraction(Decimal(str(p))) for p in net_closed_pnls]
    size = len(values)
    ordered = sorted(range(size), key=lambda i: -values[i])
    profits = sum((v for v in values if v > 0), Fraction())
    losses = -sum((v for v in values if v < 0), Fraction())
    tests = []
    for rule in rules:
        n = requested(rule, size)
        possible = complete is True and 0 < n <= size
        removed = ordered[:n] if possible else []
        g = profits - sum((values[i] for i in removed if values[i] > 0), Fraction())
        l = losses + sum((values[i] for i in removed if values[i] < 0), Fraction())
        reason = ("incomplete_ledger" if complete is not True else "no_closed_trades" if not size else
                  "insufficient_trades" if n > size else "empty_remainder" if n == size else
                  "no_losses" if not l else None)
        tests.append(dict(rule=rule, executor=ENGINE, version=VERSION, requested=n,
            removed=len(removed) if possible else None, remaining=size-n if possible else None,
            removedHash=digest(removed) if possible else None,
            gains=number(g) if possible else None, losses=number(l) if possible else None,
            net=number(g-l) if possible else None, profitFactor=None if reason else ratio(g,l),
            status="UNAVAILABLE" if reason else decide(rule,g,l), reason=reason))
    report = dict(version=VERSION, sourceHash=SOURCE, scope=scope, trades=size,
                  inputHash=digest([number(v) for v in values]), tests=tests)
    return dict(report, resultHash=digest(report))


def failures(report):
    return [f"whatif_{i}_{test['status'].lower()}" for i,test in enumerate(report["tests"],1)
            if test["rule"]["mode"] == "eliminatory" and test["status"] != "PASS"]


def screen(verdict, net, config, complete):
    report = evaluate(net, config, complete=complete)
    reasons = failures(report)
    result = dict(verdict, whatIf=report)
    if reasons:
        result["reasons"] = [*verdict["reasons"], *reasons]
        if verdict["outcome"] == "PASS":
            result["outcome"] = "FAIL" if any(r.endswith("_fail") for r in reasons) else "UNAVAILABLE"
    return result


def admitted(row, profile):
    """Verify recorded arithmetic cheaply on admission. No ranking or history I/O on a signal."""
    if "whatIf" not in profile:
        return "whatIf" not in row
    try:
        report = row["whatIf"]
        size = row["trades"]
        if (report["resultHash"] != digest({k:v for k,v in report.items() if k != "resultHash"})
                or report["version"] != VERSION or report["sourceHash"] != SOURCE or report["scope"] != "final_oos"
                or report["trades"] != size or failures(report)
                or [t["rule"] for t in report["tests"]] != validate(profile["whatIf"])["tests"]):
            return False
        for t in report["tests"]:
            rule = t["rule"]
            n = requested(rule, size)
            if t["executor"] != ENGINE or t["version"] != VERSION or t["requested"] != n:
                return False
            if n >= size:
                if t["status"] != "UNAVAILABLE":
                    return False
                continue
            g, l = Fraction(t["gains"]), Fraction(t["losses"])
            if (t["removed"] != n or t["remaining"] != size-n or g < 0 or l < 0
                    or g > Fraction(row["net_gains_usdt"]) or l > Fraction(row["net_losses_usdt"])
                    or (g and l != Fraction(row["net_losses_usdt"])) or t["net"] != number(g-l)
                    or t["profitFactor"] != (ratio(g,l) if l else None)
                    or t["status"] != (decide(rule,g,l) if l else "UNAVAILABLE")):
                return False
        return True
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return False


def verify_row(result, profile):
    pooled = profile.get("mining",{}).get("mode") == "robustness"
    report = result.get("whatIf")
    if report is not None:
        if (not pooled or report.get("scope") != "pooled_validation" or report.get("sourceHash") != SOURCE
                or report.get("version") != VERSION or [t["rule"] for t in report["tests"]] != profile["whatIf"]["tests"]
                or report.get("resultHash") != digest({k:v for k,v in report.items() if k != "resultHash"})):
            raise ValueError("mismatched_validation_whatif_evidence")
    for row in result["strategies"]:
        proof = row.get("whatIf")
        if row["outcome"] == "PASS" and not admitted(row, profile):
            raise ValueError("missing_or_invalid_whatif_approval")
        if (row.get("ledger_complete") or proof is not None) and (
                not proof or proof["sourceHash"] != SOURCE or proof["version"] != VERSION
                or proof["scope"] != "final_oos" or proof["trades"] != row["trades"]
                or [item["rule"] for item in proof["tests"]] != profile["whatIf"]["tests"]
                or proof["resultHash"] != digest({k:v for k,v in proof.items() if k!="resultHash"})):
            raise ValueError("mismatched_whatif_evidence")


def summary(rows, config, campaign):
    totals = [dict(rule=rule, executor=ENGINE, PASS=0, FAIL=0, INFO=0, UNAVAILABLE=0)
              for rule in config["tests"]]
    contracts = []
    for row in rows:
        reports = [s["whatIf"] for s in row["strategies"] if s.get("whatIf")]
        if "whatIf" in row:
            reports.append(row["whatIf"])
        for report in reports:
            for counter, test in zip(totals,report["tests"],strict=True):
                counter[test["status"]] += 1
        contracts.append(dict(symbol=row["symbol"], evaluated=len(reports), status=row["status"],
                              proofsHash=digest([r["resultHash"] for r in reports])))
    return dict(version=VERSION, sourceHash=SOURCE, campaign=campaign, tests=totals, contracts=contracts)
