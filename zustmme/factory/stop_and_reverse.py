"""Single-contract stop-and-reverse execution policy for signed, confirmed events."""
from decimal import Decimal as D, ROUND_CEILING, ROUND_FLOOR

from ledger import campaign_screen

from position_policy import ACCOUNTING as VERSION, VERSION as POLICY, Event, decide, target
from position_size import affordable_quantity
from position_producers import selected, catalog
import hashlib
import json


def simulate(market, events, spec, start, end, step, profile, *, scope=None):
    """Event keys are bar openings. Settlement precedes both legs at the next open."""
    if not selected(profile):
        raise ValueError("unregistered_position_policy")
    leverage = catalog()[profile["exitMode"]]["backtestLeverage"]
    if profile.get("backtestLeverage", leverage) != leverage:
        raise ValueError("backtest_leverage_requires_liquidation_model")
    scope = scope or [profile.get("runId"), profile["preset"], getattr(spec, "symbol", "single")]
    import exit_policy
    terms = exit_policy.select(profile.get("exitPolicy"), None)
    if terms:
        from roi_replay import valid
        tape, interval_ms, hashes = profile["_exit_tape"]
        basis = terms["takeProfit"]["triggerPrice"]
    processed = set()
    prices, marks, rates, interval = market
    cash = D(str(profile["initialCapitalUsdt"]))
    fee = D(str(profile["feeBps"])) / 10000
    slip = D(str(profile["slippageBps"])) / 10000
    equity = [cash]
    trades, flows, fills, decisions, issues = [], [], [], [], []
    pos = None
    unrealized = D(0)

    def price(side):
        rounding = ROUND_CEILING if side > 0 else ROUND_FLOOR
        units = (opening * (1 + side * slip) / spec.tick_size).to_integral_value(rounding=rounding)
        if units <= 0:
            raise ValueError("nonpositive_execution_price")
        return units * spec.tick_size

    def record(leg, qty, px):
        cost = abs(qty) * px * fee
        fills.append(dict(id=identity + ":" + leg, trigger_event_id=event, leg=leg, at_ms=t,
                          position_policy=POLICY, opening=str(opening),
                          rounding_usdt=str(qty * (px - opening * (1 + side * slip))),
                          signed_quantity=str(qty), price=str(px), fee_usdt=str(cost),
                          slippage_usdt=str(qty * (px - opening))))
        return cost

    for t in range(start, end, step):
        if t not in prices or t not in marks:
            issues.append(f"missing_last_or_mark:{t}")
            break
        opening = prices[t][0]
        if pos and (t in rates or (interval is not None and t % interval == 0)):
            if t not in rates:
                issues.append(f"missing_expected_settlement:{t}")
                break
            flow = -pos["qty"] * marks[t][0] * rates[t]
            cash += flow
            pos["funding"] += flow
            flows.append(dict(settlement_ms=t, usdt=str(flow), rate=str(rates[t]),
                              signed_quantity=str(pos["qty"]), mark=str(marks[t][0])))
        signal, event = events.get(t-step,(0,None))
        actual = ("long" if pos["qty"] > 0 else "short") if pos else "flat"
        side = target(signal,actual)
        if t > start and t-step in events and (side or not isinstance(signal,list)):
            if side not in (-1, 1):
                raise ValueError("invalid_reversal_pulse")
            pulse = Event(event, profile["preset"], scope[-1], step, "long" if side == 1 else "short", t, t, t)
            identity = hashlib.sha256(json.dumps([*scope, event]).encode()).hexdigest()
            action = dict(trigger_event_id=event, at_ms=t, desired=side, event=vars(pulse), id=identity,
                          position_policy=POLICY, clock="historical_next_open", cash_before=str(cash))
            decisions.append(action)
            decision = decide(pulse, actual, opened=identity in processed)
            processed.add(identity)
            if decision.action == "hold":
                action["reason"] = decision.reason
            else:
                px = price(side)
                if decision.action == "close":
                    cost = record("close", -pos["qty"], px)
                    gain = pos["qty"] * (px - pos["entry"]) - cost
                    cash += gain
                    trades.append(dict(entry_ms=pos["entry_ms"], exit_ms=t, entry=str(pos["entry"]),
                                       exit=str(px), signed_quantity=str(pos["qty"]),
                                       net_usdt=str(gain - pos["fee"] + pos["funding"])))
                    action.update(closed_event=pos["event_id"], cash_after_close=str(cash))
                    pos = None
                    decision = decide(pulse, "flat", requires_close=True, closed=True)
                if isinstance(signal,list) and actual != "flat":
                    action["reason"] = "signal_exit"
                else:
                    if decision.action != "open":
                        raise ValueError(decision.reason)
                    qty = affordable_quantity(cash, px, spec.quantity_step, leverage, fee)
                    if qty <= 0 or qty * px * (D(1) / leverage + fee) > cash:
                        action["reason"] = "insufficient_balance"
                    elif qty < spec.minimum_quantity:
                        action["reason"] = "below_minimum_quantity"
                    elif qty * px < spec.minimum_notional:
                        action["reason"] = "below_minimum_notional"
                    else:
                        cost = record("open", side * qty, px)
                        cash -= cost
                        pos = dict(entry_ms=t, entry=px, qty=side * qty, fee=cost, funding=D(0), event_id=event)
                        action["reason"] = "opened"
            action["cash_after"] = str(cash)
            action["actual"] = (1 if pos["qty"] > 0 else -1) if pos else 0
        if terms and pos:
            if "roi" not in pos:
                pos["roi"] = exit_policy.historical(terms, profile["exitPolicy"]["history"], scope[-1],
                    "long" if pos["qty"] > 0 else "short", pos["entry"], abs(pos["qty"]), leverage, spec.tick_size)
            goal = pos["roi"]
            timer = terms["timeExit"].get("bars")
            for stamp in range(t, t+step, interval_ms):
                last, trigger = tape["last"].get(stamp), tape[basis].get(stamp)
                if not valid(last) or not valid(trigger):
                    issues.append("missing_exit_bar")
                    break
                side = -1 if pos["qty"] > 0 else 1
                due = timer and stamp >= pos["entry_ms"]+timer*step
                gap = exit_policy.touched(goal, trigger[0])
                touch = exit_policy.touched(goal, trigger[1 if side < 0 else 2])
                if not (due or gap or touch):
                    continue
                opening = last[0] if due or gap else (D(goal["targetPrice"]) if basis == "last"
                                                     else last[2 if side < 0 else 1])
                px = price(side)
                when = stamp if due or gap else stamp+interval_ms-1
                event = identity = pos["event_id"] + "/exit/" + str(when)
                cost = record("close", -pos["qty"], px)
                fills[-1]["at_ms"] = when
                gain = pos["qty"]*(px-pos["entry"])-cost
                cash += gain
                trades.append(dict(entry_ms=pos["entry_ms"], exit_ms=when, entry=str(pos["entry"]),
                    exit=str(px), signed_quantity=str(pos["qty"]), net_usdt=str(gain-pos["fee"]+pos["funding"]),
                    roi=goal, exit_reason="time" if due else "take_profit", ambiguous=not (due or gap)))
                pos = None
                break
        unrealized = pos["qty"] * (marks[t][1] - pos["entry"]) if pos else D(0)
        equity.append(cash + unrealized)
    signal, event = events.get(end-step,(0,None))
    side = target(signal,("long" if pos["qty"]>0 else "short") if pos else "flat")
    if side:
        pulse = Event(event, profile["preset"], scope[-1], step, "long" if side == 1 else "short", end, end, end)
        decisions.append(dict(trigger_event_id=event, id=hashlib.sha256(json.dumps([*scope, event]).encode()).hexdigest(),
                              event=vars(pulse), at_ms=end, desired=side, actual=(1 if pos["qty"]>0 else -1) if pos else 0,
                              cash_before=str(cash), cash_after=str(cash), clock="historical_next_open",
                              reason="no_next_open", position_policy=POLICY))
    verdict = campaign_screen([p["net_usdt"] for p in trades], equity, complete=not issues, profile=profile)
    if terms:
        verdict.update(roi_exit=terms, roi_history=profile["exitPolicy"]["history"]["mode"],
                       execution_interval_ms=interval_ms, execution_sha256=hashes,
                       roi_statistics=dict(takeProfits=sum(r.get("exit_reason")=="take_profit" for r in trades),
                                           timers=sum(r.get("exit_reason")=="time" for r in trades)))
    return dict(**verdict, trades=len(trades), ledger_complete=not issues, data_issues=issues,
                final_equity=str(equity[-1]), realized_net_usdt=str(cash - equity[0]),
                unrealized_usdt=str(unrealized), open_position={k: str(v) for k,v in pos.items()} if pos else None,
                net_funding_usdt=str(sum((D(x["usdt"]) for x in flows), D(0))),
                fees_usdt=str(sum((D(x["fee_usdt"]) for x in fills), D(0))),
                slippage_usdt=str(sum((D(x["slippage_usdt"]) for x in fills), D(0))),
                trade_ledger=trades, funding_ledger=flows, fills=fills, decisions=decisions, equity=list(map(str, equity)))
