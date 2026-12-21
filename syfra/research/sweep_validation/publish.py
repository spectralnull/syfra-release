"""Self-contained reader, one Markdown page per round, portable evidence and exports."""

from collections import Counter
from html import escape
from zipfile import ZIP_DEFLATED, ZipFile

from research.sweep_validation.analysis import DEST, csv_rows
from research.sweep_validation.common import (
    EXITS,
    FLOORS,
    HERE,
    RESULTS as OUT,
    ROUNDS,
    VERSIONS,
    digest,
    load,
    table,
    utc,
    window,
)


def fmt(value, decimals=2):
    if value in (None, ""):
        return "—"
    return (
        f"{float(value):,.{decimals}f}".replace(",", " ")
        .replace(".", ",")
        .replace(" ", "\u202f")
        .replace("-", "−")
    )


def data(name):
    return csv_rows(DEST / (name + ".csv"))


def subset(rows, **criteria):
    return [r for r in rows if all(str(r.get(k)) == str(v) for k, v in criteria.items())]


def one(rows, **criteria):
    (x,) = subset(rows, **criteria)
    return x


def label(x):
    return {"v6a": "V6-A", "sweep_wick_3r": "3R", "all": "Total"}.get(x, x)


def points(values, w=810, h=176):
    rows = []
    for path in values:
        curr = 0
        series = [0]
        for y in path:
            curr += float(y)
            series.append(curr)
        rows.append(series)
    low = min(map(min, rows))
    high = max(map(max, rows))

    def ys(x):
        return 10 + (high - x) * (h - 20) / max(high - low, 1e-9)

    result = [
        f'<svg role="img" aria-label="Variação acumulada da carteira em USDT ao final de cada dia" viewBox="0 0 {w + 80} {h}">',
        f'<path stroke="#778aa2" stroke-dasharray="4 5" d="M0 {ys(0)}H{w}"/>',
    ]
    for value in (low, high):
        result.append(f'<text x="{w + 8}" y="{ys(value) + 4}">{fmt(value)}</text>')
    for series, color in zip(rows, ("#53ddba", "#f5bc67")):
        coords = " ".join(f"{i * w / (len(series) - 1):.1f},{ys(y):.1f}" for i, y in enumerate(series))
        result.append(f'<polyline points="{coords}" fill="none" stroke="{color}" stroke-width="2.3" />')
    return "".join(result) + "</svg>"


class Page:
    def __init__(self, title):
        self.web = [f"<h2>{escape(title)}</h2>"]
        self.md = ["# " + title]

    def paragraph(self, t):
        self.web.append("<p>" + escape(t) + "</p>")
        self.md.append(t)

    def section(self, t):
        self.web.append("<h3>" + escape(t) + "</h3>")
        self.md.append("## " + t)

    def grid(self, headers, rows):
        def line(values, tag):
            return "<tr>" + "".join(f"<{tag}>{escape(str(v))}</{tag}>" for v in values) + "</tr>"

        self.web.append(
            '<div class="scroll"><table><thead>'
            + line(headers, "th")
            + "</thead><tbody>"
            + "".join(line(row, "td") for row in rows)
            + "</tbody></table></div>"
        )
        self.md.append(
            "\n".join(
                "| " + " | ".join(map(str, row)) + " |" for row in [headers, ["---"] * len(headers), *rows]
            )
        )

    def save(self, n):
        folder = DEST if not n else DEST / f"r{n}"
        (folder / "relatorio.md").write_text("\n\n".join(self.md) + "\n", encoding="utf-8")
        return "".join(self.web)


def page(n):
    numbers = (n,) if n else ROUNDS
    first, cut, end = window(numbers[0])
    title = (
        f"Rodada {n} · {utc(cut)[:10]} a {utc(end - 86400000)[:10]}"
        if n
        else "Três janelas de avaliação · 90 dias"
    )
    p = Page(title)
    if n:
        p.paragraph(
            f"Formação de {utc(first)[:10]} a {utc(cut - 86400000)[:10]} UTC. A lista é congelada na virada do dia. "
            + (
                "Esta janela já era conhecida e serve à regressão."
                if n == 3
                else "A análise é retrospectiva."
            )
        )
    else:
        p.paragraph(
            "Testes consecutivos de 14/09 a 12/12/2026 UTC. Cada rodada começa sem posições, com novo saldo inicial. Os totais somam a variação de equity sem reinvestimento entre rodadas."
        )
        result = one(data("consolidated"), case="v6a-PF-ideal-fixed")
        p.paragraph(
            f"Na carteira de 100 USDT com prioridade pelo maior fator de lucro (PF), a V6-A somou {fmt(result['net'])} USDT. O resultado cobre as três avaliações com saldos reiniciados."
        )
        p.grid(
            [
                "Rodada",
                "V6-A por PF",
                "V6-A priorizando 3R",
                "V6-A aprovadas",
                "Positivas depois",
            ],
            [
                [
                    i,
                    *[
                        fmt(
                            one(data("wallets"), round=i, version=v, policy=k, clock="ideal", sizing="fixed")[
                                "net"
                            ]
                        )
                        for v, k in [("v6a", "PF"), ("v6a", "3R")]
                    ],
                    sel["candidates"],
                    sel["profitable"],
                ]
                for i in ROUNDS
                for sel in [one(data("selection"), round=i, version="v6a", floor=0, exit="all")]
            ],
        )
    p.section("1 · O veto supera um descarte de mesma frequência?")
    comparison = subset(data("control"), round=n or "all")

    def interval(key):
        tag = key if n else key.removesuffix("_vs_zero")
        row = one(data("bootstrap"), contrast=tag, round=n or "all", block=5)
        return f"{fmt(row['per_day'], 3)} [{fmt(row['low'], 3)} a {fmt(row['high'], 3)}]"

    p.grid(
        ["Saída", "V6-A", "P5 aleatório", "Mediana", "P95 aleatório", "Percentil A"],
        [
            [
                label(r["exit"]),
                *[fmt(r[k]) for k in ("v6a", "q05", "median", "q95")],
                fmt(r["percentile"], 1),
            ]
            for r in comparison
        ],
    )
    p.grid(
        ["Saída", "A − média aleatória por dia · IC 95%"],
        [[label(key), interval("veto_random_" + key)] for key in EXITS],
    )
    ctrl = [load(OUT / "control" / f"r{i}" / "run.json") for i in numbers]
    fixed = sum(x["fixed"] for x in ctrl)
    groups = sum(x["groups"] for x in ctrl)
    p.paragraph(
        f"{ctrl[0]['seeds']} sementes por janela. Em {fixed} de {groups} grupos não vazios ({fmt(100 * fixed / groups, 1)}%) havia somente uma máscara possível. Os quantis descrevem o controle aleatório. O percentil mede a posição do PnL da V6-A nessa distribuição."
    )
    p.section("2 · Resultado posterior das candidatas aprovadas")
    rows = data("selection")
    sel = []
    for v in VERSIONS:
        for floor in FLOORS:
            group = [one(rows, round=i, version=v, floor=floor, exit="all") for i in numbers]

            def total(k):
                return sum(float(x[k] or 0) for x in group)

            count = total("complete")
            trades = total("trades")
            sel.append(
                [
                    label(v),
                    floor or "Sem piso",
                    int(total("contracts")),
                    int(total("candidates")),
                    int(count),
                    int(total("profitable")),
                    int(trades),
                    fmt(total("net") if count else None),
                    fmt(total("closed") / trades if trades else None, 4),
                ]
            )
    p.grid(
        [
            "Versão",
            "Piso",
            "Contratos",
            "Aprovadas",
            "Com dados",
            "Positivas",
            "Trades",
            "Líquido",
            "Média / trade",
        ],
        sel,
    )
    p.paragraph(
        "Carteiras independentes de 100 USDT por candidata. As contagens consolidadas somam participações por rodada. O piso usa somente trades encerrados na formação. Candidatas sem cobertura seguem na lista aprovada e o líquido agrega apenas livros completos."
    )
    p.section("3 · Uma carteira Paper compartilhada")
    p.paragraph(
        "Referência com 100 USDT de saldo único, nominal de até 20 USDT e cinco vagas. O cenário de 400 USDT usa a margem por vaga da configuração MSS como sensibilidade. Os valores de compra e venda usam spread simulado de dois ticks. As posições abertas são marcadas no corte."
    )
    financial = data("wallets" if n else "consolidated")

    def wallet_row(v, policy, clock, sizing):
        if n:
            return one(financial, round=n, version=v, policy=policy, clock=clock, sizing=sizing)
        return one(financial, case="-".join((v, policy, clock, sizing)))

    for clock, sizing in [("ideal", "fixed"), ("ideal", "slots")] + (
        [("matched", "fixed"), ("observed", "fixed")] if n == 3 else []
    ):
        p.paragraph(
            "Somente recibos Paper conciliados, com atraso observado e primeiro minuto disponível depois do recebimento."
            if clock == "observed"
            else "Mesmo subconjunto de 115 recibos Paper conciliados, com execução ideal no fechamento."
            if clock == "matched"
            else (
                "Fechamento ideal com nominal fixo."
                if sizing == "fixed"
                else "Fechamento ideal com margem por vaga."
            )
        )
        results = []
        for v in VERSIONS:
            for policy in ("PF", "3R"):
                s = wallet_row(v, policy, clock, sizing)
                results.append(
                    [
                        label(v) + " · " + policy,
                        fmt(s["net"]),
                        fmt(s["daily"], 3),
                        int(float(s["trades"])),
                        int(float(s["open"])),
                        fmt(s["expectation"], 4),
                        fmt(s["drawdown"]),
                        fmt(s["fees"]),
                        fmt(s["funding"]),
                        fmt(s["slot_occupancy_pct"], 1) + "%",
                        int(float(s["issues"])),
                    ]
                )
        p.grid(
            [
                "Prioridade",
                "Líquido",
                "Por dia",
                "Trades",
                "Abertas",
                "Média / trade",
                "DD",
                "Taxas",
                "Funding",
                "Ocupação",
                "Falhas",
            ],
            results,
        )
    if n in (0, 3):
        matched = one(data("wallets"), round=3, version="v6a", policy="PF", clock="matched", sizing="fixed")
        delayed = one(data("wallets"), round=3, version="v6a", policy="PF", clock="observed", sizing="fixed")
        p.paragraph(
            f"Na rodada 3, o Monitor Paper tinha 148 recebimentos no prazo em 3.098 sinais. Apenas 115 coincidiram com a reconstrução. Nessa fração, a V6-A por PF teve {fmt(matched['net'])} USDT sem atraso e {fmt(delayed['net'])} USDT com atraso em {delayed['trades']} encerramentos. A cobertura é seletiva e impede extrapolar o resultado para toda a carteira."
        )
    p.grid(
        ["Contraste na carteira de 100 USDT", "Média diária e IC 95%"],
        [
            [name, interval(k)]
            for name, k in [
                ("V6-A por PF contra zero", "v6a-PF-ideal-fixed_vs_zero"),
                ("V6-A com 3R prioritário menos PF", "v6a-3R_vs_v6a-PF_ideal-fixed"),
            ]
        ],
    )
    p.web.append(
        "<p>"
        + "Equity acumulada em USDT por dia. Verde indica prioridade por PF e amarelo indica prioridade para 3R."
        + "</p>"
    )
    days = [r for i in numbers for r in csv_rows(DEST / f"r{i}" / "daily.csv")]
    p.web.append(
        points(
            [
                [row[k] for row in days]
                for k in ("v6a-PF-ideal-fixed", "v6a-3R-ideal-fixed")
            ]
        )
    )
    p.grid(
        [
            "Versão",
            "Conflitos",
            "Mudou a saída",
            "Mudou admissão ou saída",
            "Limite de vagas",
            "Saldo ou mínimo",
            "Volume",
        ],
        [
            [
                label(v) + " · " + policy,
                *[
                    int(float(r.get(k) or 0))
                    for k in ("conflicts", "changed_exit", "changed", "position_limit_reached")
                ],
                sum(int(float(r.get(k) or 0)) for k in ("insufficient_funds", "quantity_below_minimum")),
                fmt(r["volume"]),
            ]
            for v in VERSIONS
            for policy in ("PF", "3R")
            for r in [wallet_row(v, policy, "ideal", "fixed")]
        ],
    )
    contributions = Counter()
    for r in data("contributions"):
        if r["case"] == "v6a-PF-ideal-fixed" and int(r["round"]) in numbers:
            contributions[r["symbol"]] += float(r["net"])
    top = sorted(contributions.items(), key=lambda x: -abs(x[1]))[:8]
    p.grid(
        ["Maiores contribuições absolutas · V6-A por PF", "Resultado líquido"],
        [[s, fmt(x, 4)] for s, x in top],
    )
    p.section("Memória V6-B em observação")
    bands = data("memory")
    output = []
    for tag, description in [
        ("below_075", "Abaixo de 0,75 ATR"),
        ("at_least_075", "A partir de 0,75 ATR"),
        ("no_competing_extreme", "Sem extremo"),
        ("insufficient_history", "Dados insuficientes"),
    ]:
        relevant = [one(bands, round=i, scenario="v6a-PF-ideal-fixed", band=tag) for i in numbers]
        trades = sum(int(r["trades"]) for r in relevant)
        net = sum(float(r["closed"]) for r in relevant)
        output.append(
            [
                description,
                sum(int(r["signals"]) for r in relevant),
                trades,
                fmt(net),
                fmt(net / trades if trades else None, 4),
            ]
        )
    p.grid(["Faixa", "Sinais", "Encerrados", "Líquido fechado", "Média / trade"], output)
    p.paragraph(
        "A memória não interfere na admissão. A tabela considera os sinais preservados dos contratos selecionados e os trades encerrados da carteira compartilhada de 100 USDT por PF."
    )
    p.section("Cobertura e interpretação")
    p.grid(
        [
            "Rodada",
            "Fase",
            "Utilizáveis",
            "Sem listagem",
            "Início tardio",
            "Lacunas",
            "Candidatos",
            "V6-A",
            "Vetos",
            "Indisponíveis",
        ],
        [
            [
                r["round"],
                "Formação" if r["phase"] == "train" else "Avaliação",
                *[r[k] for k in ("usable", "unlisted", "late", "gaps", "candidates", "v6a", "veto")],
                int(r["missing_tick"]) + int(r["off_grid"]),
            ]
            for r in data("coverage")
            if int(r["round"]) in numbers
        ],
    )
    p.paragraph(
        "Universo de referência de 13/12 com risco de sobrevivência. Somente a terceira janela dispõe de recibos históricos parciais. A disponibilidade de cotações executáveis permanece sem comprovação. O Paper atual não foi modificado."
    )
    p.paragraph(
        "Valores financeiros em USDT. Os intervalos usam 10.000 reamostragens de blocos circulares pareados de cinco dias, com todos os ativos do dia juntos. Há apenas 30 dias por janela e três cortes com formações sobrepostas. As estimativas são retrospectivas, sem confirmação independente."
    )
    return p.save(n)


def main():
    contents = [page(n) for n in (0, *ROUNDS)]
    html = (HERE / "report.html").read_text()
    body = "".join(
        f'<article id="page{n}"' + (" hidden" if n else "") + ">" + content + "</article>"
        for n, content in enumerate(contents)
    )
    (DEST / "index.html").write_text(html.replace("<!--PANELS-->", body), encoding="utf-8")
    files = []
    for path in sorted(OUT.rglob("*")):
        if not path.is_file():
            continue
        parts = path.relative_to(OUT).parts
        if (
            parts[0] in ("audit", "prospective", "report")
            or (
                parts[0] in ("control", "wallet", "selection")
                and "cache" not in parts
                and "prices" not in parts
                and not (parts[0] == "selection" and parts[1] in ("train", "forward"))
            )
            or parts == ("minutes", "index.csv")
        ):
            if path.name != "checksums.csv":
                files.append(path)
    table(DEST / "checksums.csv", [dict(file=str(p.relative_to(OUT)), sha256=digest(p)) for p in files])
    with ZipFile(OUT / "validacao-v6.zip", "w", ZIP_DEFLATED, compresslevel=6) as z:
        for p in [*files, DEST / "checksums.csv"]:
            z.write(p, str(p.relative_to(OUT)))
        root = HERE.parents[1]
        for name in (
            "docs/validacao/sweep-v6-validacao.md",
            "docs/exemplos/sweep-v6-validacao-paper.json",
            "docs/referencia/sweep-v6.md",
            "docs/exemplos/sweep-v6-paper.json",
            "research/runtime/sweep-validation.patch",
            "research/runtime/sweep-v6.patch",
            "research/verify_sweep_memory.py",
        ):
            z.write(root / name, name)
        for p in sorted(HERE.iterdir()):
            if p.is_file() and p.suffix in (".py", ".sh", ".json", ".html"):
                z.write(p, str(p.relative_to(root)))


if __name__ == "__main__":
    main()
