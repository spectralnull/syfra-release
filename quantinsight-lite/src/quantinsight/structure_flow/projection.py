"""As-of projection onto an evaluator row and explicit filter profiles."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from math import isfinite

from quantinsight.trade_flow import FeatureSnapshot
from .common import Event, SCHEMA_VERSION, canonical_hash, clock, frozen, wire
from .journal import StructureJournal, TapeReceipt

RULE_VERSION = "structure_filters.v1"
PROFILES = ("INDEPENDENT","HTF_CONTEXT","ALIGNED_STRUCTURE","DUAL_MSS_WINDOW","COUNTERTREND_2H","SWEEP_MSS","SWEEP_ONLY")
M = 60_000
SOURCE_NATURE = {"heatmap": "estimated", "pivot": "proxy", "book": "observed"}
SOURCE_POLICIES = {"ANY_COMPATIBLE_SOURCE": None, "HEATMAP_ONLY": "heatmap",
                   "PIVOT_ONLY": "pivot", "ORDERBOOK_ONLY": "book"}


@dataclass(frozen=True, slots=True)
class FilterPolicy:
    profile: str = "INDEPENDENT"
    direction: str = "BULLISH"
    require_sweep: bool = True
    require_mss_2h: bool = True
    sequence: str = "none"
    event_window_ms: int = 8 * 60 * M
    decision_delay_ms: int = 5_000
    freshness_grace_ms: int = 5_000
    ttl_ms: int = M
    require_cvd: bool = False
    min_strength_percentile: Decimal | None = None
    min_persistence_ms: int = 0
    cvd_window_minutes: int = 15
    cvd_threshold: Decimal = Decimal(0)
    known_at_ms: int = 0
    source_policy: str = "ANY_COMPATIBLE_SOURCE"

    @property
    def rule_hash(self):
        config = wire(self)
        if self.source_policy == "ANY_COMPATIBLE_SOURCE":
            # Byte-for-byte legacy rule identity for the original unrestricted policy.
            config.pop("source_policy")
        return canonical_hash((RULE_VERSION, config))

    def __post_init__(self):
        if self.profile not in PROFILES or self.direction not in ("BULLISH","BEARISH"):
            raise ValueError("unknown filter profile or direction")
        if self.source_policy not in SOURCE_POLICIES:
            raise ValueError("unknown liquidity source policy")
        if self.profile == "SWEEP_ONLY" and (not self.require_sweep or self.require_mss_2h):
            raise ValueError("SWEEP_ONLY requires a confirmed sweep and require_mss_2h=False")
        if self.profile == "SWEEP_MSS" and not (self.require_sweep and self.require_mss_2h):
            raise ValueError("SWEEP_MSS requires both a confirmed sweep and 2h MSS")
        if self.sequence not in ("none","physical","confirmation"):
            raise ValueError("unknown sequence policy")
        if self.sequence != "none" and (self.profile!="HTF_CONTEXT" or not self.require_sweep or not self.require_mss_2h):
            raise ValueError("ordered sequence requires HTF_CONTEXT with sweep and 2h MSS")
        for value in (self.require_sweep,self.require_mss_2h,self.require_cvd):
            if type(value) is not bool:
                raise ValueError("required conditions must be boolean")
        for value in (self.known_at_ms,self.decision_delay_ms,self.freshness_grace_ms,self.ttl_ms,self.event_window_ms):
            clock(value)
        if (not 1 <= self.event_window_ms <= 7*1440*M or not self.ttl_ms or type(self.cvd_window_minutes) is not int
                or not 1 <= self.cvd_window_minutes <= 10080):
            raise ValueError("invalid event window, expiry or CVD horizon")
        if (self.min_strength_percentile is not None and
                (not isinstance(self.min_strength_percentile, Decimal) or not self.min_strength_percentile.is_finite()
                 or not 0 <= self.min_strength_percentile <= 1)):
            raise ValueError("choose an exact minimum strength percentile in [0,1]")
        clock(self.min_persistence_ms)
        if (self.min_strength_percentile is not None or self.min_persistence_ms) and (
                self.profile not in ("HTF_CONTEXT", "SWEEP_MSS", "SWEEP_ONLY") or not self.require_sweep):
            raise ValueError("zone thresholds require a profile with a sweep condition")
        if not isinstance(self.cvd_threshold,Decimal) or not self.cvd_threshold.is_finite() or not 0 <= self.cvd_threshold <= 1:
            raise ValueError("choose an exact normalized CVD threshold in [0,1]")


@dataclass(frozen=True, slots=True)
class FilterDecision:
    decision_id: str
    book: str
    profile: str
    rule_hash: str
    perspective: str
    evaluation_end_ms: int
    decision_at_ms: int
    analysis_at_ms: int
    valid_until_ms: int
    receipt: TapeReceipt
    outcome: str
    reasons: tuple[str, ...]
    features: dict
    validity_mask: dict
    evidence_ids: tuple[str, ...]
    version: str = RULE_VERSION
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self):
        object.__setattr__(self, "features", frozen(self.features))
        object.__setattr__(self, "validity_mask", frozen(self.validity_mask))

    @property
    def available_at_ms(self):
        """This derived decision was evaluated at the declared analysis cutoff."""
        return self.analysis_at_ms

    def to_dict(self):
        return {**wire(self), "available_at_ms": self.available_at_ms}

    def research_row(self, *, evaluation_minutes: int):
        """Flatten audit decimals to finite floating-point evaluator columns. Undefined inputs are null."""
        if (type(evaluation_minutes) is not int or evaluation_minutes <= 0
                or self.evaluation_end_ms % (evaluation_minutes*M)):
            raise ValueError("row requires an aligned evaluation candle")
        row = {
            "timestamp": self.evaluation_end_ms - evaluation_minutes*M,
            "decision_at_ms": self.decision_at_ms, "analysis_at_ms": self.analysis_at_ms,
            "valid_until_ms": self.valid_until_ms, "decision_id": self.decision_id,
            "perspective": self.perspective, "filter_outcome": self.outcome, "book": self.book,
            "evaluation_minutes": evaluation_minutes, "rule_hash": self.rule_hash,
            "sweep_timeframe_minutes": self.features["sweep_timeframe_minutes"],
            "sweep_price_basis": self.features["channels"]["sweep"]["price_basis"],
            "mss_price_basis_2h": self.features["channels"]["mss_120"]["price_basis"],
            "mss_price_basis_4h": self.features["channels"]["mss_240"]["price_basis"],
            "validity_mask": dict(self.validity_mask),
        }
        for key in sorted(EXPORT_COLUMNS):
            value = self.features[key] if self.validity_mask.get(key) else None
            if value is not None:
                value = float(value)
                if not isfinite(value):
                    raise ValueError("research adapter requires finite numeric features")
            row["qi_sf_"+key] = value
        return row


# Public numeric columns used by the external research adapter. Directions are signed, missing is null.
EXPORT_COLUMNS = frozenset(
    [f"{k}_{tf}h" for tf in (2,4) for k in ("structure_direction","mss_direction","mss_age_seconds","break_distance_atr","mss_failed")]
    + [f"{side}_{k}" for side in ("above","below") for k in
       ("cluster_distance_atr","cluster_strength_raw","cluster_strength_percentile","cluster_observed_age_seconds",
        "cluster_staleness_seconds","approach_rate_atr_per_bar","overshoot_atr")]
    + ["sweep_age_seconds","sweep_reclaim_direction","cvd_normalized_delta"]
)


def _sign(direction):
    return {"BULLISH":1,"BEARISH":-1,"UP":1,"DOWN":-1}.get(direction)


def project(journal: StructureJournal, *, evaluation_end_ms: int, decision_at_ms: int, policy: FilterPolicy,
            perspective="as_known", analysis_at_ms=None, receipt: TapeReceipt | None=None,
            cvd: FeatureSnapshot | None=None) -> FilterDecision:
    """Select each detector independently by economic close AND publication position, then compose."""
    end, decision = clock(evaluation_end_ms), clock(decision_at_ms)
    if decision < end or end%M:
        raise ValueError("decision requires a closed UTC evaluation minute")
    cutoff = decision if analysis_at_ms is None else clock(analysis_at_ms)
    if cutoff < decision or (perspective=="as_known" and cutoff!=decision):
        raise ValueError("invalid analysis cutoff for this perspective")
    vintage = journal.cutoff(cutoff,perspective=perspective,receipt=receipt)
    features = dict.fromkeys(sorted(EXPORT_COLUMNS))
    mask = dict.fromkeys(features,False)
    evidence, checks, channels = [], [], {}
    expiry = decision + policy.ttl_ms
    expected = _sign(policy.direction)

    def check(condition, reason, label=None):
        checks.append((condition, reason, label or reason))

    def assign(key, value, valid=True):
        features[key] = value
        mask[key] = bool(valid and value is not None)

    def context(lane, tf):
        latest = journal.latest(lane, end, vintage)
        if latest is not None and (latest.available_at_ms > cutoff or latest.bar_end_ms > end):
            latest = None
        fresh_until = latest.bar_end_ms + tf*M + policy.freshness_grace_ms if latest else 0
        status = "UNAVAILABLE" if not latest else "STALE" if decision >= fresh_until else latest.status
        reasons = latest.reasons if latest else ("no_published_candle",)
        if latest and decision >= fresh_until:
            reasons = (*reasons, "latest_closed_bar_stale")
        channels[lane] = {"status": status, "available_at_ms": latest.available_at_ms if latest else None,
                          "bar_end_ms": latest.bar_end_ms if latest else None, "timeframe_minutes": tf,
                          "reasons": reasons, "price_basis": latest.price_basis if latest else None,
                          "detector_version": latest.detector_version if latest else None,
                          "revision": latest.revision if latest else None}
        if latest:
            evidence.append(latest.revision)
        return latest, status == "VALID", fresh_until

    structural = {}
    for h in (2,4):
        f,ok,fresh = context(f"mss_{h*60}",h*60)
        fields = f.features if f else {}
        direction = _sign(fields.get("structure_direction"))
        mss = Event.from_dict(fields["last_mss"]) if fields.get("last_mss") else None
        failed = fields.get("mss_failed")
        assign(f"structure_direction_{h}h",direction,ok)
        assign(f"mss_direction_{h}h",_sign(mss.values.get("direction")) if mss else None,ok)
        assign(f"mss_age_seconds_{h}h",(decision-mss.confirmed_at_ms)/1000 if mss else None,ok)
        assign(f"mss_failed_{h}h",failed,ok)
        assign(f"break_distance_atr_{h}h",fields.get("break_distance_atr"),ok)
        features[f"mss_{h}h_event"] = mss.to_dict() if mss else None
        features[f"structure_since_ms_{h}h"] = fields.get("structure_since_ms")
        if fields.get("mss_failure_event"):
            features[f"mss_{h}h_failure"] = fields["mss_failure_event"]
        if mss:
            evidence.extend((mss.event_id,mss.revision))
        structural[h] = (direction,ok,mss,failed,fresh)

    f,sweep_ok,sweep_fresh = context("sweep",journal.sweep_minutes)
    data = f.features if f else {}
    features["episodes"] = data.get("episodes",())
    features["cooccurring_sweep_ids"] = data.get("cooccurring_sweep_ids", ())
    channels["sweep"].update(source_status=data.get("source_status", channels["sweep"]["status"]),
                             search_status=data.get("search_status", channels["sweep"]["status"]))
    source = journal.zone_source_at(end, vintage) if hasattr(journal, "zone_source_at") else None
    required = SOURCE_POLICIES[policy.source_policy]
    if source is not None:
        channels["sweep"]["liquidity_source"] = {**source, "nature": SOURCE_NATURE.get(source["source_type"])}

    def compatible(values):
        return required is None or (values.get("source_type") == required
                                    and values.get("nature") == SOURCE_NATURE[required]
                                    and values.get("cluster_price_basis") == channels["sweep"]["price_basis"])

    source_ok = True
    if required is not None:
        source_ok = bool(source and source["source_type"] == required and source["book"] == journal.book.book
                         and source["price_basis"] == channels["sweep"]["price_basis"]
                         and source["status"] == "valid" and channels["sweep"]["source_status"] == "VALID"
                         and decision < sweep_fresh
                         and (source["valid_until_ms"] is None or decision < source["valid_until_ms"]))
        features["source_policy"] = policy.source_policy
        check(True if source_ok else None, "REQUIRED_SOURCE_UNAVAILABLE", "required_liquidity_source")
        if source_ok:
            expiry = min(expiry, sweep_fresh, source["valid_until_ms"] or expiry)

    for side in ("above","below"):
        selected = data.get("selected_"+side)
        features["selected_"+side] = selected
        for name in EXPORT_COLUMNS:
            if name.startswith(side+"_"):
                assign(name,selected.get(name[len(side)+1:]) if selected else None,sweep_ok and source_ok and (selected is None or compatible(selected)))
    # One bounded file cursor, one selected version per bar. Keep only potentially active episodes.
    active = {}
    step = journal.sweep_minutes * M
    first = max(step, ((decision-policy.event_window_ms)//step+1)*step)
    last_end = end//step*step
    required_bars = max(0, (last_end-first)//step+1)
    observed_bars = 0
    selected_last = data.get("last_sweep")
    last = Event.from_dict(selected_last) if selected_last else None
    need_search = (policy.profile in ("HTF_CONTEXT", "SWEEP_MSS", "SWEEP_ONLY") and policy.require_sweep
                   or f is not None and "last_sweep" not in data)
    recent = journal.history("sweep", first, end, vintage) if need_search else ()
    for row in recent:
        if row.available_at_ms > cutoff:
            continue
        if (row.status == "VALID" and row.features.get("source_status", "VALID") == "VALID"
                and row.features.get("search_status", row.status) == "VALID"):
            observed_bars += 1
        for event in row.events:
            if event.kind == "SWEEP_CONFIRMED" and compatible(event.values):
                active[event.entity_id] = event
                if last is None or (-event.confirmed_at_ms, event.event_id) < (-last.confirmed_at_ms, last.event_id):
                    last = event
            elif event.kind in ("EXPIRED", "INVALIDATED", "ACCEPTED_BEYOND"):
                active.pop(event.entity_id, None)
    sweeps = sorted(active.values(), key=lambda e: (-e.confirmed_at_ms, e.event_id))
    live_ids = {e["event_id"] for e in features["episodes"]
                if e.get("sweep_state") == "SWEEP_CONFIRMED" and e.get("event_id")}
    def observable_sweep(event):
        return decision < sweep_fresh and (sweep_ok or event.event_id in live_ids)

    last_readable = bool(last and source_ok and compatible(last.values) and (sweep_ok or observable_sweep(last)))
    assign("sweep_age_seconds", (decision-last.confirmed_at_ms)/1000 if last else None, last_readable)
    assign("sweep_reclaim_direction", _sign(last.values.get("reclaim_direction")) if last else None, last_readable)
    features["latest_sweep"] = last.to_dict() if last else None
    alive = None
    if last:
        if last.valid_until_ms is not None and decision >= last.valid_until_ms:
            alive = False
        elif last_readable:
            alive = last.entity_id in active or last.event_id in live_ids
    features["last_sweep_operationally_valid"] = alive
    if last:
        evidence.extend((last.event_id, last.revision))
    features["sweep_timeframe_minutes"] = journal.sweep_minutes
    features["channels"] = channels
    if policy.known_at_ms > decision or journal.known_at_ms > decision:
        check(None,"configuration_unknown_at_decision")
    if decision > end+policy.decision_delay_ms:
        check(None,"decision_deadline_missed")

    def state(h, wanted):
        nonlocal expiry
        direction,ok,_,_,fresh = structural[h]
        check(direction==wanted if ok and direction is not None else None,f"structure_{h}h")
        if ok:
            expiry=min(expiry,fresh)

    def occurrence(h):
        nonlocal expiry
        _,ok,event,failed,fresh = structural[h]
        known_context = structural[h][0] is not None
        if ok:
            expiry=min(expiry,fresh)
        if not ok or not known_context:
            check(None,f"mss_{h}h_history_unavailable")
        elif event is None:
            check(False,f"no_confirmed_mss_{h}h")
        else:
            timely = decision < event.confirmed_at_ms+policy.event_window_ms
            valid = event.valid_until_ms is None or decision < event.valid_until_ms
            check(timely and valid and not failed and _sign(event.values["direction"])==expected
                  if failed is not None else None, f"mss_{h}h_condition")
            if valid and event.valid_until_ms is not None:
                expiry = min(expiry, event.valid_until_ms)
            if timely:
                expiry=min(expiry,event.confirmed_at_ms+policy.event_window_ms)
        return event

    profile = policy.profile
    if profile=="INDEPENDENT":
        eligible_until = [row[4] for row in structural.values() if row[1]]
        if sweep_ok:
            eligible_until.append(sweep_fresh)
        check(True if eligible_until else None, "no_eligible_detector", "independent_detector_available")
        if eligible_until:
            expiry = min(expiry, max(eligible_until))
    elif profile=="ALIGNED_STRUCTURE":
        state(2,expected)
        state(4,expected)
    elif profile=="DUAL_MSS_WINDOW":
        occurrence(2)
        occurrence(4)
    elif profile=="COUNTERTREND_2H":
        state(4,-expected)
        state(2,expected)
        occurrence(2)
    else:
        if profile == "HTF_CONTEXT":
            state(4,expected)
        mss = occurrence(2) if policy.require_mss_2h else None
        if policy.require_sweep:
            candidates = [e for e in sweeps if source_ok and _sign(e.values.get("reclaim_direction")) == expected
                          and decision < min(e.valid_until_ms or 2**63-1, e.confirmed_at_ms+policy.event_window_ms)
                          and observable_sweep(e)]
            unverified_zone = False
            if policy.min_strength_percentile is not None or policy.min_persistence_ms:
                qualified = []
                for event in candidates:
                    tests = []
                    if policy.min_strength_percentile is not None:
                        rank = event.values.get("cluster_strength_percentile")
                        tests.append(None if rank is None else Decimal(rank) >= policy.min_strength_percentile)
                    if policy.min_persistence_ms:
                        age = event.values.get("cluster_observed_age_seconds")
                        tests.append(None if age is None else Decimal(age) >= Decimal(f"{policy.min_persistence_ms}e-3"))
                    if all(v is True for v in tests):
                        qualified.append(event)
                    elif False not in tests:
                        unverified_zone = True
                candidates = qualified
            if not candidates:
                complete = sweep_ok and observed_bars == required_bars
                failure = ("sweep_feed_unavailable" if not sweep_ok else "no_eligible_sweep" if complete
                           else "sweep_search_window_incomplete")
                if unverified_zone:
                    failure = "frozen_zone_metric_unavailable"
                check(False if complete and not unverified_zone else None, failure, "qualifying_sweep_observed")
            else:
                check(True, "sweep_confirmation", "qualifying_sweep_observed")
                selected = candidates[0]
                features["candidate_sweep"] = selected.to_dict()
                if policy.sequence != "none" and mss:
                    since = features["structure_since_ms_4h"]
                    def ordering(e):
                        if since is None:
                            return None
                        if policy.sequence == "confirmation":
                            if since == e.available_at_ms or e.available_at_ms == mss.available_at_ms:
                                return None
                            return since < e.available_at_ms < mss.available_at_ms
                        if since >= e.end_ms or mss.end_ms <= e.start_ms:
                            return False
                        if since <= e.start_ms and e.end_ms <= mss.start_ms:
                            return True
                        return None  # Context changed mid-episode or economic intervals overlap.
                    ordered = [(e, ordering(e)) for e in candidates]
                    selected = next((e for e, ok in ordered if ok is True), None)
                    ambiguous = any(ok is None for _, ok in ordered)
                    check(True if selected else None if ambiguous else False,
                          "ordering_unresolved" if ambiguous else "wrong_sequence", "required_sequence")
                if selected:
                    features["matched_sweep"] = selected.to_dict()
                    evidence.extend((selected.event_id, selected.revision))
                    expiry = min(expiry, sweep_fresh, selected.valid_until_ms or expiry,
                                 selected.confirmed_at_ms + policy.event_window_ms)
    if policy.require_cvd:
        valid = (cvd is not None and cvd.spec.books == (journal.book,) and cvd.window_minutes == policy.cvd_window_minutes
                 and cvd.perspective == perspective and cvd.event_time_ms == end and cvd.decision_at_ms == cutoff
                 and cvd.normalized_delta.eligible and cvd.normalized_delta.available_at_ms <= cutoff)
        value = cvd.normalized_delta.value if valid else None
        assign("cvd_normalized_delta", value)
        if valid:
            features["cvd_provenance"] = {"event_time_ms": cvd.event_time_ms, "decision_at_ms": cvd.decision_at_ms,
                                          "available_at_ms": cvd.normalized_delta.available_at_ms,
                                          "revision": cvd.normalized_delta.revision,
                                          "series_id": cvd.spec.series_id, "config_id": cvd.config_id}
            evidence.append(cvd.normalized_delta.revision)
        meets = None if value is None else value > policy.cvd_threshold if expected == 1 else (
            value < policy.cvd_threshold.copy_negate())
        check(meets, "cvd_unavailable" if value is None else "cvd_condition", "normalized_delta_condition")
    outcome = "UNAVAILABLE" if any(flag is None for flag, _, _ in checks) else (
        "FAIL" if any(not flag for flag, _, _ in checks) else "PASS")
    reasons = tuple(reason for flag, reason, _ in checks if flag is not True)
    features["policy_checks"] = tuple({"condition": label, "outcome": "UNAVAILABLE" if ok is None
                                      else "PASS" if ok else "FAIL"} for ok, _, label in checks)
    if "configuration_unknown_at_decision" in reasons or "decision_deadline_missed" in reasons:
        mask = dict.fromkeys(mask, False)
    rule_hash=policy.rule_hash
    eid=canonical_hash((journal.book,rule_hash,vintage,perspective,end,decision,cutoff,evidence,outcome,reasons))
    return FilterDecision(eid,journal.book.book,profile,rule_hash,perspective,end,decision,cutoff,expiry,vintage,
                          outcome,reasons,features,mask,tuple(dict.fromkeys(evidence)))
