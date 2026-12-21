"""Exercise the local research RPCs against a disposable database and a synthetic cache."""
from contextlib import redirect_stdout
from copy import deepcopy
from importlib.metadata import version
from pathlib import Path
import os
import random
import sys

from .core import Check, register
from .runner import HISTORY
from .sweep_archive import require


@register(Check("motor-functional", 1, ("motor-lab",), (), ("motorPython",), 60,
                ("producer", "modules"), direct=True, ttl=0))
def functional(change, context):
    # This check is only run in the validation child. Never accept a real data directory.
    require(Path.cwd().parent == HISTORY and Path.cwd().name.startswith("tmp")
            and Path(os.environ["HOME"]).resolve() == Path.cwd() == Path(os.environ["TMPDIR"]).resolve()
            and change["kind"] == "synthetic", "laboratório requer ambiente descartável")
    with redirect_stdout(sys.stderr):
        from mm_engine.paths import data_home
        require(data_home().resolve().is_relative_to(Path.cwd()), "diretório não isolado")
        from mm_engine.rpc.handlers import build_default_handlers
        return _exercise(build_default_handlers())


def _fixture(handlers):
    import numpy as np
    import pandas as pd
    from mm_engine.data.cache import merge_save
    from mm_engine.generator.vocabulary import random_strategy

    def run(method, /, **args):
        return handlers[method](args, lambda *a, **kw: None)

    run("config.set", key="cpu", value=dict(mode="single", cores=1, high_priority=False))
    require(run("config.get")["workers_efetivos"] == 1, "orçamento de CPU divergente")
    i = np.arange(4320)
    t = 1704067200000 + i * 3600000
    close = 1000 + 120 * np.sin(i * .18) + i * .03
    opened = np.roll(close, 1)
    opened[0] = close[0]
    frame = pd.DataFrame(dict(timestamp=t, open=opened, close=close,
                              high=np.maximum(opened, close)+1, low=np.minimum(opened, close)-1,
                              volume=np.full(len(i), 50.), datetime=pd.to_datetime(t, unit="ms", utc=True)))
    merge_save("linear", "BTCUSDT", "60", frame, source="bybit")
    dates = dict(start=int(t[0]), end=int(t[-1]))
    series = dict(symbol="BTCUSDT", category="linear", interval="60")
    common = dict(data=dict(**series, source="bybit", **dates), precision="ohlc", initial_equity=1000)
    strategy = random_strategy(random.Random(12), name="audit-test", sizing_mode="fixed_quote",
                               fixed_quote=100).model_dump(mode="json")
    require(strategy["entry"]["right"]["kind"] == "const", "vocabulário nativo mudou")
    bank = run("databank.bank_create", name="lab")["id"]
    grid, ids = {}, []
    for value in (70, 65, 75):
        variant = deepcopy(strategy)
        variant["entry"]["right"]["value"] = float(value)
        bt = run("backtest.run", **common, autofetch=False, strategy_def=variant)
        coverage = bt["coverage"]
        require(not coverage["partial"] and coverage["bars"] == len(i) and coverage["first_ts"] == dates["start"]
                and coverage["last_ts"] == dates["end"], "cobertura nativa incompleta")
        if value == 70:
            sample = bt["trades"]
        grid[str(value)] = {k: bt["metrics"][k] for k in ("total_trades", "total_return_pct", "sharpe")}
        if value != 75:
            ids.append(run("databank.save", **series, name="test-"+str(value), strategy_def=variant,
                           metrics=bt["metrics"], databank_id=bank)["id"])
    require(len(set(ids)) == 2 and grid["70"]["total_trades"] > 0, "amostra nativa inválida")
    base = dict(**common, strategy_id=ids[0], seed=127, autofetch=False)
    return run, common, dates, bank, ids, grid, base, sample


def _exercise(handlers):
    run, common, dates, bank, ids, grid, base, _ = _fixture(handlers)
    gen = dict(**common, databank_id=bank, population=10, generations=0,
               mode="random", min_trades=1, save_top=1, seed=135)
    require(run("generator.preflight", **gen)["can_mine"], "preflight indisponível")
    g = run("generator.run", **gen)
    spec = dict(path="entry.right.value", min=65, max=75, step=5, values=[65, 70, 75], type="float")
    opt = run("optimizer.run", **base, param_specs=[spec], method="grid", population=5, generations=1)
    stress = run("robustness.run", **base)
    wf = run("walkforward.run", **base, n_splits=3)
    mc = run("montecarlo.run", **base, n_simulations=100)
    portfolio = run("portfolio.run", **dates, ids=ids, autofetch=False)
    slices = [[s[k] for k in ("is_start_ts", "is_end_ts", "oos_start_ts", "oos_end_ts")] for s in wf["slices"]]
    require(g["evaluated"] == 10 and stress["total"] == len(stress["results"]) > 0
            and mc["trades_in_base"] == grid["70"]["total_trades"] and mc["n_simulations"] == 100
            and portfolio["n_members"] == 2 and portfolio["metrics"] and portfolio["correlation"]
            and len(slices) == 3 and all(a < b < c < d for a, b, c, d in slices), "contrato RPC divergente")
    modules = dict(backtest=dict(bars=4320, grid=grid),
                   generator={k: g[k] for k in ("evaluated", "passed_is", "saved")},
                   optimizer={k: opt[k] for k in ("saved", "best_fitness", "history")},
                   robustness=dict(total=stress["total"], survived=stress["survived"],
                                   scenarios=[r["name"] for r in stress["results"]]),
                   walkforward=dict(mode=wf["mode"], optimize=wf["optimize"], slices=slices),
                   montecarlo={k: mc[k] for k in ("mode", "trades_in_base", "n_simulations")},
                   portfolio=dict(members=portfolio["n_members"], clockWarning=bool(portfolio.get("aviso_relogio"))))
    return dict(producer="mm-engine " + version("mm-engine"), modules=modules,
                status="pending" if opt["best_fitness"] is None else "pass",
                limitation="Cache artificial. Sem comprovação de busca em grade pelo optimizer.")


def compare_whatif(params, trades):
    """Compare the same saved backtest at native publication precision. Never send a Factory book."""
    from decimal import Decimal
    from mm_engine.robustness.api import whatif_run_rpc
    from ledger import campaign_screen
    from research_profile import DEFAULT_PROFILE
    import whatif

    def native(**options):
        return whatif_run_rpc({**params, **options}, lambda *args, **kw: None)

    try:
        whatif_run_rpc(dict(trades=[dict(pnl_quote=1)], remove_pct=5), lambda *args, **kw: None)
    except KeyError as exc:
        require(exc.args == ("strategy_id",), "contrato externo WhatIf mudou")
    else:
        raise ValueError("Reavaliar suporte a livro externo do WhatIf nativo")
    pnl = [Decimal(str(t["pnl_quote"])) for t in trades]
    curve = [Decimal(params["initial_equity"])]
    for value in pnl:
        curve.append(curve[-1]+value)
    config = dict(tests=[dict(removePct=x, mode="informative") for x in (0.1, 1, 5, 5.25, 80)])
    profile = dict(DEFAULT_PROFILE, initialCapitalUsdt=params["initial_equity"], whatIf=config)
    report = campaign_screen(pnl, curve, complete=True, profile=profile)["whatIf"]
    comparisons = []
    for test in report["tests"]:
        pct = test["rule"]["removePct"]
        rpc = native(remove_pct=pct)
        require(rpc["total_trades"] == len(pnl) and rpc["removed"] == test["removed"]
                and abs(Decimal(str(rpc["base_net"])) - sum(pnl)) <= Decimal(".005")
                and abs(Decimal(str(rpc["whatif_net"])) - Decimal(test["net"])) <= Decimal(".005")
                and abs(Decimal(str(rpc["whatif_profit_factor"])) - Decimal(test["profitFactor"])) <= Decimal(".00005"),
                "divergência entre o WhatIf nativo e o livro líquido")
        exact = whatif.evaluate(pnl,dict(tests=[dict(removeCount=test["removed"],mode="informative")]))["tests"][0]
        require(all(test[k] == exact[k] for k in ("net","profitFactor","removedHash")), "remoção exata divergente")
        comparisons.append(dict(percent=pct, removed=test["removed"], factoryNet=test["net"],
                                factoryPF=test["profitFactor"], nativeNet=rpc["whatif_net"],
                                nativePF=rpc["whatif_profit_factor"]))
    probe = native(remove_n=1, trades=[dict(pnl_quote=-9999)])
    require(probe["removed"] == comparisons[2]["removed"] != 1 and probe["total_trades"] == len(pnl)
            and probe["whatif_net"] == comparisons[2]["nativeNet"], "reavaliar suporte nativo a remove_n/trades")
    return dict(producer="mm-engine "+version("mm-engine")+" · whatif.run × "+whatif.ENGINE+" "+whatif.VERSION,
                comparisons=comparisons, inputHash=report["inputHash"], sourceHash=report["sourceHash"],
                trades=len(pnl), externalLedger=False, exactCount=False,
                limitation="Livro sintético nativo. O RPC refaz a simulação e ignora trades e remove_n.")


@register(Check("whatif-parity", 1, ("worker", "profile", "whatif-test"), (), ("motorPython",), 90,
                ("producer","comparisons"), sources=("research","runtime","broker"), ttl=0))
def parity(change, context):
    require(Path.cwd().parent == HISTORY and Path.cwd().name.startswith("tmp")
            and Path(os.environ["HOME"]).resolve() == Path.cwd() == Path(os.environ["TMPDIR"]).resolve(),
            "WhatIf requer laboratório descartável")
    with redirect_stdout(sys.stderr):
        from mm_engine.paths import data_home
        require(data_home().resolve().is_relative_to(Path.cwd()), "diretório não isolado")
        from mm_engine.rpc.handlers import build_default_handlers
        *_, base, sample = _fixture(build_default_handlers())
        return compare_whatif(base, sample)
