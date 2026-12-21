"""Shared closed-bar strategy replay: a physical pre-cut view, immutable selection and a single final replay."""
from itertools import groupby
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
from quantinsight.structure_flow.bybit_history import recorded_bybit_klines
from quantinsight.structure_flow.common import canonical_hash
import occ_signal as occ
from factory import mining, stop_and_reverse as sar
from market import capture, load, save
from parametric import digest, plan_for, pin
from position_policy import VERSION as POLICY
from position_producers import factory

STEP = occ.STEP_MS
HOUR = 3600000


def funding_clock(rates, start, end):
    """Require UTC-aligned settlements and repeated evidence for each change of cadence."""
    stamps = sorted(t for t in rates if start <= t < end)
    if len(stamps) < 3 or stamps[0] != start:
        raise ValueError("inconclusive_funding_initial")
    regimes = []
    offset = 0
    for step, group in groupby(b-a for a,b in zip(stamps,stamps[1:])):
        count = len(list(group))
        if step not in (HOUR, 2*HOUR, 4*HOUR, 8*HOUR) or count < 2 or stamps[offset] % step:
            raise ValueError("inconclusive_funding_gap")
        regimes.append(dict(start=stamps[offset], hours=step//HOUR, intervals=count))
        offset += count
    if stamps[-1]+step != end:
        raise ValueError("inconclusive_funding_end")
    return regimes


def market_view(raw, symbol, first, begin, end):
    from campaign import table
    # Only feed pre-cut records to normalization, the indicator and the optimizer.
    def pages(key):
        for p in raw[key]:
            u = urlsplit(p["url"])
            q = parse_qs(u.query)
            funding = key=="funding"
            a,b = ("startTime","endTime") if funding else ("start","end")
            if int(q[a][0]) >= end or int(q[b][0]) < (begin if funding else first):
                continue
            reply = p["response"]
            batch = reply["result"]
            path = {"funding":"funding/history","last":"kline","mark":"mark-price-kline"}[key]
            if (u.hostname != "api.bybit.com" or u.path != "/v5/market/"+path or q["symbol"] != [symbol]
                    or q["category"] != ["linear"] or str(reply["retCode"]) != "0"
                    or not end <= int(reply["time"]) <= p["received_at_ms"]
                    or (not funding and (batch["symbol"] != symbol or q["interval"] != ["15"]))
                    or (funding and len(batch["list"]) >= 200)):
                raise ValueError("invalid_"+key+"_capture")
            selected = []
            for r in batch["list"]:
                t = int(r["fundingRateTimestamp"] if funding else r[0])
                if (begin if funding else first) <= t < end:
                    if funding and r["symbol"] != symbol:
                        raise ValueError("wrong_funding_contract")
                    selected.append(r)
            yield {**p,"response":{**reply, "result":{**batch,"list":selected}}}
    last = list(pages("last"))
    bars = [bar for p in last for bar in recorded_bybit_klines(p,sweep_minutes=15)]
    if any(not bar.closed for bar in bars):
        raise ValueError("open_last_candle")
    rows = sorted((b.raw_payload for b in bars), key=lambda r:int(r[0]))
    frame = occ.candle_frame(rows, first, end, max(p["received_at_ms"] for p in last))
    prices, marks, rates = table(last), table(pages("mark")), table(pages("funding"), funding=True)
    if set(prices) != set(marks):
        raise ValueError("incomplete_mark")
    regimes = funding_clock(rates, begin, end)
    data_hash = digest([rows, sorted((t,str(x),str(y)) for t,(x,y) in marks.items()),
                        sorted((t,str(x)) for t,x in rates.items())])
    return frame, (prices, marks, rates, None), data_hash, regimes


def replay(point, frame, market, spec, p, plan, symbol, start):
    strategy, events = factory(p["preset"]).evaluate_signal(symbol,point,frame,start,p)
    def evaluate(begin, end, scenario):
        cfg = plan["criteria"]
        shock = {}
        if scenario == "fees":
            shock["feeBps"] = p["feeBps"]+cfg["feeStressBps"]
        if scenario == "slippage":
            shock["slippageBps"] = p["slippageBps"]+cfg["slippageStressBps"]
        delay = cfg["delayBars"]*STEP if scenario=="delay" else 0
        active = {t+delay:e for t,e in events.items() if begin<=t and t+delay<end}
        return sar.simulate(market, active, spec, begin, end, STEP, {**p,**shock},
                            scope=[plan["campaign"], strategy.name, symbol])
    return strategy, events, evaluate


def candidate(point, view, spec, p, plan, symbol, folder):
    frame, market, data_hash, _ = view
    key = digest([plan, symbol, point, data_hash])
    path = folder/"cache"/symbol/(key+".json.gz")
    if path.exists():
        cached = load(path)
        if cached["hash"] != digest([key,cached["result"]]):
            raise ValueError("cache_mismatch")
        return cached["result"]
    internal = {k:v for k,v in p.items() if k != "whatIf"}
    strategy, events, run = replay(point,frame,market,spec,internal,plan,symbol,plan["windows"][0][0])
    result = mining.assess(point, plan, run, 96)
    result.update(signalHash=digest(events), pulseCount=len(events), strategyId=strategy.name,
                  cacheKey=key, inputHash=data_hash)
    save(path, dict(hash=digest([key,result]), result=result))
    return result


def final_row(point, view, spec, p, plan, profile, symbol, frozen, data_root, raw):
    a,b = plan["final"]
    frame, market, data_hash, regimes = view
    strategy, events, run = replay(point,frame,market,spec,p,plan,symbol,a)
    verdict = run(a,b,"baseline")
    ledger = {k:verdict.pop(k) for k in ("equity","trade_ledger","funding_ledger","fills","decisions")}
    row = dict(campaign_id=plan["campaign"], symbol=symbol, preset=p["preset"], rule_version=p["preset"],
               source=profile["source"], zone_source=None, strategy_parameters=point, rule_hash=profile["model"]["ruleHash"],
               hold_bars=None, timeframe="15m", sweep_minutes=15, exit_mode=profile["exit_mode"], position_policy=POLICY,
               paper_eligible=plan["paper"] and verdict["outcome"]=="PASS", freeze=frozen,
               plan_hash=digest(plan), backtest_sizing=p["backtestSizing"], fee_bps=p["feeBps"],
               slippage_bps=p["slippageBps"], tick_size=str(spec.tick_size), quantity_step=str(spec.quantity_step),
               minimum_quantity=str(spec.minimum_quantity), minimum_notional_usdt=str(spec.minimum_notional),
               listing_version=[spec.symbol_id, spec.launch_time_ms], history_start_ms=plan["anchor"],
               history_end_ms=b, history_sha256=occ.digest(data_root/"public_data"/(symbol+".json.gz")),
               series_sha256={k:canonical_hash(raw[k]) for k in ("last","mark","funding")},
               warmup_bars=profile["warmup_bars"], id=strategy.name, strategy_id=strategy.name,
               strategy_def=strategy.model_dump(mode="json"), pulse_count=len(events),
               signal_hash=digest(events), input_hash=data_hash, **verdict)
    evidence = getattr(factory(p["preset"]), "signal_evidence", None)
    if evidence:
        row.update(evidence(profile))
    return row, ledger


def final_reason(rows):
    return ", ".join(sorted({reason for row in rows for reason in row["reasons"]})) or "unavailable_final"


def evaluate_symbol(state, symbol, profile, data_root):
    prepare_model = factory(profile["rule_version"]).prepare_model
    from ops.control_state import ControlGate
    p = profile["research_profile"]
    folder = state/"campaigns"/profile["campaign_id"]
    plan = plan_for(profile)
    first, (cut,end) = plan["anchor"], plan["final"]
    details = dict(symbol=symbol, planHash=digest(plan), periods=[], final=[], funding={}, freeze=None)
    result = dict(symbol=symbol, status="evaluated", strategies=[])
    ledgers = {}
    def checkpoint():
        save(folder/"mining"/(symbol+".json.gz"),details)
    try:
        compatible = []
        if prepare_model(p,compatible=compatible) != profile["model"] and profile["model"] not in compatible:
            raise ValueError("mining_model_changed")
        pin(folder/"mining-plan.json",plan)
        snapshot = BybitUniverseSnapshot.from_dict(load(folder/"catalog.json.gz"))
        if snapshot.snapshot_id != profile["catalog_id"] or symbol not in {m.symbol for m in snapshot.members}:
            raise ValueError("contract_missing_in_pinned_catalog")
        spec = snapshot.contract_at(symbol,decision_at_ms=snapshot.available_at_ms,max_age_ms=86400000)
        if spec.launch_time_ms > first:
            raise ValueError("insufficient_occ_listing_history")
        raw = capture(data_root,symbol,first,end)
        if (raw["symbol"],raw["from_ms"],raw["to_ms"]) != (symbol,first,end):
            raise ValueError("wrong_history_contract")
        if p.get("exitPolicy"):
            from roi_replay import inputs
            p = dict(p, _exit_tape=inputs(data_root, symbol, first, end, raw, p))
        targets = plan["grid"]
        if plan["windows"]:
            view = market_view(raw,symbol,first,plan["windows"][0][0],cut)
            details["funding"]["formation"] = view[-1]
            for point in targets:
                if ControlGate(state).policy()["intent"]=="pause":
                    checkpoint()
                    return dict(result, status="paused")
                try:
                    row = candidate(point,view,spec,p,plan,symbol,folder)
                except (ArithmeticError, ValueError, ImportError, RuntimeError) as exc:
                    row = dict(parameters=point,reasons=[str(exc)[:140]],unavailable=True)
                details["periods"].append(row)
                save(folder/"progress"/(symbol+".json"),dict(executed=len(details["periods"]),planned=len(targets)))
            frozen = mining.freeze(plan,symbol,details["periods"],view[2])
            # Immutable before any calls consuming the final price path.
            pin(folder/"selection"/(symbol+".json"),frozen)
            details["freeze"] = frozen
            checkpoint()
            targets = [frozen["parameters"]] if frozen["parameters"] is not None and plan["stages"]["final"] else []
            if all(r.get("unavailable") for r in details["periods"]):
                raise ValueError("no_evaluable_candidates")
        if targets:
            view = market_view(raw,symbol,first,cut,end)
            details["funding"]["final"] = view[-1]
            for point in targets:
                if ControlGate(state).policy()["intent"]=="pause":
                    checkpoint()
                    return dict(result, status="paused")
                row, book = final_row(point,view,spec,p,plan,profile,symbol,details["freeze"],data_root,raw)
                result["strategies"].append(row)
                ledgers[row["id"]] = book
                details["final"].append(dict(parameters=point,outcome=row["outcome"],reasons=row["reasons"],
                    paper=row["paper_eligible"],pf=row.get("profit_factor"),drawdown=row.get("max_drawdown_pct"),
                    **({"whatIf":row["whatIf"]} if "whatIf" in row else {}),
                    trades=row["trades"],inputHash=row["input_hash"],signalHash=row["signal_hash"],
                    fees=row["fees_usdt"],slippage=row["slippage_usdt"],funding=row["net_funding_usdt"],
                    ledgerHash=digest(book)))
            save(folder/"evidence"/(symbol+".json.gz"),dict(campaign_id=plan["campaign"],model=profile["model"],
                accounting=ledgers,plan_hash=digest(plan),freeze=details["freeze"],
                history_sha256=row["history_sha256"],series_sha256=row["series_sha256"]))
            if any(not r["ledger_complete"] for r in result["strategies"]):
                raise ValueError("incomplete_final_ledger")
            if all(r["outcome"]=="UNAVAILABLE" for r in result["strategies"]):
                result.update(status="unavailable",reason=final_reason(details["final"]))
    except (ImportError, ArithmeticError, KeyError, IndexError, StopIteration, TypeError, ValueError, RuntimeError) as exc:
        result.update(status="unavailable",reason=str(exc)[:160],strategies=[])
        details["unavailable"] = result["reason"]
    periods = details["periods"]
    if plan["mode"] == "robustness" and len(periods)==1 and "whatIf" in periods[0]:
        result["whatIf"] = periods[0]["whatIf"]
    final = details["final"]
    calls = sum("signalHash" in r for r in periods) + len(final)
    folds = sum(len(r.get("windows",())) for r in periods)
    stresses = sum(sum(map(len,r.get("stresses",{}).values())) for r in periods)
    stages = plan["stages"]
    counts = dict(signals=calls, indicator=calls, optimizer=int(bool(details["freeze"]) and bool(stages["optimizer"])),
                  walkforward=folds, robustness=stresses, final=len(final), execution=2*folds+stresses+len(final),
                  sensitivity=sum("neighbors" in r for r in periods), generator=0,
                  montecarlo=sum("mc" in r for r in periods),
                  dailyDiagnostic=sum("simulations" in r.get("dailyDiagnostic",{}) for r in periods))
    if "whatIf" in plan:
        results = periods if plan["mode"]=="robustness" else final
        counts["whatIf"] = sum(len(r.get("whatIf",{}).get("tests",[])) for r in results)
        import whatif
        stages = dict(stages,whatIf=whatif.ENGINE)
    details["usage"] = {k:dict(requested=plan["engineRequest"] if stages[k] else None,
                                 executor=stages[k] if count else None, completed=count,
                                 version=profile["model"]["version"] if k in ("signals","indicator","dailyDiagnostic")
                                 else whatif.VERSION if k=="whatIf" else plan["version"]) for k,count in counts.items()}
    checkpoint()
    frozen = details["freeze"] or {}
    result["mining"] = dict(symbol=symbol, status=result["status"], reason=result.get("reason"),
        executed=len(periods) or len(details["final"]), unavailable=sum(bool(r.get("unavailable")) for r in periods)
            + sum(r["outcome"]=="UNAVAILABLE" for r in final),
        stresses=stresses, calls=counts,
        simulations=sum(r.get("mc",{}).get("simulations",0) for r in periods),
        nativeSimulations=sum(r.get("dailyDiagnostic",{}).get("simulations",0) for r in periods),
        selected=frozen.get("parameters"), freeze=frozen.get("hash"),
        rejected=sum(row["outcome"]=="FAIL" for row in details["final"]),
        eligible=sum(row["paper"] for row in details["final"]))
    return result
