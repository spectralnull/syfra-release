"""Causal cluster reactions and paired research on closed Bybit candles."""

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import product


BAR_MS = 15 * 60_000
STRUCTURE_MS = 8 * BAR_MS
ENTRY_WINDOW_MS = 120_000
FUNDING_MAX_AGE_MS = 8 * 3_600_000
FAMILIES = ("rejection", "continuation")
TIMINGS = ("reaction_15m", "pivot_break_2h")
VARIANTS = ("base", "funding", "position_flow", "both")


@dataclass(frozen=True)
class Candle:
    open_ms: int
    available_at_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    evidence_id: str = ""
    minutes: int = 15

    @property
    def end_ms(self):
        return self.open_ms + self.minutes * 60_000


@dataclass(frozen=True)
class Zone:
    id: str
    venue: str
    lower: Decimal
    upper: Decimal
    available_at_ms: int
    valid_until_ms: int
    evidence_id: str = ""


@dataclass(frozen=True)
class Structure:
    end_ms: int
    available_at_ms: int
    close: Decimal
    high_pivot: Decimal | None
    low_pivot: Decimal | None
    direction: str
    evidence_id: str = ""
    valid: bool = True
    high_pivot_id: str = ""
    low_pivot_id: str = ""


@dataclass(frozen=True)
class Quote:
    event_ms: int
    available_at_ms: int
    bid: Decimal
    ask: Decimal
    evidence_id: str = ""


@dataclass(frozen=True)
class Observation:
    effective_ms: int
    available_at_ms: int
    value: Decimal
    evidence_id: str = ""


@dataclass(frozen=True)
class Candidate:
    family: str
    timing: str
    side: str
    zone: Zone
    touch: Candle
    frozen_structure: Structure
    reaction: Candle
    context: Structure
    authorized_at_ms: int
    available_at_ms: int

    @property
    def pivot(self):
        return self.frozen_structure.high_pivot if self.side == "long" else self.frozen_structure.low_pivot

    @property
    def age_bars(self):
        return (self.authorized_at_ms - self.touch.open_ms) // BAR_MS

    @property
    def expires_at_ms(self):
        return self.authorized_at_ms + ENTRY_WINDOW_MS

    @property
    def identity(self):
        return (self.zone.venue, self.zone.id, self.touch.open_ms, self.family, self.side, self.timing)


@dataclass(frozen=True)
class ReactionAnalysis:
    candidates: tuple[Candidate, ...]
    coverage: dict[str, int]


@dataclass
class Touch:
    zone: Zone
    candle: Candle
    structure: Structure
    available_at_ms: int
    previous_side: str | None = None
    completed: set = field(default_factory=set)


def structures_from_candles(symbol, tick_size, candles):
    """Build the native MSS snapshots under the active dated Bybit catalog."""
    from .alg_runtime import link_quantinsight
    link_quantinsight()
    from quantinsight.structure_flow import MSSConfig, MSSDetector, book_for
    from quantinsight.structure_flow.common import Candle as NativeCandle

    book = book_for("bybit", symbol)
    detector = MSSDetector(book, 120, MSSConfig(tick_size))
    structures = []
    for candle in sorted(candles, key=lambda value: value.open_ms):
        if candle.minutes != 120:
            raise ValueError("The structure detector requires native 2h Bybit candles.")
        frame = detector.push(NativeCandle(book, 120, "LAST", candle.open_ms, candle.end_ms,
                                          candle.open, candle.high, candle.low, candle.close,
                                          candle.available_at_ms, candle.available_at_ms,
                                          candle.evidence_id or f"bybit:{symbol}:2h:{candle.open_ms}"))
        high = frame.features.get("swing_high") or {}
        low = frame.features.get("swing_low") or {}
        structures.append(Structure(candle.end_ms, frame.available_at_ms, candle.close,
                                    Decimal(str(high["price"])) if high else None,
                                    Decimal(str(low["price"])) if low else None,
                                    frame.features["structure_direction"], frame.revision,
                                    frame.status == "VALID", high.get("revision", ""), low.get("revision", "")))
    return tuple(structures)


def structure_at(structures, end_ms, available_by):
    return next((frame for frame in reversed(structures.get(end_ms, ()))
                 if frame.available_at_ms <= available_by), None)


def structure_ready(structures, end_ms, ready, deadline):
    known = structure_at(structures, end_ms, ready)
    if known and known.valid:
        return known
    return next((frame for frame in structures.get(end_ms, ())
                 if ready < frame.available_at_ms < deadline and frame.valid), None)


def authorize(touch, reaction, family, side, structures, max_age_bars, coverage):
    authorization_limit = touch.candle.open_ms + max_age_bars * BAR_MS
    clock = reaction.end_ms
    deadline = clock + ENTRY_WINDOW_MS
    context = structure_ready(structures, clock // STRUCTURE_MS * STRUCTURE_MS, touch.available_at_ms, deadline)
    if context:
        ready = max(touch.available_at_ms, context.available_at_ms)
        if ready < deadline:
            yield Candidate(family, TIMINGS[0], side, touch.zone, touch.candle, touch.structure,
                            reaction, context, clock, ready)
        else:
            coverage["late_reaction"] += 1
    else:
        coverage["missing_reaction_context"] += 1

    pivot = touch.structure.high_pivot if side == "long" else touch.structure.low_pivot
    sign = 1 if side == "long" else -1
    for auth in range((clock // STRUCTURE_MS + 1) * STRUCTURE_MS, authorization_limit + 1, STRUCTURE_MS):
        deadline = auth + ENTRY_WINDOW_MS
        current = structure_ready(structures, auth, touch.available_at_ms, deadline)
        previous = structure_ready(structures, auth - STRUCTURE_MS,
                                   current.available_at_ms if current else auth, deadline)
        if not previous or not current:
            coverage["missing_confirmation_context"] += 1
            return
        if sign * (previous.close - pivot) <= 0 < sign * (current.close - pivot):
            ready = max(touch.available_at_ms, previous.available_at_ms, current.available_at_ms)
            if ready < deadline:
                yield Candidate(family, TIMINGS[1], side, touch.zone, touch.candle, touch.structure,
                                reaction, current, auth, ready)
            else:
                coverage["late_confirmation"] += 1
            return
    coverage["no_pivot_break"] += 1


def evaluate_reactions(candles, zones, structures, *, max_age_bars):
    if type(max_age_bars) is not int or max_age_bars <= 0:
        raise ValueError("Declare a positive maximum lifetime in 15m candles.")
    candles = sorted(candles, key=lambda candle: candle.open_ms)
    publications = iter(sorted(zones, key=lambda zone: (zone.available_at_ms, zone.venue, zone.id)))
    publication = next(publications, None)
    frames = defaultdict(list)
    for frame in sorted(structures, key=lambda value: (value.end_ms, value.available_at_ms)):
        if frame.end_ms % STRUCTURE_MS or frame.available_at_ms < frame.end_ms:
            raise ValueError("Structure frames require an aligned, closed 2h candle.")
        frames[frame.end_ms].append(frame)

    candidates, touched, active, tracked = [], set(), {}, {}
    coverage = Counter(candles=len(candles))
    previous = None
    for candle in candles:
        if (candle.minutes != 15 or candle.open_ms % BAR_MS or candle.available_at_ms < candle.end_ms
                or not 0 < candle.low <= min(candle.open, candle.close) <= max(candle.open, candle.close) <= candle.high
                or (previous is not None and candle.open_ms < previous.end_ms)):
            raise ValueError("Reaction evaluation requires unique closed 15m Bybit candles.")
        gap = previous is not None and candle.open_ms > previous.end_ms
        while publication is not None and publication.available_at_ms <= candle.open_ms:
            if not 0 < publication.lower <= publication.upper or publication.valid_until_ms <= publication.available_at_ms:
                raise ValueError("Invalid heatmap zone bounds or publication clock.")
            key = publication.venue, publication.id
            missing_prefix = previous is None and publication.available_at_ms < candle.open_ms
            published_during_touch = (previous is not None and previous.open_ms < publication.available_at_ms < previous.end_ms
                                      and previous.low <= publication.upper and previous.high >= publication.lower)
            within_gap = gap and publication.available_at_ms < candle.open_ms and publication.valid_until_ms > previous.end_ms
            if key not in touched and (missing_prefix or published_during_touch or within_gap):
                touched.add(key)
                coverage["unobserved_first_touch"] += 1
            if key not in touched:
                active[key] = publication
            publication = next(publications, None)
        if gap:
            coverage["missing_candles"] += (candle.open_ms - previous.end_ms) // BAR_MS
            unobserved = {key for key, zone in active.items()
                          if zone.available_at_ms < candle.open_ms and zone.valid_until_ms > previous.end_ms}
            coverage["unobserved_first_touch"] += len(unobserved - touched)
            touched.update(unobserved)
            tracked.clear()
        previous = candle

        for key, zone in list(active.items()):
            if key in touched or zone.valid_until_ms <= candle.open_ms:
                del active[key]
                continue
            if candle.low > zone.upper or candle.high < zone.lower:
                continue
            # If the feature expires mid-bar, OHLC cannot prove when its touch occurred.
            touched.add(key)
            del active[key]
            coverage["touches"] += 1
            if zone.valid_until_ms < candle.end_ms:
                coverage["touch_after_possible_expiration"] += 1
                continue
            context_end = candle.open_ms // STRUCTURE_MS * STRUCTURE_MS
            structure = structure_at(frames, context_end, candle.open_ms)
            if not structure or not structure.valid:
                coverage["missing_touch_structure"] += 1
                continue
            tracked[key] = Touch(zone, candle, structure, candle.available_at_ms)

        for key, touch in list(tracked.items()):
            if candle.end_ms > touch.candle.open_ms + max_age_bars * BAR_MS:
                del tracked[key]
                continue
            touch.available_at_ms = max(touch.available_at_ms, candle.available_at_ms)
            zone = touch.zone
            side = "long" if candle.close > zone.upper else "short" if candle.close < zone.lower else None
            if not side:
                touch.previous_side = None
                continue
            rejection = candle.low < zone.lower if side == "long" else candle.high > zone.upper
            continuation = touch.previous_side == side
            touch.previous_side = side
            for family, matched in zip(FAMILIES, (rejection, continuation)):
                if not matched or (family, side) in touch.completed:
                    continue
                touch.completed.add((family, side))
                coverage[f"{family}_reactions"] += 1
                pivot = touch.structure.high_pivot if side == "long" else touch.structure.low_pivot
                if pivot is None:
                    coverage["missing_touch_pivot"] += 1
                    continue
                candidates.extend(authorize(touch, candle, family, side, frames, max_age_bars, coverage))
    candidates.sort(key=lambda row: (row.authorized_at_ms, row.identity))
    return ReactionAnalysis(tuple(candidates), dict(coverage))


@dataclass(frozen=True)
class Admission:
    candidate: Candidate
    quote: Quote | None
    spread_bps: Decimal | None
    funding: Observation | None
    position_flow: Observation | None
    status: str

    @property
    def paired(self):
        return self.status == "eligible" and self.funding is not None and self.position_flow is not None


def observation_at(observations, times, authorized, ready, expires, *, max_age_ms):
    first = bisect_left(times, authorized - max_age_ms)
    end = bisect_right(times, authorized)
    pending = None
    for index in range(end - 1, first - 1, -1):
        item = observations[index]
        if item.effective_ms <= item.available_at_ms <= ready:
            return item
        if ready < item.available_at_ms < expires and (pending is None or item.available_at_ms < pending.available_at_ms):
            pending = item
    return pending


def execution_evidence(candidates, quotes, funding, position_flow, *, max_spread_bps=15):
    """Find the same observed admission quote for all four filter variants."""
    quotes = sorted(quotes, key=lambda quote: (quote.available_at_ms, quote.event_ms))
    quote_times = tuple(quote.available_at_ms for quote in quotes)
    funding = sorted(funding, key=lambda item: (item.effective_ms, item.available_at_ms))
    funding_times = tuple(item.effective_ms for item in funding)
    position_flow = sorted(position_flow, key=lambda item: (item.effective_ms, item.available_at_ms))
    flow_times = tuple(item.effective_ms for item in position_flow)
    rows = []
    for candidate in candidates:
        clock, expires = candidate.authorized_at_ms, candidate.expires_at_ms
        flow = observation_at(position_flow, flow_times, clock, candidate.available_at_ms, expires, max_age_ms=0)
        ready = max(candidate.available_at_ms, flow.available_at_ms if flow else 0)
        rate = observation_at(funding, funding_times, clock, ready, expires, max_age_ms=FUNDING_MAX_AGE_MS)
        ready = max(ready, rate.available_at_ms if rate else 0)
        start, end = bisect_left(quote_times, ready), bisect_left(quote_times, expires)
        quote = next((quotes[index] for index in range(start, end)
                      if ready <= quotes[index].event_ms <= quotes[index].available_at_ms
                      and 0 < quotes[index].bid <= quotes[index].ask), None)
        spread = None if quote is None else (quote.ask - quote.bid) * 20_000 / (quote.ask + quote.bid)
        status = "missing_bbo" if quote is None else "spread_exceeds_limit" if spread > max_spread_bps else "eligible"
        rows.append(Admission(candidate, quote, spread, rate, flow, status))
    return tuple(rows)


@dataclass(frozen=True)
class Comparison:
    family: str
    timing: str
    variant: str
    max_age_bars: int | None
    funding_threshold: Decimal | None
    flow_threshold: Decimal | None
    training_score: Decimal | None
    oos_score: Decimal | None
    entries: tuple[Admission, ...]


def filter_rows(rows, age, rate=None, flow=None):
    selected = []
    for row in rows:
        if row.candidate.age_bars > age:
            continue
        side = 1 if row.candidate.side == "long" else -1
        if rate is not None and -side * row.funding.value < rate:
            continue
        if flow is not None and side * row.position_flow.value < flow:
            continue
        selected.append(row)
    return tuple(selected)


def compare_variants(rows, *, oos_start_ms, oos_end_ms, training_start_ms, max_age_grid,
                     funding_grid, flow_grid, score, variants=VARIANTS, cohort=None):
    """Freeze one lifetime per family/timing, then tune filters on the paired training cut.

    score(entries, start_ms, end_ms) must settle outcomes only within the supplied window.
    It returns None when the sample cannot be scored. Funding thresholds use the favorable
    settled rate (positive receives), Flow uses aligned aggressive imbalance in percentage points.
    An alternate cohort can define another measure while sharing cuts across its variants.
    """
    if not training_start_ms < oos_start_ms < oos_end_ms:
        raise ValueError("Training and OOS require separate chronological windows.")
    ages = sorted(set(max_age_grid))
    rates, flows = sorted(set(funding_grid)), sorted(set(flow_grid))
    variants = tuple(variants)
    if not variants or len(set(variants)) != len(variants) or not set(variants) <= set(VARIANTS):
        raise ValueError("Select distinct supported comparison variants.")
    needs_rate = any(variant in ("funding", "both") for variant in variants)
    needs_flow = any(variant in ("position_flow", "both") for variant in variants)
    if (not ages or any(type(age) is not int or age <= 0 for age in ages)
            or (needs_rate and not rates) or (needs_flow and not flows)):
        raise ValueError("Declare nonempty training grids for lifetime and the selected filters.")

    eligible = defaultdict(list)
    for row in rows:
        if not (row.paired if cohort is None else cohort(row)):
            continue
        if (needs_rate and row.funding is None) or (needs_flow and row.position_flow is None):
            continue
        candidate = row.candidate
        eligible[candidate.family, candidate.timing].append(row)

    fitted = []
    for family, timing in product(FAMILIES, TIMINGS):
        training, oos = [], []
        for row in eligible.get((family, timing), ()):
            candidate = row.candidate
            if training_start_ms <= candidate.touch.open_ms and candidate.authorized_at_ms < oos_start_ms:
                training.append(row)
            elif oos_start_ms <= candidate.touch.open_ms and candidate.authorized_at_ms < oos_end_ms:
                oos.append(row)

        def training_value(age, rate=None, flow=None):
            selected = filter_rows(training, age, rate, flow)
            return score(selected, training_start_ms, oos_start_ms) if selected else None

        age_fits = [(age, training_value(age)) for age in ages]
        supported = [(age, value) for age, value in age_fits if value is not None]
        age, base_score = max(supported, key=lambda item: (item[1], -item[0])) if supported else (None, None)
        for variant in variants:
            if age is None:
                fitted.append((family, timing, variant, None, None, None, None, oos))
                continue
            rate_grid = rates if variant in ("funding", "both") else [None]
            flow_grid = flows if variant in ("position_flow", "both") else [None]
            if variant == "base":
                fits = [(None, None, base_score)]
            else:
                fits = [(rate, flow, training_value(age, rate, flow)) for rate, flow in product(rate_grid, flow_grid)]
                fits = [fit for fit in fits if fit[2] is not None]
            if not fits:
                fitted.append((family, timing, variant, age, None, None, None, oos))
                continue
            rate, flow, training_score = max(fits, key=lambda fit: fit[2])
            fitted.append((family, timing, variant, age, rate, flow, training_score, oos))

    results = []
    for family, timing, variant, age, rate, flow, training_score, oos in fitted:
        entries = filter_rows(oos, age, rate, flow) if training_score is not None else ()
        oos_score = score(entries, oos_start_ms, oos_end_ms) if entries else None
        results.append(Comparison(family, timing, variant, age, rate, flow, training_score, oos_score, entries))
    return tuple(results)
