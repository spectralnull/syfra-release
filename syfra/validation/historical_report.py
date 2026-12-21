"""Render an existing v1 historical report. No engine or operational process is started."""
import argparse
import gzip
import hashlib
import json
import re

from .panels import factory_study
from .runner import HISTORY, records
from .sources import digest, read_json


def verify(report):
    data = next(r["data"] for r in report["results"] if r["check"] == "historical-replay")
    protocol = data["studyProtocol"]
    registration = read_json(HISTORY / "protocols" / (report["registration"] + ".json"))
    if (digest(registration) != report["registration"] or registration["protocolHash"] != digest(protocol)
            or digest(protocol) != report["plan"]["protocol"] or registration["sources"] != report["plan"]["sources"]):
        raise ValueError("Protocolo incompatível")
    panel = []
    for name in ("operations", "monitor", "panel"):
        key = data["artifacts"][name]
        path = HISTORY / "artifacts" / (key + ".jsonl.gz")
        if (not re.fullmatch("[0-9a-f]{64}", key) or path.resolve() != path or path.stat().st_size > 32 << 20
                or hashlib.sha256(path.read_bytes()).hexdigest() != key):
            raise ValueError("Artefato inválido")
        if name == "panel":
            with gzip.open(path, "rb") as stream:
                for row in stream:
                    if len(panel) >= 10000 or len(row) > 8192:
                        raise ValueError("Painel excede o orçamento")
                    panel.append(json.loads(row))
    if digest(panel) != data["panel"]:
        raise ValueError("Painel divergente")
    actual = factory_study(panel, protocol)
    actual.pop("trace")
    if actual != data["study"]:
        raise ValueError("A comparação não foi reproduzida")


def money(n):
    return "indisponível" if n is None else f"{float(n):+.6f}".replace(".", ",")


def render(key, report):
    rows = {r["check"]: r for r in report["results"]}
    print("# Factory · seleção e persistência histórica\n")
    print(f'[Relatório v1](v1/{key}.json) · reprodução `{report["resultHash"]}`\n')
    print("Referência uniforme por janela e saída, com a mesma quantidade de estratégias. "
          "O efeito é a diferença média em USDT por estratégia e período, incluindo a marcação aberta.\n")
    if any(rows[name]["status"] != "pass" for name in ("historical-replay", "historical-effect")):
        for r in rows.values():
            if r["status"] != "pass":
                print(r["check"], r.get("reason", r["status"]))
        return 2
    data = rows["historical-replay"]["data"]
    eco = rows["historical-effect"]["data"]
    study, coverage = data["study"], data["coverage"]
    result = study["primary"]
    print(f'**Evidência insuficiente para confirmar vantagem.** {eco["reason"].capitalize()}. '
          'Dados históricos, execuções simuladas e nenhuma autorização financeira.\n')
    print(f'Foram verificadas séries de {coverage["contracts"]} contratos. Das {coverage["total"]} '
          f'candidatas em três janelas, {coverage["approved"]} foram aprovadas, {study["rejected"]["count"]} '
          f'reprovadas e {coverage["total"]-coverage["eligible"]} indisponíveis na formação. '
          f'Faltaram {coverage["missing"]} resultados posteriores no conjunto elegível.\n')
    print("| Janela UTC, fim exclusivo | Aprovadas | Controle | Factory | Diferença |")
    print("|---|---:|---:|---:|---:|")
    from datetime import datetime, timezone
    for window, w in zip(data["windows"], result["windows"]):
        dates = [str(datetime.fromtimestamp(window[k]/1000,timezone.utc).date()) for k in ("cut","end")]
        print(f'| {" a ".join(dates)} | {w["selected"]} | {money(w["base"]["expectation"])} | '
              f'{money(w["candidate"]["expectation"])} | {money(w["difference"])} |')
    print(f'| Todas | {result["selected"]} | {money(result["base"]["expectation"])} | '
          f'{money(result["candidate"]["expectation"])} | **{money(result["difference"])}** |\n')
    random = result["random"]
    share = result["concentration"]["largestAbsoluteShare"]
    if share is not None:
        print(f'O maior contrato em contribuição absoluta respondeu por {100 * share:.2f}% da soma das '
              'contribuições absolutas ao contraste, após reunir janelas e saídas.\n')
    print(f'O controle acima é a média exata esperada dos sorteios. Em {random["draws"]} sorteios, '
          f'a faixa central de 95% foi de {money(random["range95"][0])} a {money(random["range95"][1])}. '
          f'Fração de cauda superior {random["upperTail"]:.4f}, ajustada {random["adjustedTail"]:.4f}. '
          'A prioridade aleatória do contrato é compartilhada entre janelas e saídas. '
          'A faixa descreve a seleção aleatória condicional ao painel observado.\n')
    print("## Contabilidade das aprovadas\n")
    arm = result["candidate"]
    print(f'Em livros independentes, o bruto aos preços simulados foi {money(arm["gross"])} USDT. '
          f'Taxas de {money(arm["fees"])} e funding assinado de {money(arm["funding"])} '
          f'levam a {money(arm["net"])} líquidos. Houve {int(arm["trades"])} encerramentos, '
          f'com {money(arm["closedPerTrade"])} USDT por operação, e {int(arm["opened"])} posições '
          f'com marcação líquida de {money(arm["mark"])}. Spread e derrapagem estão nos preços de execução. '
          'O total soma simulações independentes, cada uma com capital próprio.\n')
    print("## Sensibilidade e priorização\n")
    print(f'- Taxas dobradas e fills fixos · efeito de {money(result["doubleFeeDelta"])}.')
    print(f'- Metade superior por PF entre aprovadas, arredondada para cima por estrato · '
          f'efeito de {money(study["highPF"]["difference"])} contra controle do mesmo tamanho.')
    for row in study["sensitivity"]:
        print(f'- Mínimo de {row["minimumTrades"]} operações na formação · {row["selected"]} selecionadas, '
              f'efeito {money(row["difference"])}.')
    monitor = data["monitor"]
    print(f'\nCom capital compartilhado, priorizar 3R em vez de PF mudou {monitor["changed"]} decisões e '
          f'alterou o saldo em {money(monitor["delta"])} USDT nas três janelas do Monitor Paper. '
          'A comparação usa relógio ideal e capital reiniciado em cada janela.\n')
    print('| Janela | Oportunidades | Alterações | PF | 3R | Diferença |')
    print('|---|---:|---:|---:|---:|---:|')
    for r in monitor["windows"]:
        print(f'| {r["window"]} | {r["opportunities"]} | {r["changed"]} | {money(r["base"]["net"])} | '
              f'{money(r["candidate"]["net"])} | {money(r["delta"])} |')
    first = monitor["firstDifference"]
    if first:
        print(f'\nPrimeira divergência em `{first["id"]}` · {first["base"]["strategy"]} → {first["candidate"]["strategy"]}.')
    receipts = monitor["receiptCoverage"]
    print(f'\nNa última janela, {receipts["matched"]} de {receipts["events"]} eventos originais tinham '
          f'recibo Paper pareado. Nesse subconjunto, o replay com recebimento imediato terminou em '
          f'{money(receipts["matchedControl"]["net"])} USDT e o replay com horários observados em '
          f'{money(receipts["observed"]["net"])}. A baixa cobertura impede generalização.')
    print("\n## Evidências\n")
    print(f'Manifesto de origem `{data["source"]}` · protocolo `{report["plan"]["protocol"]}`\n')
    for k,v in data["artifacts"].items():
        print(f'- [{k} · JSONL compactado](v1/artifacts/{v}.jsonl.gz)')
    print("\nO universo é retrospectivo e os custos de execução são modelados. As janelas foram exploradas "
          "anteriormente. O ajuste cobre as comparações desta família e não corrige a mineração anterior desconhecida. "
          "Uma confirmação requer outro período e catálogo contemporâneo, com critérios congelados antes da coleta.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--report")
    parser.add_argument("--verify", action="store_true", help="conferir hashes e recalcular os contrastes")
    args = parser.parse_args()
    for key, report in records():
        if (not args.report or args.report == key) and any(r["check"] == "historical-effect" for r in report["results"]):
            if args.verify:
                verify(report)
            raise SystemExit(render(key, report))
    raise SystemExit("Relatório histórico ausente.")
