"""Read-only AlgoMaker Factory adapter. Historical and incremental calls use the same AST."""

from dataclasses import replace
import hashlib
from math import isclose, isfinite

import numpy as np
from mm_engine.backtest import api, runcfg
from mm_engine.backtest.engine_v2 import warmup_bars
from mm_engine.strategy import evaluator
from mm_engine.strategy.ast import StrategyDef

FIELDS = (
    "entry_time",
    "exit_time",
    "side",
    "entry_price",
    "exit_price",
    "qty",
    "fee_quote",
    "slip_quote",
    "pnl_quote",
    "entry_exec",
    "exit_exec",
    "reason",
    "partials",
)
SIGNALS = ("entry_long", "entry_short", "exit_long", "exit_short")


def operands(node, lag=0):
    if isinstance(node, list):
        for value in node:
            yield from operands(value, lag)
    if isinstance(node, dict):
        if node.get("kind") in ("series", "ref"):
            yield node, lag + node.get("shift", 0)
        else:
            for value in node.values():
                yield from operands(value, lag)
                if node.get("kind") in ("crossover", "crossunder"):
                    yield from operands(value, lag + 1)


def compile_member(m):
    sd = m["rules"]
    if not any(sd.get(k) for k in ("entry", "entry_long", "entry_short")):
        raise ValueError("Entrada nativa ausente.")
    if sd.get("_genoma_oculto") or sd.get("_pair"):
        raise ValueError("Regras ocultas ou série adicional necessária.")
    if (sd.get("_run_cfg") or {}).get("precision", "ohlc") != "ohlc":
        raise ValueError("A precisão gravada exige outro feed intrabar.")
    model = StrategyDef.model_validate(sd)
    ids = {i.id for i in model.indicators}
    for key in (*SIGNALS, "entry", "exit"):
        for op, lag in operands(sd.get(key)):
            if lag < 0 or lag > 10000 or op["kind"] == "ref" and op["id"] not in ids:
                raise ValueError("Referência ou atraso inválido em " + key)
    return model


def ready_offset(m, history, model):
    # Use the first observable value of each operand actually referenced by a rule.
    # Do not demand initialization of the exporter's unused declarations.
    inputs = evaluator.compute_indicators(history, model.indicators)
    mask = np.ones(len(history), dtype=bool)
    for key in (*SIGNALS, "entry", "exit"):
        for op, lag in operands(m["rules"].get(key)):
            series = history[op["field"]] if op["kind"] == "series" else inputs[op["id"]][op["output"]]
            mask &= np.isfinite(series.shift(lag).to_numpy(dtype=float))
    return int(np.argmax(mask)) if mask.any() else len(history)


def prehistory(model, frame):
    # In 0.0.219 backtest.run requests 50 additional context bars beyond its convergence guard.
    return frame.tail(warmup_bars(model) + 50)


def prefix(m, model, bars, warm):
    cfg = m["rules"]["_run_cfg"]
    settings = runcfg.make_run_cfg(
        m["symbol"],
        m["category"],
        cfg["initial_equity"],
        costs_raw=cfg.get("costs")
        or {k: cfg[k] for k in ("taker_fee", "slippage_bps", "maker_fee") if k in cfg},
    )
    settings = replace(settings, main_tf=m["interval"], precision="ohlc")
    return api.run_backtest(
        bars.reset_index(drop=True),
        model,
        settings,
        warmup_df=warm.reset_index(drop=True) if len(warm) else None,
    )


def trades(result):
    rows = result.trades.to_dict("records")
    for t in rows:
        for k in ("entry_time", "exit_time"):
            t[k] = int(t[k].value // 1_000_000)
    return [{k: t.get(k) for k in FIELDS} for t in rows]


def close(a, b):
    return (
        isclose(a, b, rel_tol=1e-10, abs_tol=1e-8)
        if type(a) in (int, float) and type(b) in (int, float)
        else a == b
    )


def compare(a, b, fields):
    for i, (x, y) in enumerate(zip(a, b)):
        for k in fields:
            if not close(x.get(k), y.get(k)):
                return dict(index=i, field=k, reference=x.get(k), actual=y.get(k))
    if len(a) != len(b):
        return dict(field="count", reference=len(a), actual=len(b))


def compare_equity(receipt, result):
    eq = result.equity
    by_time = {int(t.value // 1_000_000): float(v) for t, v in eq.items()}
    if not receipt["equity"]:
        return dict(field="equityUnavailable")
    for point in receipt["equity"]:
        if not close(point["equity"], by_time.get(point["t"])):
            return dict(
                field="equity", at=point["t"], reference=point["equity"], actual=by_time.get(point["t"])
            )
    drawdown = float(((eq / eq.cummax() - 1) * 100).min())
    reported = receipt["metrics"]["max_drawdown_pct"]
    if not isfinite(drawdown) or abs(drawdown - reported) > 0.000051:
        return dict(field="drawdown", reference=reported, actual=drawdown)


def signal_hash(res):
    return hashlib.sha256(res.signals[list(SIGNALS)].to_numpy(dtype=np.uint8).tobytes()).hexdigest()


def run(m, series, start, end, step, ident):
    model = compile_member(m)
    bars = series[(series.timestamp >= start) & (series.timestamp < end)].reset_index(drop=True)
    warm = prehistory(model, series[series.timestamp < start])
    first_finite = ready_offset(
        m, series[series.timestamp < end].tail(len(bars) + len(warm)).reset_index(drop=True), model
    )
    needed = max(first_finite, warmup_bars(model))
    if not len(bars) or bars.timestamp.iloc[0] != start or bars.timestamp.iloc[-1] + step != end:
        raise ValueError("Histórico incompleto no período solicitado.")
    raw = api.run_backtest_rpc(
        dict(
            id=ident,
            autofetch=False,
            precision="ohlc",
            destino=m["origin"],
            data=dict(
                symbol=m["symbol"], interval=m["interval"], category=m["category"], start=start, end=end - 1
            ),
        ),
        lambda *a, **kw: None,
    )
    if raw["coverage"]["partial"] or raw["coverage"]["bars"] != len(bars):
        raise ValueError("A referência deslocou ou encurtou a janela.")
    replay = prefix(m, model, bars, warm)
    rows = trades(replay)
    first = compare(raw["trades"], rows, FIELDS) or compare_equity(raw, replay)
    # Compare prefix signals, trades and equity before the terminal candle. EOF is valuation only.
    checks = []
    for n in sorted({len(bars) // 3, len(bars) * 2 // 3, len(bars) - 1}):
        if n < 32:
            continue
        chunk = prefix(m, model, bars.iloc[:n], warm)
        edge = int(bars.timestamp.iloc[n - 1])
        left = [t for t in rows if t["exit_time"] < edge]
        right = [t for t in trades(chunk) if t["exit_time"] < edge]
        delta = compare(left, right, FIELDS)
        if not delta and not chunk.signals.equals(replay.signals.iloc[:n]):
            delta = dict(field="signals")
        if not delta and not np.allclose(
            chunk.equity.iloc[:-1], replay.equity.iloc[: n - 1], rtol=1e-10, atol=1e-8
        ):
            delta = dict(field="equityPrefix")
        if delta and not first:
            first = dict(stage="prefix", through=edge, **delta)
        checks.append(dict(through=edge, bars=n, signals=signal_hash(chunk), match=not delta))
    return dict(
        warmup=len(warm),
        required=needed,
        firstFinite=first_finite,
        convergence=warmup_bars(model),
        coldBars=max(0, needed - len(warm)),
        bars=len(bars),
        reference=dict(
            trades=len(raw["trades"]),
            pf=raw["metrics"].get("profit_factor"),
            drawdown=raw["metrics"]["max_drawdown_pct"],
            final=raw["metrics"]["final_equity"],
            sampledEquity=len(raw["equity"]),
            costs=raw["costs_efetivos"],
        ),
        signals=signal_hash(replay),
        prefixes=checks,
        firstDifference=first,
        parity=not first and bool(checks),
        trades=rows,
        liquidated=bool(replay.liquidado),
    )
