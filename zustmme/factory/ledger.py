"""Single-position linear USDT paper ledger for the predeclared timer exits."""
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext
from fractions import Fraction
from quantinsight.structure_flow.bybit_factory import screen_oos as quantinsight_screen
from market import STEP
from research_profile import DEFAULT_PROFILE, FEE_BPS, SLIPPAGE_BPS, sweep_minutes

D = Decimal
FEE = D(str(FEE_BPS)) / 10_000
SLIPPAGE = D(str(SLIPPAGE_BPS)) / 10_000


def _finite_decimal(amount):
    # Sums of finite decimal USDT amounts have a terminating decimal expansion.
    with localcontext() as ctx:
        ctx.prec = len(str(abs(amount.numerator))) + len(str(amount.denominator)) * 4 + 2
        return str(D(amount.numerator) / D(amount.denominator))


def campaign_screen(net_closed_pnls, equity, *, complete, profile=DEFAULT_PROFILE):
    """Keep the exact evidence for independent admission of the same campaign by the Monitor."""
    verdict = quantinsight_screen(net_closed_pnls, equity, complete=complete,
                                 initial_capital=profile["initialCapitalUsdt"],
                                 min_profit_factor=profile["minProfitFactorExclusive"],
                                 max_drawdown_pct=profile["maxDrawdownPctInclusive"])
    unavailable = verdict["outcome"] == "UNAVAILABLE"
    if "whatIf" in profile:
        from whatif import screen
        verdict = screen(verdict, net_closed_pnls, profile["whatIf"], complete)
    if unavailable:
        return verdict
    pnl = [Fraction(str(x)) for x in net_closed_pnls]
    gains = sum((p for p in pnl if p > 0), Fraction(0))
    losses = -sum((p for p in pnl if p < 0), Fraction(0))
    peak, drawdown = Fraction(str(equity[0])), Fraction(0)
    for amount in equity:
        current = Fraction(str(amount))
        peak = max(current, peak)
        drawdown = max(drawdown, (peak - current) / peak)
    limit = Fraction(str(profile["maxDrawdownPctInclusive"]))
    if profile.get("drawdownComparison") == "lt" and 100 * drawdown == limit:
        verdict["outcome"] = "FAIL"
        verdict["reasons"].append("max_drawdown_not_below_strict_limit")
    return dict(verdict,
                net_gains_usdt=_finite_decimal(gains), net_losses_usdt=_finite_decimal(losses),
                max_drawdown_fraction=[drawdown.numerator, drawdown.denominator])


def fill(price, side, tick):
    slipped = price * (1 + side * SLIPPAGE)
    rounding = ROUND_CEILING if side > 0 else ROUND_FLOOR
    return (slipped / tick).to_integral_value(rounding=rounding) * tick


def simulate(raw, markets, native, spec, hold, beginning, end, *, input_issues=(), profile=DEFAULT_PROFILE,
             use_available_equity=False):
    prices, marks, rates, interval = markets
    signal_step = sweep_minutes(profile) * 60_000
    capital = D(str(profile["initialCapitalUsdt"]))
    fixed_notional = D(str(profile.get("fixedQuoteUsdt", DEFAULT_PROFILE["fixedQuoteUsdt"])))
    cash = capital
    equity, trades, issues = [capital], [], set(input_issues)
    position = None
    cashflows = []
    for ts in range(beginning, end, STEP):
        row, mark = prices.get(ts), marks.get(ts)
        if row is None or mark is None:
            issues.add("missing_last_or_mark")
            break
        # A settlement occurs just before fills at the same scheduled opening in this simulation.
        if position and (ts in rates or ts % interval == 0):
            if ts not in rates:
                issues.add("missing_expected_settlement")
            else:
                amount = -position["qty"] * mark[0] * rates[ts]
                position["funding"] += amount
                cash += amount
                cashflows.append({"settlement_ms": ts, "mark": str(mark[0]), "rate": str(rates[ts]),
                                  "signed_quantity": str(position["qty"]), "usdt": str(amount)})
        if position and ts >= position["entry_ms"] + hold * signal_step:
            qty = position["qty"]
            px = fill(row[0], -1 if qty > 0 else 1, spec.tick_size)
            exit_gain = qty * (px - position["entry"]) - abs(qty) * px * FEE
            cash += exit_gain
            trades.append(dict(entry_ms=position["entry_ms"], exit_ms=ts, signed_quantity=str(qty),
                               entry=str(position["entry"]), exit=str(px),
                               net_usdt=str(exit_gain - position["fee"] + position["funding"])))
            position = None
        elif not position and ts + hold * signal_step < end:
            side = native.get(ts - signal_step) if ts > beginning else None
            if side:
                px = fill(row[0], side, spec.tick_size)
                if px <= 0:
                    issues.add("nonpositive_fill")
                    break
                # Reserve the opening fee from the same balance as the order notional.
                notional = cash / (1 + FEE) if use_available_equity else fixed_notional
                qty = (notional / px / spec.quantity_step).to_integral_value(rounding=ROUND_FLOOR) * spec.quantity_step
                if qty >= spec.minimum_quantity and qty * px >= spec.minimum_notional and cash >= qty * px * (1 + FEE):
                    charge = qty * px * FEE
                    cash -= charge
                    position = dict(entry_ms=ts, entry=px, qty=side * qty, fee=charge, funding=D(0))
        equity.append(cash + (position["qty"] * (mark[1] - position["entry"]) if position else 0))
    if position:
        issues.add("open_position_at_end")
    verdict = campaign_screen([p["net_usdt"] for p in trades], equity, complete=not issues, profile=profile)
    return dict(**verdict, trades=len(trades), ledger_complete=not issues, data_issues=sorted(issues),
                final_equity=str(equity[-1]), net_funding_usdt=str(sum((D(x["usdt"]) for x in cashflows), D(0))),
                trade_ledger=trades, funding_ledger=cashflows, equity=[str(x) for x in equity])
