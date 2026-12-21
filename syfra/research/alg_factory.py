"""Isolated native references, ordered replay and separate collateral simulations."""

import json
import os
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from uuid import uuid4

from .alg_contract import digest, encode, immutable, source_path
from .alg_market import aggregate, instruments, load, sha, public_read
from .alg_runtime import link


def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto") and not public_read.get():
        raise PermissionError("Factory .alg offline")


def member(task):
    link()
    from mm_engine.data.cache import load_cached
    from factory.alg_replay import run

    m, ident, start, end = task
    step = m["step"]
    t = time.perf_counter()
    try:
        series = load_cached(m["category"], m["symbol"], m["interval"])
        start = (start + step - 1) // step * step
        end = end // step * step
        receipt = run(m, series, start, end, step, ident)
        receipt.update(start=start, end=end, elapsedMs=round((time.perf_counter() - t) * 1000, 2))
        return receipt
    except Exception as exc:
        return dict(error=type(exc).__name__ + " · " + str(exc).split("\n")[0][:200])


def reference(ids, rev):
    from mm_engine.portfolio.api import portfolio_run_rpc

    if len(set(ids)) != len(ids):
        return dict(pending="Composição com multiplicidade sem confirmação da referência nativa.")
    try:
        result = portfolio_run_rpc(
            dict(
                ids=ids,
                capital=rev["policy"]["reference"],
                start=rev["start"],
                end=rev["end"] - 1,
                precision="ohlc",
                merge_type="simulated",
                hidratar=False,
                autofetch=False,
                recompute=True,
            ),
            lambda *a, **kw: None,
        )
        return dict(
            engine="AlgoMaker.portfolio.run",
            count=result["n_members"],
            metrics=result["metrics"],
            stats=result["stats"],
            margin=result.get("margem"),
            absolute=result.get("sizing_absoluto_membros"),
            adjusted=len(result.get("janela_ajustada") or {}),
            window=result.get("janela"),
            publishedTrades=len(result["trades"]),
            tradeHash=digest(result["trades"]),
        )
    except Exception as exc:
        return dict(pending=str(exc)[:200])


def evaluate(root, rev, market, work, progress=lambda *a: None):
    from mm_engine.data.cache import save_cached
    from mm_engine.databank import api
    from .databank_native import import_package, resolve_members
    from mm_engine.paths import data_home

    if data_home().resolve() != work.resolve():
        raise ValueError("Banco de replay não isolado.")
    if sha(market.parent / "catalog.json.gz") != rev["market"]["catalog"]:
        raise ValueError("Catálogo alterado.")
    bank = api.databank_bank_create_rpc(dict(name="Replay " + uuid4().hex), None)["id"]
    receipt = import_package(
        work,
        dict(
            bankId=bank,
            requestId=str(uuid4()),
            content=source_path(root, rev["sha256"]).read_bytes().decode(),
        ),
    )
    if receipt["sha256"] != rev["sha256"]:
        raise ValueError("Fonte alterada.")
    _, dest = resolve_members(bank, receipt["record"]["id"])
    policy = rev["policy"]
    active = [m for m in rev["members"] if m["index"] not in policy["exclude"]]
    terms = instruments(market)
    feed, errors = {}, {}
    for symbol in sorted({m["symbol"] for m in active}):
        try:
            raw, prices, rates = load(market, symbol, rev["market"]["files"][symbol])
            if symbol not in terms:
                raise ValueError("Contrato inelegível no catálogo.")
            for tf, step in sorted({(m["interval"], m["step"]) for m in active if m["symbol"] == symbol}):
                bars = aggregate(raw, step)
                save_cached("linear", symbol, tf, bars)
            if "exitSource" in policy:
                from .alg_roi import Quotes
                from .alg_market import STEP
                prices = Quotes(prices, {int(row.timestamp)+STEP:(row.open,row.high,row.low,row.close)
                                         for row in raw.itertuples()})
            feed[symbol] = (prices, rates)
        except Exception as exc:
            errors[symbol] = str(exc)[:150]
    jobs = [
        (m, dest[m["index"]]["id"], rev["start"], rev["end"]) for m in active if m["symbol"] not in errors
    ]
    results = {m["key"]: dict(error=errors[m["symbol"]]) for m in active if m["symbol"] in errors}
    with ProcessPoolExecutor(max_workers=policy["workers"]) as workers:
        for job, receipt in zip(jobs, workers.map(member, jobs)):
            results[job[0]["key"]] = receipt
            progress(job[0], receipt)
    port = (
        reference([j[1] for j in jobs], rev)
        if len(jobs) == len(active)
        else dict(pending="Histórico incompleto.")
    )
    return results, port, terms, feed


def wire(obj):
    return json.loads(json.dumps(obj, default=str, allow_nan=False))


def paper(rev, results, terms, feed, name, policy):
    from monitor.alg_portfolio import Wallet, events
    from execution.strategy_health import measures
    import whatif

    from .alg_roi import overlay
    wallet = overlay(Wallet(rev, terms, name, policy))
    stream = []
    cold = {}
    for m in wallet.members.values():
        key = m["key"]
        row = results[key]
        threshold = row["start"] + row["coldBars"] * m["step"]
        candidates = list(events(m, row))
        early = {
            e["event"]
            for e in candidates
            if e["kind"] == "open" and e["at"] <= threshold and row["coldBars"]
        }
        cold[key] = len(early)
        stream.extend(e for e in candidates if e["event"] not in early)
    wallet.replay(stream, feed, rev["end"])
    # Observe runs outside the event loop and has no veto.
    out = wallet.report()
    out.update(
        opportunityHash=digest(stream),
        recent=wallet.journal[-50:],
        coldExcluded=sum(cold.values()),
        coldByMember=cold,
        health={
            k: dict(
                measures(wallet.closed[k]),
                identity=digest([wallet.scope, k]),
                mode="observe",
                reasons=wallet.rejected[k],
            )
            for k in wallet.members
        },
    )
    closed = [t["net"] for trades in wallet.closed.values() for t in trades]
    if policy.get("whatIf"):
        tests = whatif.evaluate(closed, policy["whatIf"], scope="retrospective_paper")
        out["whatIf"] = tests
        out["veto"] = whatif.failures(tests)
    if "minPF" in policy:
        from decimal import Decimal

        pf = measures([dict(net=v) for v in closed])["pf"]
        if pf is None or pf < Decimal(str(policy["minPF"])):
            out.setdefault("veto", []).append("minPF")
    return wire(out), wire(wallet.journal)


def simulate(rev, results, port, terms, feed, account):
    policy = rev["policy"]
    report = dict(
        native=port,
        approval=[],
        live="Sem homologação de instrumentos, proteções e autorização independente.",
    )
    if len(results) != len(rev["members"]) - len(policy["exclude"]) or any(
        r.get("error") for r in results.values()
    ):
        report["approval"].append("Reteste incompleto. Para excluir membros, crie outra revisão.")
        return report, {}
    if not all(r["parity"] and not r["liquidated"] for r in results.values()):
        report["approval"].append("Divergência ou liquidação no replay.")
    count = sum(len(r["trades"]) for r in results.values())
    net = sum(t["pnl_quote"] for r in results.values() for t in r["trades"])
    report["replay"] = dict(count=count, net=net, matched=sum(r["parity"] for r in results.values()))
    if (
        port.get("count") != len(results)
        or port["metrics"]["total_trades"] != count
        or abs(port["stats"]["net_profit"] - net) > 0.00501
    ):
        report["approval"].append("Referência consolidada indisponível ou divergente.")
    if any(r["coldBars"] for r in results.values()):
        report["approval"].append(
            "Aquecimento incompleto antes do corte. Prolongue a captura ou altere a janela."
        )
    logs = {}
    try:
        out, logs["paper"] = paper(rev, results, terms, feed, account, policy)
        report["paper"] = out
        if out.get("veto"):
            report["approval"] += out["veto"]
        if any(not out["byMember"].get(key) and out["health"][key]["reasons"] for key in results):
            report["approval"].append("Há membros sem admissão. Verifique os mínimos e a margem.")
        if policy.get("shadowCapital") or policy.get("shadowExitPolicy"):
            from .alg_roi import shadow_terms
            shadow = shadow_terms(policy)
            report["shadow"], logs["shadow"] = paper(rev, results, terms, feed, account + "/shadow", shadow)
    except (KeyError, ValueError, ArithmeticError) as exc:
        report["approval"].append("Paper bloqueado · " + str(exc)[:240])
    return report, logs


def execute(path):
    import sys
    import tempfile
    from .databank_factory import _read, _save, _error
    from .alg_campaign import folder, get_revision

    sys.addaudithook(offline)
    state = _read(path)
    root = path.parents[2]
    try:
        with tempfile.TemporaryDirectory(dir=path.parent) as td:
            os.environ["MM_DATA_HOME"] = td
            link()
            rev = get_revision(root, state["period"]["revision"])
            if (rev["bankId"], rev["recordId"]) != (state["bankId"], state["recordId"]):
                raise ValueError("Registro divergente da revisão.")
            policy = rev["policy"]
            rows = [m for m in rev["members"] if m["index"] not in policy["exclude"]]
            if rev["issues"] or any(m["issues"] for m in rows):
                raise ValueError("Resolva as incompatibilidades antes do teste.")
            if "paperRun" in state["period"]:
                from .alg_monitor import monitor

                run = state["period"]["paperRun"]
                receipt = json.loads((folder(root) / "runs" / run / "receipt.json").read_bytes())
                if (
                    receipt["period"]["revision"] != rev["revision"]
                    or receipt["status"] != "completed"
                    or receipt["report"]["approval"]
                    or not receipt["report"]["paper"]
                ):
                    raise ValueError("Recibo incompatível ou sem aceite para Paper.")
                if (
                    digest(json.loads((folder(root) / "runs" / run / "instruments.json").read_bytes()))
                    != receipt["report"]["instrumentsHash"]
                ):
                    raise ValueError("Termos de instrumento alterados.")
                monitor(root, rev, run, state, lambda obj: _save(path, obj))
                return
            state.update(name=rev["name"], status="running", total=len(rows))
            _save(path, state)
            market = Path((folder(root) / "feeds" / rev["revision"]).read_text())

            def progress(m, row):
                state.update(processed=state["processed"] + 1, last=m["name"], contract=m["symbol"])
                _save(path, state)

            results, port, terms, feed = evaluate(root, rev, market, Path(td), progress)
            report, logs = simulate(rev, results, port, terms, feed, state["requestId"])
            from execution.alg_consolidation import catalog_coverage

            report["bingx"] = catalog_coverage(root / "live", rows)
            report["instrumentsHash"] = digest(terms)
            get_revision(root, rev["revision"])
            run = folder(root) / "runs" / state["requestId"]
            for name, value in (("logs", logs), ("members", results), ("instruments", terms)):
                immutable(run / (name + ".json"), encode(value))
            state["results"] = [
                dict(key=m["key"], **{k: v for k, v in results[m["key"]].items() if k not in ("trades",)})
                for m in rows
            ]
            state.update(
                report=report,
                processed=len(rows),
                passed=sum(r.get("parity", False) for r in results.values()),
            )
            state.update(
                failed=len(rows) - state["passed"], status="partial" if report["approval"] else "completed"
            )
            immutable(run / "receipt.json", encode(state))
    except Exception as exc:
        state.update(status="failed", error=_error(exc))
    _save(path, state)
