"""Explicit in-process plugin for the AlgoMaker Python registry and vectorized AST.

The optional mm_engine import happens only when registering or evaluating. Each
input batch is one book, one timeframe, one policy and one temporal perspective.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from itertools import islice

from .common import canonical_hash
from .manifest import REGISTRY_VERSION
from .projection import EXPORT_COLUMNS, FilterDecision

FEATURES = tuple("qi_sf_" + key for key in sorted(EXPORT_COLUMNS))
_GATE_CODE = "QI_SF_POLICY_CHECK"
_TAG = REGISTRY_VERSION + "/projection.v1"


def _column_reader(column, tag=_TAG):
    def compute(df, **params):
        values = df[column].astype(float)
        valid = df[column + "_valid"].eq(True) & values.notna()
        return values.where(valid).to_frame("value").assign(valid=valid.astype(float))
    compute.qi_structure_flow = (tag, column)
    return compute


def _policy_check(df, slot=0, **params):
    # All batch rows have a canonical ordered set of mandatory checks. A missing
    # slot is an unused conjunction operand (true), not a missing feature.
    def value(checks):
        if slot >= len(checks):
            return 1.0
        return {"PASS": 1.0, "FAIL": 0.0, "UNAVAILABLE": float("nan")}[checks[slot]["outcome"]]
    values = df["qi_policy_checks"].map(value)
    return values.to_frame("value").assign(valid=values.notna().astype(float))


_policy_check.qi_structure_flow = (_TAG, "policy_check")


def register_features():
    """Install 27 projected columns plus a mandatory-check accessor in this process only."""
    from mm_engine.indicators.registry import IndicatorParam

    specs = [(name.upper(), _column_reader(name), []) for name in FEATURES]
    specs.append((_GATE_CODE, _policy_check, [IndicatorParam("slot", "int", 0, min=0, max=31)]))
    _register_specs(specs, "Causal QuantInsight Structure Flow receipt projection")
    return tuple(name.upper() for name in FEATURES)


def _register_specs(specs, description):
    from mm_engine.indicators.registry import IndicatorSpec, get, register

    pending = []
    for code, compute, params in specs:
        try:
            existing = get(code)
        except KeyError:
            existing = None
        if existing is not None:
            if getattr(existing.func, "qi_structure_flow", None) != compute.qi_structure_flow:
                raise ValueError(f"indicator code already registered by another plugin: {code}")
        else:
            pending.append(IndicatorSpec(code=code, name=code, category="custom",
                           description=description, params=params,
                           outputs=["value", "valid"], builtin=False, func=compute))
    for spec in pending:
        register(spec)


def mining_templates(levels_by_feature):
    """Build process-local native templates with user-declared numerical search levels."""
    return _mining_templates(levels_by_feature, register_features())


def _mining_templates(levels_by_feature, codes):
    from mm_engine.indicators.registry import get
    from mm_engine.generator.vocabulary import template_de_spec

    allowed = {code.lower() for code in codes}
    templates = []
    for feature, levels in levels_by_feature.items():
        if feature not in allowed or len(levels) != 2 or not all(map(isfinite, levels)) or levels[0] >= levels[1]:
            raise ValueError("expected feature ID and two increasing, finite search levels")
        templates.append(template_de_spec(get(feature.upper()), kind="oscilador", levels=list(levels)))
    return templates


def guarded_condition(node, declarations):
    """Wrap a native AST condition with mandatory masks for every referenced QI operand.

    Returns (known, actionable). Use both to distinguish false and unavailable.
    Crossovers also depend on the previous bar. The guard stays outside NOT/OR.
    """
    return _guarded_condition(node, declarations, {name.upper() for name in FEATURES})


def _guarded_condition(node, declarations, codes, *, mixed=False):
    from mm_engine.strategy.ast import all_of, cmp_gt, const, ref

    projected = {decl.id for decl in declarations if decl.code in codes}
    required = set()
    def visit(obj, lag=0):
        if isinstance(obj, list):
            for item in obj:
                visit(item, lag)
        elif isinstance(obj, dict):
            kind = obj.get("kind")
            supported = (None, "ref", "const", "cmp", "and", "or", "not", "crossover", "crossunder")
            if kind not in supported and not (mixed and kind in {"arith", "series", "time"}):
                raise ValueError(f"unsupported operand in a guarded QuantInsight rule: {kind}")
            if kind == "ref":
                if obj["id"] not in projected:
                    if mixed and any(decl.id == obj["id"] for decl in declarations):
                        return
                    raise ValueError("rule references an undeclared or unsupported QuantInsight feature")
                shift = obj.get("shift", 0)
                if shift < 0 or obj.get("output", "value") != "value":
                    raise ValueError("research condition requires a nonnegative shift of a feature value")
                required.update((obj["id"], shift + back) for back in range(lag+1))
            else:
                for child in obj.values():
                    visit(child, lag + int(kind in ("crossover","crossunder")))
    visit(node.model_dump())
    if not required:
        if mixed:
            return None, node
        raise ValueError("expected a registered QuantInsight feature reference")
    known = all_of(*(cmp_gt(ref(key,"valid",shift),const(0.5)) for key,shift in sorted(required)))
    return known, all_of(known,node)


@dataclass(frozen=True)
class NativeBatch:
    """Engine frame and associated immutable original receipts (bounded by the caller's batch)."""
    frame: object
    receipts: tuple[FilterDecision, ...]


def engine_input(decisions, *, evaluation_minutes: int, bars=None, allow_reconciled=False, max_rows=4096):
    """Construct native inputs at the consumer's cutoff. Optional OHLCV must have identical UTC opens."""
    import pandas as pd

    if type(max_rows) is not int or not 1 <= max_rows <= 65536:
        raise ValueError("choose a batch cap of 1..65536 scheduled rows")
    receipts = tuple(islice(decisions, max_rows + 1))
    if len(receipts) > max_rows:
        raise ValueError("batch row limit exceeded; partition the tape before evaluation")
    if not receipts:
        raise ValueError("provide at least one scheduled decision")
    first = receipts[0]
    signature = (first.book, first.rule_hash, first.receipt.segment, first.perspective)
    if first.perspective != "as_known" and not allow_reconciled:
        raise ValueError("reconciled research must be explicitly enabled")
    rows = []
    for decision in receipts:
        if (decision.book, decision.rule_hash, decision.receipt.segment, decision.perspective) != signature:
            raise ValueError("partition by book, segment, perspective and policy before evaluation")
        row = decision.research_row(evaluation_minutes=evaluation_minutes)
        if rows and row["timestamp"] != rows[-1]["timestamp"] + evaluation_minutes * 60_000:
            raise ValueError("one receipt per scheduled bar is required, including unavailable decisions")
        checks = decision.features["policy_checks"]
        if not 1 <= len(checks) <= 32:
            raise ValueError("unsupported policy check count")
        # Joins and mask enforcement are done here before the AST sees the arrays.
        row.update({f"qi_sf_{key}_valid": good for key, good in decision.validity_mask.items()})
        row["qi_policy_checks"] = checks
        row["qi_receipt_hash"] = canonical_hash(decision.to_dict())
        rows.append(row)
    frame = pd.DataFrame(rows)
    return NativeBatch(_with_price_bars(frame, bars), receipts)


def _with_price_bars(frame, bars):
    import pandas as pd

    if bars is not None:
        if "timestamp" not in bars or list(bars["timestamp"]) != list(frame["timestamp"]):
            raise ValueError("price bars and decision rows must have identical UTC opens")
        if not bars.index.is_unique:
            raise ValueError("price rows must have unique index identities")
        if isinstance(bars.index, pd.DatetimeIndex):
            expected = pd.DatetimeIndex(pd.to_datetime(frame["timestamp"],unit="ms",utc=True))
            if bars.index.tz is None or not (bars.index.tz_convert("UTC") == expected).all():
                raise ValueError("price datetime index differs from UTC bar opens")
        collisions = (set(bars) & set(frame)) - {"timestamp"}
        if collisions:
            raise ValueError("input bars already contain reserved receipt columns")
        frame.index = bars.index
        frame = bars.join(frame.drop(columns="timestamp"))
    return frame


def policy_operands(batch):
    """Native declarations and ASTs for all mandatory policy facts in the current batch."""
    from mm_engine.strategy.ast import IndicatorDecl, all_of, cmp_gt, const, ref
    slots = max(len(c) for c in batch.frame["qi_policy_checks"])
    ids = [f"qi_check_{i}" for i in range(slots)]
    declarations = [IndicatorDecl(id=key,code=_GATE_CODE,params={"slot":i}) for i,key in enumerate(ids)]
    def conjunction(output):
        return all_of(*(cmp_gt(ref(key,output),const(0.5)) for key in ids))
    return declarations, conjunction("valid"), conjunction("value")


def guarded_strategy(strategy, batch):
    """Bind a generated numeric strategy to all receipt policy facts and source masks.

    Returns a new native StrategyDef and the per-condition availability ASTs.
    Only Structure Flow numeric predicates are supported by this binding.
    """
    from mm_engine.strategy.ast import all_of
    register_features()
    gates, policy_known, passed = policy_operands(batch)
    occupied = {decl.id for decl in strategy.indicators}
    if any(decl.id in occupied for decl in gates):
        raise ValueError("native strategy already uses reserved policy fact identifiers")
    updates = {"indicators": list(strategy.indicators) + gates}
    availability = {}
    for field in ("entry","exit","entry_long","exit_long","entry_short","exit_short"):
        node = getattr(strategy,field)
        if node is not None:
            known,actionable = guarded_condition(node,strategy.indicators)
            availability[field] = all_of(policy_known,known)
            updates[field] = all_of(policy_known,passed,actionable)
    if not availability:
        raise ValueError("native strategy has no numeric conditions")
    return strategy.model_copy(update=updates), availability


def evaluate_batch(batch, *, condition=None):
    """Evaluate receipt policy facts and an optional (feature_id, op, threshold) in the real native AST.

    The independent numeric condition is tri-state. Output dictionaries reference
    the original immutable receipt, which includes source evidence and rule hash.
    """
    from mm_engine.strategy.ast import CmpNode, IndicatorDecl, const, ref
    from mm_engine.strategy.evaluator import compute_indicators, evaluate

    frame = batch.frame
    if len(frame) != len(batch.receipts):
        raise ValueError("one audit receipt required per native row")
    codes = register_features()
    decls = [IndicatorDecl(id=name, code=code) for name, code in zip(FEATURES, codes)]
    gates, policy_known, policy_passed = policy_operands(batch)
    decls.extend(gates)
    native = compute_indicators(frame, decls)
    known = evaluate(policy_known, frame, native)
    passed = evaluate(policy_passed, frame, native)

    ok = truth = None
    if condition is not None:
        name, op, threshold = condition
        if name not in FEATURES or op not in (">", "<", ">=", "<=", "==", "!=") or not isfinite(threshold):
            raise ValueError("expected an existing numeric feature, comparison operator and finite threshold")
        known_node, actionable = guarded_condition(CmpNode(op=op, left=ref(name), right=const(threshold)), decls)
        ok = evaluate(known_node, frame, native) & known
        truth = evaluate(actionable, frame, native) & passed

    for i, receipt in enumerate(batch.receipts):
        if frame["qi_receipt_hash"].iloc[i] != canonical_hash(receipt.to_dict()):
            raise ValueError("engine row and audit receipt differ")
        values, masks = {}, {}
        for key in FEATURES:
            good = bool(native[key]["valid"].iloc[i])
            masks[key[6:]] = good
            values[key] = float(native[key]["value"].iloc[i]) if good else None
        expected = receipt.research_row(evaluation_minutes=int(frame["evaluation_minutes"].iloc[i]))
        if (masks != dict(receipt.validity_mask) or any(value != expected[key] for key,value in values.items())
                or expected["timestamp"] != frame["timestamp"].iloc[i]
                or tuple(frame["qi_policy_checks"].iloc[i]) != tuple(receipt.features["policy_checks"])):
            raise ValueError("native input lost alignment, validity, evidence or numeric precision")
        outcome = "UNAVAILABLE" if not known.iloc[i] else "PASS" if passed.iloc[i] else "FAIL"
        condition_outcome = (None if ok is None else "UNAVAILABLE" if not ok.iloc[i]
                             else "PASS" if truth.iloc[i] else "FAIL")
        yield {"decision_id": receipt.decision_id, "outcome": outcome, "condition_outcome": condition_outcome,
               "numbers": values, "validity_mask": masks, "receipt": receipt.to_dict()}
