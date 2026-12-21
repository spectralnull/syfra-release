"""Paper OOS execution from public LAST candles. A modeled two-tick spread is not observed BBO."""
from decimal import Decimal as D, ROUND_FLOOR

from ledger import FEE, campaign_screen, fill
from market import STEP
from research_profile import sweep_minutes
from sweep_bracket import exit_touch, paper_levels


def reference_limit(last, tick, direction, bound):
    # Passive buy at the modeled bid, passive sell at the modeled ask.
    px = last - direction * tick
    return px if bound is None else (min(px, bound) if direction > 0 else max(px, bound))


def advance_order(order, stamp, last, tick):
    direction, mode = order["direction"], order["mode"]
    opposite = last + direction * tick
    if opposite <= 0 or (last - tick) <= 0:
        return None
    if mode == "market":
        price = fill(opposite, direction, tick)
        return price if price > 0 else None
    if stamp <= order.get("observed", -1):
        return None
    order["observed"] = stamp
    current = order.get("limit")
    if current is not None and direction * (opposite - current) <= 0:
        return current
    desired = reference_limit(last, tick, direction, order.get("bound"))
    if current is None:
        order["limit"] = desired
    elif desired != current and (mode == "chase_continuous" or (mode == "chase_once" and not order.get("amended"))):
        order.update(limit=desired, amended=True)
    return None


def quantity(cash, price, policy, profile, spec):
    leverage = D(str(policy.get("leverage", 1)))
    cost = 1 / leverage + FEE
    if profile.get("backtestSizing") == "available_equity":
        # One independent OOS test. Wallet leverage and shared slots belong to the Monitor.
        cost = 1 + FEE
        nominal = cash / cost
    elif policy.get("positionSizing") == "margin_per_slot":
        budget = cash / profile.get("maxPositions", 1)
        nominal = budget / cost
    else:
        nominal = min(D(str(profile["fixedQuoteUsdt"])), cash / cost)
    qty = (nominal / price / spec.quantity_step).to_integral_value(rounding=ROUND_FLOOR) * spec.quantity_step
    if qty < spec.minimum_quantity or qty * price < spec.minimum_notional or qty * price * cost > cash:
        return D(0)
    return qty


def simulate_paper(markets, extrema, directions, spec, start, end, *, profile, hold, minutes=None, signal_extrema=None, input_issues=()):
    prices, marks, rates, interval = markets
    signal_step = sweep_minutes(profile) * 60_000
    if signal_extrema is None:
        signal_extrema = extrema
    policy = profile["paperExecution"]
    multiple = profile.get("riskRewardMultiple", 3)
    tick = spec.tick_size
    step = 60_000 if minutes is not None else STEP
    cash = D(str(profile["initialCapitalUsdt"]))
    spread_limit = D(str(policy["maxSpreadBps"])) if "maxSpreadBps" in policy else None
    equity, trades, funding, issues = [cash], [], [], set(input_issues)
    entry = position = exit_order = last_mark = None
    through = start

    def close(px, stamp, trigger, reason):
        nonlocal position, cash, exit_order
        if px <= 0:
            issues.add("nonpositive_exit_fill")
            return
        qty = position["qty"]
        fee = abs(qty) * px * FEE
        gain = qty * (px - position["entry"]) - fee
        cash += gain
        trades.append(dict(signal_bar_open_ms=position["signal"], entry_ms=position["time"],
                           exit_ms=stamp, exit_bar_open_ms=(stamp // STEP)*STEP,
                           signed_quantity=str(qty), entry=str(position["entry"]), exit=str(px),
                           trigger=str(trigger), exit_reason=reason,
                           exit_order_mode=exit_order["mode"],
                           stop=str(position["stop"]) if position["stop"] is not None else None,
                           target=str(position["target"]) if position["target"] is not None else None,
                           entry_fee=str(position["fee"]), exit_fee=str(fee), funding=str(position["funding"]),
                           net_usdt=str(gain - position["fee"] + position["funding"])))
        position = exit_order = None

    def admit(stamp, last):
        nonlocal entry, position, cash
        if not entry:
            return
        due = entry["signal"] + signal_step + hold * signal_step if hold is not None else None
        if stamp > entry["expires"] or (due is not None and stamp >= due):
            entry = None
            return
        if cash <= 0 or last <= tick:
            return
        if spread_limit is not None and 20_000 * tick > spread_limit * last:
            return
        previous = dict(entry)
        px = advance_order(entry, stamp, last, tick)
        price = px if px is not None else entry.get("limit")
        if price is None:
            return
        direction, signal = entry["direction"], entry["signal"]
        side = "long" if direction > 0 else "short"
        stop = target = None
        if hold is None:
            wick = signal_extrema[signal][1 if direction > 0 else 0]
            try:
                stop, target = paper_levels(side, price, wick, tick, multiple)
            except ValueError:
                # Keep the previous quote if an amendment would invalidate the bracket.
                entry = previous if px is None and "limit" in previous else None
                return
        if "qty" not in entry or (px is None and price != previous.get("limit")):
            capacity = quantity(cash, price, policy, profile, spec)
            if capacity == 0:
                entry = previous if px is None and "limit" in previous else None
                return
            entry["qty"] = min(entry.get("qty", capacity), capacity)
        if px is None:
            return
        qty = entry["qty"]
        entry = None
        fee = qty * px * FEE
        cash -= fee
        position = dict(qty=direction*qty, side=side, stop=stop, target=target, time=stamp, signal=signal,
                        entry=px, funding=D(0), fee=fee)

    def exits(stamp, op, high, low, *, point):
        nonlocal exit_order
        if not position:
            return
        direction = -1 if position["qty"] > 0 else 1
        event = None
        # Once triggered, a resting stop owns this exit until filled. Its OCO target
        # cannot execute, even if LAST subsequently moves back through the target.
        stop_working = exit_order is not None and exit_order["reason"] == "stop_loss"
        if position["stop"] is not None and not stop_working:
            event = exit_touch(position["side"], op, high, low, position["stop"], position["target"])
            if exit_order:
                stop = position["stop"]
                if position["qty"] > 0 and low <= stop:
                    event = ("stop_loss", min(op, stop))
                elif position["qty"] < 0 and high >= stop:
                    event = ("stop_loss", max(op, stop))
        if event and event[0] == "stop_loss":
            # A working take profit stays suspended while the stop owns this position.
            exit_order = None
        if exit_order is None:
            due = point and hold is not None and stamp >= position["signal"] + signal_step + hold * signal_step
            if event is None and not due:
                return
            reason, trigger = event if event else ("time", op)
            mode = policy.get("stopMode", "market") if reason == "stop_loss" else policy["exitMode"]
            exit_order = dict(mode=mode, direction=direction, reason=reason, trigger=trigger,
                              bound=position["target"] if reason == "take_profit" else None)
            px = advance_order(exit_order, stamp, trigger, tick)
        elif point:
            px = advance_order(exit_order, stamp, op, tick)
        else:
            return
        if px is not None:
            close(px, stamp, exit_order["trigger"], exit_order["reason"])

    for ts in range(start, end, step):
        parent = ts // STEP * STEP
        row, mark, bounds = prices.get(parent), marks.get(parent), extrema.get(parent)
        if row is None or mark is None or bounds is None:
            issues.add("missing_last_or_mark")
            break
        bar = minutes.get(ts) if minutes is not None else (row[0], *bounds, row[1])
        if bar is None:
            issues.add("missing_execution_minute")
            break
        op, high, low, last = bar
        if not 0 < low <= min(op, last) <= max(op, last) <= high:
            issues.add("invalid_last_ohlc")
            break
        if ts == parent and position and (ts in rates or ts % interval == 0):
            if ts not in rates:
                issues.add("missing_expected_settlement")
            else:
                paid = -position["qty"] * mark[0] * rates[ts]
                position["funding"] += paid
                cash += paid
                funding.append(dict(settlement_ms=ts, mark=str(mark[0]), rate=str(rates[ts]),
                                    signed_quantity=str(position["qty"]), usdt=str(paid)))

        if entry and ts > entry["expires"]:
            entry = None
        if ts == parent and not entry and not position and ts > start and directions.get(ts - signal_step):
            entry = dict(mode=policy["entryMode"], signal=ts-signal_step, direction=directions[ts-signal_step],
                         expires=ts + profile["entryWindowSeconds"] * 1000)
        admit(ts, op)
        exits(ts, op, op, op, point=True)
        # Opening print precedes intrabar extremes. When both touch, use the stop first.
        # Assign unresolved intrabar touches to the completed candle, never an invented second.
        close_stamp = ts + step - 1
        if position:
            exits(close_stamp, op, high, low, point=False)
            exits(close_stamp, last, last, last, point=True)
        # Passive entries can also match against the next observed close. It cannot use
        # earlier extremes to close a trade that was admitted only at this last print.
        admit(close_stamp, last)
        if position and position["time"] == close_stamp:
            exits(close_stamp, last, last, last, point=True)
        if ts + step == parent + STEP:
            last_mark = mark[1]
            equity.append(cash + (position["qty"] * (last_mark - position["entry"]) if position else 0))
            through = ts + step
        if issues:
            break

    complete = not issues and through == end
    marked = None
    if position and last_mark is not None:
        unrealized = position["qty"] * (last_mark - position["entry"])
        net = unrealized + position["funding"] - position["fee"]
        marked = dict(side=position["side"], signal_bar_open_ms=position["signal"], entry_ms=position["time"],
                      entry=str(position["entry"]), signed_quantity=str(position["qty"]), entry_fee=str(position["fee"]),
                      stop=str(position["stop"]) if position["stop"] is not None else None,
                      target=str(position["target"]) if position["target"] is not None else None,
                      mark=str(last_mark), mark_as_of_ms=through, gross_unrealized_usdt=str(unrealized),
                      posted_funding_usdt=str(position["funding"]), net_marked_usdt=str(net) if complete else None)
        if exit_order:
            marked["pending_exit"] = {"reason": exit_order["reason"], "mode": exit_order["mode"],
                                      "trigger": str(exit_order["trigger"]),
                                      "limit": str(exit_order["limit"]) if "limit" in exit_order else None}
    verdict = campaign_screen([trade["net_usdt"] for trade in trades], equity, complete=complete, profile=profile)
    return dict(**verdict, trades=len(trades), data_issues=sorted(issues), ledger_complete=complete,
                final_equity=str(equity[-1]) if complete else None, equity_through_ms=through,
                open_position_at_oos_end=(position is not None) if complete else None, position_at_last_mark=marked,
                open_net_marked_usdt=(marked["net_marked_usdt"] if marked else "0") if complete else None,
                net_funding_usdt=str(sum((D(r["usdt"]) for r in funding), D(0))),
                trade_ledger=trades, funding_ledger=funding, equity=[str(e) for e in equity])
