"""Offline production of sealed family experiments, one worker per historical asset."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stdout
from decimal import Decimal as D
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys

from .core import CHECKS, Check, register
from .family_ledger import Market, schedule
from .family_sources import compile_rule, entries, external, perturb, propose
from .formation import SOURCE, curve_metrics, directions, formation, signal_index
from .history_checks import writer
from .runner import HISTORY, invoke, publish
from .sources import ROOT, WORKER, digest, read_json
from .sweep_archive import MANIFEST, index, market, read, require

PROTOCOL = "6f04e625e0f22de855601647cbbedab9e5e9f9c059f4e4183ab00e5e92281ce4"
FILES = ("proposals", "families", "fills", "controls", "search")


def ensure(p):
    require(digest(p) == PROTOCOL and p["source"] == SOURCE and p["phase"] == "exploration"
            and p["confirmation"] == "reserved" and p["comparisons"] == len(p["tests"])*len(p["families"]),
            "experimento exploratório não registrado")


def native_audit(frame, spec, asset, p):
    """A prespecified formation-only cross-check, never included in the economic results."""
    from mm_engine.data.cache import merge_save
    from mm_engine.paths import data_home
    from mm_engine.rpc.handlers import build_default_handlers

    require(Path.cwd().parent == HISTORY and Path.cwd() == Path(os.environ["HOME"]).resolve()
            and data_home().resolve().is_relative_to(Path.cwd()), "cache descartável obrigatório")
    handlers = build_default_handlers()
    def rpc(name, /, **params):
        return handlers[name](params, lambda *args, **kw: None)
    rpc("config.set", key="cpu", value=dict(mode="single", cores=1, high_priority=False))
    require(rpc("config.get")["workers_efetivos"] == 1, "orçamento do motor divergente")
    series = dict(symbol=asset, category="linear", interval=str(p["intervalMinutes"]))
    merge_save("linear", asset, series["interval"], frame.reset_index(drop=True), source="bybit")
    data = dict(**series, source="bybit", start=int(frame.index[0]), end=int(frame.index[-1]))
    args = dict(data=data, precision="ohlc", initial_equity=p["capital"], autofetch=False)
    ast = compile_rule(spec).model_dump(mode="json")
    bt = rpc("backtest.run", **args, strategy_def=ast)
    require(bt["coverage"]["bars"] == len(frame) and not bt["coverage"]["partial"] and
            bt["coverage"]["last_ts"] == data["end"], "corte nativo divergente")
    bank = rpc("databank.bank_create", name="discovery")["id"]
    item = rpc("databank.save", **series, strategy_def=ast, databank_id=bank,
               name="entry-diagnostic", metrics=bt["metrics"])
    args.update(seed=p["seed"], strategy_id=item["id"])
    stress = rpc("robustness.run", **args)
    wf = rpc("walkforward.run", **args, n_splits=3)
    mc = rpc("montecarlo.run", **args, n_simulations=100)
    require(stress["total"] == len(stress["results"]) > 0 and len(wf["slices"]) == 3 and
            all(s["is_end_ts"] < s["oos_start_ts"] <= s["oos_end_ts"] <= data["end"] for s in wf["slices"])
            and mc["n_simulations"] == 100 and mc["trades_in_base"] == bt["metrics"]["total_trades"],
            "diagnóstico nativo divergente")
    return dict(asset=asset, spec=spec, bars=len(frame), last=data["end"], trades=mc["trades_in_base"],
                stresses=stress["total"], survived=stress["survived"], splits=len(wf["slices"]),
                simulations=mc["n_simulations"], mode=mc["mode"])


def candidates(catalog):
    pool = {}
    for row in catalog:
        if row["status"] == "ready":
            pool.setdefault(row["identity"], row)
    return pool


def frame_for(data, start, end, p):
    import pandas as pd
    step = p["intervalMinutes"]*60000
    stamps = list(range(start-p["warmup"]*step, end, step))
    frame = pd.DataFrame([data.raw["last"][str(t)] for t in stamps], index=stamps,
                         columns=["open","high","low","close"], dtype=float)
    frame["timestamp"] = stamps
    frame["datetime"] = pd.to_datetime(stamps, unit="ms", utc=True)
    # The export has no volume. Only OHLC rules are admitted by this pinned adapter.
    frame["volume"] = 0.
    return frame


class Stage:
    def __init__(self, data, start, end, profile, p, signals, window):
        import numpy as np
        self.prices = Market(data, start, end, profile, p)
        self.frame = frame_for(data, start, end, p)
        self.events = signals
        self.cache = {}
        self.p = p
        rng = np.random.default_rng([p["seed"], window, self.prices.days])
        self.perm = np.array([rng.permutation(self.prices.days) for _ in range(p["draws"])])

    def schedule(self, spec):
        m = self.prices
        key = spec["code"], spec["period"], spec["level"]
        if key not in self.cache:
            self.cache[key] = entries(spec, self.frame, self.events, m.step, check_prefix=True)
        return schedule(self.cache[key], m.start, m.end, m.step, spec["hold"], spec.get("delay", 0))

    def sensitivity(self, spec, net, family):
        values, distances = [], []
        m = self.prices
        for dimension, offset, trial in perturb(spec, self.p["families"][family], self.p["sensitivity"]):
            quote = D(str(trial["quote"]))
            amount = D(0)
            for t in self.schedule(trial):
                require(m.capital + amount > 2*quote, "capacidade inválida na perturbação")
                amount += m.trade(t, trial["hold"], quote)["net"]
            difference = abs(amount/quote - net/m.quote)
            distances.append(difference)
            values.append(dict(dimension=dimension, offset=offset, net=amount, distance=difference))
        return max(distances) if distances else None, values

    def replay(self, spec, key, write):
        m = self.prices
        times = self.schedule(spec)
        ledger, summary, trades = m.run(times, spec["hold"])
        for item in trades:
            write(dict(**key, **item))
        return ledger, summary, m.null(times, spec["hold"], self.perm)


def features(ledger, summary, prices):
    result = curve_metrics(ledger, prices.start, prices.end)
    pnl = [D(r["net_usdt"]) for r in ledger["trade_ledger"]]
    gains = sum((v for v in pnl if v > 0), D(0))
    losses = -sum((v for v in pnl if v < 0), D(0))
    volume = sum(map(abs, pnl))
    gross = sum(abs(D(r["signed_quantity"])*(D(r["exit"])-D(r["entry"]))) for r in ledger["trade_ledger"])
    result.update(pf=gains/losses if losses else None, expectancy=summary["netPerTrade"],
                  drawdown=ledger["max_drawdown_pct"], frequency=D(len(pnl))/prices.days,
                  concentration=max(map(abs, pnl))/volume if volume else None,
                  costs=(summary["fees"]-summary["funding"])/gross if gross else None)
    return result


def lock_search(catalog, trained, nulls, setup, p):
    """Freeze every incumbent before loading the test period, counting repeats against budget."""
    import numpy as np
    locks = []
    for family in sorted(p["families"]):
        for method in p["methods"]:
            attempts = [r for r in catalog if r["family"] == family and r["method"] == method]
            require(len(attempts) == p["attempts"], "orçamento desigual")
            for n in p["prefixes"]:
                ids = [r["identity"] for r in attempts[:n] if r["status"] == "ready"]
                item = dict(**setup, method=method, family=family, attempts=n, distinct=len(ids))
                if ids:
                    best = max(ids, key=lambda k: trained[k]["training"]["net"])
                    peaks = np.maximum.reduce([nulls[k][:, 1] for k in ids])
                    item.update(winner=best, training=trained[best]["training"]["net"],
                                nullBest=float(peaks.mean()), null95=float(np.quantile(peaks, .95)))
                locks.append(item)
    return locks


def run_fold(data, w, p, pool, catalog, output, fetch):
    import numpy as np
    sym = data.spec.symbol
    fit = Stage(data, w.cut, w.end, w.profile, p, w.events[sym], w.n)
    frozen, locks, nulls = {}, [], {}
    for hold in p["exits"]:
        setup = dict(asset=sym, window=w.n, exit=hold)
        trained = {}
        for ident, row in pool.items():
            spec = dict(**row["spec"], source=row["source"], hold=hold, quote=p["quote"])
            key = dict(**setup, identity=ident)
            ledger, summary, nulls[ident] = fit.replay(spec, dict(**key, stage="formation"), output["fills"])
            metrics = features(ledger, summary, fit.prices)
            metrics["sensitivity"], variants = fit.sensitivity(spec, summary["net"], row["family"])
            trained[ident] = dict(**key, family=row["family"], spec=spec, start=w.cut, available=w.end, end=w.until,
                                  training=summary, metrics=metrics, variants=variants, approved=ledger["outcome"] == "PASS",
                                  factory=ledger["outcome"], reasons=ledger["reasons"])
            frozen[hold, ident] = trained[ident]
        locks.extend(lock_search(catalog, trained, nulls, setup, p))
    freeze = digest(json.loads(json.dumps([list(frozen.values()), locks], default=str)))
    fit.prices.trade.cache_clear()
    # First access to forward labels. Neither the Factory decision nor the incumbents can inspect them.
    raw = fetch(f"report/r{w.n}/events.csv")
    signals = external((dict(open=int(r["t"]), known=int(r["t"])+fit.prices.step, side=1 if r["side"]=="long" else -1)
                        for r in raw if r["symbol"] == sym and r["a"] == "True" and r["valid"] == "True"),
                       w.end, w.until, fit.prices.step)
    test = Stage(data, w.end, w.until, w.profile, p, signals, w.n)
    controls = defaultdict(lambda: np.zeros((p["draws"], 2)))
    for (hold, ident), card in frozen.items():
        key = dict(asset=sym, window=w.n, exit=hold, identity=ident, stage="test")
        _, result, null = test.replay(card["spec"], key, output["fills"])
        controls[card["family"]] += null
        output["families"](dict(**card, result=result, freeze=freeze, known=w.until))
    for lock in locks:
        output["search"](dict(**lock, freeze=freeze))
    for family, samples in controls.items():
        output["controls"](dict(window=w.n, asset=sym, family=family, samples=samples.tolist()))
    test.prices.trade.cache_clear()
    return freeze


@register(Check("discovery-asset", 1, ("family-input",), (),
                ("workerLedger", "motorPython", "quantinsight", "sweepArchive"), 900,
                ("producer", "asset", "locks"), direct=True, ttl=0,
                sources=("experiments", "runtime"), artifacts=FILES))
def build(change, context):
    p = change["protocol"]
    ensure(p)
    require(version("mm-engine") == p["engine"], "motor diferente do registrado")
    sym = context["asset"]
    require(sym in p["assets"], "ativo fora da exploração")
    hashes = index(read(MANIFEST, SOURCE), "file")
    def fetch(name):
        return read(name, hashes[name]["sha256"])
    specs = index(fetch("audit/contract_specs.csv"), "symbol")
    prices = index(fetch("audit/market.csv"), "symbol")
    mh = prices[sym]["sha256"]
    data = market(read("market/"+sym+".json.gz", mh), specs[sym])
    require(not int(specs[sym]["changes"]) and not specs[sym]["unresolved"], "grade histórica variável")
    events = read("signals/"+sym+".json.gz", signal_index()[sym+".json.gz"])
    require(events["market_sha256"] == mh, "série divergente")
    catalog = propose(p)
    pool = candidates(catalog)
    locks, diagnostic = [], None
    with ExitStack() as stack, redirect_stdout(sys.stderr):
        output = {key: writer(stack, key) for key in FILES}
        for row in catalog:
            output["proposals"](row)
        previous = None
        for n in p["windows"]:
            w = formation(n, fetch)
            require(events["rule_hash"] == w.rule and (previous is None or previous <= w.end)
                    and events["through"] >= w.end and w.until <= 1797120000000, "período fora da exploração")
            previous = w.until
            directions(sym, data, events["events"], w, [])
            if sym == p["assets"][0] and n == p["windows"][0]:
                anchor = next(r for r in catalog if r["family"] == "trend" and r["method"] == "sample")
                diagnostic = native_audit(frame_for(data, w.cut, w.end, p).iloc[p["warmup"]:],
                                          dict(anchor["spec"], hold=p["exits"][0], quote=p["quote"]), sym, p)
            locks.append(run_fold(data, w, p, pool, catalog, output, fetch))
    return dict(producer="AlgoMaker + Paper", asset=sym, locks=locks, native=diagnostic, market=mh)


def prepare():
    p = read_json(ROOT/"validation/examples/discovery.json")["protocol"]
    ensure(p)
    sources = [ROOT/"validation"/f for f in ("discovery.py","family_ledger.py","family_sources.py",
                                             "formation.py","sweep_archive.py","history_checks.py")]
    sources += [WORKER/"sweep_v6.py", WORKER/"research_profile.py", *sorted((WORKER/"factory").glob("*.py"))]
    def fingerprint():
        return digest([hashlib.sha256(f.read_bytes()).hexdigest() for f in sources])
    recipe = dict(protocol=p, code=fingerprint())
    publish(HISTORY/"recipes", recipe)
    task = CHECKS["discovery-asset"][0].describe()
    def part(asset):
        result = invoke(dict(task, check=task["id"]), dict(protocol=p), dict(asset=asset), HISTORY)
        if result["status"] != "pass":
            raise ValueError(result.get("reason", "formação indisponível"))
        return result["data"]
    with ThreadPoolExecutor(max_workers=3) as workers:
        parts = list(workers.map(part, p["assets"]))
    require(fingerprint() == recipe["code"], "produtor alterado durante o estudo")
    receipt = dict(**recipe, parts=parts)
    print(json.dumps(dict(receipt=publish(HISTORY/"families", receipt), **receipt), indent=2))


if __name__ == "__main__":
    prepare()
