"""Known offline AlgoMaker/QuantInsight acceptance run on a pinned Bybit archive."""
import gzip
import hashlib
import json
from math import isclose
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures"
HISTORY = FIXTURES / "bybit_xrpusdt_kline_20261127.json.gz"
HISTORY_SHA256 = "df5789ba24179cd8134a768fce2190957e42d56465e08b59dfde1d9b0662e90a"


def evaluate():
    import pandas as pd
    from mm_engine.backtest.engine_v2 import CostsCfg, RunCfgV2, run_backtest_v2
    from mm_engine.backtest.metrics import compute_metrics
    from mm_engine.strategy.ast import IndicatorDecl, RiskConfig, StrategyDef, cmp_gt, const, ref
    from quantinsight.structure_flow.bybit_factory import screen_oos
    from quantinsight.structure_flow.bybit_history import recorded_bybit_klines

    archived = HISTORY.read_bytes()
    if hashlib.sha256(archived).hexdigest() != HISTORY_SHA256:
        raise ValueError("Hash do histórico de aceitação divergente")
    closed = (bar for bar in recorded_bybit_klines(json.loads(gzip.decompress(archived))) if bar.closed)
    day = sorted(closed, key=lambda bar: bar.open_time)[:96]
    stamps = [int(bar.raw_payload[0]) for bar in day]
    if stamps != list(range(1795392000000, 1795478400000, 900000)):
        raise ValueError("Histórico XRPUSDT de 23 de novembro incompleto")
    bars = pd.DataFrame([{field: float(getattr(bar, field)) for field in ("open", "high", "low", "close", "volume")}
                         for bar in day])
    bars["timestamp"] = stamps
    bars["datetime"] = pd.to_datetime(stamps, unit="ms", utc=True)
    strategy = StrategyDef(
        name="syfra.engine.rsi14.ohlc15m", long_only=True,
        indicators=[IndicatorDecl(id="rsi14", code="RSI", params={"period": 14})],
        entry_long=cmp_gt(const(40), ref("rsi14")),
        risk=RiskConfig(sizing="fixed_quote", fixed_quote=250, exit_after_bars=8),
    )
    config = RunCfgV2(initial_equity=1000, contract_size=1, main_tf="15m",
                      costs=CostsCfg(taker_fee=0.00055, maker_fee=0.0002, slippage_bps=1.0))
    result = run_backtest_v2(bars, strategy, config)
    metrics = compute_metrics(result.equity, result.trades, 1000)
    screen = screen_oos(result.trades.pnl_quote, result.equity, complete=True)
    trades = []
    for trade in result.trades.itertuples():
        trades.append({
            "side": trade.side, "entryUtc": trade.entry_time.isoformat(), "exitUtc": trade.exit_time.isoformat(),
            "entry": round(trade.entry_price, 8), "exit": round(trade.exit_price, 8),
            "quantity": round(trade.qty, 8), "netPnl": round(trade.pnl_quote, 8),
        })
    return {
        "fixtureSha256": HISTORY_SHA256, "strategy": strategy.name, "candles": len(day),
        "signalsUtc": {column: result.signals.index[result.signals[column]].map(lambda t: t.isoformat()).tolist()
                       for column in result.signals.columns},
        "trades": trades, "metrics": {name: getattr(metrics, name) for name in
                                      ("total_trades", "max_drawdown_pct", "profit_factor", "final_equity")},
        "quantInsightVerdict": screen["outcome"],
    }


def same_observation(expected, actual):
    # Discrete values (including timestamps and counts) remain exact.
    if isinstance(expected, float):
        return type(actual) in (int, float) and isclose(expected, actual, rel_tol=0, abs_tol=1e-8)
    if type(expected) is not type(actual):
        return False
    if isinstance(expected, dict):
        return expected.keys() == actual.keys() and all(same_observation(v, actual[k]) for k, v in expected.items())
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(same_observation(a, b) for a, b in zip(expected, actual))
    return expected == actual


def verify():
    actual = evaluate()
    expected = json.loads((FIXTURES / "linux-reference.json").read_text(encoding="utf-8"))["result"]
    if actual.keys() != expected.keys():
        raise ValueError("Estrutura do replay divergente da referência Linux")
    for field, value in expected.items():
        if not same_observation(value, actual[field]):
            raise ValueError(f"Replay divergente da referência Linux no campo {field}")
    return actual
