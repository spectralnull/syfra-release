"""Render or independently recalculate a frozen selection experiment from its receipts."""
import argparse

from .intelligence import investigate
from .runner import HISTORY, records
from .selection_checks import PROTOCOL, adapt, inputs, reconciliation, rows
from .sources import digest, read_json
from .sweep_archive import require


def verify(report, data):
    p = data["studyProtocol"]
    receipt = read_json(HISTORY / "protocols" / (report["registration"] + ".json"))
    require(digest(receipt) == report["registration"] and receipt["protocolHash"] == digest(p) == PROTOCOL
            and all(receipt[k] == report["plan"][k] for k in ("sources", "base", "candidate")),
            "registro divergente")
    cards, panel = inputs(data["inputs"])
    decisions = []
    study = investigate(cards, adapt(cards, panel), p, decisions.append)
    require(study == data["study"] and reconciliation(panel) == data["coverage"]
            and digest(decisions) == digest(list(rows(data["artifacts"]["decisions"]))),
            "reprodução divergente")


def num(x, fmt="+.4f"):
    return "—" if x is None else format(x, fmt).replace(".", ",")


def render(key, data):
    s, c = data["study"], data["coverage"]
    null = s["control"]
    print("# Inteligência de seleção · V6-A\n")
    print(f'Exploração histórica Paper. [Evidência do Syfra](v1/{key}.json). '
          "Confirmação inédita reservada. Nenhuma recomendação ou autorização financeira.\n")
    print(f'Das {c["total"]} candidatas por período, {c["eligible"]} eram elegíveis. '
          f'O Factory reprovou {c["rejected"]}. Excluindo apenas para sensibilidade as {c["noClosed"]} '
          f'sem encerramentos e as {c["noLoss"]} sem perdas, restam {c["finiteRejected"]} reprovadas. '
          f'O efeito do Factory nesse recorte foi {num(c["finiteDifference"], "+.6f")} USDT.\n')
    if not any(v["evidence"] == "exploratory" for v in s["metrics"].values()):
        print("**Nenhuma métrica cumpriu o critério de evidência exploratória.** "
              "Os dados disponíveis não sustentam atribuir pesos ou alterar a aprovação.\n")
    print("## Políticas\n")
    print(f'{null["slots"]} vagas por política no conjunto das três janelas. Médias por estratégia e período em USDT. '
          f'As caudas usam {null["trials"]} controles pareados e ajuste de Bonferroni. '
          'A última coluna mostra a diferença líquida com taxas duplicadas.\n')
    print("| Política | P(líquido > 0) | Diferença em p.p. | Líquido | Diferença | Cauda positiva ajustada | Cauda líquida ajustada | Dif. taxa ×2 |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|")
    print(f'| Aleatória | {num(null["hitRate"], ".2%")} | — | {num(null["meanNet"], "+.6f")} | — | — | — | — |')
    for name, item in s["policies"].items():
        print(f'| {name} | {num(item["hitRate"], ".2%")} | {num(100*item["hitLift"], "+.2f")} | '
              f'{num(item["candidate"]["expectation"], "+.6f")} | {num(item["difference"], "+.6f")} | '
              f'{num(item["hitTail"]["adjusted"], ".2%")} | {num(item["netTail"]["adjusted"], ".2%")} | '
              f'{num(item["doubleFeeDelta"])} |')
    print("\n## Persistência do efeito contra o controle\n")
    print("As diferenças de proporção estão em pontos percentuais e as financeiras em USDT. "
          "As duas caudas aqui são brutas. A coluna de concentração indica a maior parcela absoluta "
          "do efeito atribuída a um único contrato.\n")
    print("| Política | Diferença positiva 1 / 2 / 3 | Diferença líquida 1 / 2 / 3 | Cauda positiva | Cauda líquida | Concentração |")
    print("|---|---|---|---:|---:|---:|")
    for name, item in s["policies"].items():
        hits = " / ".join(num(100*w["hitLift"], "+.2f") for w in item["windows"])
        net = " / ".join(num(w["difference"]) for w in item["windows"])
        print(f'| {name} | {hits} | {net} | {num(item["hitTail"]["upper"], ".2%")} | '
              f'{num(item["netTail"]["upper"], ".2%")} | {num(item["largestAbsoluteShare"], ".2%")} |')
    print("\n## Associação entre formação e desempenho posterior\n")
    print("Spearman por janela, com o sentido favorável definido antes do teste. "
          "Q1 e Q5 mostram a proporção positiva nos extremos. Empates ficam juntos. "
          "A ausência de uma métrica mantém a decisão daquele item no Factory.\n")
    print("| Métrica | Cobertura | ρ positivo 1 / 2 / 3 | ρ líquido 1 / 2 / 3 | Q1 → Q5 | Evidência |")
    print("|---|---:|---|---|---|---|")
    for name, item in s["metrics"].items():
        def rho(k):
            return " / ".join(num(w[k]) for w in item["windows"])
        def rate(i):
            bins = [w["quantiles"][i] for w in item["windows"]]
            n = sum(b["count"] for b in bins)
            return num(sum(b["count"]*(b["hitRate"] or 0) for b in bins)/n if n else None, ".2%")
        label = "exploratória" if item["evidence"] == "exploratory" else "inconclusiva"
        print(f'| {name} | {item["count"]} | {rho("hitRho")} | {rho("netRho")} | {rate(0)} → {rate(-1)} | {label} |')
    pairs = [" × ".join(c["pair"]) for c in s["correlations"] if c["redundant"]]
    flags = [k for k, v in s["metrics"].items() if v["deteriorated"]]
    print("\nPares com ordenação redundante em todas as janelas — " + (", ".join(pairs) or "nenhum") + ".")
    if flags:
        print("\nA associação positiva da primeira janela ficou nula ou negativa na última para " + ", ".join(flags) + ".")
    else:
        print("\nNenhuma métrica passou de associação positiva na primeira janela para nula ou negativa na última. "
              "Oscilações intermediárias constam da tabela. Três janelas são insuficientes para confirmar estabilidade.")
    print("\n## Escolha temporal\n")
    for fold in s["walk"]:
        previous = ", ".join(map(str, fold["trainWindows"])) or "nenhuma"
        print(f'- Janela {fold["window"]} com `{fold["chosen"]}`. Janelas anteriores disponíveis nesta escolha — {previous}.')
    print(f'\nForam registradas {s["decisions"]} avaliações de política e janela e '
          f'{data["perturbations"]} replays de sensibilidade. [Decisões por estrato]'
          f'(v1/artifacts/{data["artifacts"]["decisions"]}.jsonl.gz).\n')
    print("O conjunto de contratos é retrospectivo. As formações se sobrepõem e a busca anterior é desconhecida. "
          "O controle condiciona vagas, calendário, custos e exposição contratada. O giro realizado pode variar. "
          "O estudo não reproduz a concorrência por saldo no Monitor.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--report")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    for key, report in records():
        if args.report and key != args.report:
            continue
        for row in report["results"]:
            if row["check"] == "selection-intelligence" and row["status"] == "pass":
                if args.verify:
                    verify(report, row["data"])
                render(key, row["data"])
                raise SystemExit(0)
    raise SystemExit("Estudo de seleção ausente ou incompleto.")
