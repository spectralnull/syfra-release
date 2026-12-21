"""Consume only hashed, sealed research receipts. No dependency on a running service."""
from collections import Counter, defaultdict
from contextlib import ExitStack
from decimal import Decimal as D
import gzip
import hashlib
import io
import json
import re

from .core import Check, register
from .discovery import FILES, ensure
from .experiment import Unsupported
from .family_ledger import COLUMNS
from .generalization import analyze
from .history_checks import writer
from .runner import HISTORY
from .sources import digest, read_json, unique
from .sweep_archive import require

OUTPUTS = ("strata", "incumbents", "diagnoses")


def permitted(file):
    return (file.parent == HISTORY/"families" and re.fullmatch(r"[a-f0-9]{64}\.json", file.name) or
            file.parent == HISTORY/"artifacts" and re.fullmatch(r"[a-f0-9]{64}\.jsonl\.gz", file.name))


def asset(key, receipt=False):
    require(isinstance(key, str) and re.fullmatch("[0-9a-f]{64}", key), "identificador inválido")
    file = (HISTORY/"families"/(key+".json") if receipt else HISTORY/"artifacts"/(key+".jsonl.gz"))
    require(file.resolve() == file and permitted(file), "fonte não autorizada")
    if not file.is_file():
        raise Unsupported("execute a formação de famílias para reconstruir o recibo")
    require(file.stat().st_size <= 32 << 20, "arquivo excessivo")
    return file


def records_for(key):
    raw = asset(key).read_bytes()
    require(hashlib.sha256(raw).hexdigest() == key, "hash de evidência divergente")
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as data:
        total = 0
        while True:
            line = data.readline(131073)
            if not line:
                break
            total += len(line)
            require(len(line) <= 131072 and total <= 256 << 20, "orçamento de descompressão excedido")
            yield json.loads(line, object_pairs_hook=unique)


def verify_fills(rows, trades, p):
    ledger, previous = {}, {}
    step = p["intervalMinutes"]*60000
    for row in rows:
        for stage, first, end, result in (("formation",row["start"],row["available"],row["training"]),
                                           ("test",row["available"],row["end"],row["result"])):
            key = row["asset"], row["window"], row["exit"], row["identity"], stage
            ledger[key] = (first, end, result, defaultdict(D))
    for fill in trades:
        key = fill["asset"], fill["window"], fill["exit"], fill["identity"], fill["stage"]
        first, end, _, totals = ledger[key]
        require(first < fill["entry"] < fill["end"] < end and
                fill["end"]-fill["entry"] == step*fill["exit"] and previous.get(key, first) < fill["entry"]
                and fill["entry"]//86400000 == fill["end"]//86400000, "operação fora do calendário")
        previous[key] = fill["end"]
        for field in COLUMNS:
            totals[field] += D(fill[field])
        totals["trades"] += 1
    for _, _, summary, totals in ledger.values():
        require(all(totals[k] == D(summary[k]) for k in (*COLUMNS, "trades")), "livro divergente")
        require(totals["reference"]-sum(totals[k] for k in ("spread","slippage","rounding","fees"))
                +totals["funding"] == totals["net"], "custos divergentes")


def load_experiment(key, p):
    ensure(p)
    receipt = read_json(asset(key, True))
    require(digest(receipt) == key and receipt["protocol"] == p and
            [part["asset"] for part in receipt["parts"]] == p["assets"], "recibo incompatível")
    pool, controls, choices, catalog = [], [], [], None
    for part in receipt["parts"]:
        files = part["artifacts"]
        require(set(files) == set(FILES), "conjunto de evidências incompleto")
        proposals = list(records_for(files["proposals"]))
        require(catalog is None or catalog == proposals, "métodos com universos divergentes")
        catalog = proposals
        rows = list(records_for(files["families"]))
        locks = list(records_for(files["search"]))
        require(all(r["asset"] == part["asset"] and r["start"] < r["available"] < r["end"] == r["known"]
                    for r in rows), "data ou identidade inválida")
        for w, frozen in zip(p["windows"], part["locks"], strict=True):
            cards = [{k:v for k,v in row.items() if k not in ("freeze","result","known")}
                     for row in rows if row["window"] == w]
            winners = [{k:v for k,v in row.items() if k != "freeze"} for row in locks if row["window"] == w]
            require(digest([cards, winners]) == frozen and
                    all(r["freeze"]==frozen for r in rows+locks if r["window"]==w), "formação alterada")
        verify_fills(rows, records_for(files["fills"]), p)
        pool.extend(rows)
        choices.extend(locks)
        controls.extend(records_for(files["controls"]))
    return pool, controls, choices, catalog, receipt["parts"][0]["native"]


def protocol(change):
    p = change["protocol"]
    ensure(p)
    base = change["base"]["family-lab"]
    expected = dict(data=base["data"], destination="archived-paper")
    if (change["kind"] != "snapshot" or base != dict(expected, version="matched-days.v1", compiled={"selector":"matched-days"})
            or change["candidate"]["family-lab"] != dict(expected, version="families.v1", compiled={"selector":"frozen-factory"})):
        raise Unsupported("revisões ou calendário divergentes")
    return p, base["data"]


@register(Check("family-discovery", 1, ("family-study",), (), ("pair","protocol"), 90,
                ("producer","study","inputs"), axis="quantitative", direct=True, ttl=0,
                sources=("experiments","runtime"), artifacts=OUTPUTS))
def study(change, context):
    p, key = protocol(change)
    pool, controls, choices, catalog, native = load_experiment(key, p)
    with ExitStack() as stack:
        writers = {k:writer(stack,k) for k in OUTPUTS}
        results = analyze(pool, controls, choices, catalog, p, writers)
    return dict(producer="AlgoMaker 0.0.219 · Paper · Syfra", study=results, studyProtocol=p,
                inputs=key, native=native, limitation="Estudo exploratório. Custos modelados. "
                "O catálogo é retrospectivo e não há confirmação em dados inéditos.")


@register(Check("family-effect", 1, ("family-study",), (), ("pair","protocol"), 4, ("outcome",),
                axis="economic", direct=True, ttl=0, after=("family-discovery",)))
def economic(change, context):
    protocol(change)
    results = context["prior"]["family-discovery"]["study"]
    return dict(outcome="insufficient", recommended=[], confirmation="reserved",
                diagnoses=dict(Counter(r["diagnosis"] for r in results["families"])),
                reason="Janelas já estudadas e busca prévia desconhecida. Nenhuma promoção automática.")
