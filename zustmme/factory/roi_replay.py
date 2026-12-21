"""Forward replay for linear USDT fills. Signals remain on their producer's clock."""
from decimal import Decimal as D, ROUND_FLOOR
from hashlib import sha256

import exit_policy as roi
from ledger import FEE, fill, campaign_screen
from market import STEP, capture_execution_minutes, execution_minute_file, load, page, save
from paper_replay import advance_order, quantity
from research_profile import sweep_minutes


def bars(pages, symbol, start, end, step):
    result = {}
    for doc in pages:
        r = doc["response"]["result"]
        if doc["response"]["retCode"] or r["symbol"] != symbol or r["category"] != "linear":
            raise ValueError("Unverified contract or source")
        for row in r["list"]:
            ts = int(row[0])
            if ts < start or ts >= end:
                continue
            if ts % step or ts in result or ts + step > doc["received_at_ms"]:
                raise ValueError("Repeated, misaligned or forming execution bar")
            result[ts] = tuple(D(x) for x in row[1:5])
    return result


def inputs(root, symbol, start, end, raw, profile):
    """Cache once per instrument. Never splice partial minute coverage into a coarser tape."""
    policy = profile["exitPolicy"]
    mark = any(x.get("takeProfit", {}).get("triggerPrice") == "mark"
               for x in [policy, *policy.get("variants", {}).values()])
    tape, hashes = {}, {}
    path = execution_minute_file(root, symbol, start, end)
    capture_execution_minutes(root, symbol, start, end)
    tape["last"] = bars(load(path), symbol, start, end, 60_000)
    hashes["last"] = sha256(path.read_bytes()).hexdigest()
    if mark:
        path = path.with_name(path.name.replace(".execution-", ".mark-"))
        if not path.exists():
            save(path, [page("mark-price-kline", symbol=symbol, interval="1", start=t,
                        end=min(t+60_000_000,end)-1, limit=1000) for t in range(start,end,60_000_000)])
        tape["mark"] = bars(load(path), symbol, start, end, 60_000)
        hashes["mark"] = sha256(path.read_bytes()).hexdigest()
    if all(not series for series in tape.values()):
        return ({k:bars(raw[k], symbol, start, end, STEP) for k in tape}, STEP, {})
    return tape, 60_000, hashes


def valid(bar):
    if bar is None:
        return False
    op, high, low, last = bar
    return all(v.is_finite() for v in bar) and 0 < low <= min(op,last) <= max(op,last) <= high


def replay(markets, signals, spec, symbol, terms, source, start, end, profile, *, issues=()):
    _, marks, rates, interval = markets
    tape, step, hashes = source
    paper = profile.get("paperExecution")
    basis = terms["takeProfit"]["triggerPrice"]
    history = profile["exitPolicy"]["history"]
    timer = terms["timeExit"].get("bars")
    signal_step = sweep_minutes(profile)*60_000
    cash = D(str(profile["initialCapitalUsdt"]))
    equity, trades, funding, errors = [cash], [], [], set(issues)
    tick = spec.tick_size
    leverage = (paper.get("leverage", 1) if paper and profile.get("backtestSizing") != "available_equity" else 1)
    pending = position = None
    through = start
    for ts in range(start, end, step):
        parent = ts // STEP * STEP
        last, trigger = tape["last"].get(ts), tape[basis].get(ts)
        mark = marks.get(parent)
        if not valid(last) or not valid(trigger) or not mark:
            errors.add("missing_or_invalid_exit_bar")
            break
        op, high, low, close = last
        if position and (ts in rates or interval and ts % interval == 0):
            if ts not in rates or parent != ts:
                errors.add("missing_expected_settlement")
                break
            amount = -position["qty"]*mark[0]*rates[ts]
            position["funding"] += amount
            cash += amount
            funding.append(dict(settlement_ms=ts, mark=str(mark[0]), rate=str(rates[ts]),
                                signed_quantity=str(position["qty"]), usdt=str(amount)))
        side = signals.get(ts-signal_step) if ts == parent and ts > start else None
        if side and not pending and not position:
            pending = dict(direction=int(side), mode=paper["entryMode"] if paper else "market",
                           at=ts, expires=ts+profile["entryWindowSeconds"]*1000)
        if pending and ts > pending["expires"]:
            pending = None
        if pending:
            sign = pending["direction"]
            wide = paper and "maxSpreadBps" in paper and 20_000*tick > D(str(paper["maxSpreadBps"]))*op
            px = None if wide else advance_order(pending, ts, op, tick) if paper else fill(op, sign, tick)
            if px is not None and px > 0:
                if paper:
                    qty = quantity(cash, px, paper, profile, spec)
                else:
                    nominal = (cash/(1+FEE) if profile.get("backtestSizing") == "available_equity"
                               else D(str(profile["fixedQuoteUsdt"])))
                    qty = (nominal/px/spec.quantity_step).to_integral_value(rounding=ROUND_FLOOR)*spec.quantity_step
                    if qty < spec.minimum_quantity or qty*px < spec.minimum_notional or qty*px*(1+FEE) > cash:
                        qty = D(0)
                if qty > 0:
                    try:
                        target = roi.historical(terms, history, symbol, "long" if sign > 0 else "short",
                                                px, qty, leverage, tick)
                    except ValueError as exc:
                        errors.add(str(exc))
                        break
                    fee = qty*px*FEE
                    cash -= fee
                    position = dict(qty=sign*qty, entry=px, time=ts, signal=pending["at"]-signal_step,
                                    fee=fee, funding=D(0), roi=target, entry_cost=sign*qty*(px-op),
                                    due=pending["at"]+timer*signal_step if timer else None,
                                    mfe=D(0), mae=D(0))
                pending = None
        if position:
            p = position
            qty, receipt = p["qty"], p["roi"]
            due = p["due"] is not None and ts >= p["due"]
            gap = roi.touched(receipt, trigger[0])
            hit = gap or roi.touched(receipt, trigger[1 if qty > 0 else 2])
            # Timer wins ties at the opening. Unknown intrabar order excludes post-fill extrema.
            price = op
            ambiguous = hit and not gap and not due
            if ambiguous:
                price = D(receipt["targetPrice"]) if basis == "last" else (low if qty > 0 else high)
            bounds = (op, price) if hit or due else (high, low)
            for observed in bounds:
                gain = qty*(observed-p["entry"])
                p["mfe"] = max(p["mfe"], gain)
                p["mae"] = min(p["mae"], gain)
            if hit or due:
                direction = -1 if qty > 0 else 1
                px = fill(price + (direction*tick if paper else 0), direction, tick)
                if px <= 0:
                    errors.add("nonpositive_exit_fill")
                    break
                fee = abs(qty)*px*FEE
                gain = qty*(px-p["entry"])-fee
                cash += gain
                stamp = ts+step-1 if ambiguous else ts
                trades.append(dict(entry_ms=p["time"], signal_bar_open_ms=p["signal"], exit_ms=stamp,
                    exit_bar_open_ms=parent, signed_quantity=str(qty), entry=str(p["entry"]), exit=str(px),
                    exit_reason="time" if due else "take_profit", exit_order_mode="market",
                    entry_fee=str(p["fee"]), exit_fee=str(fee), funding=str(p["funding"]),
                    execution_cost_usdt=str(p["entry_cost"]+qty*(price-px)), net_usdt=str(gain-p["fee"]+p["funding"]),
                    mfe_usdt=str(p["mfe"]), mae_usdt=str(p["mae"]), ambiguous_bars=int(ambiguous or due and gap),
                    trigger=str(trigger[0] if gap else receipt["targetPrice"]) if not due else None,
                    target=receipt["targetPrice"], roi=receipt, execution="modeled_no_depth"))
                position = None
        if ts+step == parent+STEP:
            equity.append(cash + (position["qty"]*(mark[1]-position["entry"]) if position else 0))
            through = ts+step
    complete = not errors and through == end
    marked = None
    if position and complete:
        net = equity[-1]-cash-position["fee"]+position["funding"]
        marked = dict(signal_bar_open_ms=position["signal"], entry_ms=position["time"], entry=str(position["entry"]),
                      signed_quantity=str(position["qty"]), net_marked_usdt=str(net), roi=position["roi"])
    result = campaign_screen([t["net_usdt"] for t in trades], equity, complete=complete, profile=profile)
    return dict(**result, ledger_complete=complete, trades=len(trades), trade_ledger=trades,
                funding_ledger=funding, data_issues=sorted(errors), equity=list(map(str,equity)),
                equity_through_ms=through, open_position_at_oos_end=bool(marked) if complete else None,
                position_at_last_mark=marked, open_net_marked_usdt=marked["net_marked_usdt"] if marked else "0",
                final_equity=str(equity[-1]) if complete else None,
                net_funding_usdt=str(sum((D(t["usdt"]) for t in funding), D(0))),
                roi_exit=terms, roi_statistics=roi.statistics(trades), roi_history=history["mode"],
                return_pct=str((equity[-1]/equity[0]-1)*100) if complete else None,
                slippage_usdt=str(sum((D(t["execution_cost_usdt"]) -
                    (abs(D(t["signed_quantity"]))*tick*2 if paper else 0) for t in trades), D(0))),
                execution_interval_ms=step, execution_sha256=hashes, liquidity="simulated_without_historical_depth")
