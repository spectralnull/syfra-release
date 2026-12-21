"""Versioned reports, immutable evidence, process deadlines and independent verdicts."""
from datetime import datetime, timezone
import json
import hashlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

from .sources import ROOT, QI, WORKER, EXTRA, canonical, digest, read_json

HISTORY = ROOT / ".state/validation/v1"


def publish(folder, obj):
    if folder.resolve() != folder or len(canonical(obj)) > 1_000_000:
        raise ValueError("Destino irregular ou relatório grande demais")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = digest(obj)
    dest = folder / (key + ".json")
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as temp:
        temp.write(canonical(obj))
    try:
        os.link(temp.name, dest)
    except FileExistsError:
        if dest.is_symlink() or digest(read_json(dest)) != key:
            raise ValueError("Conflito com evidência existente")
    finally:
        Path(temp.name).unlink()
    return key


def records(folder=HISTORY):
    if folder.resolve() != folder:
        raise ValueError("Histórico vinculado")
    for path in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True):
        item = read_json(path)
        if digest(item) != path.stem or item["schema"] != 1:
            raise ValueError("Integridade do histórico inválida")
        yield path.stem, item


def evidence(history):
    for key, report in history:
        for row in report["results"]:
            if "key" in row and "reused" not in row:
                yield dict(row, evidence=key, at=report["at"])


def publish_artifact(folder, path):
    target = folder / "artifacts"
    if (target.resolve() != target or path.resolve() != path or not path.is_file()
            or path.stat().st_size > 32 << 20):
        raise ValueError("artefato inválido")
    target.mkdir(mode=0o700, exist_ok=True)
    key = hashlib.sha256(path.read_bytes()).hexdigest()
    dest = target / (key + ".jsonl.gz")
    path.chmod(0o600)
    try:
        os.link(path, dest)
    except FileExistsError:
        if dest.is_symlink() or hashlib.sha256(dest.read_bytes()).hexdigest() != key:
            raise ValueError("conflito de artefato")
    return key


def invoke(task, change, context, folder):
    from research.databank import motor_python
    interpreter = motor_python() if "motorPython" in task["requires"] else sys.executable
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        env = dict(PATH=os.defpath, HOME=temp, TMPDIR=temp, LANG="C.UTF-8", OPENBLAS_NUM_THREADS="1",
                   OMP_NUM_THREADS="1", SYFRA_STRATEGY_RUNTIME_DIR=str(WORKER), QUANTINSIGHT_ROOT=str(QI), QI_EXTRA_PACKAGES=str(EXTRA),
                   NODE_OPTIONS="--max-old-space-size=384", CI="true")
        job = dict(check=task["check"], change=change, context=context)
        with subprocess.Popen([interpreter, "-I", "-B", "-S", str(ROOT / "validation/child.py")],
                              cwd=temp, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env=env, start_new_session=True) as proc:
            try:
                out = proc.communicate(canonical(job), timeout=task["seconds"] + 15)[0]
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                return dict(status="fail", reason="tempo esgotado")
        if not proc.returncode and len(out) < 500000:
            try:
                result = json.loads(out)
                if result.get("status") == "pass" and task.get("artifacts"):
                    result["data"]["artifacts"] = {
                        name: publish_artifact(folder, Path(temp) / (name + ".jsonl.gz"))
                        for name in task["artifacts"]}
                return result
            except ValueError:
                pass
        return dict(status="fail", reason=f"processo sem resultado válido ({proc.returncode})")


def verdicts(plan, results):
    def rows(axis):
        return [r for r in results if r["axis"] == axis]

    def state(axis):
        values = {r["status"] for r in rows(axis)}
        return next((k for k in ("fail", "pending", "pass") if k in values), "not-applicable")

    def outcome(axis):
        group = rows(axis)
        if len(group) != 1 or state(axis) != "pass":
            return "unobserved" if axis == "operational" else "insufficient"
        return group[0]["data"]["outcome"]

    technical = state("technical")
    if plan["issues"] and technical != "fail":
        technical = "pending"
    quantitative = state("quantitative")
    if plan["quantitativeGaps"] and quantitative != "fail":
        quantitative = "pending"
    return dict(technical=technical, quantitative=quantitative,
                economic=outcome("economic") if plan["protocol"] else "not-applicable",
                economicReason=("separe as hipóteses econômicas" if len(rows("economic")) > 1
                                else "protocolo pré-registrado" if plan["protocol"] else "sem hipótese econômica"),
                operational=outcome("operational") if rows("operational") else "not-applicable",
                authorization="none")


def execute(plan, change, saved, now, archive=None, folder=HISTORY, unchanged=None):
    if folder.resolve() != folder:
        raise ValueError("Histórico vinculado")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    registration = None
    if "protocol" in change:
        registration = publish(folder / "protocols", {"schema": 1, "protocolHash": plan["protocol"], "base": plan["base"],
                                      "candidate": plan["candidate"], "sources": plan["sources"], "at": now})
    rows = []
    for task in plan["tasks"]:
        action = task["action"]
        if action == "skip":
            continue
        result = {k: task[k] for k in ("check", "version", "subjects", "axis", "key") if k in task}
        if action == "reuse":
            item = next(s for s in saved if s["evidence"] == task["evidence"] and s["key"] == task["key"])
            result.update(reused=task["evidence"], status=item["status"], data=item["data"])
        elif action == "pending":
            result.update(status="pending", reason=task["reason"])
        else:
            try:
                context = dict(files=list(plan["files"]), archive=archive, subjects=task["subjects"])
                required = task.get("after", ())
                if required:
                    context["prior"] = {r["check"]: r["data"] for r in rows
                                        if r["check"] in required and r["status"] == "pass"}
                if set(required) - context.get("prior", {}).keys():
                    result.update(status="pending", reason="pré-requisito sem evidência válida")
                else:
                    result.update(invoke(task, change, context, folder))
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                result.update(status="fail", reason=type(exc).__name__)
        rows.append(result)
    if unchanged is not None and not unchanged():
        raise ValueError("Fontes mudaram durante a verificação")
    verdict = verdicts(plan, rows)
    stable = [{k: v for k, v in r.items() if k != "reused"} for r in rows]
    report = dict(schema=1, at=now, timestamp=datetime.fromtimestamp(now, timezone.utc).isoformat(),
                  plan=plan, registration=registration, results=rows, verdict=verdict, resultHash=digest([stable, verdict]))
    return publish(folder, report), report
