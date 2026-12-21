"""BingX source adapter. All ledgers, strategy rules and selection stay in the installed engine."""
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
import gzip
import json
from pathlib import Path


STEP = 900_000


class SignalCatalog:
    """Use the frozen book for a signal, with a fresh exchange check at decision time."""

    def __init__(self, root, spec):
        from quantinsight.market_data.tradfi_perpetuals import PerpetualSnapshot
        campaign = spec["campaign_id"]
        if not campaign.startswith("bingx-") or Path(campaign).name != campaign:
            raise ValueError("bingx_campaign_path_mismatch")
        with gzip.open(root / "campaigns" / campaign / "catalog.json.gz", "rt", encoding="utf-8") as stream:
            self.pinned = PerpetualSnapshot.from_dict(json.load(stream))
        self.current = None

    def refresh(self, current, listing, expected):
        from .stock_universe import compatible_revision
        member = self.pinned.contract_at(expected["symbol"], decision_at_ms=self.pinned.available_at_ms,
                                         max_age_ms=86_400_000)
        if member.stock_revision != expected["revision"] or not compatible_revision(expected, listing):
            raise ValueError("bingx_signal_listing_changed")
        self.current = current

    def contract_at(self, symbol, *, decision_at_ms, max_age_ms):
        self.current.contract_at(symbol, decision_at_ms=decision_at_ms, max_age_ms=max_age_ms)
        return self.pinned.contract_at(symbol, decision_at_ms=self.pinned.available_at_ms, max_age_ms=max_age_ms)

    def activate(self, decision_at_ms, *, max_age_ms):
        self.current.members_at(decision_at_ms, max_age_ms=max_age_ms)
        return self.pinned.activate(self.pinned.available_at_ms, max_age_ms=max_age_ms)


@contextmanager
def overrides(module, **values):
    """Bind native callbacks for one synchronous controller, restoring even on failure."""
    original = {name: getattr(module, name) for name in values}
    try:
        for name, value in values.items():
            setattr(module, name, value)
        yield
    finally:
        for name, value in original.items():
            setattr(module, name, value)


def sweep_context(listing):
    import sweep_v6

    def identity(symbol, opened, side):
        if symbol != listing["symbol"]:
            raise ValueError("bingx_sweep_identity_mismatch")
        return f"bingx:LAST:{symbol}:15m:{opened}:{side}:{listing['revision']}"

    # Never apply Bybit's dated tick exceptions to a symbol on another book.
    return overrides(sweep_v6, event_key=identity, event_tick=lambda symbol, opened, tick: tick)


def native_context():
    """Keep the installed producer's event IDs tied to its actual exchange."""
    import occ_signal

    def context(symbol):
        from quantinsight.exchange_types import Exchange, ExchangeProduct
        from quantinsight.market_data.models import InstrumentIdentity
        from quantinsight.strategies import StrategyMarketContext
        return StrategyMarketContext(instrument=InstrumentIdentity(
            exchange=Exchange.BINGX, product=ExchangeProduct.PERPETUALS, symbol=symbol), timeframe="15m")

    return overrides(occ_signal, context=context)


def validate(raw, listing, start, end):
    if (listing["exchange"] != "bingx" or any(raw[k] != listing[k]
            for k in ("exchange", "environment", "symbol", "listingId", "revision"))
            or (raw["startMs"], raw["endMs"]) != (start, end)
            or not start < end <= raw["receivedAtMs"]):
        raise ValueError("bingx_history_identity_or_clock_mismatch")
    for key in ("last", "mark"):
        if key not in raw:
            continue
        seen = set()
        for row in raw[key]:
            opened = row[0]
            o, h, low, c = map(Decimal, row[1:5])
            if (type(opened) is not int or opened in seen or opened % STEP or not start <= opened < end
                    or not all(v.is_finite() for v in (o,h,low,c))
                    or not 0 < low <= min(o,c) <= max(o,c) <= h):
                raise ValueError("bingx_invalid_" + key)
            if key == "last" and (not Decimal(row[5]).is_finite() or Decimal(row[5]) < 0):
                raise ValueError("bingx_invalid_last_volume")
            seen.add(opened)
    seen = set()
    for r in raw.get("funding", ()):
        due = r["fundingRateTimestamp"]
        if (r["symbol"] != raw["symbol"] or type(due) is not int or due in seen
                or not start <= due < end or not Decimal(r["fundingRate"]).is_finite()):
            raise ValueError("bingx_invalid_funding")
        seen.add(due)


def history(folder, listing, first, end):
    from market import load, save
    from . import stock_bingx

    path = folder / "public_data" / (listing["symbol"] + ".json.gz")
    if path.exists():
        raw = load(path)
    else:
        raw = stock_bingx.capture(listing, first, end)
        validate(raw, listing, first, end)
        save(path, raw)
    validate(raw, listing, first, end)
    return raw


def closed_rows(raw):
    from quantinsight.market_data.tradfi_perpetuals import normalize_bingx_kline_rows

    return normalize_bingx_kline_rows(raw["symbol"], raw["last"], requested_at_ms=raw["endMs"],
                                      received_at_ms=raw["receivedAtMs"])


def tape(raw, first, end):
    return {key: {r[0]: tuple(map(Decimal, r[1:5])) for r in raw[key] if first <= r[0] < end}
            for key in ("last", "mark")}


def markets(raw, first, begin, end):
    def prices(key):
        return {r[0]: (Decimal(r[1]), Decimal(r[4])) for r in raw[key] if first <= r[0] < end}

    return (prices("last"), prices("mark"), {r["fundingRateTimestamp"]: Decimal(r["fundingRate"])
            for r in raw["funding"] if begin <= r["fundingRateTimestamp"] < end})


def signals(symbol, rows, tick, start, cut, window, *, observe=False):
    """Supply native LAST candles to the same closed-tape detector.

    The upstream projection requires Bybit quote turnover, which BingX does
    not supply. No empty volume or substitute exchange is injected.
    """
    from factory.v6_signals import ClosedTape, PivotClusterSource, SweepConfig, SweepDetector
    from quantinsight.structure_flow.common import book_for, canonical_hash
    from quantinsight.structure_flow.feeds import candle_from_ohlcv
    from strategy_rules import evaluate_pair
    from sweep_v6 import SIDES, project

    class Tape(ClosedTape):
        def __init__(self):
            self.book = book_for("bingx", symbol)
            self.pivots = PivotClusterSource(self.book, 15, "LAST", swing_length=20)
            self.detector = SweepDetector(self.book, 15, SweepConfig(tick))

    stream = Tape()
    memory = None
    if observe:
        from sweep_memory import Memory
        memory = Memory(stream.book, tick)
    stats = {s: dict(eligible=0, reasons=Counter(), source_bars=Counter(), **{"pass": 0}) for s in SIDES}
    events, unavailable, previous = [], [], None
    for row in rows:
        source = candle_from_ohlcv(row, available_at_ms=cut, clock_kind="reconciled")
        opened, end = source.start_ms, source.end_ms
        raw = [row.raw_payload[k] for k in ("time", "open", "high", "low", "close", "volume")]
        if (source.book != stream.book or not row.closed or end-opened != STEP
                or not end <= row.source_metadata.metadata["response_time_ms"] <= source.received_at_ms <= cut
                or (previous is not None and opened != previous)
                or tuple(map(Decimal, raw[1:6])) != (row.open, row.high, row.low, row.close, row.volume)):
            raise ValueError("bingx_invalid_or_nonconsecutive_last")
        previous = end
        candle = replace(source, received_at_ms=end, available_at_ms=end, source_event_ms=None,
                         clock_kind="simulated", source_id=f"{source.source_id}|receipt_ms={source.received_at_ms}|raw={canonical_hash(raw)}")
        stream.push(candle)
        if memory is not None:
            memory.push(candle)
        if opened < start:
            continue
        pair = evaluate_pair(stream, end_ms=end, decision_ms=end, close=row.close, perspective="reconciled",
                             entry_window_seconds=window)
        projected = project(pair, symbol=symbol, opened=opened, ohlc=raw[1:5], tick=tick,
                            events=stream.frame.events, memory=memory)
        for side, decision in projected.items():
            info = stats[side]
            info["source_bars"][decision.features["zone_source"]] += 1
            info["pass"] += int(decision.outcome == "PASS")
            info["eligible"] += int(decision.outcome != "UNAVAILABLE")
            info["reasons"].update(decision.reasons)
            if decision.outcome == "UNAVAILABLE":
                unavailable.append((opened, side, decision.reasons, pair[side].outcome, pair[side].reasons))
            if decision.features["wick_clusters"] or any(e.kind == "SWEEP_CONFIRMED" for e in stream.frame.events):
                events.append(dict(**decision.features["sweep_v6"], decision_id=decision.decision_id,
                                   available_at_ms=decision.available_at_ms, valid_until_ms=decision.valid_until_ms,
                                   evidence_ids=decision.evidence_ids, raw_ohlc=raw[1:5],
                                   received_ms=source.received_at_ms))
    return dict(events=events, unavailable=unavailable, coverage=stats)


def native(state, symbol, profile, folder, raw):
    """Reuse train, freeze, independent OOS and declared native exit policies."""
    from factory import occ_mining
    from occ_signal import candle_frame
    from parametric import digest
    import roi_replay
    from quantinsight.market_data.tradfi_perpetuals import PerpetualSnapshot

    def capture(root, contract, first, end):
        if (root, contract, first, end) != (folder, symbol, raw["startMs"], raw["endMs"]):
            raise ValueError("bingx_wrong_mining_contract")
        return dict(raw, from_ms=first, to_ms=end)

    def view(data, contract, first, begin, end):
        if contract != symbol or not raw["startMs"] <= first <= begin < end <= raw["endMs"]:
            raise ValueError("bingx_wrong_mining_window")
        rows = sorted((r for r in data["last"] if first <= r[0] < end), key=lambda r: r[0])
        frame = candle_frame(rows, first, end, data["receivedAtMs"])
        prices, marks, rates = markets(data, first, begin, end)
        if set(prices) != set(marks):
            raise ValueError("bingx_incomplete_mark")
        regimes = occ_mining.funding_clock(rates, begin, end)
        digest_data = digest([data["revision"], rows, sorted((t,str(x),str(y)) for t,(x,y) in marks.items()),
                              sorted((t,str(x)) for t,x in rates.items())])
        return frame, (prices, marks, rates, None), digest_data, regimes

    def inputs(root, contract, first, end, data, params):
        capture(root, contract, first, end)
        return tape(data, first, end), STEP, {}

    with (native_context(),
          overrides(occ_mining, capture=capture, market_view=view, BybitUniverseSnapshot=PerpetualSnapshot),
          overrides(roi_replay, inputs=inputs)):
        if "mining" not in profile["research_profile"]:
            return _declared_points(profile, symbol, folder, raw, view)
        return occ_mining.evaluate_symbol(state, symbol, profile, folder)


def _declared_points(profile, symbol, folder, raw, view):
    """An explicit grid has no formation or freeze. Preserve the declared Paper point."""
    from factory import occ_mining
    from market import DAY, load, save
    from parametric import contract_for, grid
    from position_producers import factory
    from quantinsight.market_data.tradfi_perpetuals import PerpetualSnapshot

    research = profile["research_profile"]
    if factory(research["preset"]).prepare_model(research) != profile["model"]:
        raise ValueError("bingx_native_model_changed")
    anchor, end = profile["history_start_ms"], profile["history_end_ms"]
    start = end - profile["oos_days"] * DAY
    snapshot = PerpetualSnapshot.from_dict(load(folder / "catalog.json.gz"))
    spec = snapshot.contract_at(symbol, decision_at_ms=snapshot.available_at_ms, max_age_ms=DAY)
    params = research["strategyParameters"]
    paper_point = {k: v[0] if isinstance(v, list) else v for k, v in params.items()}
    points = grid(contract_for(research), params)
    if paper_point not in points:
        raise ValueError("bingx_explicit_position_policy_point_required")
    # Same callback as the post-selection OOS replay. No parameter retuning,
    # stress defaults or extra backtest on the candidate chosen for Paper.
    data = view(raw, symbol, anchor, start, end)
    if "exitPolicy" in research:
        research = dict(research, _exit_tape=(tape(raw, anchor, end), STEP, {}))
    common = dict(campaign=profile["campaign_id"], anchor=anchor, final=[start,end], criteria={})
    candidates, ledgers = [], {}
    for point in sorted(points, key=lambda p: p != paper_point):
        row, ledger = occ_mining.final_row(point, data, spec, research, dict(common, paper=point == paper_point),
                                          profile, symbol, None, folder, raw)
        ledgers[row["strategy_id"]] = ledger
        candidates.append(row)
    coverage = dict(warmup_bars=profile["warmup_bars"], oos_bars=(end-start)//STEP)
    save(folder / "evidence" / (symbol + ".json.gz"), dict(
        campaign_id=profile["campaign_id"], model=profile["model"], history_coverage=coverage,
        history_sha256=candidates[0]["history_sha256"], series_sha256=candidates[0]["series_sha256"],
        accounting=ledgers))
    return dict(symbol=symbol, status="evaluated", bars=len(raw["last"]), coverage=coverage,
                strategies=candidates)


def factory_seed(listing, path, expected_hash, symbol, anchor, cut):
    with path.open("rb") as handle:
        if sha256(handle.read()).hexdigest() != expected_hash or symbol != listing["symbol"]:
            raise ValueError("bingx_native_history_digest_mismatch")
        handle.seek(0)
        with gzip.open(handle, "rt", encoding="utf-8") as stream:
            raw = json.load(stream)
    validate(raw, listing, anchor, cut)
    return sorted(raw["last"], key=lambda r: r[0]), raw["receivedAtMs"]


def observed_last(listing, end, count):
    from . import stock_bingx
    start = end - count * STEP
    raw = stock_bingx.capture(listing, start, end, last_only=True)
    validate(raw, listing, start, end)
    if len(closed_rows(raw)) != len(raw["last"]):
        raise ValueError("bingx_unconfirmed_last")
    # Both Feed and ClosedHistory accept a closed-page tuple.
    page = dict(exchange="bingx", symbol=listing["symbol"], revision=listing["revision"], list=raw["last"])
    return page, end, raw["receivedAtMs"], raw["receivedAtMs"]


def advance(feed, spec, latest, limit, at):
    """Use the journal's native BingX book, with the exact observation times from SQLite."""
    from quantinsight.structure_flow import MSSConfig, SweepConfig, book_for
    from quantinsight.structure_flow.common import Candle, canonical_hash
    from quantinsight.structure_flow.journal import StructureJournal
    from quantinsight.structure_flow.zones import PivotClusterSource

    symbol = spec["symbol"]
    catalog = feed.update_catalog()
    member = catalog.contract_at(symbol, decision_at_ms=at, max_age_ms=86_400_000)
    expected = (member.tick_size, member.quantity_step, member.minimum_quantity, member.minimum_notional)
    if tuple(Decimal(str(spec[k])) for k in ("tick_size", "quantity_step", "minimum_quantity",
                                             "minimum_notional_usdt")) != expected:
        raise ValueError("bingx_research_rules_changed")
    with catalog.activate(at, max_age_ms=86_400_000):
        book = book_for("bingx", symbol)
        model = feed.models.get(symbol)
        observe = bool(spec.get("observe_v6b"))
        identity = (member.symbol_id, member.launch_time_ms)
        if (not model or model["count"] >= 8000 or model["identity"] != identity
                or ("memory" in model) != observe or model["book"] != book):
            if model:
                model["journal"].close()
            start = max(latest-383*STEP, (member.launch_time_ms+STEP-1)//STEP*STEP)
            model = feed.models[symbol] = dict(
                identity=identity, book=book, count=0, opened=start-STEP,
                journal=StructureJournal(":memory:", book, sweep_config=SweepConfig(member.tick_size),
                    mss_config=MSSConfig(member.tick_size), sweep_minutes=15, known_at_ms=0,
                    segment=f"syfra:bingx:{start}"),
                pivot=PivotClusterSource(book, 15, "LAST", swing_length=20))
            if observe:
                from sweep_memory import Memory
                model["memory"] = Memory(book, member.tick_size)
        for opened, payload, received in feed.db.execute(
                f"SELECT opened,payload,received FROM {feed.bar_table} WHERE symbol=? AND opened>? ORDER BY opened LIMIT ?",
                (symbol, model["opened"], limit)):
            row = json.loads(payload)
            if int(row[0]) != opened or not opened+STEP <= received <= at:
                raise ValueError("bingx_unconfirmed_observed_candle")
            candle = Candle(book, 15, "LAST", opened, opened+STEP, *map(Decimal, row[1:5]),
                            received, received, "bingx_swap_kline:" + canonical_hash(row))
            model["journal"].publish(candle, published_at_ms=received)
            model["journal"].publish(model["pivot"].push(candle), published_at_ms=received)
            if observe:
                model["memory"].push(candle)
            model.update(candle=candle, opened=opened, volume=row[5], count=model["count"]+1)
        return model


def settlement_reader(paper):
    """Route each pending settlement to its original book, keeping the wallet's atomic posting."""
    import market
    from functools import wraps
    reconcile = paper.reconcile

    @wraps(reconcile)
    def read(state, db):
        queued = [r for r in state["funding"] if (r.get("stockRoute") or {}).get("source") == "bingx"]
        if not queued:
            return reconcile(state, db)
        from .stock_bingx import funding

        public, native = market.public, paper.funding_record
        observed = {}

        def settlements(path, **query):
            if path != "funding/history" or query.get("limit") != 200:
                return public(path, **query)
            symbol, first, upper = query["symbol"], query["startTime"], query["endTime"]
            item = state["funding"][0]
            binding = item.get("stockRoute")
            if not binding or binding["source"] != "bingx":
                return public(path, **query)
            listing = binding["instrument"]
            if (symbol != listing["symbol"] or first != item["from"] or upper > item["until"]
                    or binding["source"] != binding["destination"] or binding["mode"] != "paper"):
                raise ValueError("bingx_wrong_funding_route")
            records = funding(listing, first, upper)
            for row in records:
                due = row["fundingRateTimestamp"]
                key = (item["opened_ms"], symbol, due)
                mark, rate = Decimal(row["mark"]), Decimal(row["fundingRate"])
                if (key in observed or row["symbol"] != symbol or not first <= due <= upper
                        or not mark.is_finite() or not rate.is_finite() or mark <= 0):
                    raise ValueError("bingx_invalid_funding_settlement")
                observed[key] = (rate, mark)
            # The transport already paginates. Expose only the newest page so
            # the wallet's existing backward walk can resume without duplicates.
            page = sorted(records, key=lambda r: r["fundingRateTimestamp"], reverse=True)[:200]
            for row in records:
                if row not in page:
                    del observed[item["opened_ms"], symbol, row["fundingRateTimestamp"]]
            return {"list": page}, first, upper, upper

        def record(symbol, due):
            item = state["funding"][0]
            if (item.get("stockRoute") or {}).get("source") == "bingx":
                return observed[item["opened_ms"], symbol, due]
            return native(symbol, due)

        with (overrides(market, public=settlements), overrides(paper, funding_record=record)):
            return reconcile(state, db)

    return read
