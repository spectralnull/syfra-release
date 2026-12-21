"""Retest imported Databank records in a detached AlgoMaker process, using the local data cache."""
import fcntl
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

from .databank import motor_python
from .journal import ResearchError, valid_id


def _snapshot(root, request_id):
    if not valid_id(request_id):
        raise ResearchError("Identificador de teste inválido.")
    return Path(root).resolve() / "research" / "databank-tests" / (request_id + ".json")


def _save(path, state):
    # There is exactly one writer per job. Readers can poll while a member is running.
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(state, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    pending.replace(path)


def _read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ResearchError("Teste de Databank inexistente.", 404) from None


def read_test(root, request_id):
    path = _snapshot(root, request_id)
    state = _read(path)
    if state["status"] in ("queued", "running"):
        with path.with_suffix(".lock").open("a") as lease:
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return state
            state = _read(path)
            if state["status"] in ("queued", "running"):
                state.update(status="failed", error="O processo de teste foi interrompido. Os resultados já gravados estão disponíveis.")
                _save(path, state)
    return state


def start_test(root, bank_id, record_id, data):
    if not isinstance(data, dict) or data.keys() - {"requestId", "startMs", "endMs", "revision", "paperRun"}:
        raise ResearchError("Parâmetros do teste inválidos.")
    if any(not isinstance(item, str) or not item.strip() or len(item) > 160 for item in (bank_id, record_id)):
        raise ResearchError("Selecione o Databank e o registro.")
    path = _snapshot(root, data.get("requestId"))
    period = {key: data[key] for key in ("startMs", "endMs") if key in data}
    if period and (len(period) != 2 or any(type(t) is not int or not 0 < t < 253402300800000 for t in period.values())
                   or period["endMs"] - period["startMs"] < 2):
        raise ResearchError("Informe início e fim válidos do período UTC.")
    if "revision" in data:
        if (period or not isinstance(data["revision"],str) or not re.fullmatch("[a-f0-9]{64}",data["revision"])
            or "paperRun" in data and not valid_id(data["paperRun"])):
            raise ResearchError("Revisão ou recibo inválido.")
        period={k:v for k,v in data.items() if k!="requestId"}
    elif "paperRun" in data:
        raise ResearchError("Falta a revisão.")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (path.parent / "launch.lock").open("a") as launching:
        fcntl.flock(launching, fcntl.LOCK_EX)
        if path.exists():
            state = read_test(root, data["requestId"])
            if (state["bankId"], state["recordId"], state["period"]) != (bank_id, record_id, period):
                raise ResearchError("Este identificador já pertence a outro teste.", 409)
            if not ("paperRun" in period and state["status"]=="failed"):
                return state
        state = dict(requestId=data["requestId"], bankId=bank_id, recordId=record_id, period=period,
                     name=record_id, status="queued", total=0, processed=0, passed=0, failed=0, partial=0, results=[])
        with path.with_suffix(".lock").open("a") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            _save(path, state)
            try:
                subprocess.Popen(
                    [motor_python(), "-B", "-m", "research.databank_factory", str(path), str(lease.fileno())],
                    cwd=Path(__file__).resolve().parents[1],
                    env={**os.environ, "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"},
                    pass_fds=(lease.fileno(),), start_new_session=True, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except OSError:
                state.update(status="failed", error="Não foi possível iniciar o motor AlgoMaker. Confira ALGOMAKER_PYTHON.")
                _save(path, state)
    return state


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _step(interval):
    match = re.fullmatch(r"([1-9][0-9]*)([smhdw])", str(interval))
    return int(match[1]) * {"s": 1000, "m": 60000, "h": 3600000, "d": 86400000, "w": 604800000}[match[2]] if match else None


def _summary(member, report):
    raw = report.get("coverage") or {}
    first, last, bars = (_number(raw.get(k)) for k in ("first_ts", "last_ts", "bars"))
    start, end = (_number(raw.get(k)) for k in ("req_start", "req_end"))
    if None in (first, last, start, end, bars) or bars < 1:
        raise ValueError("O AlgoMaker não confirmou candles válidos na janela do teste.")
    step = _step(member["interval"])
    partial = bool(raw.get("partial"))
    if step:
        # The engine may shift an unavailable period to earlier cache data. Expose that shift.
        partial |= abs(first - start) >= step or last > end or end - last >= step
        # Linear/spot crypto candles are continuous; guard against holes inside the window.
        if member.get("category") in ("linear", "spot", "inverse", "perp"):
            partial |= bars < (last - first) // step + 1
    coverage = dict(firstMs=first, lastMs=last, bars=bars, requestedStartMs=start, requestedEndMs=end,
                    partial=partial)
    metrics, stats = report.get("metrics") or {}, report.get("stats") or {}
    result = dict(status="partial" if partial else "completed", coverage=coverage, metrics={
        "trades": _number(metrics.get("total_trades")), "profitFactor": _number(metrics.get("profit_factor")),
        "netProfit": _number(stats.get("net_profit")), "drawdownPct": _number(metrics.get("max_drawdown_pct")),
    })
    warnings = []
    if partial:
        warnings.append("Cobertura parcial. Compare o período solicitado com os candles efetivamente testados.")
    intrabar = report.get("intrabar") or {}
    if intrabar.get("pedido") != intrabar.get("usado"):
        warnings.append("A precisão solicitada não está disponível. O motor usou " + str(intrabar.get("usado")) + ".")
        result["status"] = "partial"
    if warnings:
        result["error"] = " ".join(warnings)
    return result


def _refs(node):
    if isinstance(node, dict):
        if node.get("kind") == "ref":
            yield node.get("id")
        for value in node.values():
            yield from _refs(value)
    elif isinstance(node, list):
        for child in node:
            yield from _refs(child)


def _monitor_issues(rec):
    # Current campaign Monitor consumes directional QuantInsight receipts on Bybit 15m bars.
    strategy = rec["strategy_def"]
    issues = []
    if rec.get("interval") != "15m":
        issues.append(f"O setup usa candles de {rec.get('interval')}; o Monitor de campanhas recebe sinais de 15m.")
    if rec.get("category") not in ("perp", "linear"):
        issues.append("O contrato de origem não é um perpétuo linear.")
    if strategy.get("_genoma_oculto"):
        issues.append("O Databank restringe a leitura das regras de entrada e saída. Compatibilidade dessas regras pendente.")
    else:
        indicators = {ind.get("id"): ind.get("code") for ind in strategy.get("indicators", [])}
        entries = [(side, rule) for side, rule in (("long", strategy.get("entry_long") or strategy.get("entry")),
                                                    ("short", strategy.get("entry_short"))) if rule]
        if not entries or any(not any(indicators.get(ref) == "ZUSTMME_PIVOT_SWEEP_V5_" + side.upper()
                                      for ref in _refs(rule)) for side, rule in entries):
            issues.append("A entrada original não está vinculada a um recibo direcional de Liquidity Sweep do Monitor.")
        if any(strategy.get(key) for key in ("exit", "exit_long", "exit_short")):
            issues.append("As saídas por expressão do setup exigem um executor que avalie essas regras.")
    sizing = (strategy.get("risk") or {}).get("sizing")
    if sizing != "fixed_quote":
        issues.append(f"O dimensionamento original ({sizing or 'não informado'}) requer suporte da política de execução da conta.")
    return issues


def _evaluate(member, bank_id, period):
    from mm_engine.backtest.api import run_backtest_rpc
    from .databank_native import definition_hash, record_in

    def selected_revision():
        current = record_in(bank_id, member["id"])
        if (definition_hash(current["strategy_def"]) != member["definitionHash"]
                or (current.get("symbol"), current.get("interval")) != (member["symbol"], member["interval"])):
            raise ValueError("O setup mudou durante o teste. Inicie um novo teste para avaliar a revisão atual.")
        return current

    rec = selected_revision()
    cfg = rec["strategy_def"].get("_run_cfg") or {}
    params = {"id": member["id"], "autofetch": False}
    if precision := cfg.get("precision"):
        params["precision"] = precision
    if destino := cfg.get("destino"):
        params["destino"] = destino
    if period:
        params["data"] = {"symbol": rec["symbol"], "category": rec["category"], "interval": rec["interval"],
                          "start": period["startMs"], "end": period["endMs"] - 1}
    issues = _monitor_issues(rec)
    try:
        # Use the public by-ID operation even when a license masks the Databank's AST.
        # Check again before publishing metrics because the operator can edit a setup mid-run.
        report = run_backtest_rpc(params, lambda *args, **kwargs: None)
        selected_revision()
        result = _summary({**member, "category": rec.get("category")}, report)
    except Exception as exc:
        result = dict(status="failed", error=_error(exc))
    return {**result, "monitorIssues": issues}


def _error(exc):
    message = getattr(exc, "message", None)
    return (message if isinstance(message, str) and message.strip() else str(exc).strip() or type(exc).__name__)[:640]


def _run(path, resolve, evaluate):
    state = _read(path)
    try:
        record, members = resolve(state["bankId"], state["recordId"])
        if not members:
            raise ValueError("O registro não tem setups disponíveis para testar.")
        state.update(status="running", total=len(members), name=record["name"])
        _save(path, state)
        for member in members:
            row = {key: member.get(key) for key in ("id", "name", "symbol", "interval", "definitionHash")}
            try:
                row.update(evaluate(member, state["bankId"], state["period"]))
            except Exception as exc:
                row.update(status="failed", error=_error(exc))
            state["results"].append(row)
            state["processed"] += 1
            counter = {"completed": "passed", "partial": "partial", "failed": "failed"}[row["status"]]
            state[counter] += 1
            _save(path, state)
        if state["failed"] == state["total"]:
            state["status"] = "failed"
        elif state["failed"] or state["partial"]:
            state["status"] = "partial"
        else:
            state["status"] = "completed"
    except Exception as exc:
        state.update(status="failed", error=_error(exc))
    _save(path, state)


if __name__ == "__main__":
    with os.fdopen(int(sys.argv[2]), "a") as active_lease:
        path = Path(sys.argv[1])
        # Resolve from the native environment in the worker, never on a live executor.
        if "revision" in _read(path)["period"]:
            from .alg_factory import execute
            execute(path)
        else:
            from .databank_native import resolve_members
            _run(path, lambda bank, record: resolve_members(bank, record, include_rules=True), _evaluate)
