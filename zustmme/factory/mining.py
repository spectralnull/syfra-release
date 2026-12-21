"""The optimizer consumes only pre-cut ledger callbacks. No market or strategy imports."""
from decimal import Decimal as D
from statistics import median
from random import Random
from parametric import digest


def quantiles(sample):
    xs = sorted(sample)
    return {str(q): str(xs[(len(xs)*q+99)//100-1]) for q in (5, 50, 95)}


def blocks(days, cfg):
    """Circular moving blocks of net daily returns, rescaled at the new equity."""
    rng = Random(cfg["seed"])
    width = cfg["blockDays"]
    if len(days) < width:
        raise ValueError("insufficient_days_for_blocks")
    returns, drops = [], []
    for _ in range(cfg["simulations"]):
        cash = peak = D(1)
        dd = D(0)
        for i in range(0, len(days), width):
            j = rng.randrange(len(days))
            for offset in range(min(width, len(days)-i)):
                cash *= 1 + days[(j+offset) % len(days)]
                peak = max(peak, cash)
                dd = max(dd, 1 - cash/peak)
        returns.append(100*(cash-1))
        drops.append(100*dd)
    return dict(method="Factory.compound_blocks", seed=cfg["seed"], simulations=len(returns),
                blockDays=width, days=len(days), inputHash=digest(list(map(str,days))),
                returnPct=quantiles(returns), drawdownPct=quantiles(drops))


def daily_diagnostic(deltas, initial, cfg):
    """Native additive portfolio statistic. It must never decide a compounded simulation."""
    import numpy as np
    from mm_engine.montecarlo.api import mc_from_daily_blocks
    result = mc_from_daily_blocks(np.array(deltas, dtype=float), float(initial), n_sims=cfg["simulations"],
                    bloco_dias=cfg["blockDays"], return_samples=0,
                    seed=cfg["seed"], rnd=np.random.default_rng(cfg["seed"]))
    if result["n_simulations"] != cfg["simulations"]:
        raise ValueError("native_simulation_count")
    return dict(method="AlgoMaker.mc_from_daily_blocks", additive=True, gate=False, seed=cfg["seed"],
                simulations=result["n_simulations"], inputHash=digest(list(map(str,deltas))),
                profitablePct=float(result["profitable_pct"]))


def measure(book, bars_per_day):
    if not book["ledger_complete"]:
        raise ValueError("incomplete_ledger")
    curve = list(map(D, book["equity"]))
    if min(curve) <= 0 or (len(curve)-1) % bars_per_day:
        raise ValueError("invalid_equity_or_clock")
    peak, dd = curve[0], D(0)
    for amount in curve:
        peak = max(peak, amount)
        dd = max(dd, 1-amount/peak)
    net = [D(t["net_usdt"]) for t in book["trade_ledger"]]
    profits = [x for x in net if x > 0]
    fees, slip, funding = (D(book[k]) for k in ("fees_usdt","slippage_usdt","net_funding_usdt"))
    amount = curve[-1]-curve[0]
    obs = dict(trades=len(net), returnPct=str(100*amount/curve[0]), drawdownPct=str(100*dd),
               fees=str(fees), slippage=str(slip), funding=str(funding),
               net=str(amount), gross=str(amount + fees + slip - funding),
               concentration=str(max(profits)/sum(profits)) if profits else None,
               openAtCut=book["open_position"] is not None, ledgerHash=digest(book))
    return obs, curve[::bars_per_day]


def assess(point, plan, evaluate, bars_per_day, diagnostic=daily_diagnostic):
    cfg = plan["criteria"]
    windows, days, deltas, reasons = [], [], [], []
    stress = {"fees": [], "slippage": [], "delay": []} if plan["stages"]["robustness"] else {}
    validation_pnls = []
    pooled = plan.get("whatIf") if plan.get("mode") == "robustness" else None
    for a,b,c in plan["windows"]:
        train,_ = measure(evaluate(a,b,"baseline"), bars_per_day)
        book = evaluate(b,c,"baseline")
        valid, curve = measure(book, bars_per_day)
        if pooled:
            validation_pnls.extend(t["net_usdt"] for t in book["trade_ledger"])
        windows.append(dict(train=train, validation=valid))
        if train["trades"] < cfg["minTrainTrades"]:
            reasons.append("training_sample")
        for x,y in zip(curve,curve[1:]):
            days.append(y/x-1)
            deltas.append(y-x)
        for scenario in stress:
            stress[scenario].append(measure(evaluate(b,c,scenario), bars_per_day)[0])
    trades = sum(w["validation"]["trades"] for w in windows)
    returns = [D(w["validation"]["returnPct"]) for w in windows]
    worst = max(D(w["validation"]["drawdownPct"]) for w in windows)
    positive = sum(r>0 for r in returns)
    if trades < cfg["minTrades"]:
        reasons.append("validation_sample")
    if positive < cfg["minPositive"]:
        reasons.append("positive_windows")
    result = dict(parameters=point, windows=windows, trades=trades, positive=positive,
                  medianPct=str(median(returns)), worstDrawdownPct=str(worst), stresses=stress)
    if stress:
        result["mc"] = blocks(days, cfg)
        try:
            if not plan["stages"]["dailyDiagnostic"]:
                raise ImportError("native_daily_blocks_missing")
            result["dailyDiagnostic"] = diagnostic(deltas, plan["initial"], cfg)
        except (ImportError, KeyError, TypeError, ArithmeticError, ValueError, RuntimeError) as exc:
            result["dailyDiagnostic"] = dict(unavailable=type(exc).__name__, gate=False)
        if D(result["mc"]["drawdownPct"]["95"]) > cfg["maxMcDrawdownPct"]:
            reasons.append("mc_drawdown")
        if cfg["requireStress"]:
            reasons.extend("stress_"+name for name, rows in stress.items()
                           if median(D(r["returnPct"]) for r in rows) <= 0)
    if pooled:
        import whatif
        result["whatIf"] = whatif.evaluate(validation_pnls, pooled, scope="pooled_validation")
        reasons.extend(whatif.failures(result["whatIf"]))
    return dict(result, reasons=sorted(set(reasons)))


def freeze(plan, symbol, rows, data_hash):
    ordered = sorted(rows, key=lambda row: tuple(row["parameters"][k] for k in sorted(row["parameters"])))
    if [r["parameters"] for r in ordered] != plan["grid"]:
        raise ValueError("incomplete_grid")
    if plan["stages"]["sensitivity"]:
        for i,row in enumerate(ordered):
            row["neighbors"] = [dict(parameters=other["parameters"], medianPct=other.get("medianPct"),
                                     reasons=other["reasons"]) for other in ordered[max(0,i-1):i+2] if other is not row]
    eligible = [r for r in ordered if not r["reasons"]]
    # Stable sort: the canonical parameter tuple is the final tie breaker.
    winner = min(eligible, key=lambda r: (-D(r["medianPct"]),D(r["worstDrawdownPct"])), default=None)
    record = dict(symbol=symbol, planHash=digest(plan), dataHash=data_hash, trials=len(ordered),
                  evidenceHash=digest(ordered), parameters=winner["parameters"] if winner else None,
                  status="selected" if winner else "abstained")
    return dict(record, hash=digest(record))
