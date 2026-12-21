"""Reconstruct the frozen training cards without opening any validation labels."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from decimal import Decimal as D
import hashlib
from importlib.metadata import version
import json
import math
from types import SimpleNamespace

from .core import Check, register
from .history_checks import writer
from .sources import ROOT, WORKER, digest, read_json
from .sweep_archive import ARCHIVE, MANIFEST, index, market, millis, read, require, simulate

SOURCE = "83d4ec0f57cdad7c501792aa2f3339335026deafee1e9a35cec32e869eca6a55"
SIGNALS = "4b6579dcb259523dd350101da447189e1fb73fe9db06a0a84413348a0cb685bd"
SHARDS = 4
DAY = 86400000
RECIPE = dict(manifest=SOURCE, signals=SIGNALS, engine="0.0.219", model="v6a", rounds=[1, 2, 3],
              offsets=[-1, 1], timerExits=["T8", "T16"], clock="UTC", sampling="daily", shards=SHARDS)


def formation(n, fetch):
    prefix = f"selection/r{n}/"
    frozen = fetch(prefix + "frozen.json")
    start, cut, end = (millis(frozen[k]) for k in ("start", "cut", "end_exclusive"))
    require(start < cut < end and frozen["interval"] == "[start,end)" and frozen["round"] == n,
            "janela inválida")
    coverage = index(fetch(prefix + "training_coverage.csv"), "symbol")
    cards = defaultdict(list)
    for r in fetch(prefix + "train.csv"):
        if r["version"] == RECIPE["model"] and r["complete"] == "True":
            cards[r["symbol"]].append(r)
    # simulate() takes a half-open replay interval called cut..end.
    return SimpleNamespace(n=n, cut=start, end=cut, until=end, profile=frozen["terms"],
                           coverage=coverage, cards=cards, rule=frozen["compiled"]["ruleHash"])


def directions(sym, data, events, w, changes):
    from sweep_v6 import STEP, ticks, keep

    c = w.coverage[sym]
    first = max(w.cut, data.spec.launch)
    require(c["status"] == "ok" and first == int(c["first_ms"]) and w.end == int(c["end_ms"])
            and int(c["start_ms"]) == w.cut, "corte de formação inválido")
    selected = {}
    invalid = missing = 0
    for event in events:
        t = event["open_ms"]
        if not first <= t < w.end:
            continue
        require(t + STEP == event["available_at_ms"] <= w.end and event["symbol"] == sym
                and event["side"] in ("long", "short") and event["v5"], "sinal de formação inválido")
        tick = data.spec.tick_size
        for effective, old, new in reversed(changes):
            if t >= effective:
                tick = tick if tick == new else None
                break
            if t + STEP > effective:
                tick = None
                break
            tick = old
        try:
            if tick is None:
                missing += 1
                continue
            values = ticks(event["raw_ohlc"], tick)
        except ValueError as exc:
            if str(exc) != "off_tick_grid":
                raise
            invalid += 1
            continue
        if keep(event["side"], values):
            require(t not in selected, "sinal duplicado")
            selected[t] = 1 if event["side"] == "long" else -1
    require(missing == int(c["missing_tick"]) and invalid == int(c["off_grid"]) and len(selected) == int(c["v6a"]), "cobertura de sinais divergente")
    w.events = {sym: selected}


def curve_metrics(ledger, start, end):
    from mm_engine.backtest.metrics import compute_metrics
    from market import STEP
    import pandas as pd

    curve = list(map(D, ledger["equity"]))
    require(len(curve) == 1 + (end-start)//STEP, "curva descontínua")
    peak = curve[0]
    absolute = D(0)
    for value in curve:
        peak = max(peak, value)
        absolute = max(absolute, peak-value)
    # Start at the first complete UTC boundary; never pad a pre-listing day.
    stamps = list(range(end, start-1, -DAY))[::-1]
    values = [curve[(t-start)//STEP] for t in stamps]
    daily = pd.Series(list(map(float, values)), index=pd.to_datetime(stamps, unit="ms", utc=True))
    native = compute_metrics(daily, pd.DataFrame(), float(values[0])) if len(set(values)) > 1 else {}
    def metric(key, valid):
        v = getattr(native, key, None)
        return v if valid and v is not None and math.isfinite(v) else None
    losses = sum(x > y for x, y in zip(values, values[1:]))
    thirds = [curve[(len(curve)-1)*j//3] for j in range(4)]
    return dict(sharpe=metric("sharpe", len(values) >= 3),
                sortino=metric("sortino", losses >= 2), calmar=metric("calmar", losses > 0),
                recovery=(curve[-1]-curve[0])/absolute if absolute else None,
                stability=sum(x < y for x, y in zip(thirds, thirds[1:])) if len(curve) >= 4 else None)


def card(data, w, r):
    from market import STEP

    ledger = simulate(data, w, r)
    trades = ledger["trade_ledger"]
    pnl = [D(t["net_usdt"]) for t in trades]
    net = D(r["net"])
    capital = D(str(w.profile["initialCapitalUsdt"]))
    start = max(w.cut, data.spec.launch)
    gains = sum((v for v in pnl if v > 0), D(0))
    losses = -sum((v for v in pnl if v < 0), D(0))
    require(ledger["ledger_complete"] and len(trades) == int(r["trades"]) and
            (ledger["outcome"] == "PASS") == (r["pass_factory"] == "True") and
            D(ledger["final_equity"]) - capital == net and sum(pnl) == D(r["closed"]) and
            D(ledger["net_funding_usdt"]) == D(r["funding"]) and
            ((not losses and not r["losses"] and not r["pass_factory"] == "True") or
             (losses and gains == D(r["gains"]) and losses == D(r["losses"]))),
            "replay de formação divergente")
    items = trades + ([ledger["position_at_last_mark"]] if ledger["position_at_last_mark"] else [])
    fees = sum(D(t["entry_fee"]) + D(t.get("exit_fee", 0)) for t in items)
    require(fees == D(r["fees"]) and all(start <= t["signal_bar_open_ms"] <= t["entry_ms"]-STEP
            and t["entry_ms"] < w.end and t.get("exit_ms", 0) < w.end for t in items), "custos ou relógio divergentes")
    metrics = curve_metrics(ledger, start, w.end)
    mass = sum(map(abs, pnl))
    gross_mass = sum(abs(D(t["signed_quantity"]) * (D(t.get("exit", t.get("mark"))) - D(t["entry"]))) for t in items)
    sensitivity = []
    if r["exit"] in RECIPE["timerExits"]:
        for offset in RECIPE["offsets"]:
            alt = simulate(data, w, r, offset)
            require(alt["ledger_complete"], "perturbação sem cobertura")
            sensitivity.append(D(alt["final_equity"]) - capital)
    metrics.update(pf=gains/losses if losses else None,
                   expectancy=D(r["expectation"]) if pnl else None, drawdown=D(r["dd_pct"]),
                   frequency=D(len(pnl))*DAY/(w.end-start),
                   concentration=max(map(abs, pnl))/mass if mass else None,
                   costs=(fees-D(r["funding"]))/gross_mass if gross_mass else None,
                   sensitivity=max(abs(x-net) for x in sensitivity) if sensitivity else None)
    return dict(strategy=r["id"], window=w.n, contract=r["symbol"], exit=r["exit"],
                start=start, available=w.end, end=w.until, approved=r["pass_factory"] == "True",
                trainingTrades=len(pnl), metrics=metrics, perturbations=sensitivity, trainingNet=net,
                budget=capital, exposure=w.profile["fixedQuoteUsdt"], terms=digest(w.profile))


def signal_index():
    files = sorted((ARCHIVE / "signals").glob("*.json.gz"))
    require(all(f.resolve() == f and f.stat().st_size <= 8 << 20 for f in files), "sinais inválidos")
    hashes = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files}
    require(digest(hashes) == SIGNALS, "índice de sinais divergente")
    return hashes


@register(Check("training-curves", 1, ("training-curves",), (),
                ("workerLedger", "motorPython", "quantinsight", "sweepArchive"), 1200,
                ("producer", "count"), direct=True, ttl=0, sources=("experiments", "runtime"), artifacts=("training",)))
def reconstruct(change, context):
    shard = context["shard"]
    require(version("mm-engine") == RECIPE["engine"] and 0 <= shard < SHARDS, "versão ou partição inválida")
    hashes = index(read(MANIFEST, SOURCE), "file")
    def fetch(name):
        return read(name, hashes[name]["sha256"])
    markets = index(fetch("audit/market.csv"), "symbol")
    specs = index(fetch("audit/contract_specs.csv"), "symbol")
    windows = [formation(n, fetch) for n in RECIPE["rounds"]]
    signals = signal_index()
    ticks = defaultdict(list)
    for entry in read_json(ROOT / "research/sweep_validation/ticks.json"):
        for symbol, old, new in entry["changes"]:
            ticks[symbol].append((millis(entry["at"]), D(old), D(new)))
    count = 0
    with ExitStack() as stack:
        write = writer(stack, "training")
        for sym in sorted(markets)[shard::SHARDS]:
            name = sym + ".json.gz"
            mh = markets[sym]["sha256"]
            data = market(read("market/" + name, mh), specs[sym])
            events = read("signals/" + name, signals[name])
            require(events["symbol"] == sym and events["market_sha256"] == mh, "sinais sem lastro")
            for w in windows:
                if not w.cards[sym]:
                    continue
                require(events["through"] >= w.end and events["rule_hash"] == w.rule, "regra ou cobertura divergente")
                directions(sym, data, events["events"], w, ticks[sym])
                for r in w.cards[sym]:
                    write(card(data, w, r))
                    count += 1
    return dict(producer="Paper + mm_engine.backtest.metrics", count=count)


def prepare():
    from .runner import HISTORY, invoke, publish
    from .core import CHECKS
    sources = [ROOT / "validation" / f for f in ("formation.py", "sweep_archive.py", "history_checks.py")]
    sources += [ROOT / "research/sweep_validation/ticks.json", WORKER / "sweep_v6.py",
                *sorted((WORKER / "factory").glob("*.py"))]
    def fingerprint():
        return digest([hashlib.sha256(f.read_bytes()).hexdigest() for f in sources])
    inputs = dict(recipe=RECIPE, code=fingerprint())
    publish(HISTORY / "recipes", inputs)
    task = CHECKS["training-curves"][0].describe()
    def part(shard):
        response = invoke(dict(task, check=task["id"]), {}, dict(shard=shard), HISTORY)
        if response["status"] != "pass":
            raise ValueError(response.get("reason", "replay pendente"))
        return response["data"]
    with ThreadPoolExecutor(max_workers=SHARDS) as pool:
        parts = list(pool.map(part, range(SHARDS)))
    require(fingerprint() == inputs["code"], "fontes alteradas durante a formação")
    receipt = dict(**inputs, parts=parts)
    print(json.dumps(dict(receipt=publish(HISTORY / "training", receipt), **receipt), indent=2))


if __name__ == "__main__":
    prepare()
