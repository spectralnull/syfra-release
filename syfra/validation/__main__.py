"""Local impact plan, isolated verification, sanitized export and history lookup."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time
import subprocess

from . import checks  # noqa: F401
from .core import CHECKS, plan, sanitize, same_inputs
from .runner import records, execute, evidence
from .sources import compare_installation, inventory, registry, read_json, safe


def show(data):
    print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))


def explain(doc):
    print("Referência", doc["reference"] or doc["referenceReport"] or doc["kind"])
    for name, reasons in doc["impact"].items():
        print(" ", name, "←", ", ".join(reasons))
    for name, fields in doc["differences"].items():
        if fields == ["request"] and name not in doc["impact"]:
            print(" ", name, "texto alterado, perfil efetivo igual")
    for issue in doc["issues"]:
        print("!", issue)
    for name in doc["quantitativeGaps"]:
        print("! falta replay pareado das versões efetivas", name)
    for task in doc["tasks"]:
        print(f'{task["action"]:8} {task["check"]:20}', task["reason"], task["subjects"] or "")
    if doc["withheld"]:
        print("Fora do escopo público, sem leitura", ", ".join(doc["withheld"]))
    sys.stdout.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["plan", "run", "history", "registry"])
    parser.add_argument("--base", help="revisão Git de referência")
    parser.add_argument("--change", type=Path, help="par de versões compiladas ou declaração")
    parser.add_argument("--reference-report", help="comparar fontes e runtime com evidência anterior")
    parser.add_argument("--archive", type=Path, help="ZIP candidato")
    parser.add_argument("--component", help="filtro de histórico")
    parser.add_argument("--report", help="identificador do relatório a exportar")
    parser.add_argument("--fresh", action="store_true", help="repetir sem cache")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    specs = [check for check, _ in CHECKS.values()]
    if args.command == "registry":
        show(dict(schema=1, components=registry(), checks=[s.describe() for s in specs]))
        return 0
    if args.command == "history":
        for key, report in records():
            if args.component and args.component not in report["plan"]["impact"]:
                continue
            if args.report:
                if key == args.report:
                    show(report)
                    return 0
            else:
                print(key, report["timestamp"], ",".join(report["plan"]["impact"]), report["verdict"])
        return 2 if args.report else 0
    change = dict(schema=1, kind="development", base={}, candidate={})
    if args.change:
        if not safe(args.change.name) or args.change.suffix != ".json":
            parser.error("use apenas JSON sanitizado")
        change = sanitize(read_json(args.change))
    base = args.base or (None if args.change or args.archive or args.reference_report else "HEAD")
    components = registry()
    info = inventory(components, base)
    if args.reference_report:
        previous = next((r for k, r in records() if k == args.reference_report), None)
        if previous is None:
            parser.error("referência ausente no histórico")
        compare_installation(info, args.reference_report, previous)
    archive = None
    if args.archive:
        archive = str(args.archive.resolve())
        limit = 96 if args.archive.name.startswith("syfra-windows-") else 10
        if args.archive.is_symlink() or args.archive.suffix != ".zip" or args.archive.stat().st_size > limit << 20:
            parser.error("ZIP inválido")
        checksum = hashlib.sha256(args.archive.read_bytes()).hexdigest()
        info["installed"]["archive"] = checksum
        info["files"]["@archive"] = dict(component="distribution", candidate=checksum, base=None)
    now = int(time.time())
    saved = [] if args.fresh else list(evidence(records()))
    doc = plan(change, components, info, specs, saved, now)
    if args.command == "plan":
        show(doc) if args.json else explain(doc)
        return 2 if doc["issues"] or doc["quantitativeGaps"] else 0
    if not args.json:
        explain(doc)
    def unchanged():
        current = registry()
        fresh = inventory(current, base)
        if args.change and not (base or archive or args.reference_report):
            supplied = sanitize(read_json(args.change))
            return same_inputs(doc, plan(supplied, current, fresh, specs, saved, now))
        if fresh["sources"] != info["sources"] or fresh["revision"] != info["revision"]:
            return False
        return not archive or hashlib.sha256(Path(archive).read_bytes()).hexdigest() == checksum

    key, report = execute(doc, change, saved, now, archive, unchanged=unchanged)
    if args.json:
        show(dict(id=key, **report))
    else:
        for row in report["results"]:
            data = row.get("data", {})
            print(row["status"], row["check"], row.get("reason") or data.get("failures") or
                  data.get("firstDifference") or data.get("outcome") or data.get("count", ""))
            if data.get("differences"):
                print("  Arquivos divergentes", len(data["differences"]), "·", next(iter(data["differences"])))
            if "difference" in data:
                print("  Diferença líquida média", data["difference"], data.get("protocol", {}).get("unit", "por oportunidade"),
                      "· IC 95%", data.get("interval95"))
            if "limitation" in data:
                print(" ", data["limitation"])
        print(report["verdict"])
        print("Relatório", key, "· reprodução", report["resultHash"])
    if any(r["status"] == "fail" for r in report["results"]):
        return 1
    pending = any(r["status"] == "pending" and r["axis"] != "operational" for r in report["results"])
    return 2 if doc["issues"] or doc["quantitativeGaps"] or pending else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"Entrada, inventário ou histórico inválido ({type(exc).__name__}). Sem atestado.")
