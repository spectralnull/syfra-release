"""Causal schedules and bar clocks, in UTC milliseconds, for stock perpetuals."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from .bybit_universe import _clock


def _state(listing, stamp, known):
    if stamp < listing["regularFromMs"]:
        return "outside_regular_period"
    if listing["validUntilMs"] is not None and stamp >= listing["validUntilMs"]:
        return "expired"
    for event in listing["events"]:
        if (event["publishedAtMs"] <= known
                and event["effectiveAtMs"] <= stamp < event.get("suspendedUntilMs", 0)):
            return "suspended"
    calendar = listing["calendar"]
    if calendar["publishedAtMs"] > known or calendar["mode"] == "unknown":
        return "unknown"
    if calendar.get("statusAtMs", stamp + 1) <= stamp and calendar.get("marketStatus") != "open":
        if calendar.get("marketStatus") != "close":
            return "unknown"
        # A contradictory open interval cannot override an observed closure.
        if not any(calendar["statusAtMs"] < w["startMs"] <= stamp and w["state"] == "open"
                   for w in calendar["windows"]):
            return "closed"
    result = "open" if calendar["mode"] == "continuous" else "unknown" if calendar.get("bounded") else "closed"
    for window in calendar["windows"]:
        if (window.get("publishedAtMs", calendar["publishedAtMs"]) <= known and
                window["startMs"] <= stamp < window["endMs"]):
            result = window["state"]
            if result != "open":
                return result
    return result


def session_at(listing, at_ms):
    """Calendar state only. Opening/closing permissions and account policy are independent."""
    now = _clock(at_ms)
    state = _state(listing, now, now)
    next_open = None
    if state != "open":
        calendar = listing["calendar"]
        candidates = {listing["regularFromMs"]}
        for row in calendar["windows"]:
            if row.get("publishedAtMs", calendar["publishedAtMs"]) <= now:
                candidates.update((row["startMs"], row["endMs"]))
        candidates.update(e["suspendedUntilMs"] for e in listing["events"]
                          if "suspendedUntilMs" in e and e["publishedAtMs"] <= now)
        next_open = next((t for t in sorted(candidates) if t > now and _state(listing, t, now) == "open"), None)
    return dict(state=state if state in ("open", "unknown") else "closed", reason=state, nextOpenMs=next_open)


def _same_listing(listing, record):
    return all(str(record.get(k, listing[k])) == str(listing[k])
               for k in ("exchange", "environment", "product", "symbol", "listingId"))


def _bar_clock(listing, bars, interval, as_of):
    valid, rejected = {}, set()
    for item in bars:
        bar = dict(openMs=item) if type(item) is int else item
        start = _clock(bar["openMs"])
        close = start + interval
        available = _clock(bar.get("availableAtMs", close))
        if available > as_of or close > as_of:
            continue
        if (not _same_listing(listing, bar) or bar.get("closed", True) is not True
                or bar.get("priceType", "LAST") != "LAST" or available < close or start % interval
                or bar.get("closeMs", close) not in (close, close-1)):
            rejected.add(start)
            continue
        if start in valid and valid[start] != bar:
            rejected.add(start)
        valid[start] = bar
    return valid, rejected


def coverage(listing, bars, start_ms, end_ms, interval_ms, *, warmup=0, as_of_ms=None):
    """Check a [start,end) grid of closed LAST bars; never pad a pause.

    Integers are already verified open times scoped to this listing. Mapping rows
    can carry the native identity, priceType, closed flag and actual availability.
    Split boundaries do not rewrite pre-event prices. Only explicitly verified,
    already adjusted homogeneous series may share the same warmup.
    """
    if not _clock(interval_ms) or _clock(end_ms) <= _clock(start_ms) or type(warmup) is not int or warmup < 0:
        raise ValueError("invalid_coverage_window")
    cut = _clock(as_of_ms if as_of_ms is not None else end_ms)
    usable, rejected = _bar_clock(listing, bars, interval_ms, cut)
    gaps, unknown, segments, accepted = [], [], [], []
    reset, was_open, sessions, expected = True, False, 0, 0
    since = listing["regularFromMs"]
    end = min(cut, end_ms, listing["validUntilMs"] or end_ms)
    first = -(-max(start_ms, since) // interval_ms) * interval_ms
    actions = [e for e in listing["events"] if e["publishedAtMs"] <= cut
               and not (e.get("continuity") is True and e.get("treatment") in ("venue_adjusted", "unchanged"))]
    boundaries = sorted({max(e["effectiveAtMs"], e["publishedAtMs"]) for e in actions})
    calendar = listing["calendar"]
    windows = calendar["windows"]
    resets = []
    for stamp in range(first, end - interval_ms + 1, interval_ms):
        close = stamp + interval_ms
        state = _state(listing, stamp, stamp)
        if state == "open":
            # A partial session or suspension does not make a complete candle.
            state = _state(listing, close-1, close-1)
            if state == "open" and any(stamp < w["startMs"] < close and w["state"] != "open"
                                        and w.get("publishedAtMs", calendar["publishedAtMs"]) < close for w in windows):
                state = "closed"
            if state == "open" and stamp < calendar.get("archivedUntilMs", 0):
                # Even a sub-bar hole in archived evidence must remain unknown.
                for window in windows:
                    boundary = window["endMs"]
                    if stamp < boundary < close:
                        state = _state(listing, boundary, boundary)
                        if state != "open":
                            break
            if state == "open" and any(stamp < t < close for t in boundaries):
                state = "corporate_action"
        if state != "open":
            if state == "unknown":
                unknown.append(stamp)
                reset = True
            was_open = False
            continue
        if not was_open:
            sessions += 1
        was_open = True
        expected += 1
        if stamp not in usable or stamp in rejected:
            gaps.append(stamp)
            reset = True
            continue
        if accepted and any(accepted[-1] < t <= stamp for t in boundaries):
            reset = True
            resets.append(stamp)
        if reset:
            segments.append([])
            reset = False
        segments[-1].append(stamp)
        accepted.append(stamp)
    lost = sum(min(warmup, len(s)) for s in segments)
    if unknown:
        status = "unknown_session"
    elif since > start_ms or end < end_ms:
        status = "insufficient_sample"
    elif expected == 0:
        status = "closed"
    elif gaps:
        status = "gap"
    else:
        status = "insufficient_sample" if len(accepted) <= lost else "ok"
    return dict(status=status, daysRequested=(end_ms-start_ms)/86_400_000,
                regularFromMs=since, regularUntilMs=listing["validUntilMs"],
                availableStartMs=accepted[0] if accepted else None, sessions=sessions, expectedBars=expected,
                validBars=len(accepted), validOpenMs=accepted, gapOpenMs=gaps, unknownOpenMs=unknown,
                rejectedOpenMs=sorted(t for t in rejected if start_ms <= t < end), segments=segments,
                warmup=warmup, warmupBars=lost, resetOpenMs=resets, usableBars=len(accepted)-lost)


def timed_exit(listing, destination, bars, entry_ms, count, prices, *, as_of_ms, interval_ms=900_000):
    """Count complete source bars then find the first available, permitted destination price.

    Price observations use atMs, price and optional availableAtMs. No fill or
    submission is inferred. A gap or an unverified event requires reconciliation.
    """
    start, cut = _clock(entry_ms), _clock(as_of_ms)
    if type(count) is not int or count <= 0 or start > cut or not _clock(interval_ms):
        raise ValueError("invalid_exit_clock")
    from .stock_perpetuals import _equivalent
    if destination["underlyingId"] != listing["underlyingId"] or _equivalent(listing, [destination]):
        raise ValueError("unverified_destination")
    if start < listing["regularFromMs"]:
        return dict(state="unverified", bars=0, dueMs=None)
    if start == cut:
        return dict(state="holding", bars=0, dueMs=None)
    bars = list(bars)
    report = coverage(listing, bars, start, cut, interval_ms, as_of_ms=cut)
    valid, _ = _bar_clock(listing, bars, interval_ms, cut)
    opens = report["validOpenMs"][:count]
    ready = len(opens) == count
    due = max(max(t + interval_ms, valid[t].get("availableAtMs", 0)) for t in opens) if ready else None
    if any(t < (due or cut) for key in ("gapOpenMs", "unknownOpenMs", "resetOpenMs") for t in report[key]):
        return dict(state="unverified", bars=len(opens), dueMs=None)
    if not ready:
        return dict(state="holding", bars=len(opens), dueMs=None)
    for row in sorted(prices, key=lambda r: r.get("availableAtMs", r["atMs"])):
        observed = _clock(row["atMs"])
        t = _clock(row.get("availableAtMs", observed))
        if (not due <= observed <= t <= cut or not _same_listing(destination, row)
                or row.get("canClose", destination["canClose"]) is not True
                or _state(destination, observed, observed) != "open" or _state(destination, t, t) != "open"):
            continue
        try:
            price = Decimal(str(row["price"]))
        except (InvalidOperation, KeyError):
            continue
        if price.is_finite() and price > 0:
            return dict(state="ready", bars=count, dueMs=due, executableAtMs=t, price=str(price))
    return dict(state="pending", bars=count, dueMs=due, session=session_at(destination, cut))
