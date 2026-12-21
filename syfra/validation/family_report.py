"""Offline reproduction and plain-text exports of a registered family study."""
import argparse
from collections import Counter
import csv
import json

from .family_checks import OUTPUTS, analyze, load_experiment, records_for
from .family_ledger import COLUMNS
from .runner import HISTORY, records
from .sources import digest, read_json
from .sweep_archive import require

NAMES = dict(trend="Tendência", reversion="Reversão à média", structure="Estrutura",
             volatility="Volatilidade", momentum="Momentum", breakout="Rompimento")
DIAGNOSES = {"no-gross":"Sem vantagem bruta observada", "costs":"Custos consumiram a vantagem bruta",
             "not-persistent":"Resultado histórico positivo sem persistência",
             "positive-unselected":"Positiva sem seleção demonstrada", "preliminary":"Capacidade seletiva preliminar",
             "insufficient":"Evidência insuficiente"}


def verify(report, data):
    p = data["studyProtocol"]
    registration = read_json(HISTORY/"protocols"/(report["registration"]+".json"))
    require(digest(registration) == report["registration"] and
            registration["protocolHash"] == digest(p) == report["plan"]["protocol"] and
            all(registration[k] == report["plan"][k] for k in ("base","candidate","sources")),
            "registro de exploração incompatível")
    pool, controls, choices, catalog, native = load_experiment(data["inputs"], p)
    outputs = {k:[] for k in OUTPUTS}
    actual = analyze(pool, controls, choices, catalog, p, {k:v.append for k,v in outputs.items()})
    require(actual == data["study"] and native == data["native"], "reprodução divergente")
    for name, values in outputs.items():
        require(values == list(records_for(data["artifacts"][name])), "detalhamento divergente")


def export(data):
    items = list(records_for(data["artifacts"]["diagnoses"]))
    directory = HISTORY.parent
    fields = ["family","asset","window","exit","identity","approved","diagnosis","trades",
              *COLUMNS, "allInCost","breakEvenBps","maxFeeBps","netPerTrade"]
    with (directory/"custos-35.csv").open("w", newline="") as file:
        writer = csv.DictWriter(file, fields, extrasaction="ignore")
        writer.writeheader()
        for r in items:
            writer.writerow(dict(r, **r["result"]))
    with (directory/"metricas-35.csv").open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["family","asset","window","exit","metric","count","netRho","hitRho","quantiles"])
        for r in records_for(data["artifacts"]["strata"]):
            for metric, info in r["metrics"].items():
                writer.writerow([r["family"],r["asset"],r["window"],r["exit"],metric,info["count"],
                                 info["netRho"],info["hitRho"],json.dumps(info["quantiles"])])
    receipt = read_json(HISTORY/"families"/(data["inputs"]+".json"))
    with (directory/"tentativas-35.json").open("w") as file:
        json.dump(list(records_for(receipt["parts"][0]["artifacts"]["proposals"])),file,indent=2)


def num(value, digits=4):
    return "—" if value is None else f"{value:.{digits}f}".replace(".", ",")


def render(key, data):
    study = data["study"]
    families = [r for r in study["families"] if r["distinct"]]
    print("# Descoberta e generalização de vantagens estatísticas\n")
    print("**Exploração histórica Paper. Evidência econômica insuficiente.** "
          "Nenhuma estratégia recomendada. A confirmação em período inédito permanece reservada.\n")
    print(f'{study["attempts"]} propostas, {study["unique"]} regras distintas, {study["units"]} avaliações '
          f'e {study["perturbations"]} perturbações de formação. '
          f'{study["controls"]} sorteios por teste e ajuste de Bonferroni para {study["tests"]} comparações.\n')
    def total(field):
        return sum(r["test"][field] for r in families)
    print(f'Em {total("active")} avaliações com operações, houve {total("trades")} encerramentos. '
          f'Das {total("grossPositive")} avaliações positivas aos preços de referência, {total("consumed")} '
          f'perderam essa condição depois dos custos. Ao todo, {total("positive")} terminaram positivas no líquido. '
          "As contagens incluem configurações correlacionadas e períodos de um mesmo contrato.\n")
    print("## Qualidade da descoberta\n")
    print("Médias em USDT por estratégia e período, incluindo inatividade. Formação de 90 dias e teste de 30 dias. "
          "A referência usa preços de abertura e a quantidade efetiva. O sorteio troca dias inteiros.\n")
    print("| Família | Regras | Formação bruta | Formação líquida | Teste bruto | Teste líquido | Sorteio líquido | Diagnóstico do teste |")
    print("|---|---:|---:|---:|---:|---:|---:|---|")
    for f in families:
        values = [num(f[stage][k]) for stage in ("formation","test") for k in ("reference","net")]
        print("|",NAMES[f["family"]],"|",f["distinct"],"|"," | ".join(values),"|",
              num(f["timing"]["net"]["control"]),"|",DIAGNOSES[f["diagnosis"]],"|")
    print("\n## Quanto sobrevive a cada etapa\n")
    print("Cada coluna de preço ou custo mostra o resultado acumulado em USDT. Funding recebido aumenta o resultado. "
          "A última coluna conta avaliações que perderam a condição de lucro.\n")
    print("| Família | Referência | Spread | Derrapagem | Arredondamento | Taxas | Funding e líquido | Positivas brutas | Consumidas |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for f in families:
        v = f["test"]
        print("|",NAMES[f["family"]],"|"," | ".join(num(v["stages"][k]) for k in COLUMNS[:6]),
              "|",v["grossPositive"],"|",v["consumed"],"|")
    print("\n## Capacidade seletiva do Factory\n")
    print("A referência sorteia as mesmas vagas dentro de família, contrato, janela e saída. "
          "Traços representam ausência de comparação. O efeito corresponde à diferença líquida média.\n")
    print("| Família | Aprovadas | Reprovadas | Indisponíveis | Líquido das aprovadas | Sorteio | Efeito | Cauda ajustada |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|")
    for f in families:
        v = f["policies"]["factory"]
        print("|",NAMES[f["family"]],"|"," | ".join(str(f["factoryDecisions"].get(k,0))
              for k in ("PASS","FAIL","UNAVAILABLE")),"|",
              " | ".join(num(v[k]) for k in ("net","control","lift","adjusted")),"|")
    print("\n## Generalização das métricas\n")
    print("Spearman com resultado líquido por janela. Menor sensibilidade tem sentido favorável. "
          "As diferenças usam o terço superior de cada ordenação contra o mesmo número de vagas sorteadas.\n")
    print("| Família | Estabilidade | Efeito | Cauda ajustada | Sensibilidade | Efeito | Cauda ajustada |")
    print("|---|---|---:|---:|---|---:|---:|")
    for f in families:
        cols = []
        for name in ("stability","sensitivity"):
            v = f["policies"][name]
            cols.extend([" / ".join(num(x,3) for x in f["metrics"][name]["net"]),num(v["lift"]),num(v["adjusted"])])
        print("|",NAMES[f["family"]],"|"," | ".join(cols),"|")
    print("\n## Efeito do orçamento de busca\n")
    print("Para cada orçamento, média do melhor resultado de formação e do melhor obtido nos calendários sorteados. "
          "A última coluna acompanha a regra escolhida antes de consultar o teste. Cada sequência usa 1, 3 e 6 tentativas.\n")
    print("| Família | Método | Formação | Melhor sob sorteio | Posterior |")
    print("|---|---|---|---|---|")
    for f in families:
        for method,label in (("sample","Amostragem"),("grid","Grade")):
            subset = [r for r in f["search"] if r["method"]==method]
            cols = [" / ".join(num(r[k],3) for r in subset) for k in ("formation","nullBest","test")]
            print("|",NAMES[f["family"]],"|",label,"|"," | ".join(cols),"|")
    counts = Counter(r["diagnosis"] for r in records_for(data["artifacts"]["diagnoses"]))
    print("\n## Diagnósticos por configuração, ativo, período e saída\n")
    for code, label in DIAGNOSES.items():
        print(f'- {label} — {counts[code]}')
    print("\nO diagnóstico individual prioriza cobertura e perda de persistência. As contagens contábeis "
          "de lucro consumido incluem todos os casos, inclusive os de baixa cobertura. "
          "Nenhum resultado isolado demonstra capacidade de seleção.\n")
    print("Amostra restrita a três contratos, posições compradas intradiárias e duas durações. "
          "A exposição nominal é fixa, a quantidade depende do lote e o universo é retrospectivo. "
          "Sem conclusão sobre outras direções, mercados, saídas ou janelas futuras.\n")
    print(f'[Relatório v1](v1/{key}.json) · [Recibo dos dados](v1/families/{data["inputs"]}.json) '
          "· [Custos](custos-35.csv) · [Métricas](metricas-35.csv) · [Tentativas](tentativas-35.json)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--report")
    parser.add_argument("--verify",action="store_true")
    parser.add_argument("--export",action="store_true")
    args = parser.parse_args()
    for key, report in records():
        if args.report and key != args.report:
            continue
        for r in report["results"]:
            if r["check"] == "family-discovery" and r["status"] == "pass":
                if args.verify:
                    verify(report,r["data"])
                if args.export:
                    export(r["data"])
                render(key,r["data"])
                raise SystemExit(0)
    raise SystemExit("Estudo de famílias ausente ou incompleto.")
