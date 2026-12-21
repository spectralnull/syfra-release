"""Single-position Bybit ledger for the Factory's market timer and margin-ROI contracts."""
from decimal import Decimal as D, ROUND_FLOOR
from functools import lru_cache
from math import isclose

import exit_policy as roi
from ledger import FEE, campaign_screen, fill
from market import STEP
from research_profile import sweep_minutes
from roi_replay import valid

from .backtest_leverage import FIELD, CAPABILITY, VENUE, validate


@lru_cache(maxsize=256)
def native_strategy(sign, leverage, bars):
    from mm_engine.strategy.ast import CmpNode, ConstNode, RiskConfig, SeriesNode, StrategyDef
    # The original strategy has already emitted exactly one event. The first
    # row carries that pulse into the next open, never an extra indicator.
    pulse = CmpNode(op=">", left=SeriesNode(field="volume"), right=ConstNode(value=0))
    risk = RiskConfig(sizing="fixed_pct", fixed_pct=100*leverage, exit_after_bars=bars)
    return StrategyDef(name="syfra_isolated_fill", long_only=sign > 0, risk=risk,
                       **({"entry": pulse} if sign > 0 else {"entry_short": pulse}))


def native_liquidation(tape, start, stop, step, price, signed_qty, leverage, margin, tick,
                       *, target=None, triggers=None):
    """Run the installed motor on one isolated leg. Fees and funding stay in the shared ledger."""
    import pandas as pd
    from mm_engine.backtest.engine_v2 import CostsCfg, RunCfgV2, run_backtest_v2

    # The first and last flat rows carry the signal and settle the native
    # timer. Only a liquidation on a real Bybit bar is consumed as a fill.
    rows = [(float(price),)*4]
    for stamp in range(start, stop, step):
        bar = tape.get(stamp)
        if not valid(bar):
            break  # The forward loop reports a gap only if it reaches this timestamp.
        op, high, low, close = bar
        if stamp == start:
            op, high, low = price, max(price, high), min(price, low)
        rows.append(tuple(map(float, (op, high, low, close))))
        if target:
            trigger = triggers.get(stamp)
            if not valid(trigger) or roi.touched(target, trigger[1 if signed_qty > 0 else 2]):
                break
    count = len(rows)-1
    if not count:
        raise ValueError("missing_native_entry_bar")
    rows.append((rows[-1][-1],)*4)
    frame = pd.DataFrame(rows, columns=["open", "high", "low", "close"])
    frame["datetime"] = pd.to_datetime(range(start-step, start+(count+1)*step, step), unit="ms", utc=True)
    frame["volume"] = [1.] + [0.]*(count+1)
    config = RunCfgV2(initial_equity=float(margin), max_leverage=leverage, main_tf=f"{step//60000}m",
                      contract_size=1, pip_size=float(tick),
                      costs=CostsCfg(taker_fee=0, maker_fee=0, slippage_bps=0))
    sign = 1 if signed_qty > 0 else -1
    result = run_backtest_v2(frame, native_strategy(sign, leverage, count), config)
    if len(result.trades) != 1 or not isclose(result.max_leverage_used, leverage):
        raise ValueError("native_leverage_mismatch")
    trade = result.trades.iloc[0]
    if (trade.side != ("long" if sign > 0 else "short") or trade.entry_time != frame.datetime.iloc[1]
            or not isclose(trade.entry_price, float(price)) or not isclose(abs(trade.qty), float(abs(signed_qty)))):
        raise ValueError("native_exposure_mismatch")
    if result.liquidado:
        stamp = int(trade.exit_time.timestamp()*1000)
        level = D(str(trade.exit_price))
        if trade.reason != "liquidacao" or not start <= stamp < start+count*step or not level.is_finite() or level <= 0:
            raise ValueError("native_liquidation_mismatch")
        return stamp, level
    if trade.reason != "time_bars" or trade.exit_time != frame.datetime.iloc[-1]:
        raise ValueError("native_timer_mismatch")
    return None, None


def size(balance, price, leverage, spec):
    # Multiply before division so non-terminating 1/L cannot round up the lot.
    unit = price*spec.quantity_step*(1 + leverage*FEE)
    lots = (balance*leverage/unit).to_integral_value(rounding=ROUND_FLOOR)
    qty = lots*spec.quantity_step
    if qty <= 0 or qty < spec.minimum_quantity or qty*price < spec.minimum_notional:
        return D(0)
    if qty*price*(1+leverage*FEE) > balance*leverage:
        raise ValueError("insufficient_margin_after_rounding")
    return qty


def replay(markets, signals, spec, symbol, source, start, end, profile, *, hold=None,
           terms=None, issues=(), references=None):
    validate(profile)
    policy = profile[FIELD]
    _, marks, rates, interval = markets
    tape, step, hashes = source
    basis = terms["takeProfit"]["triggerPrice"] if terms else "last"
    timer = terms["timeExit"].get("bars") if terms else hold
    signal_step = sweep_minutes(profile)*60_000
    paper = profile.get("paperExecution")
    tick = spec.tick_size
    cash = D(str(profile["initialCapitalUsdt"]))
    equity, trades, settlements, errors = [cash], [], [], set(issues)
    position, through, skipped = None, start, 0
    levels = {}
    for side in ("long", "short"):
        if policy["mode"] == VENUE:
            ref = (references or {}).get(f"{symbol}:{side}")
            if not ref:
                errors.add(f"missing_leverage:{symbol}:{side}")
                continue
            levels[side] = ref["leverage"]
        else:
            levels[side] = policy.get("multiplier", 1)

    for ts in range(start, end, step):
        if errors:
            break
        parent = ts//STEP*STEP
        bar, trigger = tape["last"].get(ts), tape[basis].get(ts)
        mark = marks.get(parent)
        if not valid(bar) or not valid(trigger) or not mark:
            errors.add("missing_or_invalid_exit_bar")
            break
        op, high, low, _ = bar
        if position and (ts in rates or interval and ts % interval == 0):
            if ts not in rates or parent != ts:
                errors.add("missing_expected_settlement")
                break
            amount = -position["qty"]*mark[0]*rates[ts]
            position["funding"] += amount
            cash += amount
            settlements.append(dict(settlement_ms=ts, mark=str(mark[0]), rate=str(rates[ts]),
                                    signed_quantity=str(position["qty"]), usdt=str(amount)))
        sign = signals.get(ts-signal_step) if ts == parent and ts > start else None
        due = ts + timer*signal_step if timer else None
        if (sign and not position and cash > 0 and (terms or paper or due < end)):
            side = "long" if sign > 0 else "short"
            leverage = levels[side]
            wide = paper and "maxSpreadBps" in paper and 20_000*tick > D(str(paper["maxSpreadBps"]))*op
            px = fill(op+(sign*tick if paper else 0), sign, tick)
            if px <= 0:
                errors.add("nonpositive_entry_fill")
                break
            qty = D(0) if wide else size(cash, px, leverage, spec)
            if qty:
                margin, fee = qty*px/leverage, qty*px*FEE
                try:
                    receipt = (roi.historical(terms, profile["exitPolicy"]["history"], symbol, side,
                                              px, qty, leverage, tick) if terms else None)
                    liq_ts, level = native_liquidation(tape["last"], ts, min(due or end, end), step,
                                                       px, sign*qty, leverage, margin, tick,
                                                       target=receipt, triggers=tape[basis])
                except ValueError as exc:
                    errors.add(str(exc))
                    break
                position = dict(qty=sign*qty, entry=px, fee=fee, funding=D(0), due=due, roi=receipt,
                                liq_ts=liq_ts, level=level, entry_cost=sign*qty*(px-op),
                                evidence=dict(entry_ms=ts, signal_bar_open_ms=ts-signal_step, entry=str(px),
                                    signed_quantity=str(sign*qty), leverage=leverage, initial_margin_usdt=str(margin),
                                    entry_notional_usdt=str(qty*px), equity_before_usdt=str(cash),
                                    entry_fee=str(fee), roi=receipt, native_fixed_pct=100*leverage))
                cash -= fee
            else:
                skipped += 1
        if position:
            p = position
            qty, receipt = p["qty"], p["roi"]
            direction = -1 if qty > 0 else 1
            timed = p["due"] is not None and ts >= p["due"]
            gap = bool(receipt and roi.touched(receipt, trigger[0]))
            hit = bool(receipt and (gap or roi.touched(receipt, trigger[1 if qty > 0 else 2])))
            # An opening TP precedes intrabar extremes. Without tick chronology
            # prefer liquidation when both intrabar thresholds were crossed.
            liquidated = ts == p["liq_ts"] and not gap
            if timed or hit or liquidated:
                price = op
                intrabar = not timed and not gap
                if liquidated:
                    price = min(op, p["level"]) if qty > 0 else max(op, p["level"])
                elif intrabar:
                    price = D(receipt["targetPrice"]) if basis == "last" else (low if qty > 0 else high)
                px = fill(price+(direction*tick if paper else 0), direction, tick)
                if px <= 0:
                    errors.add("nonpositive_exit_fill")
                    break
                fee = abs(qty)*px*FEE
                gain = qty*(px-p["entry"])-fee
                cash += gain
                trades.append(dict(**p["evidence"], exit_ms=ts+step-1 if intrabar else ts,
                    exit_bar_open_ms=parent, exit=str(px), exit_order_mode="market",
                    exit_reason="liquidation" if liquidated else "time" if timed else "take_profit",
                    liquidation_price=str(p["level"]) if liquidated else None,
                    target=receipt["targetPrice"] if receipt else None, exit_fee=str(fee),
                    funding=str(p["funding"]), net_usdt=str(gain-p["fee"]+p["funding"]),
                    execution_cost_usdt=str(p["entry_cost"]+qty*(price-px)),
                    ambiguous_bars=int(hit and (liquidated or timed)), equity_after_usdt=str(cash)))
                position = None
        if ts+step == parent+STEP:
            equity.append(cash+(position["qty"]*(mark[1]-position["entry"]) if position else 0))
            through = ts+step

    complete = not errors and through == end
    marked = None
    if position and complete:
        net = equity[-1]-cash-position["fee"]+position["funding"]
        marked = dict(**position["evidence"], net_marked_usdt=str(net), funding=str(position["funding"]))
    verdict = campaign_screen([t["net_usdt"] for t in trades], equity, complete=complete, profile=profile)
    details = dict(roi_exit=terms, roi_statistics=roi.statistics(trades),
                   roi_history=profile["exitPolicy"]["history"]["mode"]) if terms else {}
    return dict(**verdict, **details, ledger_complete=complete, trades=len(trades), trade_ledger=trades,
                funding_ledger=settlements, data_issues=sorted(errors), equity=list(map(str, equity)),
                equity_through_ms=through, open_position_at_oos_end=bool(marked) if complete else None,
                position_at_last_mark=marked, open_net_marked_usdt=marked["net_marked_usdt"] if marked else "0",
                final_equity=str(equity[-1]) if complete else None,
                return_pct=str((equity[-1]/equity[0]-1)*100) if complete else None,
                net_funding_usdt=str(sum((D(t["usdt"]) for t in settlements), D(0))),
                slippage_usdt=str(sum((D(t["execution_cost_usdt"]) -
                    (abs(D(t["signed_quantity"]))*tick*2 if paper else 0) for t in trades), D(0))),
                execution_interval_ms=step, execution_sha256=hashes, liquidity="simulated_without_historical_depth",
                backtest_leverage=policy, leverage_by_side=levels, liquidation_model=CAPABILITY["liquidation"],
                liquidations=sum(t["exit_reason"] == "liquidation" for t in trades), skipped_entries=skipped)
