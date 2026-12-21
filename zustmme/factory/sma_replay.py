"""Paper replay for the QuantInsight SMA close-entry, delayed-bracket policy."""
from decimal import Decimal, ROUND_FLOOR

from ledger import campaign_screen
from sma_crossover import STEP_MS, advance_bracket, new_bracket

D = Decimal


def simulate(frame, receipts, spec, start, end, profile, marks, rates, interval):
    """Advance the same persisted bracket as the Monitor. All timestamps are UTC ms."""
    fee = D(str(profile["feeBps"])) / 10_000
    slip = D(str(profile["slippageBps"])) / 10_000
    from research_profile import available_equity
    nominal = None if available_equity(profile) else D(str(profile["fixedQuoteUsdt"]))
    cash = D(str(profile["initialCapitalUsdt"]))
    equity, trades, settlements, fills = [cash], [], [], []
    issues = set()
    position = None
    # Retain all actual settlements, including off-schedule events. Missing expected
    # settlements matter only during exposure. The timestamped mark prices the cashflow.
    expected = range(start + (-start % interval), end, interval)
    missing_exposed = 0
    due_by_bar = {}
    for stamp in sorted(set(expected) | set(rates)):
        if start <= stamp < end:
            due_by_bar.setdefault(stamp // STEP_MS * STEP_MS, []).append(stamp)

    for row in frame.itertuples():
        opened = row.Index.value // 1_000_000
        if opened < start or opened >= end:
            continue
        close = D(str(row.close))
        receipt = receipts[opened]
        can_enter = position is None
        if receipt["outcome"] == "UNAVAILABLE":
            issues.update(receipt["reasons"])
        if position:
            bracket, hit = advance_bracket(position["bracket"], opened, row.open, row.high, row.low, close)
            position["bracket"] = bracket
            for stamp in due_by_bar.get(opened, ()):
                if hit and stamp > hit["at_ms"]:
                    if hit["time_basis"] == "bar_intrabar_unknown" and rates.get(stamp) != 0:
                        issues.add("settlement_order_within_exit_bar_unknown")
                    continue
                if stamp not in rates or stamp not in marks:
                    missing_exposed += 1
                    issues.add("missing_funding_rate_or_settlement_mark")
                    continue
                mark = marks[stamp][0]
                amount = -position["qty"] * mark * rates[stamp]
                cash += amount
                position["funding"] += amount
                settlements.append(dict(settlement_ms=stamp, mark=str(mark), rate=str(rates[stamp]),
                                        signed_quantity=str(position["qty"]), usdt=str(amount)))
            if hit:
                price = D(hit["price"]) * (1 - slip)
                qty = position["qty"]
                commission = qty * price * fee
                gain = qty * (price - position["entry"])
                cash += gain - commission
                trade = dict(event_id=bracket["event_id"], entry_ms=position["entry_ms"], exit_ms=hit["at_ms"],
                             entry=str(position["entry"]), exit=str(price), signed_quantity=str(qty),
                             exit_reason=hit["reason"], time_basis=hit["time_basis"], bracket=bracket,
                             fees_usdt=str(commission + position["fee"]), funding_usdt=str(position["funding"]),
                             net_usdt=str(gain - commission - position["fee"] + position["funding"]))
                trades.append(trade)
                fills.append(dict(event_id=bracket["event_id"], action="exit", at_ms=hit["at_ms"],
                                  price=str(price), quantity=str(qty), fee=str(commission), reason=hit["reason"]))
                position = None
                can_enter = hit["time_basis"] != "bar_close"
        if can_enter and cash > 0 and receipt["outcome"] == "PASS":
            price = close * (1 + slip)
            affordable = cash / (1 + fee) if nominal is None else min(nominal, cash / (1 + fee))
            qty = (affordable / price / spec.quantity_step).to_integral_value(rounding=ROUND_FLOOR) * spec.quantity_step
            if qty >= spec.minimum_quantity and qty * price >= spec.minimum_notional:
                commission = qty * price * fee
                cash -= commission
                position = dict(entry_ms=receipt["confirmed_at_ms"], entry=price, qty=qty, fee=commission,
                                funding=D(0), bracket=new_bracket(receipt))
                fills.append(dict(event_id=receipt["event_id"], action="entry", at_ms=position["entry_ms"],
                                  price=str(price), quantity=str(qty), fee=str(commission)))
        equity.append(cash + (position["qty"] * (close - position["entry"]) if position else 0))
    verdict = campaign_screen([t["net_usdt"] for t in trades], equity, complete=not issues, profile=profile)
    coverage = dict(interval_minutes=interval // 60_000, expected_events=len(expected),
                    observed_events=sum(start <= t < end for t in rates),
                    applied_settlements=len(settlements), missing_during_exposure=missing_exposed)
    verdict.update(funding_coverage=coverage, trades=len(trades), ledger_complete=not issues, data_issues=sorted(issues),
                   final_equity=str(equity[-1]), equity_through_ms=end - 1,
                   net_funding_usdt=str(sum((D(f["usdt"]) for f in settlements), D(0))))
    position_at_end = ({**position, **{k: str(position[k]) for k in ("entry","qty","fee","funding")}}
                       if position else None)
    ledger = dict(equity=[str(e) for e in equity], trade_ledger=trades, fills=fills,
                  funding_ledger=settlements, position_at_last_mark=position_at_end)
    return verdict, ledger
