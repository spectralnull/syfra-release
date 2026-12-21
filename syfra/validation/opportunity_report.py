"""Read a sealed phase 4 report offline. Check the ledger independently of the event producer."""
import argparse
from collections import Counter, defaultdict
import csv
import json
from math import isclose

from .event_checks import FILES, PROTOCOL
from .family_checks import records_for
from .family_report import NAMES, num
from .opportunity import DAY
from .runner import HISTORY, records
from .sources import digest, read_json
from .sweep_archive import require

FAMILIES = dict(NAMES, recovery="Retorno do CCI")
SIDES = {"long":"Compra", "short":"Venda", "both":"Ambas"}
GROUP = ("family","minutes","mode","horizon")


def close(a,b):
    return isclose(a,b,rel_tol=1e-9,abs_tol=1e-8)


def ledger(record, price, side, duration):
    x = record["execution"]
    q = x["quantity"]
    gain = record["reference"]["bps"]
    peak, trough = record["mfe"]["bps"], record["mae"]["bps"]
    require(q*side>0 and close(abs(q)*x["entryFill"],x["exposure"]) and
            close(x["turnover"],abs(q)*(x["entryFill"]+x["exitFill"])) and
            close(gain*abs(q)*price/10000,x["reference"]) and
            close(x["net"],q*(x["exitFill"]-x["entryFill"])-x["fees"]+x["funding"]) and
            close(x["net"],x["reference"]-x["spread"]-x["slippage"]-x["rounding"]-x["fees"]+x["funding"]) and
            close(record["executable"]["bps"],10000*x["net"]/x["exposure"]), "execução divergente")
    require(peak>=max(0,gain) and trough<=min(0,gain) and
            close(peak-gain,record["giveback"]["bps"]) and close(gain-trough,record["recovery"]["bps"]) and
            (close(record["efficiency"],gain/peak) if peak else record["efficiency"] is None),
            "excursão divergente")
    a,b = record["timeMfe"],record["timeMae"]
    for bound,value in ((a,peak),(b,trough)):
        require((0<=bound[0]<=bound[1]<=duration) if value else bound is None, "tempo divergente")
    order = ("one-sided" if not a or not b else "favorable-first" if a[1]<=b[0] else
             "adverse-first" if b[1]<=a[0] else "ambiguous")
    require(order==record["order"],"ordem divergente")


def recount(data):
    p = data["studyProtocol"]
    counts, groups = Counter(),defaultdict(Counter)
    available = {row["identity"]:row for row in records_for(data["artifacts"]["attempts"]) if row["status"]=="ready"}
    counts["rules"] = len(available)
    for asset in p["assets"]:
        seen = set()
        for event in records_for(data["artifacts"]["paths-"+asset.lower()]):
            t,side,m,w = (event[k] for k in ("entry","side","minutes","window"))
            end = p["endExclusive"]-30*DAY*(len(p["windows"])-1-p["windows"].index(w))
            start = end-30*DAY
            step = m*60000
            key = (m,t,side)
            require(key not in seen and event["asset"]==asset and event["available"]==t and
                    m in p["frames"] and side in (-1,1) and start<=t<end and t%step==0 and
                    event["common"]==(t<start+p["days"]*DAY) and
                    sorted(map(int,event["paths"]))==p["horizons"],"evento fora do calendário")
            seen.add(key)
            counts["uniqueEvents"] += 1
            counts["outside"] += int(not event["common"])
            for family,ids in event["families"].items():
                require(ids and len(set(ids))==len(ids) and all(available[k]["family"]==family and
                        m in available[k]["availableFrames"] for k in ids),"identidade divergente")
                counts["rawSignals"] += len(ids)
            for h in p["horizons"]:
                r = event["paths"][str(h)]
                require((r is None)==(t+step*h>=end),"censura divergente")
                if r is None:
                    counts["censored"] += 1
                    continue
                ledger(r,event["referencePrice"],side,step*h)
                counts["complete"] += 1
                counts["ambiguous"] += r["order"]=="ambiguous"
                if not event["common"]:
                    continue
                for family in event["families"]:
                    for mode in ("both","long" if side==1 else "short"):
                        g = groups[family,m,mode,h]
                        g["n"] += 1
                        g[w] += 1
                        g[asset] += 1
                        for field in ("reference","theoretical","executable","mfe","mae"):
                            g[field] += r[field]["bps"]
                        g["grossMoney"] += r["execution"]["reference"]
                        g["netMoney"] += r["execution"]["net"]
    study = data["study"]
    require(all(study["coverage"][k]==v for k,v in counts.items()),"cobertura divergente")
    rows = list(records_for(data["artifacts"]["hypotheses"]))
    require(len(rows)==len(study["effects"])==p["comparisons"],"orçamento divergente")
    for r,summary in zip(rows,study["effects"]):
        key = tuple(r[k] for k in GROUP)
        n = r["n"]
        g = groups.pop(key,Counter())
        require(n==g["n"] and all(r[k]==v for k,v in summary.items() if k in r),"resumo divergente")
        if not n:
            continue
        require(all(g[f["window"]]==f["count"] for f in r["windows"]) and
                all(g[a]==r["assets"].get(a,0) for a in p["assets"]) and
                all(close(g[k]/n,r[k]) for k in ("reference","mfe","mae")) and
                close(g["executable"]/n,r["net"]) and close(g["theoretical"]/n,summary.get("theoretical",g["theoretical"]/n))
                and close(r["lift"],r["reference"]-r["control"]) and
                close(r["adjusted"],min(1,r["upper"]*len(rows))) and
                all(close(r["metrics"][k]["money"],g[k+"Money"]) for k in ("gross","net")),
                "agregação divergente")
    require(not groups,"comparação omitida")


def verify(report,data):
    reg = read_json(HISTORY/"protocols"/(report["registration"]+".json"))
    require(digest(reg)==report["registration"] and reg["protocolHash"]==PROTOCOL==
            digest(data["studyProtocol"])==report["plan"]["protocol"] and
            all(reg[k]==report["plan"][k] for k in ("base","candidate","sources")) and
            set(data["artifacts"])==set(FILES) and data["study"]["confirmation"]=="reserved" and
            not data["study"]["recommended"] and report["verdict"]["authorization"]=="none",
            "registro incompatível")
    recount(data)
    behavior,coverage = data["study"]["behavior"],data["study"]["coverage"]
    count = Counter()
    for row in records_for(data["artifacts"]["behavior"]):
        legacy = row["source"]=="phase-3.5"
        count["legacyPairs" if legacy else "pairs"] += 1
        count["legacySimilar" if legacy else "similar"] += row["redundant"]
        count["exact"] += not legacy and row["exact"]
    require(all(dict(**behavior,**coverage)[k]==v for k,v in count.items()),"pares divergentes")
    persistence = Counter()
    for r in records_for(data["artifacts"]["normalization"]):
        persistence[r["asset"],r["identity"],r["exit"]] += r["net"]["money"]>0
    require(behavior["persistence"]==[list(persistence.values()).count(i) for i in range(4)],
            "persistência divergente")
    for r in records_for(data["artifacts"]["exposures"]):
        require(all(a[1]<b[0] for a,b in zip(r["orders"],r["orders"][1:])), "posições sobrepostas")


def flatten(row):
    for k,v in row.items():
        if isinstance(v,dict):
            for name,number in flatten(v):
                yield k+"_"+name,number
        else:
            yield k,json.dumps(v,ensure_ascii=False) if isinstance(v,list) else v


def table(name, rows):
    with (HISTORY.parent/name).open("w",newline="",encoding="utf-8") as f:
        writer = csv.DictWriter(f,list(dict.fromkeys(k for r in rows for k in r)))
        writer.writeheader()
        writer.writerows(rows)


def export(data):
    def entries(name):
        return records_for(data["artifacts"][name])
    comparisons, regimes = [],[]
    for row in entries("hypotheses"):
        base = {k:row[k] for k in GROUP}
        for regime in row.pop("regimes",[]):
            for w in regime["windows"]:
                regimes.append(dict(**base,axis=regime["axis"],label=regime["label"],**w,
                                    recurring=regime["label"] in row["regime"],descriptiveOnly=True))
        for w in row.pop("windows",[]):
            row["window"+str(w["window"])] = w
        for key,values in row.pop("quantiles",{}).items():
            row[key+"Percentiles"] = dict(zip(("p10","p50","p90"),values))
        comparisons.append(dict(flatten(row)))
    table("oportunidades-4.csv",comparisons)
    table("regimes-4.csv",regimes)
    table("normalizacao-35.csv",[dict(flatten(r)) for r in entries("normalization")])
    with (HISTORY.parent/"similaridade-4.csv").open("w",newline="",encoding="utf-8") as f:
        writer = None
        for row in entries("behavior"):
            if writer is None:
                writer = csv.DictWriter(f,list(row))
                writer.writeheader()
            writer.writerow(dict(flatten(row)))
    with (HISTORY.parent/"tentativas-4.json").open("w",encoding="utf-8") as f:
        json.dump(list(entries("attempts")),f,indent=2,ensure_ascii=False)


def render(key,data):
    study, p = data["study"],data["studyProtocol"]
    c, b = study["coverage"], study["behavior"]
    rows = list(records_for(data["artifacts"]["hypotheses"]))
    positive = [r for r in rows if r.get("net",0)>0]
    valid = [r for r in positive if r["diagnosis"]!="insufficient"]
    print("# Qualidade das oportunidades de mercado\n")
    print("**Exploração histórica com execução simulada. A confirmação em períodos inéditos permanece reservada.**\n")
    print(f'{c["attempts"]} propostas, {c["duplicate"]} duplicatas e {c["rules"]} regras distintas. '
          f'{c["rawSignals"]} sinais de {len(p["assets"])} ativos produziram {c["uniqueEvents"]} eventos '
          f'distintos por direção, abertura, ativo e intervalo. Dos {c["complete"]} percursos completos, '
          f'{c["minuteRefined"]} incluem trechos de um minuto e {c["ambiguous"]} preservam ordem incerta. '
          f'{c["outside"]} eventos tardios ficaram fora da comparação e {c["censored"]} percursos não tinham cobertura.\n')
    print("## O que os sinais acrescentaram ao mercado\n")
    print(f'Em {len(rows)} comparações, {sum(r["diagnosis"]=="possible" for r in rows)} satisfizeram os critérios '
          f'para possível vantagem, {sum(r["diagnosis"]=="undemonstrated" for r in rows)} não demonstraram vantagem e '
          f'{sum(r["diagnosis"]=="insufficient" for r in rows)} tiveram cobertura insuficiente. '
          f'A menor probabilidade unilateral foi {num(min(r["upper"] for r in rows if r["n"]))} '
          f'e a menor ajustada foi {num(min(r["adjusted"] for r in rows if r["n"]))}.\n')
    print(f'{sum(r.get("metrics",{}).get("gross",{}).get("money",0)>0 for r in rows)} grupos tiveram saldo bruto positivo. '
          f'Em {sum(bool(r.get("costs")) for r in rows)} deles o custo total consumiu esse saldo. '
          f'Dos {len(positive)} grupos com retorno líquido médio positivo, '
          f'{sum(r["mode"]=="short" for r in positive)} foram de vendas e '
          f'{sum(r["control"]>0 for r in positive)} tiveram controle bruto positivo. '
          f'Entre os {len(valid)} com cobertura suficiente, '
          f'{sum(all(w["lift"]>0 for w in r["windows"]) for r in valid)} superaram o controle nas três janelas.\n')
    print("### Grupos com média líquida positiva\n")
    print("Médias em bps por evento. A diferença compara as aberturas de referência ao controle bruto. "
          "O líquido usa o valor efetivo da entrada simulada. As linhas compartilham sinais e janelas.\n")
    print("| Família | Lado | Min | H | Eventos | Bruto | Controle | Diferença | Líquido | Diferença nas janelas 1 / 2 / 3 | Cobertura |")
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|")
    for r in positive:
        print("|",FAMILIES[r["family"]],"|",SIDES[r["mode"]],"|",r["minutes"],"|",r["horizon"],"|",r["n"],"|",
              " | ".join(num(r[k],2) for k in ("reference","control","lift","net")),"|",
              " / ".join(num(w["lift"],2) for w in r["windows"]),"|",
              "Insuficiente" if r["diagnosis"]=="insufficient" else "Suficiente","|")
    print("\n## Trajetória, contexto e custos\n")
    print(f'{sum(bool(r.get("regime")) for r in rows)} comparações tiveram ao menos uma associação descritiva '
          'recorrente por regime. Esses recortes não autorizam filtros. Liquidez indisponível.\n')
    if positive:
        r = max(positive,key=lambda x:x["net"])
        m, q = r["metrics"], r["quantiles"]
        print(f'Exemplo escolhido após a medição pelo maior líquido médio, sem valor confirmatório. '
              f'{FAMILIES[r["family"]]}, {SIDES[r["mode"]].lower()}, {r["minutes"]} min, H{r["horizon"]}. '
              f'As medianas de MFE e MAE foram {num(q["mfe"][1],2)} e {num(q["mae"][1],2)} bps. '
              f'Houve devolução de pelo menos {num(100*p["givebackShare"],0)}% do movimento em '
              f'{num(100*r["giveback"],1)}% dos casos com MFE positivo. O pico observado não garante execução. '
              f'O teto de custo foi {num(m["breakEvenBps"],2)} bps do giro, o custo efetivo foi '
              f'{num(m["costBps"],2)} e a margem líquida foi {num(m["marginBps"],2)} bps do giro.\n')
    print("A seleção de um horizonte após observar o resultado exige nova confirmação. "
          f'Foram usadas {p["draws"]} permutações de blocos de {p["blockDays"]} dias por janela, com ajuste de Bonferroni. '
          "A dependência entre blocos e o histórico incompleto de pesquisas anteriores limitam a inferência. "
          "Operações hipotéticas podem se sobrepor. Sua soma não representa o resultado de uma conta.\n")
    print("## Reavaliação da fase 3.5\n")
    print("Pares de valores indicam bruto e líquido. As taxas usam razão de somas.\n")
    print("| Família | Operações | Inativas | USDT | USDT/op. | bps do giro | bps da entrada | USDT/h |")
    print("|---|---:|---:|---|---|---|---|---|")
    for name,record in sorted(study["baseline"].items(), key=lambda item:-item[1]["gross"]["turnoverBps"]):
        columns = [" / ".join(num(record[side][k],digits) for side in ("gross","net"))
                   for k,digits in (("money",2),("perTrade",4),("turnoverBps",2),("exposureBps",2),("perHour",4))]
        print("|",FAMILIES[name],"|",record["trades"],"|",record["inactive"],"|"," | ".join(columns),"|")
    print("\nCombinações com zero, uma, duas ou três janelas positivas, respectivamente, "
          +", ".join(map(str,b["persistence"]))+".\n")
    specs = {r["identity"]:r["spec"] for r in records_for(data["artifacts"]["attempts"])}
    for pair in b["persistentPairs"]:
        a,z = (specs[pair[k]] for k in ("left","right"))
        print(f'{pair["asset"]} T{pair["hold"]} · {a["code"]} de {a["period"]} e {z["period"]} períodos '
              f'com limiar {a["level"]}. Das {pair["trades"][0]} e {pair["trades"][1]} entradas, '
              f'{pair["shared"]} coincidem. Coincidência de sinais de {num(100*pair["signals"],1)}%, '
              f'de entradas de {num(100*pair["entries"],1)}% e de posições de {num(100*pair["positions"],1)}%. '
              f'Exposição simultânea durante {num(pair["simultaneousHours"],1)} h, '
              f'{num(100*pair["simultaneousExposure"],1)}% da menor exposição acumulada. '
              f'Correlação diária de {num(pair["pnlCorrelation"],3)} para resultados e '
              f'{num(pair["lossCorrelation"],3)} para perdas. A sobreposição limita a evidência independente.\n')
    print(f'Na fase 3.5 houve {b["legacySimilar"]} pares com forte sobreposição em {b["legacyPairs"]}. '
          f'Na fase 4 houve {c["similar"]} em {c["pairs"]} pares para H{p["behaviorHorizon"]}. '
          f'Os {c["exact"]} pares com operações exatamente iguais incluem séries curtas. As contagens podem se sobrepor.\n')
    print("## Evidências locais\n")
    print(f'[Relatório para Evidências](v1/{key}.json) · [Comparações](oportunidades-4.csv) · '
          '[Regimes](regimes-4.csv) · [Normalização](normalizacao-35.csv) · '
          '[Similaridade](similaridade-4.csv) · [Tentativas](tentativas-4.json)\n')
    print("Registros completos em JSONL comprimido, identificados pelo SHA-256 do arquivo.\n")
    for label,checksum in sorted(data["artifacts"].items()):
        print(f'- [{label}](v1/artifacts/{checksum}.jsonl.gz)')


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--report")
    parser.add_argument("--verify",action="store_true")
    parser.add_argument("--export",action="store_true")
    args = parser.parse_args()
    for key, report in records():
        if args.report and key!=args.report:
            continue
        for result in report["results"]:
            if result["check"]=="opportunity-paths" and result["status"]=="pass":
                if args.verify or args.export:
                    verify(report,result["data"])
                if args.export:
                    export(result["data"])
                render(key,result["data"])
                raise SystemExit(0)
    raise SystemExit("Estudo de oportunidades ausente ou incompleto.")
