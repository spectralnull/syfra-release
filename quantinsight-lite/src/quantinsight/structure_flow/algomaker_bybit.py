"""Optional native AlgoMaker projection of Bybit Linear strategy receipts.

Both consumers register the same column readers and receive the same masked
frame. No network, registration, or mm_engine import occurs at module import.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import islice
from math import isfinite

from quantinsight.derivatives.bybit_funding import INDICATIVE, REALIZED, funding_time_reasons
from quantinsight.derivatives.bybit_strategy import FEATURE_NAMES, BybitStrategyReceipt

from . import algomaker as structure
from .algomaker import (
    _column_reader, _guarded_condition, _mining_templates, _register_specs, _with_price_bars,
)
from .common import canonical_hash, clock

FEATURES = tuple("qi_bybit_" + name for name in FEATURE_NAMES)
_TAG = "quantinsight.bybit_strategy_projection.v1"
_CODES = tuple(name.upper() for name in FEATURES)
_GATE = "qi_bybit_receipt_ready"
_STRUCT_GATE = "qi_bybit_structure_policy"
_STRUCT_CODES = tuple(name.upper() for name in structure.FEATURES)
_PROJECTED = _CODES + _STRUCT_CODES


def register_features():
    """Install idempotent, process-local value/valid readers in mm_engine."""
    specs = [(name.upper(), _column_reader(name, _TAG), []) for name in (*FEATURES, _GATE, _STRUCT_GATE)]
    _register_specs(specs, "QuantInsight Bybit linear OI, classified flow and funding receipt")
    return _CODES


def mining_templates(levels_by_feature):
    """Build Factory vocabulary templates using caller-supplied finite search levels."""
    return _mining_templates(levels_by_feature, register_features())


def factory_vocabulary(building_blocks, *, levels_by_feature, destino="bybit_api"):
    """Resolve an explicit selection for the Bybit Python Factory integration.

    Delegate built-in codes to the installed Factory builder. Supply Bybit
    and Structure Flow templates only for the selected receipt codes. The caller passes the
    returned vocabulary to its generator in this process.
    """
    from mm_engine.generator.api import _build_vocab

    if destino != "bybit_api":
        raise ValueError("Bybit receipt filters require the bybit_api Python destination")
    if isinstance(building_blocks, str):
        raise ValueError("expected a sequence of indicator codes")
    selected = tuple(building_blocks)
    if not selected or len(set(selected)) != len(selected):
        raise ValueError("choose distinct explicit native indicator codes")
    custom = {code.lower() for code in selected if code in _PROJECTED}
    if set(levels_by_feature) != custom:
        raise ValueError("provide search levels for precisely the selected QuantInsight features")
    native_codes = [code for code in selected if code not in _PROJECTED]
    native = _build_vocab(native_codes, destino=destino) if native_codes else []
    bybit = {name: pair for name, pair in levels_by_feature.items() if name in FEATURES}
    legacy = {name: pair for name, pair in levels_by_feature.items() if name in structure.FEATURES}
    return native + mining_templates(bybit) + (structure.mining_templates(legacy) if legacy else [])


def guarded_condition(node, declarations):
    """Numeric masks only for a Bybit predicate. Use attach_entry_filter for scheduled strategy entries."""
    return _guarded_condition(node, declarations, _CODES)


def _schedule_guard():
    from mm_engine.strategy.ast import IndicatorDecl, cmp_gt, const, ref

    return IndicatorDecl(id=_GATE, code=_GATE.upper()), cmp_gt(ref(_GATE), const(0.5))


def _has_structure_ref(node, declarations):
    ids = {d.id for d in declarations if d.code in _STRUCT_CODES}
    pending = [node.model_dump()] if ids else []
    while pending:
        part = pending.pop()
        if isinstance(part, dict):
            if part.get("kind") == "ref" and part.get("id") in ids:
                return True
            pending.extend(part.values())
        elif isinstance(part, list):
            pending.extend(part)
    return False


def _bind_guards(node, declarations, *, mixed=False):
    from mm_engine.strategy.ast import IndicatorDecl, all_of, cmp_gt, const, ref

    known, actionable = _guarded_condition(node, declarations, _PROJECTED, mixed=mixed)
    if known is None:
        return [], None, node
    gate, scheduled = _schedule_guard()
    known, actionable = all_of(scheduled, known), all_of(scheduled, actionable)
    if not _has_structure_ref(node, declarations):
        return [gate], known, actionable
    structure.register_features()
    policy = IndicatorDecl(id=_STRUCT_GATE, code=_STRUCT_GATE.upper())
    available = cmp_gt(ref(_STRUCT_GATE, "valid"), const(0.5))
    passing = cmp_gt(ref(_STRUCT_GATE), const(0.5))
    return [gate, policy], all_of(known, available), all_of(actionable, available, passing)


def guard_generated_strategy(strategy):
    """Guard generated native predicates containing Bybit references before scoring or saving.

    Built-in indicators and OHLCV can be mixed with Bybit predicates. Unknown
    native operators are rejected instead of guessing their lag requirements.
    """
    register_features()
    if any(d.id in {_GATE, _STRUCT_GATE} for d in strategy.indicators):
        raise ValueError("native strategy already uses the receipt scheduling guard")
    if not any(d.code in _PROJECTED for d in strategy.indicators):
        return strategy
    changes = {}
    guards = {}
    for field in ("entry", "exit", "entry_long", "exit_long", "entry_short", "exit_short"):
        node = getattr(strategy, field)
        if node is None:
            continue
        bound, known, guarded = _bind_guards(node, strategy.indicators, mixed=True)
        if known is not None:
            changes[field] = guarded
            guards.update((g.id, g) for g in bound)
    if not changes:
        return strategy
    return strategy.model_copy(update={**changes, "indicators": [*strategy.indicators, *guards.values()]})


def attach_entry_filter(strategy, node, declarations):
    """Conjoin a Bybit filter to the existing collection strategy's entries.

    Return a new StrategyDef and the filter's independent availability AST.
    The original entry condition, exits, sizing and protection stay on the
    existing strategy. Missing filter evidence only blocks a new entry.
    """
    from mm_engine.strategy.ast import all_of

    register_features()
    declarations = tuple(declarations)
    if any(decl.code not in _PROJECTED or decl.id in {_GATE, _STRUCT_GATE} for decl in declarations):
        raise ValueError("expected Bybit receipt declarations for the appended filter")
    guards, known, actionable = _bind_guards(node, declarations)
    existing = {decl.id: decl for decl in strategy.indicators}
    indicators = list(strategy.indicators)
    for decl in (*declarations, *guards):
        if decl.id in existing:
            if decl != existing[decl.id]:
                raise ValueError(f"indicator alias collision: {decl.id}")
        else:
            indicators.append(decl)
            existing[decl.id] = decl
    entries = {field: all_of(original, actionable) for field in ("entry", "entry_long", "entry_short")
               if (original := getattr(strategy, field)) is not None}
    if not entries:
        raise ValueError("collection strategy has no entry condition")
    return strategy.model_copy(update={**entries, "indicators": indicators}), known


@dataclass(frozen=True)
class NativeBybitBatch:
    frame: object
    receipts: tuple[BybitStrategyReceipt, ...]
    evaluation_minutes: int
    lag_bars: int
    max_signal_age_ms: int
    now_ms: int | None = None
    structure_receipts: tuple = ()


def _native_row(receipt, minutes, lag_bars, max_signal_age_ms, *, now_ms=None):
    row = receipt.research_row(evaluation_minutes=minutes)
    step = minutes * 60_000
    close = receipt.evaluation_end_ms + lag_bars * step
    if row["timestamp"] != receipt.evaluation_end_ms - step:
        raise ValueError("receipt does not identify the evaluation bar by its UTC open")
    if receipt.decision_at_ms > close:
        raise ValueError("receipt decision occurs after native bar close; choose an explicit causal lag")
    use_at = close if now_ms is None else now_ms
    expired = use_at - receipt.decision_at_ms > max_signal_age_ms
    time_reasons = {}
    for key, ttl in ((INDICATIVE, "indicative_max_age_ms"), (REALIZED, "realized_max_age_ms")):
        column = "qi_bybit_" + key
        if row[column + "_valid"]:
            observation = receipt.evidence["funding"][key]["observation"]
            reasons = funding_time_reasons(key, event_time_ms=observation["event_time_ms"],
                                          next_funding_ms=observation["values"]["next_funding_ms"],
                                          decision_at_ms=use_at, max_age_ms=receipt.policy[ttl])
            if reasons:
                time_reasons[column] = reasons
                row[column], row[column + "_valid"] = None, 0
    for name in FEATURES:
        val, mask = row[name], row[name + "_valid"]
        if mask not in (0, 1) or bool(mask) != (val is not None):
            raise ValueError(f"inconsistent receipt mask: {name}")
        if val is not None and not isfinite(float(val)):
            raise ValueError(f"non-finite native feature: {name}")
        if expired:
            row[name] = None
            row[name + "_valid"] = 0
    return {**row, _GATE: int(not expired), _GATE+"_valid": 1, "qi_bybit_decision_expired": expired,
            "qi_bybit_funding_time_reasons": time_reasons, "timestamp": close - step,
            "qi_bybit_receipt_id": receipt.receipt_id,
            "qi_bybit_source_end_ms": receipt.evaluation_end_ms,
            "qi_bybit_decision_at_ms": receipt.decision_at_ms}


def engine_input(receipts, *, evaluation_minutes, bars=None, bars_book=None, lag_bars=0,
                 allow_reconciled=False, max_rows=4096, max_signal_age_ms=None):
    """Bind a contiguous receipt tape to native bar closes, batch or live prefix.

    lag_bars=1 intentionally uses the previous scheduled receipt at the next
    close. It never forward-fills a missing scheduled decision. bars_book is the
    caller's instrument binding for the supplied OHLCV source.
    """
    import pandas as pd

    if type(max_rows) is not int or not 1 <= max_rows <= 65_536:
        raise ValueError("choose max_rows between 1 and 65536")
    if type(evaluation_minutes) is not int or not 1 <= evaluation_minutes <= 1440:
        raise ValueError("invalid evaluation timeframe in minutes")
    if type(lag_bars) is not int or lag_bars not in (0, 1):
        raise ValueError("use the scheduled close or one explicitly lagged close")
    if max_signal_age_ms is None:
        if lag_bars:
            raise ValueError("specify maximum signal age in ms when using a previous bar")
        max_signal_age_ms = evaluation_minutes * 60_000
    clock(max_signal_age_ms)
    tape = tuple(islice(receipts, max_rows + 1))
    if not tape or len(tape) > max_rows:
        raise ValueError("expected a nonempty bounded receipt batch within max_rows")
    if not all(isinstance(r, BybitStrategyReceipt) for r in tape):
        raise ValueError("expected validated BybitStrategyReceipt inputs")
    first = tape[0]
    if first.perspective != "as_known" and not allow_reconciled:
        raise ValueError("reconciled research must be explicitly enabled")
    if bars is not None:
        if bars_book != f"bybit:linear:{first.symbol}":
            raise ValueError("OHLCV source book must match the Bybit linear receipt book")
        for key, expected in (("book", bars_book), ("symbol", first.symbol)):
            if key in bars and (bars[key].isna().any() or not bars[key].eq(expected).all()):
                raise ValueError(f"OHLCV {key} column contradicts its declared source book")
            if key in bars.attrs and bars.attrs[key] != expected:
                raise ValueError(f"OHLCV {key} metadata contradicts its declared source book")
    rows = []
    cvd_series = {}
    for r in tape:
        if (r.symbol, r.config_hash, r.perspective) != (first.symbol, first.config_hash, first.perspective):
            raise ValueError("partition tape by symbol, configuration and perspective")
        if r.perspective == "reconciled" and r.analysis_at_ms != first.analysis_at_ms:
            raise ValueError("partition reconciled tape by its common analysis cutoff")
        for horizon in ("2h", "4h"):
            cvd = r.evidence[horizon]["cvd"]
            if cvd is not None:
                signature = (cvd["config_id"], cvd["series_id"], cvd["segment"])
                if cvd_series.setdefault(horizon, signature) != signature:
                    raise ValueError("partition the tape when CVD series, config or segment changes")
        row = _native_row(r, evaluation_minutes, lag_bars, max_signal_age_ms)
        if rows and row["timestamp"] - rows[-1]["timestamp"] != evaluation_minutes * 60_000:
            raise ValueError("expected one receipt per scheduled UTC bar, including unavailable rows")
        rows.append(row)
    return NativeBybitBatch(_with_price_bars(pd.DataFrame(rows), bars), tape, evaluation_minutes, lag_bars, max_signal_age_ms)


def _structure_row(decision, minutes, use_at):
    raw = decision.research_row(evaluation_minutes=minutes)
    checks = decision.features["policy_checks"]
    outcomes = {c["outcome"] for c in checks}
    outcome = "UNAVAILABLE" if "UNAVAILABLE" in outcomes else "FAIL" if "FAIL" in outcomes else "PASS"
    if outcome != decision.outcome:
        raise ValueError("Structure Flow receipt contradicts its mandatory policy checks")
    if use_at >= decision.valid_until_ms:
        outcome = "UNAVAILABLE"
    row = {_STRUCT_GATE: {"PASS": 1, "FAIL": 0, "UNAVAILABLE": None}[outcome],
           _STRUCT_GATE + "_valid": int(outcome != "UNAVAILABLE"),
           "qi_bybit_structure_receipt_hash": canonical_hash(decision.to_dict())}
    for name in structure.FEATURES:
        value = raw[name] if use_at < decision.valid_until_ms else None
        row[name] = value
        row[name + "_valid"] = int(value is not None)
    return row


def with_structure(batch, decisions):
    """Join original Structure Flow receipts by exact Bybit book, economic/decision/vintage clocks."""
    import pandas as pd

    if batch.structure_receipts or batch.now_ms is not None:
        raise ValueError("join Structure Flow to the unbound historical schedule before executor preparation")
    legacy = structure.engine_input(decisions, evaluation_minutes=batch.evaluation_minutes,
                                    allow_reconciled=batch.receipts[0].perspective == "reconciled",
                                    max_rows=len(batch.receipts))
    if len(legacy.receipts) != len(batch.receipts):
        raise ValueError("expected exactly one Structure Flow receipt per native row")
    rows = []
    for decision, r in zip(legacy.receipts, batch.receipts):
        if ((decision.book, decision.evaluation_end_ms, decision.decision_at_ms,
             decision.perspective, decision.analysis_at_ms)
            != (f"bybit:linear:{r.symbol}", r.evaluation_end_ms, r.decision_at_ms,
                r.perspective, r.analysis_at_ms)):
            raise ValueError("Structure Flow book or cutoff differs from Bybit receipt")
        close = r.evaluation_end_ms + batch.lag_bars * batch.evaluation_minutes * 60_000
        rows.append(_structure_row(decision, batch.evaluation_minutes, close))
    extra = pd.DataFrame(rows, index=batch.frame.index)
    return replace(batch, frame=batch.frame.join(extra), structure_receipts=legacy.receipts)


def executor_input(batch, *, now_ms):
    """Refresh just the live tail before the runner consumes the enriched price frame."""
    clock(now_ms)
    if batch.receipts[-1].perspective != "as_known":
        raise ValueError("executor requires observed as_known inputs")
    last = batch.receipts[-1]
    close = last.evaluation_end_ms + batch.lag_bars * batch.evaluation_minutes * 60_000
    if now_ms < close:
        raise ValueError("native bar has not closed at executor clock")
    frame = batch.frame.copy()
    updated = _native_row(last, batch.evaluation_minutes, batch.lag_bars, batch.max_signal_age_ms,
                          now_ms=now_ms)
    if batch.structure_receipts:
        updated.update(_structure_row(batch.structure_receipts[-1], batch.evaluation_minutes, now_ms))
    for key, value in updated.items():
        frame.at[frame.index[-1], key] = value
    return replace(batch, frame=frame, now_ms=now_ms)


def evaluate_filter(batch, node, declarations):
    """Evaluate only the filter (PASS/FAIL/UNAVAILABLE), with original receipt IDs."""
    import pandas as pd
    from mm_engine.strategy.evaluator import compute_indicators, evaluate

    register_features()
    frame = batch.frame
    if len(frame) != len(batch.receipts):
        raise ValueError("receipt count differs from native frame")
    declarations = tuple(declarations)
    if len({d.id for d in declarations}) != len(declarations) or any(d.code not in _PROJECTED or d.id in {_GATE, _STRUCT_GATE} for d in declarations):
        raise ValueError("expected unique aliases for Bybit receipt features")
    guards, known, actionable = _bind_guards(node, declarations)
    if any(d.code in _STRUCT_CODES for d in declarations) and not batch.structure_receipts:
        raise ValueError("mixed predicate requires matching Structure Flow receipts")
    computed = compute_indicators(frame, [*declarations, *guards])
    available = evaluate(known, frame, computed)
    passed = evaluate(actionable, frame, computed)
    rule_hash = canonical_hash({"projection": _TAG, "condition": node.model_dump(mode="json"),
                                "declarations": [d.model_dump(mode="json") for d in declarations],
                                "source_config": batch.receipts[0].config_hash,
                                "structure_rule": batch.structure_receipts[0].rule_hash if batch.structure_receipts else None,
                                "evaluation_minutes": batch.evaluation_minutes, "lag_bars": batch.lag_bars,
                                "max_signal_age_ms": batch.max_signal_age_ms})
    for i, receipt in enumerate(batch.receipts):
        expected = _native_row(receipt, batch.evaluation_minutes, batch.lag_bars, batch.max_signal_age_ms,
                               now_ms=batch.now_ms if i == len(batch.receipts)-1 else None)
        for key in ("timestamp", "qi_bybit_receipt_id", "qi_bybit_decision_at_ms",
                    "qi_bybit_source_end_ms", "qi_bybit_decision_expired", "qi_bybit_funding_time_reasons",
                    _GATE, _GATE + "_valid"):
            if frame[key].iat[i] != expected[key]:
                raise ValueError(f"receipt and native frame differ: {key}")
        if batch.structure_receipts:
            close = receipt.evaluation_end_ms + batch.lag_bars * batch.evaluation_minutes * 60_000
            at = batch.now_ms if i == len(batch.receipts)-1 and batch.now_ms is not None else close
            expected.update(_structure_row(batch.structure_receipts[i], batch.evaluation_minutes, at))
            for key in (_STRUCT_GATE, _STRUCT_GATE + "_valid", "qi_bybit_structure_receipt_hash"):
                actual = frame[key].iat[i]
                if (expected[key] is None and not pd.isna(actual)) or (expected[key] is not None and actual != expected[key]):
                    raise ValueError("Structure Flow native policy differs from audit receipt")
        for decl in declarations:
            column = decl.code.lower()
            value = expected[column]
            projected = computed[decl.id]
            if bool(projected["valid"].iat[i]) != (value is not None) or (
                value is not None and projected["value"].iat[i] != float(value)
            ):
                raise ValueError(f"receipt and native value/mask differ: {column}")
        yield {"receipt_id": receipt.receipt_id, "rule_hash": rule_hash, "decision_at_ms": receipt.decision_at_ms,
               "native_close_ms": expected["timestamp"] + batch.evaluation_minutes * 60_000,
               "structure_receipt_hash": expected.get("qi_bybit_structure_receipt_hash"),
               "funding_time_reasons": expected["qi_bybit_funding_time_reasons"],
               "outcome": "UNAVAILABLE" if not available.iat[i] else "PASS" if passed.iat[i] else "FAIL"}


def evaluate_latest(batch, node, declarations, *, now_ms):
    """Executor filter at its actual clock; reject early, expired or reconciled signals."""
    clock(now_ms)
    if batch.receipts[-1].perspective != "as_known":
        raise ValueError("executor requires observed as_known inputs")
    last = batch.receipts[-1]
    close = last.evaluation_end_ms + batch.lag_bars * batch.evaluation_minutes * 60_000
    if now_ms < close:
        # Even the digest and reasons could disclose evidence published after now.
        return {"outcome": "UNAVAILABLE", "reason": "native_bar_not_closed", "native_close_ms": close}
    batch = executor_input(batch, now_ms=now_ms)
    # The evaluator may depend on past bars via shifts or crossovers.
    latest = None
    for latest in evaluate_filter(batch, node, declarations):
        pass
    if now_ms - latest["decision_at_ms"] > batch.max_signal_age_ms:
        return {**latest, "outcome": "UNAVAILABLE", "reason": "decision_expired"}
    return latest
