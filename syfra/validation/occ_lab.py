"""Probe only the registered OCC declaration in a disposable, network-free motor home."""
from contextlib import redirect_stdout
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


def exercise():
    import numpy as np
    import pandas as pd
    from mm_engine.paths import data_home
    from mm_engine.data.cache import merge_save
    from mm_engine.rpc.handlers import build_default_handlers
    from mm_engine.montecarlo.api import mc_from_daily_blocks
    import occ_signal

    assert data_home().resolve().is_relative_to(Path.cwd())
    handlers = build_default_handlers()
    results = {}
    def call(name, /, **kwargs):
        return handlers[name](kwargs, lambda *a, **kw: None)

    call("config.set", key="cpu", value=dict(mode="single", cores=1, high_priority=False))
    i = np.arange(96*40)
    t = 1704067200000 + i*900000
    close = 100 + 5*np.sin(i*.12)
    opened = np.roll(close, 1)
    opened[0] = close[0]
    frame = pd.DataFrame(dict(timestamp=t, open=opened, close=close, high=np.maximum(opened, close)+1,
                              low=np.minimum(opened, close)-1, volume=np.full(len(i), 50.),
                              datetime=pd.to_datetime(t, unit="ms", utc=True)))
    series = dict(symbol="BTCUSDT", category="linear", interval="15")
    merge_save("linear", "BTCUSDT", "15", frame, source="bybit")
    common = dict(data=dict(**series, source="bybit", start=int(t[0]), end=int(t[-1])),
                  precision="ohlc", initial_equity=100, autofetch=False)
    strategy = occ_signal.native_strategy("BTCUSDT", 10).model_dump(mode="json")
    bank = call("databank.bank_create", name="occ-fixture")["id"]
    ident = call("databank.save", **series, name="occ", strategy_def=strategy, metrics={}, databank_id=bank)["id"]
    spec = dict(path="indicators.0.params.ema_period", min=8, max=12, step=2, values=[8,10,12], type="int")
    for stage, options in {
        "backtest": {"strategy_def": strategy},
        "optimizer": dict(method="grid", param_specs=[spec], population=5, generations=1),
        "robustness": {}, "walkforward": dict(n_splits=3), "montecarlo": dict(n_simulations=100)
    }.items():
        if stage != "backtest":
            options.update(strategy_id=ident, seed=127)
        try:
            value = call(stage+".run", **common, **options)
            result = {k: value[k] for k in ("ok","saved","best_fitness","total","survived","n_simulations",
                      "trades_in_base","mode","optimize") if k in value}
            if "slices" in value:
                result["slices"] = len(value["slices"])
            if "metrics" in value:
                result["trades"] = value["metrics"].get("total_trades")
            result["returnedKeys"] = sorted(value)
        except Exception as exc:
            result = dict(exception=type(exc).__name__, reason=str(exc).replace(str(Path.cwd()),"[tmp]")[:180])
        results[stage] = dict(result, approval=False)
    mc = mc_from_daily_blocks(np.array([10.,-11.,12.,-5.]*8), 100., n_sims=100, bloco_dias=2,
                              return_samples=0, seed=127, rnd=np.random.default_rng(127))
    return dict(version=version("mm-engine"), indicator="QI_OCC_EMA", bars=len(i), seed=127,
                signalHash=sha256(json.dumps(strategy,sort_keys=True).encode()).hexdigest(),
                rpc=results, externalDailyKeys=sorted(mc))


if __name__ == "__main__":
    base = Path(__file__).resolve().parents[1]/".state"/"validation"
    base.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=base) as folder:
        os.chdir(folder)
        os.environ.update(HOME=folder, TMPDIR=folder)
        def isolate(event, args):
            if event in ("socket.connect","socket.getaddrinfo","socket.bind","subprocess.Popen","os.system"):
                raise PermissionError("offline")
            if event == "open" and isinstance(args[0], str) and args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT):
                if not Path(args[0]).resolve().is_relative_to(Path(folder)):
                    raise PermissionError("isolated")
        sys.addaudithook(isolate)
        with redirect_stdout(sys.stderr):
            report = exercise()
        print(json.dumps(report, indent=2, ensure_ascii=False))
