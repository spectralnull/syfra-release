"""Run the independent acceptance examples. Write a portable Markdown index to stdout."""
import time

from . import checks  # noqa: F401
from .core import CHECKS, plan
from .runner import execute, evidence
from .sources import ROOT, inventory, read_json, registry


def example(name):
    return read_json(ROOT / "validation/examples" / (name + ".json"))


def main():
    components = registry()
    installation = inventory(components)
    specs = [spec for spec, _ in CHECKS.values()]
    docs = {}
    print("# Validação contínua do Syfra\n")
    print("Dados sintéticos, sem autorização financeira. Os links abrem os relatórios completos.\n")
    print("| Mudança | Técnica | Quantitativa | Econômica | Operação |")
    print("|---|---|---|---|---|")
    for name in ("profile", "selection", "visual", "unknown", "native", "clock", "filter", "health"):
        change = example(name)
        now = int(time.time())
        doc = plan(change, components, installation, specs, now=now)
        key, report = execute(doc, change, [], now,
                              unchanged=lambda: inventory(registry())["sources"] == installation["sources"])
        docs[name] = (key, report)
        v = report["verdict"]
        print(f'| [{name}](v1/{key}.json) | {v["technical"]} | {v["quantitative"]} | '
              f'{v["economic"]} | {v["operational"]} |', flush=True)

    print("\n## Diferenças e cobertura")
    for name, (key, report) in docs.items():
        print(f"\n### {name}\n")
        print(", ".join(report["plan"]["impact"]) or "Componente sem classificação")
        for issue in report["plan"]["issues"]:
            print(f"\n- {issue}")
        for row in report["results"]:
            data = row.get("data", {})
            print(f'\n- **{row["check"]} v{row["version"]}** · {row["status"]}', row.get("reason", ""))
            if "tests" in data:
                print(f'  {data["count"]} testes em ' + ", ".join(f"`{x}`" for x in data["tests"]))
            if data.get("producer"):
                print(" ", data["producer"])
            if data.get("firstDifference"):
                first = data["firstDifference"]
                print(f"  Primeira decisão diferente em `{first}`.")
                if name == "selection":
                    event = next(e for e in data["trace"] if e["receipt"]["entry_receipt_id"] == first)
                    for label in ("base", "candidate"):
                        decision = event[label]
                        print(f'  {label} · {decision["strategy"]}, taxas {decision["feesUsdt"]}, '
                              f'funding {decision["observedFundingUsdt"]}, líquido {decision["netPnlUsdt"]} USDT.')
                elif name == "profile":
                    low, high = data["limits"]
                    print(f'  Limite exclusivo de PF {low["minProfitFactorExclusive"]} → {high["minProfitFactorExclusive"]}.')
                elif name == "filter":
                    event = next(e for e in data["trace"] if e["id"] == first)
                    print(f'  Escore {event["score"]}, custo {event["cost"]}. '
                          f'Limite {data["frozen"]["base"]["threshold"]} → {data["frozen"]["candidate"]["threshold"]}.')
            if "difference" in data:
                interval = " a ".join(f"{x:.4f}" for x in data.get("interval95", [])) or "indisponível"
                print(f'  Efeito líquido médio {data["difference"]:.6f} {data["protocol"]["unit"]}. '
                      f'Intervalo de 95% {interval}, {data["effectiveBlocks"]} blocos.')
            if "findings" in data:
                print(f'  {data["covered"]} de {data["intervals"]} intervalos com oportunidades observáveis.')
                for finding in data["findings"]:
                    print(f'  - {finding["at"]} · ' + ", ".join(finding["layers"]))
                for alert in data["alerts"]:
                    print(f'  - Alerta em {alert["at"]} · {alert["layer"]} · {alert["consecutive"]} avaliações seguidas.')
            if "limitation" in data:
                print(" ", data["limitation"])
        print(f'\nHash de reprodução `{report["resultHash"]}`.')

    # Vary only the candidate clock in a combined comparison. Re-plan against
    # previously measured evidence, including the independent visual component.
    change = example("clock")
    for side in ("base", "candidate"):
        change[side].update(example("visual")[side])
    now = int(time.time())
    previous = list(evidence(docs.values()))
    before = plan(change, components, installation, specs, previous, now)
    change["candidate"]["clock"]["compiled"]["cut"] += 1
    after = plan(change, components, installation, specs, previous, now)
    print("\n## Alteração exclusiva do corte do relógio\n")
    for left, right in zip(before["tasks"], after["tasks"]):
        if left["action"] == "reuse":
            print(f'- `{left["check"]}` · {right["action"]} · {right["reason"]}')
    if any(r["status"] == "fail" for _, doc in docs.values() for r in doc["results"]):
        return 1
    if docs["unknown"][1]["verdict"]["technical"] != "pending":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
