"""Offline .alg acceptance with a fresh Databank, no account config or factory results."""

import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import resource
import shutil
import statistics
import tempfile
import time
from uuid import uuid4

from research.alg_contract import DAY, encode
from research.alg_market import public_capture
from research.alg_runtime import link, WORKER


def other():
    items = []
    for i, (symbol, tf, code, period, lots) in enumerate(
        [("BTCUSDT", "1h", "EMA", 15, 0.003), ("ETHUSDT", "30m", "SMA", 21, 0.04)]
    ):
        left = dict(kind="series", field="close", shift=0)
        right = dict(kind="ref", id="base", output="value", shift=0)
        strategy = dict(
            name="Cross " + code,
            indicators=[dict(id="base", code=code, params=dict(period=period))],
            entry_long=dict(kind="crossover", left=left, right=right),
            exit_long=dict(kind="crossunder", left=left, right=right),
            long_only=True,
            risk=dict(
                sizing="fixed_lots", fixed_lots=lots, crypto_use_balance=False, sized_for_capital=1300
            ),
            execution=dict(mode="taker", timeout_bars=1, max_dev_bps=0),
            _run_cfg=dict(
                initial_equity=1300,
                precision="ohlc",
                destino="bybit_api",
                interval=tf,
                costs=dict(taker_fee=0.00055, maker_fee=0.0002, slippage_bps=1),
            ),
        )
        items.append(
            dict(
                id="member" + str(i),
                name=strategy["name"],
                generator_id="fixture",
                symbol=symbol,
                category="linear",
                interval=tf,
                bars=999,
                strategy_def=strategy,
            )
        )
    name = "Par de cruzamentos"
    return dict(
        format="alg",
        format_version=1,
        locked=False,
        is_portfolio=True,
        strategy=dict(
            name=name,
            generator_id="portfolio",
            symbol="BTCUSDT",
            category="linear",
            interval="1h",
            bars=999,
            metrics={},
            strategy_def=dict(
                name=name,
                _portfolio=dict(
                    merge_type="simulated",
                    capital=1300,
                    members=[dict(strategy_id=m["id"]) for m in items],
                    member_defs=items,
                ),
            ),
        ),
    )


def inventory(rows):
    def visit(d):
        if isinstance(d, dict):
            if "kind" in d:
                yield d.get("op", d["kind"])
            for v in d.values():
                yield from visit(v)
        if isinstance(d, list):
            for v in d:
                yield from visit(v)

    regs = [r["strategy_def"] for r in rows]
    return dict(
        members=len(rows),
        intervals=Counter(m["interval"] for m in rows),
        symbols=Counter(m["symbol"] for m in rows),
        indicators=sorted({i["code"] for sd in regs for i in sd["indicators"]}),
        operators=sorted(
            {
                k
                for sd in regs
                for f in ("entry", "entry_long", "entry_short", "exit", "exit_long", "exit_short")
                for k in visit(sd.get(f))
            }
        ),
        risk=sorted({k for sd in regs for k, v in sd["risk"].items() if v is not None}),
        orders=Counter((sd.get("order_entry") or {}).get("type", "market") for sd in regs),
        modes=Counter(sd["execution"]["mode"] for sd in regs),
        sources=Counter(sd["_run_cfg"]["destino"] for sd in regs),
        filters=[
            json.loads(x)
            for x in sorted({json.dumps(sd.get("filters", {}), sort_keys=True) for sd in regs})
        ],
        needs=["LAST", "MARK", "funding", "instruments", "UTC", "OHLC"],
    )


def benchmark(rev, terms):
    from monitor.alg_portfolio import Wallet

    wallet = Wallet(rev, terms, "stress")
    quotes = {s: ({}, {}) for s in terms}
    latencies = []
    start = time.process_time()
    count = 0
    expected = 0
    for n in range(1, 101):
        for p in wallet.positions.values():
            quotes[p["symbol"]][0][n] = p["entry"]

        def event(m):
            return dict(
                at=n,
                key=m["key"],
                event=m["key"] + "/" + str((n + 1) // 2),
                side="long",
                price=100,
                qty=1,
                kind="open" if n % 2 else "close",
                reason="signal",
                execution="taker",
            )

        batch = list(map(event, rev["members"]))
        t = time.perf_counter_ns()
        wallet.tick(n, batch, quotes, n)
        latencies.append((time.perf_counter_ns() - t) / 1e6)
        count += len(batch)
        if n % 2:
            expected += len(batch) + len(wallet.positions)
        if n == 51:
            snap = deepcopy(wallet.checkpoint())
            prior = wallet.journal
            wallet = Wallet(rev, terms, "stress")
            wallet.restore(snap)
            wallet.journal = prior
            wallet.tick(n, batch, quotes, n)
    wallet.reconcile()
    return dict(
        p50=statistics.median(latencies),
        p95=sorted(latencies)[94],
        p99=sorted(latencies)[98],
        cpuSeconds=time.process_time() - start,
        peakProcessKiB=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        attempted=count,
        expected=expected,
        recorded=len(wallet.journal),
        lost=expected - len(wallet.journal),
        rejected=sum(map(lambda c: sum(c.values()), wallet.rejected.values())),
        recoveryAt=51,
        scope="synthetic wallet ticks only, includes risk refusals and closes without exposure",
    )


def monitor_smoke(root, rev, run):
    """Exercise the same prefix path at simultaneous closes without making a network call."""
    from research.alg_market import STEP, load
    from research.alg_monitor import monitor
    from research.alg_campaign import folder

    market = Path((folder(root) / "feeds" / rev["revision"]).read_text())
    out = root / "alg-market/closed"
    out.mkdir(exist_ok=True, parents=True)
    frames = {sym: load(market, sym, h)[0] for sym, h in rev["market"]["files"].items()}
    anchor = rev["end"]
    times = [anchor + i * STEP for i in range(1, 17)]
    for stamp in times:
        quotes = {}
        for sym, frame in frames.items():
            row = frame.iloc[-1]
            quotes[sym] = dict(
                symbol=sym,
                mark=row.close,
                funding=0,
                available=stamp,
                last=[row.open, row.high, row.low, row.close, row.volume],
            )
        (out / f"{stamp}.json").write_bytes(
            encode(dict(market="bybit_api/linear/LAST", at=stamp, quotes=quotes))
        )

    class Done(Exception):
        pass

    seen = []
    lag = []

    def save(state):
        if state.get("cursor") and state["cursor"] not in seen:
            seen.append(state["cursor"])

    account = str(uuid4())
    for last in (times[7], times[-1]):
        then = time.perf_counter()

        def now():
            nonlocal then
            if now.stamp > anchor:
                lag.append(1000 * (time.perf_counter() - then))
            then = time.perf_counter()
            now.stamp += 2 * STEP if now.stamp == anchor - STEP else STEP
            return min(now.stamp, last)

        now.stamp = anchor - 2 * STEP

        def stop(_):
            raise Done

        try:
            monitor(root, rev, run, dict(requestId=account), save, clock=now, idle=stop)
        except Done:
            pass
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(folder(root) / "paper" / account / "paper.sqlite3")) as db:
        runs = [r[0] for r in db.execute("SELECT DISTINCT scope FROM journal")]
        books = [[r[0] for r in db.execute("SELECT at FROM journal WHERE scope=? ORDER BY at", (scope,))]
                 for scope in runs]
    if books != [times, times] or seen != times:
        raise ValueError("Monitor não reconciliou os fechamentos Paper e Shadow.")
    return dict(
        steps=len(times),
        books=len(books),
        recovery=8,
        symbols=len(frames),
        members=len(rev["members"]),
        source="synthetic",
        maxMs=max(lag),
        p99Ms=sorted(lag)[int(0.99 * len(lag))],
        p50Ms=statistics.median(lag),
        p95Ms=sorted(lag)[int(0.95 * len(lag))],
    )


def run(args, root):
    from research.databank import databank_request
    from research.databank_factory import start_test, read_test
    from research.alg_campaign import get_revision, folder
    from mm_engine.databank import api

    link()
    fixture = args.source.read_bytes()
    import hashlib

    if (
        hashlib.sha256(fixture).hexdigest()
        != "6e4c7910b595b94511241d98d8b628d88473ff9afc488ffe404ae70d96782deb"
    ):
        raise ValueError("SHA-256 de referência divergente.")
    rows = json.loads(fixture)["strategy"]["strategy_def"]["_portfolio"]["member_defs"]
    initial = inventory(rows)
    if (len(rows), len(initial["symbols"]), len(initial["indicators"])) != (165, 47, 34):
        raise ValueError("Composição inesperada.")
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "before.json").write_bytes(
        encode(
            dict(
                inventory=initial,
                importable=165,
                legacyMonitor=0,
                reason="All members outside the legacy 15m Sweep adapter.",
            )
        )
    )
    other_file = other()
    symbols = set(initial["symbols"]) | {"BTCUSDT", "ETHUSDT"}
    src, meta = public_capture(args.market, symbols, 180 * DAY, args.end)
    target = root / "alg-market/test/public_data"
    target.mkdir(parents=True)
    shutil.copyfile(src.parent / "catalog.json.gz", target.parent / "catalog.json.gz")
    for sym in symbols:
        shutil.copyfile(src / (sym + ".json.gz"), target / (sym + ".json.gz"))
    public_catalog = args.market / "live/catalog/bingx-mainnet.json"
    if public_catalog.exists():
        (root / "live/catalog").mkdir(parents=True)
        shutil.copyfile(public_catalog, root / "live/catalog/bingx-mainnet.json")
    bank = api.databank_bank_create_rpc({"name": "Lab"}, None)["id"]
    for label, raw in (
        ("individual", (args.source.parent / "estrategias/Setup_3587.alg").read_bytes()),
        ("alternative", encode(other_file)),
        ("pole", fixture),
    ):
        print(label, flush=True)
        if label == "alternative":
            (args.output / "alternative.alg").write_bytes(raw)

        def upload():
            return databank_request(
                root, "import", dict(bankId=bank, requestId=str(uuid4()), content=raw.decode())
            )

        receipt = upload()
        if receipt != upload():
            raise ValueError("Importação não idempotente.")
        rid = receipt["record"]["id"]
        params = dict(op="preview", bankId=bank, recordId=rid, policy=dict(days=args.days, workers=4))
        if label == "pole":
            params["policy"]["shadowCapital"] = 100
            preview = databank_request(
                root,
                "portfolio",
                dict(
                    op="resolve",
                    text="Use a carteira Pole Position do Databank do AlgoMaker. Preserve todos os setups e parâmetros originais. Reproduza a carteira sem otimização nos últimos 180 dias UTC completos, mais aquecimento. Use capital de referência de 7.000 USDT e dimensionamento original. Execute com 4 workers. Apresente a paridade e a cobertura antes de iniciar o Monitor em uma carteira Paper exclusiva de 7.000 USDT, com Strategy Health em Observe. Não autorize Live.",
                ),
            )
            if (
                preview["recordId"] != rid
                or preview["policy"]["capital"] != 7000
                or preview["policy"]["workers"] != 4
            ):
                raise ValueError("Resolução do console divergente.")
        preview = databank_request(root, "portfolio", params)
        rev = get_revision(root, preview["revision"])
        ident = str(uuid4())
        print(
            "issues",
            preview["issues"],
            [m["issues"] for m in preview["members"] if m["issues"]][:3],
            flush=True,
        )
        state = start_test(root, bank, rid, dict(requestId=ident, revision=rev["revision"]))
        while state["status"] in ("running", "queued"):
            time.sleep(1)
            state = read_test(root, ident)
        print(label, state["status"], state.get("error"), state.get("passed"), flush=True)
        if "report" not in state:
            raise ValueError(state.get("error", "sem relatório"))
        report = state["report"]
        for key in ("paper", "shadow"):
            wallet = report.get(key)
            if wallet:
                print(key, wallet["members"], wallet["admitted"], wallet["rejected"], flush=True)
        out = dict(
            schema=1,
            clock=datetime.now(timezone.utc).isoformat(),
            source=receipt["sha256"],
            market=rev["market"],
            start=rev["start"],
            end=rev["end"],
            policy=rev["policy"],
            revision=rev["revision"],
            engines=rev["engines"],
            authorization="none",
            history="retrospective",
            scope="isolated",
            report=report,
            members=[
                dict({k: m[k] for k in ("key", "symbol", "interval", "definitionHash", "name")}, **row)
                for m, row in zip(rev["members"], state["results"])
            ],
        )
        if label == "pole":
            out["benchmark"] = benchmark(
                rev, json.loads((folder(root) / "runs" / ident / "instruments.json").read_bytes())
            )
        if label == "pole" and args.days == 180:
            (args.output / (label + ".json")).write_bytes(encode(out))
            out["monitorSmoke"] = monitor_smoke(root, rev, ident)
        (args.output / (label + ".json")).write_bytes(encode(out))
        if label == "pole" and (
            report["paper"]["opportunityHash"] != report["shadow"]["opportunityHash"]
            or report["paper"]["scope"] == report["shadow"]["scope"]
            or out["benchmark"]["lost"]
        ):
            raise ValueError("Divergência entre simulações ou perda de eventos.")
        if state["passed"] != len(rev["members"]) or not report.get("paper"):
            raise ValueError(str(report["approval"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--market", type=Path, default=WORKER / ".state")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--days", type=int, default=180)
    parser.add_argument("--end", type=int, default=1797206400000)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        os.environ["MM_DATA_HOME"] = str(base / "engine")
        os.environ["ALGOMAKER_PYTHON"] = os.sys.executable
        run(args, base)
