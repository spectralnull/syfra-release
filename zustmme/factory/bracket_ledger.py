"""OOS accounting for a single, fixed sweep-wick 3R bracket with triggered market exits."""
from decimal import Decimal as D, ROUND_FLOOR

from ledger import FEE, campaign_screen, fill
from market import STEP
from research_profile import sweep_minutes
from sweep_bracket import exit_touch, levels


def simulate_bracket(markets, extrema, native, spec, beginning, end, *, profile, signal_extrema=None, input_issues=()):
    prices, marks, rates, interval = markets
    signal_step = sweep_minutes(profile) * 60_000
    if signal_extrema is None:
        signal_extrema = extrema
    cash = D(str(profile["initialCapitalUsdt"]))
    fixed = None if profile.get("backtestSizing") == "available_equity" else D(str(profile["fixedQuoteUsdt"]))
    equity, trades, funding, issues = [cash], [], [], set(input_issues)
    position, last_mark = None, None
    for ts in range(beginning, end, STEP):
        row, mark, bounds = prices.get(ts), marks.get(ts), extrema.get(ts)
        if row is None or mark is None or bounds is None:
            issues.add("missing_last_or_mark")
            break
        opening, close = row
        high, low = bounds
        if not (low > 0 and low <= min(opening, close) <= max(opening, close) <= high):
            issues.add("invalid_last_ohlc")
            break
        last_mark = mark[1]
        if position and (ts in rates or ts % interval == 0):
            if ts not in rates:
                issues.add("missing_expected_settlement")
            else:
                paid = -position["qty"] * mark[0] * rates[ts]
                position["funding"] += paid
                cash += paid
                funding.append(dict(settlement_ms=ts, mark=str(mark[0]), rate=str(rates[ts]),
                                    signed_quantity=str(position["qty"]), usdt=str(paid)))

        direction = native.get(ts - signal_step) if ts > beginning and position is None else None
        if direction:
            side = "long" if direction > 0 else "short"
            wick = signal_extrema[ts - signal_step][1 if direction > 0 else 0]
            entry = fill(opening, direction, spec.tick_size)
            if entry <= 0:
                issues.add("nonpositive_fill")
                break
            notional = cash / (1 + FEE) if fixed is None else fixed
            qty = (notional / entry / spec.quantity_step).to_integral_value(rounding=ROUND_FLOOR) * spec.quantity_step
            if (qty >= spec.minimum_quantity and qty * entry >= spec.minimum_notional
                    and cash >= qty * entry * (1 + FEE)):
                fee = qty * entry * FEE
                cash -= fee
                position = dict(side=side, entry=entry, entry_ms=ts, signal_ms=ts - signal_step,
                                qty=qty * direction, fee=fee, funding=D(0))
                try:
                    position["stop"], position["target"] = levels(side, entry, wick, spec.tick_size)
                except ValueError:
                    # The entry would have filled, but this bar cannot establish the requested bracket.
                    # Preserve its exposure at MARK and prevent admission of this incomplete simulation.
                    issues.add("invalid_bracket_at_fill")
                    equity.append(cash + position["qty"] * (mark[1] - entry))
                    break

        if position:
            touched = exit_touch(position["side"], opening, high, low, position["stop"], position["target"])
            if touched:
                reason, trigger = touched
                qty = position["qty"]
                px = fill(trigger, -1 if qty > 0 else 1, spec.tick_size)
                if px <= 0:
                    issues.add("nonpositive_exit_fill")
                    equity.append(cash + qty * (mark[1] - position["entry"]))
                    break
                exit_fee = abs(qty) * px * FEE
                gain = qty * (px - position["entry"]) - exit_fee
                cash += gain
                trades.append(dict(signal_bar_open_ms=position["signal_ms"], entry_ms=position["entry_ms"],
                                   exit_bar_open_ms=ts, exit_reason=reason, signed_quantity=str(qty),
                                   entry=str(position["entry"]), stop=str(position["stop"]), target=str(position["target"]),
                                   trigger=str(trigger), exit=str(px), entry_fee=str(position["fee"]),
                                   exit_fee=str(exit_fee), funding=str(position["funding"]),
                                   net_usdt=str(gain - position["fee"] + position["funding"])))
                position = None
        equity.append(cash + (position["qty"] * (mark[1] - position["entry"]) if position else 0))
    through = beginning + (len(equity) - 1) * STEP
    complete = not issues and through == end
    open_mark = None
    if position:
        qty = position["qty"]
        unrealized = qty * (last_mark - position["entry"])
        net_marked = unrealized - position["fee"] + position["funding"]
        open_mark = dict(side=position["side"], signal_bar_open_ms=position["signal_ms"], entry_ms=position["entry_ms"],
                         signed_quantity=str(qty), entry=str(position["entry"]), entry_fee=str(position["fee"]),
                         stop=str(position["stop"]) if "stop" in position else None,
                         target=str(position["target"]) if "target" in position else None,
                         mark=str(last_mark), mark_as_of_ms=through, gross_unrealized_usdt=str(unrealized),
                         posted_funding_usdt=str(position["funding"]), net_marked_usdt=str(net_marked) if complete else None)
    verdict = campaign_screen([p["net_usdt"] for p in trades], equity, complete=complete, profile=profile)
    return dict(**verdict, trades=len(trades), ledger_complete=complete, data_issues=sorted(issues),
                final_equity=str(equity[-1]) if complete else None, equity_through_ms=through,
                open_position_at_oos_end=(position is not None) if complete else None,
                open_net_marked_usdt=(open_mark["net_marked_usdt"] if open_mark else "0") if complete else None,
                net_funding_usdt=str(sum((D(x["usdt"]) for x in funding), D(0))),
                position_at_last_mark=open_mark, trade_ledger=trades, funding_ledger=funding, equity=[str(x) for x in equity])
