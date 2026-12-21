"""Causal, closed-bar full traversal/reclaim detector over a single book and price basis."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, localcontext

from .atr import ATRPoint, MATH, RollingATR
from .common import Candle, DetectorFrame, Event, canonical_hash, clock, require_book, require_tick, stable_id
from .zones import Zone, ZoneFrame

SWEEP_VERSION = "full_traverse_reclaim_v1"
COVERAGE_VERSION = "observed_zone_publication_chain.v1"
D = Decimal
_TERMINAL = {"EXPIRED", "INVALIDATED", "ACCEPTED_BEYOND"}


@dataclass(frozen=True, slots=True)
class SweepConfig:
    tick_size: Decimal
    atr_period: int = 14
    approach_bars: int = 2
    approach_distance_atr: Decimal = D("1")
    penetration_ticks: int = 1
    penetration_atr: Decimal = D("0")
    reclaim_ticks: int = 1
    reclaim_atr: Decimal = D("0")
    reclaim_max_bars: int = 2
    acceptance_close_count: int = 2
    rearm_bars: int = 1
    rearm_distance_atr: Decimal = D("1")
    interaction_max_bars: int = 16
    event_ttl_bars: int = 4
    max_clusters: int = 32
    known_at_ms: int = 0

    def __post_init__(self):
        clock(self.known_at_ms)
        positive = {"tick_size", "approach_distance_atr", "rearm_distance_atr"}
        for name in (*sorted(positive), "penetration_atr", "reclaim_atr"):
            value = getattr(self, name)
            if isinstance(value, (float, bool)):
                raise ValueError(f"{name} must be an exact decimal")
            value = Decimal(value)
            if (not value.is_finite() or value < 0 or (not value and name in positive)
                    or len(value.as_tuple().digits) > 38 or abs(value.as_tuple().exponent) > 36
                    or name != "tick_size" and value > 1000):
                raise ValueError(f"invalid {name}")
            object.__setattr__(self, name, value)
        for name, lo, hi in (("atr_period",1,512), ("approach_bars",1,128), ("penetration_ticks",1,100000),
                             ("reclaim_ticks",0,100000), ("reclaim_max_bars",0,512), ("acceptance_close_count",1,512),
                             ("rearm_bars",1,512), ("interaction_max_bars",1,4096), ("event_ttl_bars",1,4096), ("max_clusters",1,256)):
            n = getattr(self, name)
            if type(n) is not int or not lo <= n <= hi:
                raise ValueError(f"{name} must be an integer in [{lo},{hi}]")


def _provenance(frame):
    return (frame.book,frame.price_basis,frame.source_type,frame.clock_kind,frame.timeframe_minutes,
            frame.model_version,frame.model_config_hash,frame.config_hash)


def _zone_definition(zone):
    return (zone.book,zone.cluster_id,zone.price_basis,zone.source_type,zone.nature,zone.source_side,
            zone.lower,zone.upper,zone.methodology,zone.model_version,zone.model_config_hash,zone.config_hash,zone.unit,
            zone.first_seen_at_ms,zone.observed_since_ms,zone.parent_ids)


@dataclass(frozen=True, slots=True)
class _BarCoverage:
    covered_ids: frozenset[str]
    changed_ids: frozenset[str]
    reasons: tuple[str,...]
    source_covered: bool
    witnesses: tuple[str,...]
    receipt_ms: int
    proof_id: str


def _bar_coverage(candle, opening, updates, corrected, *, overflow=False):
    """Certify contiguous received leases. A later correction can withdraw, never backdate evidence."""
    frames = ([opening] if opening else []) + list(updates)
    reasons = set()
    if not opening or opening.available_at_ms > candle.start_ms:
        reasons.add("coverage_missing_at_open")
    if overflow:
        reasons.add("coverage_publication_limit")
    if corrected:
        reasons.add("coverage_corrected_after_first_price_receipt")
    basis = _provenance(opening) if opening else None
    original = {z.cluster_id:z for z in opening.clusters} if opening else {}
    eligible, changed = set(original), set()
    previous = None
    versions = {}
    for index, frame in enumerate(frames):
        start = max(candle.start_ms,frame.available_at_ms)
        stop = frames[index+1].available_at_ms if index+1<len(frames) else candle.end_ms
        if (frame.status != "valid" or frame.source_type != "heatmap" or frame.book!=candle.book or
                frame.price_basis!=candle.price_basis or frame.clock_kind!=candle.clock_kind or
                not frame.config_hash or not frame.model_config_hash or not frame.model_version or _provenance(frame)!=basis):
            reasons.add("coverage_source_mismatch_or_unavailable")
        if frame.valid_until_ms is None or frame.valid_until_ms < stop:
            reasons.add("coverage_lease_gap")
        if previous is not None and frame.effective_ms not in (
                previous.effective_ms,previous.effective_ms+frame.timeframe_minutes*60_000):
            reasons.add("coverage_source_slot_gap")
        levels = {z.cluster_id:z for z in frame.clusters}
        changed.update(levels.keys() ^ original.keys())
        for key in original.keys() & levels.keys():
            zone = levels[key]
            if (key in versions and zone.cluster_version<=versions[key] or
                    _zone_definition(zone) != _zone_definition(original[key]) or zone.valid_until_ms < stop or
                    zone.available_at_ms > start or not zone.methodology or not zone.model_config_hash or
                    not zone.model_version or not zone.config_hash or not zone.unit or
                    (zone.model_version,zone.model_config_hash,zone.config_hash) !=
                    (frame.model_version,frame.model_config_hash,frame.config_hash)):
                changed.add(key)
        versions = {key:z.cluster_version for key,z in levels.items()}
        eligible.difference_update(changed)
        previous = frame
    if previous and candle.end_ms-previous.effective_ms > previous.timeframe_minutes*60_000:
        reasons.add("coverage_missing_final_source_slot")
    if reasons:
        eligible.clear()
    witnesses = tuple(dict.fromkeys(f.evidence_id for f in (*frames,*corrected)))
    at = max((f.available_at_ms for f in (*frames,*corrected)),default=0)
    why = tuple(sorted(reasons))
    # Identical source snapshots can reach separate collectors at different times.
    # Bind the proof to their actual delivery and original leases as well as their IDs.
    timeline = [(f.evidence_id,f.effective_ms,f.available_at_ms,f.valid_until_ms,
                 [(z.cluster_id,z.cluster_version,z.valid_until_ms) for z in f.clusters])
                for f in (*frames,*corrected)]
    proof = stable_id(COVERAGE_VERSION,candle.book,candle.start_ms,candle.end_ms,timeline,
                      sorted(eligible),sorted(changed),why)
    return _BarCoverage(frozenset(eligible),frozenset(changed),why,not why,witnesses,at,proof)


@dataclass(slots=True)
class _Episode:
    zone: Zone
    side: str
    episode_id: str
    atr: ATRPoint
    origin_open: Decimal
    origin_bar_ms: int
    state: str = "TRACKED"
    first_touch_ms: int | None = None
    breach_ms: int | None = None
    overshoot: Decimal | None = None
    consecutive: int = 0
    rearm_count: int = 0
    confirmed_ms: int | None = None
    valid_until_ms: int | None = None
    confirmed_event_id: str | None = None
    evidence_id: str = ""
    approach_rate: Decimal | None = None
    coverage_proof: str | None = None


def _distance(price, zone):
    return max(zone.lower-price, Decimal(0), price-zone.upper)


def _side(price, zone):
    if price < zone.lower:
        return "ABOVE"
    if price > zone.upper:
        return "BELOW"
    return None


class SweepDetector:
    """Call push for each new closed candle. Rebuild a vintage to process historical corrections."""

    def __init__(self, book, timeframe_minutes: int, config: SweepConfig, *, price_basis: str = "LAST", continuous_zone_coverage=False):
        require_book(book)
        require_tick(book, config.tick_size)
        if type(timeframe_minutes) is not int or not 1 <= timeframe_minutes <= 1440:
            raise ValueError("sweep timeframe must be 1..1440 minutes")
        if price_basis not in {"LAST", "MARK", "INDEX"}:
            raise ValueError("unknown sweep price basis")
        self.book, self.timeframe_minutes, self.price_basis = book, timeframe_minutes, price_basis
        self.config = config
        self.config_hash = canonical_hash((SWEEP_VERSION, timeframe_minutes, price_basis, config))
        if type(continuous_zone_coverage) is not bool:
            raise ValueError("invalid zone coverage mode")
        self.continuous_zone_coverage = continuous_zone_coverage
        if continuous_zone_coverage:
            self.config_hash = canonical_hash((self.config_hash,COVERAGE_VERSION))
        self._atr = RollingATR(config.atr_period)
        self._history = deque(maxlen=config.approach_bars)
        self._episodes: dict[str, _Episode] = {}
        self._last_key = self._last_frame = self._last_zone_frame = None
        self._watermark = config.known_at_ms
        self._clock_kind = None
        self._last_sweep = None
        self._cooccurring = ()

    def state_sizes(self):
        return {"episodes": len(self._episodes), "max_episodes": self.config.max_clusters,
                "approach_closes": len(self._history), "max_approach_closes": self.config.approach_bars,
                "atr_period": self.config.atr_period}

    def _buffer(self, atr, ticks, multiple):
        steps = (multiple * atr / self.config.tick_size).to_integral_value(rounding=ROUND_CEILING)
        return max(steps, ticks) * self.config.tick_size

    def _details(self, ep, candle):
        zone, side = ep.zone, ep.side
        return dict(**({"coverage_proof_id":ep.coverage_proof} if ep.coverage_proof else {}),episode_id=ep.episode_id, sweep_state=ep.state, sweep_timeframe=self.timeframe_minutes,
                    cluster_id=zone.cluster_id, cluster_version=zone.cluster_version,
                    source_type=zone.source_type, nature=zone.nature, cluster_price_basis=zone.price_basis,
                    snapshot_id=zone.snapshot_id, source_side=zone.source_side, lower=zone.lower, upper=zone.upper,
                    cluster_strength_raw=zone.strength_raw, cluster_strength_score=zone.strength_score,
                    cluster_strength_percentile=zone.strength_percentile, cluster_unit=zone.unit, cluster_bin_width=zone.bin_width,
                    normalization_id=zone.normalization_id, cluster_center=zone.center, cluster_width=zone.width,
                    normalization_methodology=zone.methodology, model_version=zone.model_version,
                    model_config_hash=zone.model_config_hash, source_config_hash=zone.config_hash, clock_kind=candle.clock_kind,
                    first_seen_at_ms=zone.first_seen_at_ms, last_seen_at_ms=zone.last_seen_at_ms,
                    cluster_available_at_ms=zone.available_at_ms, cluster_valid_until_ms=zone.valid_until_ms,
                    cluster_observed_age_seconds=D(zone.last_seen_at_ms-zone.observed_since_ms)/1000,
                    cluster_staleness_seconds=D(candle.end_ms-zone.last_seen_at_ms)/1000,
                    cluster_distance_atr=_distance(candle.close, zone)/ep.atr.value,
                    approach_rate_atr_per_bar=ep.approach_rate, overshoot_atr=ep.overshoot,
                    price_evidence="observed_ohlc", origin_open=ep.origin_open, origin_bar_ms=ep.origin_bar_ms,
                    candle_open=candle.open, candle_high=candle.high, candle_low=candle.low, candle_close=candle.close,
                    eps_pen=self._buffer(ep.atr.value, self.config.penetration_ticks, self.config.penetration_atr),
                    eps_reclaim=self._buffer(ep.atr.value, self.config.reclaim_ticks, self.config.reclaim_atr),
                    atr_ref=ep.atr.value, atr_end_ms=ep.atr.end_ms, atr_evidence_id=ep.atr.evidence_id,
                    zone_side_at_start=side, cross_direction=("UP" if side == "ABOVE" else "DOWN") if ep.breach_ms is not None else None,
                    reclaim_direction=("DOWN" if side == "ABOVE" else "UP") if ep.confirmed_ms is not None else None,
                    confirmed_at_ms=ep.confirmed_ms, event_valid_until_ms=ep.valid_until_ms,
                    event_id=ep.confirmed_event_id, breach_bar_start_ms=ep.breach_ms,
                    first_touch_ms=ep.first_touch_ms, evidence_resolution="closed_ohlc", evidence_id=ep.evidence_id)

    def _change(self, ep, state, candle, published, reason, events):
        if ep.state == state:
            return
        ep.state = state
        ep.consecutive = 0 if state in _TERMINAL else ep.consecutive
        if state == "SWEEP_CONFIRMED":
            ep.consecutive = 0
            ep.confirmed_ms = candle.end_ms
            ep.valid_until_ms = candle.end_ms + self.config.event_ttl_bars*(candle.end_ms-candle.start_ms)
        data = self._details(ep,candle)
        data["reason"] = reason
        data["previous_confirmation_event_id"] = ep.confirmed_event_id
        deps = tuple(dict.fromkeys(x for x in (ep.evidence_id, ep.coverage_proof, *ep.zone.evidence_ids, ep.atr.evidence_id,
                                               candle.evidence_id, ep.confirmed_event_id) if x))
        event = Event.make(candle, kind=state, entity_id=ep.episode_id, detector_version=SWEEP_VERSION,
                           config_hash=self.config_hash, available_at_ms=published, evidence_ids=deps,
                           values=data, start_ms=ep.breach_ms if state=="SWEEP_CONFIRMED" else candle.start_ms,
                           confirmed_at_ms=candle.end_ms, nature=ep.zone.nature,
                           valid_until_ms=ep.valid_until_ms if state=="SWEEP_CONFIRMED" else None)
        if state == "SWEEP_CONFIRMED":
            ep.confirmed_event_id = event.event_id
        events.append(event)

    def _approach(self, ep, candle):
        if len(self._history) < self.config.approach_bars:
            return None
        if self._history[0].start_ms < ep.zone.available_at_ms:
            return None
        trajectory = [_distance(p.close, ep.zone) for p in self._history]
        trajectory.append(_distance(candle.close, ep.zone))
        if not all(left > right for left,right in zip(trajectory, trajectory[1:])):
            return None
        return (trajectory[0]-trajectory[-1]) / (self.config.approach_bars*ep.atr.value)

    def _observe(self, ep, candle, published, events):
        cfg, zone = self.config, ep.zone
        pen = self._buffer(ep.atr.value, cfg.penetration_ticks, cfg.penetration_atr)
        reclaim = self._buffer(ep.atr.value, cfg.reclaim_ticks, cfg.reclaim_atr)
        upper = ep.side == "ABOVE"
        extension = candle.high-zone.upper if upper else zone.lower-candle.low
        far_close = candle.close > zone.upper+pen if upper else candle.close < zone.lower-pen
        reclaimed = candle.close < zone.lower-reclaim if upper else candle.close > zone.upper+reclaim
        touched = candle.high >= zone.lower and candle.low <= zone.upper
        period = candle.end_ms-candle.start_ms
        if ep.state == "SWEEP_CONFIRMED":
            ep.consecutive = ep.consecutive+1 if far_close else 0
            if candle.end_ms >= ep.valid_until_ms:
                self._change(ep,"EXPIRED",candle,published,"event_ttl",events)
            elif ep.consecutive >= cfg.acceptance_close_count:
                self._change(ep,"INVALIDATED",candle,published,"post_reclaim_acceptance",events)
            return
        if (ep.state in {"APPROACHING","TOUCHED"} and ep.breach_ms is None
                and candle.start_ms-ep.origin_bar_ms >= cfg.interaction_max_bars*period):
            self._change(ep,"EXPIRED",candle,published,"pre_breach_interaction_timeout",events)
            return
        if ep.breach_ms is None and extension < pen:
            if touched:
                ep.first_touch_ms = ep.first_touch_ms if ep.first_touch_ms is not None else candle.start_ms
                ep.approach_rate = None
                self._change(ep,"TOUCHED",candle,published,"ohlc_intersection",events)
            elif ep.state in {"TRACKED", "APPROACHING"}:
                ep.approach_rate = self._approach(ep, candle)
                if (ep.approach_rate is not None and _distance(candle.close,zone) <= cfg.approach_distance_atr*ep.atr.value
                        and _side(candle.close,zone) == ep.side):
                    self._change(ep,"APPROACHING",candle,published,"decreasing_distance",events)
                elif ep.state == "APPROACHING":
                    self._change(ep,"EXPIRED",candle,published,"approach_ended_before_touch",events)
            return
        ep.approach_rate = None
        if ep.breach_ms is None:
            ep.breach_ms = candle.start_ms
            ep.overshoot = extension / ep.atr.value
        else:
            ep.overshoot = max(ep.overshoot, extension / ep.atr.value)
        ep.consecutive = ep.consecutive+1 if far_close else 0
        # Emit the most advanced observable transition for this candle.
        if ep.consecutive >= cfg.acceptance_close_count:
            self._change(ep,"ACCEPTED_BEYOND",candle,published,"consecutive_far_closes",events)
        elif reclaimed:
            self._change(ep,"SWEEP_CONFIRMED",candle,published,"full_traverse_and_reclaim",events)
        elif (candle.start_ms-ep.breach_ms)//period >= cfg.reclaim_max_bars:
            if ep.state != "BREACHED":
                self._change(ep,"BREACHED",candle,published,"penetration",events)
            self._change(ep,"EXPIRED",candle,published,"reclaim_timeout",events)
        else:
            self._change(ep,"BREACHED",candle,published,"penetration",events)

    def _frame(self,candle,published,status,reasons,events,source_status=None,search_status=None):
        entries = tuple(self._details(ep,candle) for _,ep in sorted(self._episodes.items()))
        def select(side):
            eligible = (v for v in entries if v["zone_side_at_start"] == side and v["sweep_state"] not in _TERMINAL)
            # Nearest first. A scored source outranks a proxy at an equal distance.
            return min(eligible, key=lambda v:(v["cluster_distance_atr"], v["cluster_strength_score"] is None,
                                              -(v["cluster_strength_score"] or 0), v["cluster_id"]), default=None)
        confirmed = sorted((e for e in events if e.kind == "SWEEP_CONFIRMED"), key=lambda e: e.event_id)
        if confirmed:
            self._last_sweep = confirmed[0]
            self._cooccurring = tuple(e.event_id for e in confirmed)
        features = {"last_sweep":self._last_sweep.to_dict() if self._last_sweep else None,
                    "cooccurring_sweep_ids":self._cooccurring, "episodes":entries, "selected_above":select("ABOVE"), "selected_below":select("BELOW"),
                    "source_status":source_status or status, "search_status":search_status or status,
                    "clock_kind":candle.clock_kind}
        evidence = tuple(dict.fromkeys([candle.evidence_id, *((self._last_sweep.revision,) if self._last_sweep else ()) , *(e.event_id for e in events),
                                        *(v["evidence_id"] for v in entries if v["evidence_id"])]))
        return DetectorFrame(self.book,self.timeframe_minutes,self.price_basis,SWEEP_VERSION,self.config_hash,
                             candle.start_ms,candle.end_ms,published,status,tuple(sorted(set(reasons))),features,
                             tuple(events),evidence)

    def push(self, candle: Candle, zones: ZoneFrame | None, *, published_at_ms: int | None = None,
             _coverage: _BarCoverage | None = None) -> DetectorFrame:
        if (candle.book,candle.timeframe_minutes,candle.price_basis) != (self.book,self.timeframe_minutes,self.price_basis):
            raise ValueError("candle book, timeframe or basis differs from the sweep detector")
        if self.continuous_zone_coverage != (_coverage is not None):
            raise ValueError("coverage mode requires evidence from the journal")
        if self._clock_kind not in (None,candle.clock_kind):
            raise ValueError("cannot mix candle clock provenance within a sweep stream")
        due = max(self._watermark,candle.available_at_ms, _coverage.receipt_ms if _coverage else 0, zones.available_at_ms if zones is not None else 0)
        if published_at_ms is not None and (type(published_at_ms) is not int or published_at_ms < due):
            raise ValueError("publication precedes its dependencies")
        published = due if published_at_ms is None else published_at_ms
        key = (candle.evidence_id,zones.evidence_id if zones is not None else None)
        if _coverage:
            key += (_coverage.proof_id,)
        with localcontext(MATH):
            if not candle.closed:
                return self._frame(candle,published,"UNAVAILABLE",("open_candle",),())
            if key == self._last_key:
                if zones != self._last_zone_frame:
                    raise ValueError("conflicting cluster snapshot under the same publication identity")
                return self._last_frame
            if self._history and candle.start_ms < self._history[-1].end_ms:
                raise ValueError("older or corrected candle requires a versioned replay")
            frame = self._advance(candle,zones,published,_coverage)
        self._atr.push(candle, published_at_ms=published)
        self._history.append(candle)
        self._watermark = published
        self._clock_kind = candle.clock_kind
        self._last_key,self._last_frame,self._last_zone_frame = key,frame,zones
        return frame

    def _advance(self,candle,zones,published,coverage):
        events, reasons = [], []
        if self.config.known_at_ms > candle.start_ms:
            return self._frame(candle,published,"UNAVAILABLE",("configuration_not_known_at_open",),())
        if self._history and self._history[-1].end_ms != candle.start_ms:
            for ep in self._episodes.values():
                if ep.state not in _TERMINAL:
                    self._change(ep,"EXPIRED",candle,published,"unobserved_price_gap",events)
            self._history.clear()
            self._atr.reset()
            frame = self._frame(candle,published,"UNAVAILABLE",("price_gap",),events)
            self._episodes.clear()
            return frame
        status = "VALID"
        if zones is None or zones.book != self.book:
            status = "UNAVAILABLE"
            reasons.append("missing_zones" if zones is None else "zone_book_mismatch")
        elif zones.clock_kind != candle.clock_kind:
            status = "UNAVAILABLE"
            reasons.append("zone_clock_provenance_mismatch")
        elif zones.price_basis != self.price_basis:
            status = "UNAVAILABLE"
            reasons.append("price_basis_mismatch")
        elif zones.status != "valid":
            status = {"stale":"STALE", "warmup":"WARMUP","partial":"PARTIAL","ambiguous":"AMBIGUOUS"}.get(zones.status,"UNAVAILABLE")
            reasons.extend(zones.reasons or ("zone_"+zones.status,))
        elif coverage and not coverage.source_covered:
            status = "UNAVAILABLE"
            reasons.extend(coverage.reasons)
        elif not coverage and ((zones.valid_until_ms is not None
               and zones.valid_until_ms < candle.end_ms)
              or (not zones.clusters and zones.valid_until_ms is None
                  and zones.effective_ms + zones.timeframe_minutes*60_000 < candle.end_ms)):
            status = "STALE"
            reasons.append("zone_frame_validity_elapsed")
        elif zones.available_at_ms > candle.start_ms:
            status = "AMBIGUOUS"
            reasons.append("zone_frame_not_known_at_bar_open")
        source_ok = status == "VALID"
        fresh = {z.cluster_id:z for z in zones.clusters if coverage is None or z.cluster_id in coverage.covered_ids} if source_ok else {}
        source_status = status
        # Drop retired entities as soon as their source stops tracking that identity.
        for key,ep in tuple(self._episodes.items()):
            if key not in fresh and ep.state in _TERMINAL and (source_ok or candle.start_ms >= ep.zone.valid_until_ms):
                del self._episodes[key]
        atr = self._atr.prior(candle.start_ms)
        if atr and (candle.start_ms-atr.end_ms > candle.end_ms-candle.start_ms):
            atr = None
        skip = set()
        for key, ep in tuple(self._episodes.items()):
            if ep.state in _TERMINAL:
                zone = fresh.get(key)
                clear = (zone is not None and (coverage is not None or zone.valid_until_ms >= candle.end_ms) and
                         (candle.high < zone.lower if ep.side=="ABOVE" else candle.low > zone.upper) and
                         _distance(candle.close,zone) >= self.config.rearm_distance_atr*ep.atr.value)
                if ep.rearm_count >= self.config.rearm_bars and zone is not None:
                    del self._episodes[key]
                else:
                    ep.rearm_count = ep.rearm_count+1 if clear else 0
                    skip.add(key)
                continue
            if ep.state in ("BREACHED","SWEEP_CONFIRMED"):
                ep.evidence_id = stable_id(ep.evidence_id, candle.evidence_id)
                self._observe(ep,candle,published,events)
                skip.add(key)
                continue
            incoming = fresh.get(key)
            if (status == "AMBIGUOUS" and zones is not None and zones.status == "valid"
                    and zones.available_at_ms > candle.start_ms and ep.state in {"APPROACHING", "TOUCHED"}
                    and ep.zone.valid_until_ms >= candle.end_ms and any(z.cluster_id == key for z in zones.clusters)):
                # A later refresh of this active identity cannot move its already frozen geometry.
                incoming = ep.zone
            if (incoming is None or incoming.available_at_ms > candle.start_ms or
                    (incoming.valid_until_ms < candle.end_ms if not coverage else
                     ep.state != "TRACKED" and _zone_definition(incoming)!=_zone_definition(ep.zone))):
                self._change(ep,"EXPIRED",candle,published,"source_removed_stale_or_uncertain",events)
                skip.add(key)
                continue
            if ep.state != "TRACKED":
                if coverage:
                    ep.evidence_id = stable_id(ep.evidence_id, ep.coverage_proof, coverage.proof_id)
                    ep.coverage_proof = coverage.proof_id
                ep.evidence_id = stable_id(ep.evidence_id,candle.evidence_id)
                self._observe(ep,candle,published,events)
                skip.add(key)

        # Existing episodes have priority. Admit newcomers by distance then strength then stable identity.
        order = sorted(fresh, key=lambda key: (key not in self._episodes, _distance(candle.open, fresh[key]),
                                               fresh[key].strength_score is None, -(fresh[key].strength_score or 0), key))
        for key in order:
            zone = fresh[key]
            if key in skip:
                continue
            if zone.available_at_ms > candle.start_ms:
                reasons.append("zone_not_known_at_bar_open")
                status = "AMBIGUOUS"
                continue
            if not coverage and zone.valid_until_ms < candle.end_ms:
                reasons.append("zone_expired_within_bar")
                status = "STALE"
                continue
            if atr is None or not atr.value:
                reasons.append("atr_warmup_or_late" if atr is None else "atr_zero")
                status = "WARMUP" if atr is None else "UNAVAILABLE"
                continue
            side = _side(candle.open,zone)
            if side is None:
                reasons.append("opening_reference_inside_zone")
                status = "AMBIGUOUS"
                continue
            ep = self._episodes.get(key)
            if ep is None and len(self._episodes) >= self.config.max_clusters:
                status = "PARTIAL"
                reasons.append("episode_capacity")
                continue
            if ep is None or ep.side != side:
                ep = _Episode(zone,side,stable_id(self.config_hash,self.book.book,key,side,candle.start_ms),atr,candle.open,candle.start_ms)
                self._episodes[key] = ep
            ep.zone, ep.atr = zone,atr
            ep.coverage_proof = coverage.proof_id if coverage else None
            ep.origin_open, ep.origin_bar_ms = candle.open,candle.start_ms
            ep.evidence_id = stable_id(zone.snapshot_id,zone.cluster_version,atr.evidence_id,candle.evidence_id,
                                      *(p.evidence_id for p in self._history))
            self._observe(ep,candle,published,events)
        search_status = status
        if status != "VALID" and any(ep.state == "SWEEP_CONFIRMED" for ep in self._episodes.values()):
            # This confirmed traversal uses its admitted immutable episode. Other zones lack usable inputs.
            reasons.append("confirmed_from_frozen_episode")
            status = "VALID"
        return self._frame(candle,published,status,reasons,events,source_status,search_status)
