"""Discover only durable requests at the selected destination."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from research.journal import valid_id
from research.account_runtime import base_root
from research.admission import scope_key
from bingx_host import target_for


def pending(root):
    db = root/"research/requests.sqlite3"
    if db.is_file():
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True,timeout=1)) as conn:
            rows = conn.execute("SELECT id FROM requests WHERE status='received' ORDER BY rowid LIMIT 1").fetchall()
            starts = conn.execute("SELECT request_id FROM research_live_starts WHERE status='pending' LIMIT 1").fetchall() if root!=base_root(root) else []
        for ident, in starts:
            if valid_id(ident):
                yield "start-live:"+ident
        for ident, in rows:
            if valid_id(ident):
                yield "research:"+ident
    for path in sorted((root/"research/databank-tests").glob("*.json")):
        if not valid_id(path.stem) or path.resolve() != path:
            continue
        record = json.loads(path.read_bytes())
        if record.get("requestId") == path.stem and record.get("status") in {"queued","running"}:
            yield "databank:"+path.stem


def run_job(root, runtime, role):
    import fcntl
    from ops.control_state import read_json
    from research.journal import session, get
    kind, ident = role.split(":",1)
    if not valid_id(ident) or read_json(base_root(root)/"syfra-power.json").get("phase") != "on":
        raise ValueError("Invalid request")
    scope = scope_key(target_for(root))
    if kind == "start-live":
        from research.live_start import start_for_research
        start_for_research(root,ident)
        return
    if kind == "research":
        from research.service import interpret
        from research.controller import Controller
        from research.admission import guard_dispatch
        with session(root) as db:
            row = get(db, ident)
        if row["status"] == "received":
            controller = guard_dispatch(base_root(root), root, scope, Controller(root,runtime))
            interpret(root, ident, row["version"], controller, runtime=runtime)
        return
    if kind != "databank":
        raise ValueError("Unknown job")
    from research.databank_factory import _snapshot, _read, _run, _evaluate, _save
    path = _snapshot(root,ident)
    with path.with_suffix(".lock").open("a+b") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        job = _read(path)
        if job["status"] not in {"queued","running"} or job["requestId"] != ident:
            return
        if job["status"] == "running" and "paperRun" not in job["period"]:
            job.update(status="failed",error="Teste interrompido. Resultados parciais preservados.")
            _save(path, job)
            return
        if "revision" in job["period"]:
            from research.alg_factory import execute
            execute(path)
        else:
            from research.databank_native import resolve_members
            _run(path, lambda bank, record: resolve_members(bank,record,include_rules=True), _evaluate)
