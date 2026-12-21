"""Shared point-in-time Bybit linear strategy input for research, Factory and Python execution."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from math import isfinite

from quantinsight.structure_flow.common import book_for, canonical_hash, clock, frozen, wire
from quantinsight.trade_flow import MINUTE_MS, CausalHistoryUnavailable, FeatureJournal, FeatureReceipt, FeatureSnapshot
from quantinsight.trade_flow.features import FEATURE_VERSION
from quantinsight.trade_flow.store import MissingPublicationHistory
from .bybit_funding import (
    RECEIPT_VERSION as FUNDING_VERSION, INDICATIVE, PREDICTED, REALIZED, FundingReceipt, funding_features,
)
from .bybit_oi_cvd import VERSION as OI_VERSION, _bybit_oi_cvd_windows

VERSION = "bybit.linear.strategy_input.v1"
WINDOWS = (120, 240)
FLOW = ("oi_change_pct", "cvd_normalized_delta", "oi_up_buy", "oi_up_sell", "oi_down_buy", "oi_down_sell")
FEATURE_NAMES = tuple(f"{key}_{n // 60}h" for n in WINDOWS for key in FLOW) + (INDICATIVE, REALIZED, PREDICTED)


def feature_manifest(*, universe=None, decision_at_ms=None, max_age_ms=None):
    """Describe the Factory columns. Materialize membership only at an explicit catalog vintage."""
    selected = None
    selection = {"source": "bybit_v5_instruments_info", "category": "linear", "contract_type": "LinearPerpetual",
                 "underlying": "crypto", "quote_asset": "USDT", "settlement_asset": "USDT"}
    if universe is not None:
        contracts = universe.members_at(decision_at_ms, max_age_ms=max_age_ms)
        selected = [f"bybit:linear:{item.symbol}" for item in contracts]
        selection.update(snapshot_id=universe.snapshot_id, decision_at_ms=decision_at_ms, max_age_ms=max_age_ms)
    elif decision_at_ms is not None or max_age_ms is not None:
        raise ValueError("a timestamped feature manifest requires the universe snapshot")
    meanings = {"oi_up_buy": "OI expansion with buy aggression", "oi_up_sell": "OI expansion with sell aggression",
                "oi_down_buy": "OI contraction with buy aggression", "oi_down_sell": "OI contraction with sell aggression"}
    entries = {}
    for n in WINDOWS:
        for key in FLOW:
            name = f"{key}_{n // 60}h"
            if key == "oi_change_pct":
                unit, meaning = "percent", "100 * (ending unilateral OI / starting unilateral OI - 1)"
            elif key == "cvd_normalized_delta":
                unit, meaning = "fraction", "(taker buy base - taker sell base) / classified base volume"
            else:
                unit, meaning = "binary_hypothesis", meanings[key]
            entries[name] = dict(unit=unit, meaning=meaning, window_minutes=n, supported=True)
    for key, meaning in ((INDICATIVE, "ticker fundingRate applicable to the upcoming settlement"),
                         (REALIZED, "native fundingRate of the most recent known settlement"),
                         (PREDICTED, "separate independent forecast unavailable from the admitted Bybit sources")):
        entries[key] = dict(unit="fraction_per_native_funding_period", meaning=meaning,
                            window_minutes=None, supported=key != PREDICTED)
    for name, entry in entries.items():
        column = "qi_bybit_" + name
        entry.update(column=column, native_code=column.upper(), validity_column=column + "_valid")
    return dict(version=VERSION, instruments=selected, universe=selection,
                time_unit="unix_ms_utc", features=entries, default_policy=_policy(300_000, 28_800_000, 300_000))


def _window_end(end, minutes):
    duration = minutes * MINUTE_MS
    return end - end % duration


def _policy(indicative_age, realized_age, decision_delay):
    return dict(version=VERSION, oi_method=OI_VERSION, cvd_method=FEATURE_VERSION, funding_method=FUNDING_VERSION,
                projection="latest_closed_utc_grid", windows=list(WINDOWS), oi_cadence_minutes=15,
                indicative_max_age_ms=clock(indicative_age), realized_max_age_ms=clock(realized_age),
                max_decision_delay_ms=clock(decision_delay))


@dataclass(frozen=True, slots=True)
class BybitStrategyReceipt:
    """Immutable strategy measurements. Use from_dict to verify a persisted receipt's content hash."""
    symbol: str
    evaluation_end_ms: int
    decision_at_ms: int
    perspective: str
    analysis_at_ms: int
    policy: Mapping
    values: Mapping
    reasons: Mapping
    evidence: Mapping

    def __post_init__(self):
        book = book_for("bybit", self.symbol)
        end = clock(self.evaluation_end_ms)
        decision = clock(self.decision_at_ms)
        cutoff = clock(self.analysis_at_ms)
        if (not end or end % MINUTE_MS or end > decision or cutoff < decision
                or self.perspective not in ("as_known", "reconciled")
                or (self.perspective == "as_known" and cutoff != decision)):
            raise ValueError("invalid UTC schedule, decision cutoff or perspective")
        if wire(self.policy) != _policy(self.policy["indicative_max_age_ms"], self.policy["realized_max_age_ms"],
                                  self.policy["max_decision_delay_ms"]):
            raise ValueError("unsupported strategy input policy")
        if (set(self.values) != set(FEATURE_NAMES) or set(self.reasons) != set(FEATURE_NAMES)
                or set(self.evidence) != {"2h", "4h", "funding"}):
            raise ValueError("invalid strategy input schema")
        values = {}
        for key in FEATURE_NAMES:
            value, reasons = self.values[key], self.reasons[key]
            if (not isinstance(reasons, (list, tuple)) or any(not isinstance(r, str) or not r for r in reasons)
                    or (value is None) != bool(reasons)):
                raise ValueError(f"invalid availability or reasons for {key}")
            if value is not None:
                if isinstance(value, (bool, float)):
                    raise ValueError(f"expected exact decimal or integer for {key}")
                value = Decimal(value)
                if not value.is_finite() or not isfinite(float(value)) or (value and float(value) == 0):
                    raise ValueError(f"unrepresentable native numeric value for {key}")
                if key.startswith(("oi_up_", "oi_down_")):
                    if value not in (0, 1):
                        raise ValueError("flow hypothesis flags must be binary")
                    value = int(value)
                if key.startswith("cvd_") and value.copy_abs() > 1:
                    raise ValueError("normalized delta outside [-1, 1]")
            values[key] = value
        for minutes in WINDOWS:
            label = f"{minutes // 60}h"
            item = self.evidence[label]
            expected = (book.book, self.perspective, decision, cutoff, minutes, _window_end(end, minutes))
            if tuple(item[k] for k in ("book", "perspective", "decision_at_ms", "cutoff_ms",
                                       "window_minutes", "window_end_ms")) != expected:
                raise ValueError("OI/CVD evidence belongs to a different book, window or cutoff")
            flags = [values[f"{key}_{label}"] for key in FLOW[2:]]
            joint = all(values[f"{key}_{label}"] is not None for key in FLOW[:2])
            if any((flag is not None) != joint for flag in flags) or (joint and sum(flags) > 1):
                raise ValueError("inconsistent OI/CVD hypothesis flags")
        if values[PREDICTED] is not None or set(self.evidence["funding"]) != {INDICATIVE, REALIZED, PREDICTED}:
            raise ValueError("unexpected funding fields for the admitted Bybit feeds")
        for field, obj in (("values", values), ("reasons", self.reasons), ("evidence", self.evidence),
                           ("policy", self.policy)):
            object.__setattr__(self, field, frozen(obj))

    @property
    def config_hash(self):
        return canonical_hash(self.policy)

    @property
    def available_at_ms(self):
        """Logical publication of this projection at its declared knowledge cutoff."""
        return self.analysis_at_ms

    def _payload(self):
        return dict(schema_version=VERSION, book=self.evidence["2h"]["book"], symbol=self.symbol,
                    evaluation_end_ms=self.evaluation_end_ms, decision_at_ms=self.decision_at_ms,
                    analysis_at_ms=self.analysis_at_ms, available_at_ms=self.available_at_ms,
                    perspective=self.perspective, policy=wire(self.policy),
                    config_hash=self.config_hash, values=wire(self.values), reasons=wire(self.reasons),
                    validity_mask={k: v is not None for k, v in self.values.items()}, evidence=wire(self.evidence))

    @property
    def receipt_id(self):
        return canonical_hash(self._payload())

    def to_dict(self):
        payload = self._payload()
        return dict(payload, receipt_id=canonical_hash(payload))

    @classmethod
    def from_dict(cls, row):
        receipt = cls(**{key: row[key] for key in ("symbol", "evaluation_end_ms", "decision_at_ms",
                        "perspective", "analysis_at_ms", "policy", "values", "reasons", "evidence")})
        if receipt.to_dict() != row:
            raise ValueError("strategy receipt mismatch or unrecognized field")
        return receipt

    def research_row(self, *, evaluation_minutes: int):
        if (type(evaluation_minutes) is not int or evaluation_minutes <= 0
                or self.evaluation_end_ms % (evaluation_minutes * MINUTE_MS)):
            raise ValueError("evaluation end is not on this UTC grid")
        row = dict(timestamp=self.evaluation_end_ms - evaluation_minutes * MINUTE_MS,
                   evaluation_end_ms=self.evaluation_end_ms, decision_at_ms=self.decision_at_ms,
                   evaluation_minutes=evaluation_minutes)
        for key, value in self.values.items():
            row["qi_bybit_" + key] = None if value is None else float(value)
            row["qi_bybit_" + key + "_valid"] = int(value is not None)
        return row


def project_bybit_strategy(*, symbol: str, evaluation_end_ms: int, decision_at_ms: int,
                           observations: Iterable[Mapping] = (), cvd: Mapping[int, FeatureSnapshot] | None = None,
                           funding: Iterable[FundingReceipt] = (), perspective: str = "as_known",
                           analysis_at_ms: int | None = None, indicative_max_age_ms: int = 300_000,
                           realized_max_age_ms: int = 28_800_000, max_decision_delay_ms: int = 300_000
                           ) -> BybitStrategyReceipt:
    """Project each last closed HTF bar onto the economic evaluation end. Input clocks are never shifted."""
    book = book_for("bybit", symbol)
    end, decision = clock(evaluation_end_ms), clock(decision_at_ms)
    if (end < WINDOWS[-1] * MINUTE_MS or end % MINUTE_MS or decision < end
            or perspective not in ("reconciled", "as_known")):
        raise ValueError("expected a closed UTC minute, valid cutoff and perspective")
    if perspective == "as_known" and analysis_at_ms not in (None, decision):
        raise ValueError("as_known requires the original decision cutoff")
    cutoff = decision if perspective == "as_known" else clock(analysis_at_ms)
    if cutoff < decision:
        raise ValueError("reconciliation cutoff precedes decision")
    policy = _policy(indicative_max_age_ms, realized_max_age_ms, max_decision_delay_ms)
    cvd = {} if cvd is None else cvd
    if set(cvd) - set(WINDOWS):
        raise ValueError("expected 120 and/or 240 minute flow windows")
    ends = {n: _window_end(end, n) for n in WINDOWS}
    windows = _bybit_oi_cvd_windows(symbol=symbol, ends=ends, decision_at_ms=decision,
                                  observations=observations, cvd=cvd,
                                  perspective=perspective, analysis_at_ms=cutoff)
    values, reasons, evidence = {}, {}, {}
    for n, window in windows.items():
        result = window.to_dict()
        label = f"{n // 60}h"
        values.update({f"{k}_{label}": v for k, v in result["values"].items()})
        reasons.update({f"{k}_{label}": v for k, v in result["reasons"].items()})
        evidence[label] = result["evidence"]
    rates = funding_features(book, funding, evaluation_end_ms=end, decision_at_ms=decision,
                             perspective=perspective, analysis_at_ms=cutoff, indicative_max_age_ms=indicative_max_age_ms,
                             realized_max_age_ms=realized_max_age_ms)
    values.update(rates["values"])
    reasons.update(rates["reasons"])
    evidence["funding"] = rates["evidence"]
    if decision - end > max_decision_delay_ms:
        for key in values:
            values[key] = None
            reasons[key] = [*reasons[key], "decision_deadline_exceeded"]
    return BybitStrategyReceipt(symbol, end, decision, perspective, cutoff, policy, values, reasons, evidence)


def project_from_journal(journal: FeatureJournal, *, symbol: str, evaluation_end_ms: int, decision_at_ms: int,
                         observations: Iterable[Mapping], funding: Iterable[FundingReceipt], perspective="as_known",
                         analysis_at_ms: int | None = None, flow_receipts: Mapping[int, FeatureReceipt] | None = None,
                         **policy) -> BybitStrategyReceipt:
    """Read the existing Trade Flow publication store using the same policy as a streaming caller."""
    book = book_for("bybit", symbol)
    if journal.spec.books != (book,) or not set(WINDOWS).issubset(journal.config.windows):
        raise ValueError("journal must contain the same Bybit book and both configured windows")
    cutoff = decision_at_ms if perspective == "as_known" else clock(analysis_at_ms)
    snapshots, missing, cursors = {}, {}, {}
    ends = {n: _window_end(evaluation_end_ms, n) for n in WINDOWS}
    if flow_receipts is not None and set(flow_receipts) != set(ends.values()):
        raise ValueError("provide one pinned Trade Flow receipt per distinct UTC close")
    for end in sorted(set(ends.values())):
        if end <= (journal.spec.anchor_ms or 0):
            missing.update({n: "requested closed window predates the series anchor"
                            for n, aligned in ends.items() if aligned == end})
            continue
        try:
            if flow_receipts is None:
                rows = journal.at(end, decision_at_ms=cutoff, perspective=perspective)
                source = journal.receipt
            else:
                source = flow_receipts[end]
                if (source.journal.end_ms, source.journal.as_of_ms, source.perspective) != (end, cutoff, perspective):
                    raise ValueError("Trade Flow receipt cutoff, close or perspective mismatch")
                rows = journal.replay(source)
            cursors[end] = source.to_dict()
        except (CausalHistoryUnavailable, MissingPublicationHistory) as error:
            missing.update({n: str(error) for n, aligned in ends.items() if aligned == end})
            continue
        for snapshot in rows:
            if ends.get(snapshot.window_minutes) == end:
                snapshots[snapshot.window_minutes] = snapshot
    receipt = project_bybit_strategy(symbol=symbol, evaluation_end_ms=evaluation_end_ms, decision_at_ms=decision_at_ms,
                                    observations=observations, cvd=snapshots, funding=funding, perspective=perspective,
                                    analysis_at_ms=analysis_at_ms, **policy)
    if cursors or missing:
        reasons = dict(receipt.reasons)
        evidence = wire(receipt.evidence)
        for n, end in ends.items():
            if end in cursors:
                evidence[f"{n // 60}h"]["journal_receipt"] = cursors[end]
        for n, issue in missing.items():
            label = f"{n // 60}h"
            evidence[label]["journal_unavailable"] = issue
            for key in FLOW[1:]:
                name = f"{key}_{label}"
                reasons[name] = (*reasons[name], "cvd_publication_history_unavailable")
        return replace(receipt, reasons=reasons, evidence=evidence)
    return receipt
