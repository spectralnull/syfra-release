"""Stock-specific market boundaries around the installed strategy and ledger callbacks."""
from contextlib import nullcontext
from decimal import Decimal
from hashlib import sha256
from itertools import groupby
from urllib.parse import parse_qs, urlsplit

from .stock_worker import FIELD, source_hash


def _validate_pages(raw, symbol, end):
    """Recheck cached as well as newly collected data, including MARK and settlements."""
    for key, endpoint in (("last", "kline"), ("mark", "mark-price-kline"), ("funding", "funding/history")):
        for page in raw[key]:
            url, reply = urlsplit(page["url"]), page["response"]
            query, result = parse_qs(url.query), reply["result"]
            if (url.scheme != "https" or url.hostname != "api.bybit.com"
                    or url.path != "/v5/market/" + endpoint
                    or query["category"] != ["linear"] or query["symbol"] != [symbol]
                    or str(reply["retCode"]) != "0" or result["category"] != "linear"
                    or not end <= int(reply["time"]) <= page["received_at_ms"]):
                raise ValueError("stock_history_origin_mismatch")
            if key == "funding":
                if len(result["list"]) >= 200 or any(r["symbol"] != symbol for r in result["list"]):
                    raise ValueError("stock_funding_unverified")
            elif result["symbol"] != symbol or query["interval"] != ["15"]:
                raise ValueError("stock_price_identity_mismatch")


class _Catalog(dict):
    """The worker reads funding minutes from pages. Project that one field on demand.

    Only the signed catalog fields are serialized or passed to QuantInsight.
    """
    def __missing__(self, key):
        if key != "pages":
            raise KeyError(key)
        return [{"response": {"result": {"list": [
            {"symbol": s, "fundingInterval": entry["fundingIntervalMs"] // 60_000}
            for s, entry in self["listings"].items() if entry.get("fundingIntervalMs")
        ]}}}]


def _native(state, symbol, profile, folder):
    import campaign
    import research_profile as profiles
    from position_producers import selected

    if selected(profile["research_profile"]):
        return campaign.run_symbol(state, symbol, profile, folder)
    if profile["rule_version"] == profiles.V6_PRESET:
        from factory import v6_research as module
    elif profile["rule_version"] == profiles.MSS_PRESET:
        from factory import mss_research as module
    else:
        module = campaign
    original = module.load

    def load(path):
        data = original(path)
        return _Catalog(data) if path == folder / "catalog.json.gz" else data

    # A Factory process handles one contract at a time.
    module.load = load
    try:
        return campaign.run_symbol(state, symbol, profile, folder)
    finally:
        module.load = original


def _clock_replay(times, prices, marks, rates, ohlc, directions, spec, research, hold, terms, state):
    """Index the native ledgers by closed trading candles, restoring UTC in every receipt.

    No candle or funding is synthesized. The source clock cannot move an
    expired entry into the next session. Funding stays on the actual UTC
    settlement, which must have a tradable bar and its own mark.
    """
    import ledger
    import paper_replay
    import roi_replay
    from market import STEP
    from . import backtest_leverage

    start = times[0]
    end = start + len(times) * STEP
    index = {stamp: start + i*STEP for i, stamp in enumerate(times)}

    def utc(stamp):
        slot, offset = divmod(stamp-start, STEP)
        if slot == len(times) and offset == 0:
            return times[-1] + STEP
        return times[slot] + offset

    def map_bars(values):
        return {index[t]: values[t] for t in times}

    # Only a signal received at the preceding close can enter at this open.
    signs = {index[t]: sign for t, sign in directions.items() if t + STEP in index}
    # All mandatory UTC funding observations were checked before this projection.
    market = (map_bars(prices), map_bars(marks), {index[t]: rates[t] for t in times if t in rates}, end + 1)
    source = ({key: map_bars(series) for key, series in ohlc.items()}, STEP, {})
    if backtest_leverage.FIELD in research:
        from .leveraged_ledger import replay
        refs = None
        if backtest_leverage.snapshot(research):
            from .destination import frozen, references
            refs = references(frozen(state, research))
        result = replay(market, signs, spec, spec.symbol, source, start, end, research,
                        terms=terms, hold=hold, references=refs)
    elif terms:
        result = roi_replay.replay(market, signs, spec, spec.symbol, terms, source, start, end, research)
    elif "paperExecution" in research:
        extrema = {index[t]: ohlc["last"][t][1:3] for t in times}
        result = paper_replay.simulate_paper(market, extrema, signs, spec, start, end, profile=research, hold=hold)
    else:
        result = ledger.simulate(None, market, signs, spec, hold, start, end, profile=research,
                                 use_available_equity=research.get("backtestSizing") == "available_equity")
    for item in [*result["trade_ledger"], *result["funding_ledger"], result.get("position_at_last_mark")]:
        if not item:
            continue
        for key in ("signal_bar_open_ms", "entry_ms", "exit_ms", "exit_bar_open_ms", "settlement_ms"):
            if key in item:
                item[key] = utc(item[key])
        if "mark_as_of_ms" in item:
            item["mark_as_of_ms"] = utc(item["mark_as_of_ms"]-1) + 1
    if "equity_through_ms" in result:
        result["equity_through_ms"] = utc(result["equity_through_ms"]-1) + 1
    return result


def _sweep(state, folder, profile, snapshot, spec, raw, rows, times, start, end, cut, markets):
    """One QuantInsight detector, one AlgoMaker signal projection, one ledger per requested exit."""
    from factory.v6_signals import signals
    from factory.v6_research import exit_name
    from market import STEP, save
    import exit_policy
    import research_profile as profiles
    import roi_replay
    import sweep_v6
    from strategy_rules import SOURCE, required_source
    from . import sweep_factory

    symbol = spec.symbol
    research = profile["research_profile"]
    listing = research[FIELD]["instruments"][symbol]
    bingx = listing["exchange"] == "bingx"
    if bingx:
        from .stock_bingx_worker import signals, sweep_context, tape as bingx_tape
    policy = research.get("paperExecution")
    holds = profiles.V6_EXITS[research["sweepExits"]]
    if None in holds and not policy:
        raise ValueError("stock_bracket_requires_paper_execution")
    if policy and any(policy.get(key, "market") != "market" for key in ("entryMode", "exitMode", "stopMode")):
        raise ValueError("stock_passive_replay_requires_historical_order_book")
    prices, marks, rates = markets
    events, unavailable, segments = [], [], []
    with (snapshot.activate(snapshot.available_at_ms, max_age_ms=86_400_000),
          sweep_context(listing) if bingx else nullcontext()):
        # A pivot requires consecutive candles. Restart at a planned pause
        # instead of crossing a discontinuity or inserting a flat candle.
        for _, items in groupby(enumerate(times), key=lambda p: p[1] - p[0]*STEP):
            stamps = [t for _, t in items]
            out = signals(symbol, [rows[t] for t in stamps], spec.tick_size, start, cut,
                          research["entryWindowSeconds"], observe=research["observeV6B"])
            events.extend(out["events"])
            unavailable.extend(out["unavailable"])
            segments.append(dict(startMs=stamps[0], endMs=stamps[-1]+STEP, coverage=out["coverage"]))
    active = [t for t in times if t >= start]
    nominal = research.get("fixedQuoteUsdt")
    signs = sweep_factory.directions(symbol, active, prices, events, unavailable, nominal, holds[0])
    tape = (bingx_tape(raw, start, end) if bingx else
            {key: roi_replay.bars(raw[key], symbol, start, end, STEP) for key in ("last", "mark")})
    if any(not roi_replay.valid(series.get(t)) for series in tape.values() for t in active):
        raise ValueError("stock_invalid_last_or_mark")
    entries, ledgers = [], {}
    for hold in holds:
        model = sweep_v6.strategy(symbol, hold, nominal)
        terms = exit_policy.select(research.get("exitPolicy"), hold, model.name)
        verdict = _clock_replay(active, prices, marks, rates, tape, signs, spec, research, hold, terms, state)
        sweep_factory.record_fills(events, {"v6a": verdict}, research, start, end, exit_name(hold))
        ledgers[model.name] = {k: verdict.pop(k) for k in
                               ("trade_ledger", "equity", "funding_ledger", "position_at_last_mark") if k in verdict}
        item = dict(id=model.name, strategy_id=model.name, campaign_id=profile["campaign_id"], symbol=symbol,
                    hold_bars=hold, **profiles.sizing_evidence(research), fee_bps=profiles.FEE_BPS,
                    slippage_bps=profiles.SLIPPAGE_BPS, tick_size=str(spec.tick_size),
                    quantity_step=str(spec.quantity_step), minimum_quantity=str(spec.minimum_quantity),
                    minimum_notional_usdt=str(spec.minimum_notional), source=SOURCE, zone_source=required_source(symbol),
                    rule_version=profiles.V6_PRESET, preset=profiles.V6_PRESET, observe_v6b=research["observeV6B"],
                    rule_hash=profile["rule_hash"], **verdict)
        if policy:
            item["paper_execution"] = policy
        if hold is None:
            item.update(exit_mode="sweep_wick_rr", risk_multiple=3)
        if item["outcome"] == "PASS":
            item["strategy_def"] = model.model_dump(mode="json")
        entries.append(item)
    save(folder / "evidence" / (symbol + ".json.gz"), dict(
        campaign_id=profile["campaign_id"], rule_version=profiles.V6_PRESET, sweep_factory_source=sweep_factory.SOURCE,
        decisions=events, unavailable=unavailable, segments=segments, accounting=ledgers,
        analysis_at_ms=cut, availability="simulated_close_reconciled", tradingOpenMs=active))
    source = "BingX" if bingx else "Bybit"
    return dict(symbol=symbol, status="evaluated", strategies=entries, coverage=segments, bars=len(times),
                zone_source=required_source(symbol), source=f"{source} REST LAST + MARK + funding",
                executionIntervalMs=STEP, liquidity="simulated_without_historical_depth")


def run(state, symbol, profile, data_root):
    import campaign
    import market
    from market import DAY, STEP
    from quantinsight.market_data.tradfi_perpetuals import PerpetualSnapshot
    from position_producers import selected
    from quantinsight.structure_flow.bybit_history import recorded_bybit_klines
    from research_profile import V6_PRESET, campaign_id
    from quantinsight.market_data.stock_sessions import coverage
    from .stock_universe import route

    research = profile["research_profile"]
    universe = research[FIELD]
    from . import stock_mixed
    if symbol in universe.get("crypto", {}):
        return stock_mixed.run_crypto(state, symbol, profile, data_root)
    bingx = universe["source"] == "bingx"
    binding = route(universe, symbol)
    evidence = dict(stockRoute=binding, stockWorker=source_hash(), stockCoverage=dict(
        status="unavailable", requestedDays=profile["oos_days"]))
    folder = state / "campaigns" / profile["campaign_id"]
    try:
        catalog = market.load(folder / "catalog.json.gz")
        revision = universe["sourceRevision"]
        if "crypto" in universe:
            revision = stock_mixed.catalog_id(universe["cryptoRevision"], revision)
            catalog = catalog["stocks"]
        snapshot = PerpetualSnapshot.from_dict(catalog)
        listing = catalog["listings"][symbol]
        if (folder != data_root or listing["revision"] != binding["instrument"]["revision"]
                or snapshot.snapshot_id != universe["sourceRevision"]
                or campaign_id(revision, research) != profile["campaign_id"]
                or profile["stockWorker"] != source_hash()):
            raise ValueError("stock_campaign_identity_mismatch")
        if Decimal(listing["unitsPerContract"]) != 1 or Decimal(listing["priceFactor"]) != 1:
            raise ValueError("stock_ledger_requires_unit_contract")
        spec = snapshot.contract_at(symbol, decision_at_ms=snapshot.available_at_ms, max_age_ms=DAY)
        end = snapshot.available_at_ms // DAY * DAY
        start = end - profile["oos_days"]*DAY
        anchor = profile.get("history_start_ms", start - (
            profile.get("warmup_days", 0) + profile.get("training_days", 0))*DAY)
        first = max(anchor, (listing["regularFromMs"]+STEP-1)//STEP*STEP)
        if first >= end:
            evidence["stockCoverage"].update(regularStartMs=listing["regularFromMs"], validBars=0,
                                              status="insufficient_sample", warmupBars=0)
            raise ValueError("no_regular_history")
        if bingx:
            from . import stock_bingx_worker
            raw = stock_bingx_worker.history(folder, listing, first, end)
            cut = max(snapshot.available_at_ms, raw["receivedAtMs"])
            with snapshot.activate(snapshot.available_at_ms, max_age_ms=DAY):
                candles = stock_bingx_worker.closed_rows(raw)
        else:
            raw = market.capture(folder, symbol, first, end)
            if (raw["symbol"], raw["from_ms"], raw["to_ms"]) != (symbol, first, end):
                raise ValueError("stock_cache_identity_mismatch")
            _validate_pages(raw, symbol, end)
            cut = max(snapshot.available_at_ms, *(p["received_at_ms"] for k in ("last", "mark", "funding") for p in raw[k]))
            with snapshot.activate(snapshot.available_at_ms, max_age_ms=DAY):
                candles = [c for page in raw["last"] for c in recorded_bybit_klines(page)]
        rows = {int(c.raw_payload["time" if bingx else 0]): c for c in candles if c.closed}
        if len(rows) != len(candles):
            raise ValueError("stock_duplicate_or_provisional_last")
        window = coverage(listing, sorted(rows), start, end, STEP, as_of_ms=cut)
        history = coverage(listing, sorted(rows), anchor, end, STEP, as_of_ms=cut)
        times = history["validOpenMs"]
        summary = evidence["stockCoverage"]
        warmup = profile.get("warmup_bars", profile.get("warmup_days", 0) * DAY//STEP)
        warm_end = anchor + warmup*STEP
        summary.update(status=window["status"], regularStartMs=listing["regularFromMs"],
                       availableStartMs=window["availableStartMs"], startMs=start, endMs=end,
                       expectedBars=window["expectedBars"], validBars=len(window["validOpenMs"]),
                       warmupBars=sum(t < warm_end for t in times), requestedWarmupBars=warmup,
                       trainingBars=sum(warm_end <= t < start for t in times), gapOpenMs=history["gapOpenMs"],
                       resetOpenMs=history["resetOpenMs"], unknownOpenMs=history["unknownOpenMs"],
                       sessions=window["sessions"])
        if history["status"] != "ok" or window["status"] != "ok" or first > anchor:
            summary["status"] = "insufficient_sample" if first > anchor else (
                history["status"] if history["status"] != "ok" else window["status"])
            raise ValueError("stock_" + summary["status"])
        if len(history["segments"]) > 1:
            summary["status"] = "insufficient_sample"
            raise ValueError("stock_discontinuity_requires_new_warmup")
        if bingx:
            prices, marks, rates = stock_bingx_worker.markets(raw, first, start, end)
            interval = raw.get("fundingIntervalMs") or listing.get("fundingIntervalMs")
            if listing.get("fundingIntervalMs") and interval != listing["fundingIntervalMs"]:
                raise ValueError("bingx_funding_interval_changed")
        else:
            prices = campaign.table(raw["last"])
            marks = campaign.table(raw["mark"])
            rates = campaign.table(raw["funding"], funding=True)
            interval = listing.get("fundingIntervalMs")
        if not interval or interval % STEP:
            raise ValueError("stock_funding_interval_unavailable")
        if any(t >= start and t not in marks for t in times):
            raise ValueError("stock_missing_mark")
        if any(t >= start and t % interval == 0 and t not in rates for t in times):
            raise ValueError("stock_missing_funding")
        tradable = set(times)
        if any(start <= ts < end and ts not in tradable for ts in rates):
            raise ValueError("stock_off_session_settlement_requires_mark")
        contiguous = times == list(range(anchor, end, STEP))
        if bingx and contiguous and selected(research):
            row = stock_bingx_worker.native(state, symbol, profile, folder, raw)
        elif contiguous and not bingx:
            # Prefer the unchanged native pipeline, including its one-minute
            # execution tapes, WhatIf, leverage and registered producers.
            row = _native(state, symbol, profile, folder)
        elif profile["rule_version"] == V6_PRESET:
            row = _sweep(state, folder, profile, snapshot, spec, raw, rows, times, start, end, cut,
                         (prices, marks, rates))
        else:
            raise ValueError("stock_producer_requires_contiguous_last")
        if row["status"] == "paused":
            return row
        evidence["raw_sha256"] = sha256((folder / "public_data" / (symbol + ".json.gz")).read_bytes()).hexdigest()
        path = folder / "evidence" / (symbol + ".json.gz")
        if path.exists():
            market.save(path, dict(market.load(path), **evidence))
        for item in row.get("strategies", ()):
            item.update(evidence, listing_version=[spec.symbol_id, spec.launch_time_ms])
        return dict(row, **evidence)
    except (ArithmeticError, KeyError, TypeError, ValueError, IndexError, OSError) as exc:
        return dict(symbol=symbol, status="unavailable", reason=str(exc)[:250], strategies=[], **evidence)
