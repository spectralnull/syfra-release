"""Bridge immutable evidence from the training producer and phase 2 into the common registry."""
from contextlib import ExitStack
from decimal import Decimal as D
import gzip
import hashlib
import io
import json
import re

from .core import Check, register
from .experiment import Unsupported
from .formation import RECIPE
from .history_checks import writer
from .intelligence import investigate
from .panels import matched
from .runner import HISTORY
from .sources import digest, read_json, unique
from .sweep_archive import require

PROTOCOL = "1185544fc73dcc42d380df1e2b619d6e9dee717febb899f0e961e0c0a519a044"
PANEL = "c3a414a166ac2f69ef09355327378374fc5bff92eef9adcb1ffac67c3f641c49"
HASH = re.compile("[a-f0-9]{64}")


def permitted(file):
    return ((file.parent == HISTORY / "training" and re.fullmatch(r"[a-f0-9]{64}\.json", file.name))
            or (file.parent == HISTORY / "artifacts" and re.fullmatch(r"[a-f0-9]{64}\.jsonl\.gz", file.name)))


def asset(folder, key, ext):
    require(isinstance(key, str) and HASH.fullmatch(key), "hash inválido")
    path = HISTORY / folder / (key + ext)
    require(path.resolve() == path and permitted(path), "fonte não permitida")
    if not path.is_file():
        raise Unsupported("artefato ausente, reconstrua a formação e o painel")
    return path


def rows(key):
    file = asset("artifacts", key, ".jsonl.gz")
    require(file.stat().st_size <= 32 << 20, "arquivo excessivo")
    raw = file.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == key, "conteúdo do artefato divergente")
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
        for n in range(10001):
            line = stream.readline(8193)
            if not line:
                return
            require(n < 10000 and len(line) <= 8192, "painel excede orçamento")
            yield json.loads(line, object_pairs_hook=unique)


def protocol(change):
    p = change["protocol"]
    base = change["base"]["selection-lab"]
    assets = base["data"]
    common = dict(destination="archived-paper", data=assets)
    if (change["kind"] != "snapshot" or digest(p) != PROTOCOL or set(assets) != {"training", "panel"}
            or base != dict(common, version="matched.v1", compiled={"selector": "uniform"})
            or change["candidate"]["selection-lab"] !=
            dict(common, version="policies.v1", compiled={"selector": "predeclared"})):
        raise Unsupported("protocolo ou universo incompatível com a exploração congelada")
    return p, assets


def inputs(assets):
    receipt = read_json(asset("training", assets["training"], ".json"))
    require(digest(receipt) == assets["training"] and receipt["recipe"] == RECIPE
            and len(receipt["parts"]) == RECIPE["shards"], "recibo inválido")
    cards = []
    for part in receipt["parts"]:
        shard = list(rows(part["artifacts"]["training"]))
        require(len(shard) == part["count"], "partição incompleta")
        cards.extend(shard)
    panel = list(rows(assets["panel"]))
    require(digest(panel) == PANEL, "painel da fase 2 divergente")
    return cards, panel


def adapt(cards, panel):
    labels = {}
    index = {(c["window"], c["strategy"]): c for c in cards}
    require(len(index) == len(cards), "formação duplicada")
    for row in panel:
        if not row["eligible"]:
            continue
        key = row["window"], row["strategy"]
        require(key in index and key not in labels and all(row[field] == index[key][field] for field in
                ("approved", "available", "end", "trainingTrades", "contract", "exit")), "universo divergente")
        features = index[key]["metrics"]
        pf = D(row["gains"])/D(row["losses"]) if row["losses"] and D(row["losses"]) else None
        require(D(row["drawdown"]) == D(features["drawdown"]) and
                (D(features["pf"]) if features["pf"] is not None else None) == pf, "métricas divergentes")
        labels[key] = dict(row["result"], start=row["available"], end=row["end"], known=row["end"])
    require(index.keys() == labels.keys(), "cobertura incompleta")
    return labels


def reconciliation(panel):
    eligible = [r for r in panel if r["eligible"]]
    finite = [r for r in eligible if r["trainingTrades"] and r["losses"] and D(r["losses"]) > 0]
    results = {((r["window"], r["exit"]), r["strategy"]): r["result"] for r in finite}
    signals = [{k: r[k] for k in ("window", "exit", "strategy", "contract", "approved")} for r in finite]
    score = matched(signals, results, strata=("window", "exit"), key="strategy", cluster="contract",
                    choose=lambda cohort: [r["strategy"] for r in cohort if r["approved"]],
                    seed=0, draws=0, comparisons=1)
    empty = sum(r["trainingTrades"] == 0 for r in eligible)
    return dict(total=len(panel), eligible=len(eligible), rejected=sum(not r["approved"] for r in eligible),
                noClosed=empty, noLoss=len(eligible)-empty-len(finite), finiteRejected=len(finite)-score["selected"],
                finiteDifference=score["difference"])


@register(Check("selection-intelligence", 1, ("intelligence",), (), ("pair", "protocol"), 60,
                ("producer", "study", "coverage"), axis="quantitative", direct=True, ttl=0,
                sources=("experiments", "runtime"), artifacts=("decisions",)))
def intelligence(change, context):
    p, assets = protocol(change)
    cards, panel = inputs(assets)
    labels = adapt(cards, panel)
    with ExitStack() as stack:
        study = investigate(cards, labels, p, writer(stack, "decisions"))
    return dict(producer="Paper + mm_engine.backtest.metrics + Syfra", study=study, studyProtocol=p,
                inputs=assets, coverage=reconciliation(panel), perturbations=sum(len(c["perturbations"]) for c in cards))


@register(Check("selection-effect", 1, ("intelligence",), (), ("pair", "protocol"), 4, ("outcome",),
                axis="economic", direct=True, ttl=0, after=("selection-intelligence",)))
def effect(change, context):
    p, _ = protocol(change)
    study = context["prior"]["selection-intelligence"]["study"]
    return dict(outcome="insufficient", recommended=[], confirmation=study["confirmation"],
                exploratory=[k for k, v in study["metrics"].items() if v["evidence"] == "exploratory"],
                reason="Janelas já exploradas, catálogo retrospectivo e orçamento de busca anterior desconhecido.",
                protocol=p)
