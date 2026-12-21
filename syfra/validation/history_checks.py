"""Register a historical producer and a separate consumer of its measured panel."""
from contextlib import ExitStack
import gzip
import json

from .core import Check, register
from .experiment import Unsupported
from .sources import digest
from .sweep_archive import ingest, monitor
from .panels import factory_study

ARTIFACTS = ("panel", "operations", "monitor")


def writer(stack, name):
    stream = stack.enter_context(gzip.GzipFile(name + ".jsonl.gz", mode="wb", mtime=0))
    def write(record):
        stream.write(json.dumps(record, default=str, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n")
    return write


def protocol(change, context):
    if change["kind"] != "snapshot" or len(context["subjects"]) != 1:
        raise Unsupported("forneça uma exportação histórica por vez")
    name, = context["subjects"]
    base, candidate = (change[side][name] for side in ("base", "candidate"))
    p = change["protocol"]
    expected = dict(model="v6a", destination="archived-paper", policy="flat-at-cut", data=base.get("data"))
    if (base != dict(expected, version="matched.v1", compiled={"selector": "uniform"})
            or candidate != dict(expected, version="frozen.v1", compiled={"selector": "factory-pass"})
            or p.get("source") != "sweep-archive.v1" or p.get("phase") != "exploration"
            or p.get("explored") is not True or p.get("rounds") != [1, 2, 3]
            or p.get("monitor") != dict(base="PF", candidate="3R", clock="ideal", sizing="fixed")):
        raise Unsupported("recorte, fase ou políticas incompatíveis com o adaptador histórico")
    if (p.get("hypothesis") != "factory-pass-vs-uniform" or p.get("reference") != base["version"]
            or p.get("metric") != "mean-paired-net" or p.get("unit") != "strategy-period"
            or p.get("currency") != "USDT" or p.get("strata") != ["window", "exit"]
            or p.get("costs") != "worker-fills-fees-funding-open-mark" or p.get("missing") != "inconclusive"
            or p.get("requireAllWindows") is not True or p.get("stop") != "all-frozen-rows"
            or type(p.get("seed")) is not int or type(p.get("draws")) is not int or not 100 <= p["draws"] <= 10000
            or type(p.get("familyAlpha")) not in (int,float) or not 0 < p["familyAlpha"] < 1
            or type(p.get("minimumEffect")) not in (int,float) or p["minimumEffect"] < 0
            or p.get("priorSearchCount") is not None or not isinstance(p.get("sensitivityMinTrades"), list)
            or len(p["sensitivityMinTrades"]) > 12
            or any(type(n) is not int or n < 0 for n in p["sensitivityMinTrades"])
            or p.get("comparisons") != len(p["sensitivityMinTrades"]) + 2):
        raise Unsupported("protocolo incompleto ou estimando outra hipótese")
    return p, expected["data"]


@register(Check("historical-replay", 1, ("historical-panel",), (),
                ("pair", "protocol", "workerLedger", "motorPython", "quantinsight", "sweepArchive"),
                300, ("producer", "coverage", "windows"), axis="quantitative", direct=True, ttl=0,
                sources=("experiments", "runtime"), artifacts=ARTIFACTS))
def historical(change, context):
    p, source = protocol(change, context)
    with ExitStack() as stack:
        writers = {k: writer(stack, k) for k in ARTIFACTS}
        panel, windows, rounds, hashes, coverage = ingest(p, source, writers)
        coverage.update(total=len(panel), approved=sum(r["approved"] for r in panel),
                        eligible=sum(r["eligible"] for r in panel),
                        missing=sum("missing" in r.get("result", {}) for r in panel))
        monitor_result = monitor(rounds, hashes, writers["monitor"])
        comparison = factory_study(panel, p)
        trace = comparison.pop("trace")
        if monitor_result["firstDifference"]:
            trace.insert(0, monitor_result["firstDifference"])
        return dict(producer="factory.paper_replay.simulate_paper + QuantInsight.screen_oos", coverage=coverage,
                    windows=windows, panel=digest(panel), source=source, monitor=monitor_result, study=comparison,
                    studyProtocol=p,
                    trace=trace, firstDifference=trace[0]["id"] if trace else None,
                    limitation="Histórico público retrospectivo, universo final e relógio ideal. "
                               "Execuções Paper e marcação simuladas. Sem autorização financeira.")


@register(Check("historical-effect", 1, ("historical-panel",), (), ("pair", "protocol"), 4,
                ("outcome",), axis="economic", direct=True, ttl=0, after=("historical-replay",)))
def historical_effect(change, context):
    p, source = protocol(change, context)
    previous = context["prior"]["historical-replay"]
    result = previous["study"]["primary"]
    deltas = [w["difference"] for w in result["windows"]]
    reasons = ["janelas já exploradas", "universo contemporâneo incompleto",
               "orçamento anterior de busca desconhecido"]
    if any(v is None or v <= p["minimumEffect"] for v in deltas):
        reasons.append("o efeito mínimo não se repetiu em todas as janelas")
    if result["random"]["adjustedTail"] >= p["familyAlpha"]:
        reasons.append("cauda aleatória ajustada acima do limite da família")
    return dict(outcome="insufficient", reason=", ".join(reasons), difference=result["difference"],
                protocol=dict(p, unit=p["currency"] + "/" + p["unit"]), source=source, panel=previous["panel"],
                artifacts=previous["artifacts"], observations=result["selected"], windows=deltas,
                random=result["random"], limitation="A faixa do controle representa sorteios condicionais. "
                    "Não é intervalo temporal da vantagem. Spread e derrapagem estão nos fills simulados.")


@register(Check("whatif-history", 1, ("whatif-test",), (),
                ("pair","motorPython","workerLedger","sweepArchive"), 90, ("producer","books","trades"),
                direct=True, ttl=0, sources=("experiments","runtime")))
def whatif_history(change, context):
    """Replay both profiles on identical archived inputs. Compare full books and independent sums."""
    from copy import copy
    from fractions import Fraction
    from math import ceil
    from .sweep_archive import MANIFEST, index, load_round, market, read, require, simulate
    from research.sweep_validation.audit import EXITS
    import whatif

    base, candidate = (change[k]["whatif-lab"] for k in ("base","candidate"))
    source = base.get("data")
    cfg = candidate.get("compiled",{}).get("whatIf")
    if (change["kind"] != "snapshot" or base != dict(model="v6a", destination="archived-paper",
            version="original", data=source) or candidate != dict(base,version=whatif.VERSION,compiled=dict(whatIf=cfg))
            or any(t["mode"] != "informative" for t in whatif.validate(cfg)["tests"])):
        raise Unsupported("use duas revisões do mesmo livro Sweep V6-A e provas informativas")
    hashes = {k:v["sha256"] for k,v in index(read(MANIFEST,source),"file").items()}
    markets, specs = (index(read(name,hashes[name]),"symbol") for name in ("audit/market.csv","audit/contract_specs.csv"))
    windows = [load_round(i,hashes,"v6a") for i in (1,2,3)]
    books, missing = [], []
    for symbol in ("BTCUSDT","ETHUSDT","SOLUSDT"):
        data = market(read("market/"+symbol+".json.gz",markets[symbol]["sha256"]),specs[symbol])
        for window in windows:
            variant = copy(window)
            variant.profile = dict(window.profile,whatIf=cfg)
            for exit_mode in EXITS:
                baseline = simulate(data,window,{"exit":exit_mode})
                trial = simulate(data,variant,{"exit":exit_mode})
                proof = trial.pop("whatIf",None)
                require(baseline == trial,"a prova alterou o livro, a marca final ou a aprovação original")
                if not baseline.get("ledger_complete"):
                    missing.append([symbol,window.n,exit_mode])
                    continue
                net = sorted(Fraction(t["net_usdt"]) for t in baseline["trade_ledger"])
                require(proof and proof["trades"] == len(net),"livro WhatIf ausente ou divergente")
                for rule,test in zip(cfg["tests"],proof["tests"],strict=True):
                    n = rule.get("removeCount") or ceil(len(net)*Fraction(str(rule["removePct"]))/100)
                    remaining = net[:-n] if n else []
                    gains = sum(x for x in remaining if x > 0)
                    losses = -sum(x for x in remaining if x < 0)
                    if not losses:
                        require(test["status"]=="UNAVAILABLE" and test["profitFactor"] is None,"PF indefinido")
                    else:
                        require(test["removed"] == n and Fraction(test["net"]) == gains-losses and
                                Fraction(test["gains"]) == gains and Fraction(test["losses"]) == losses and
                                abs(Fraction(test["profitFactor"])*losses-gains) <= Fraction(max(gains,1),10**32),
                                "a prova diverge do livro original")
                books.append(dict(symbol=symbol, window=window.n, exit=exit_mode, trades=len(net),
                                  ledger=digest(baseline), inputHash=proof["inputHash"], tests=proof["tests"]))
    return dict(producer="Sweep V6-A · "+whatif.ENGINE+" "+whatif.VERSION, books=books, source=source,
                trades=sum(b["trades"] for b in books), missing=missing, sourceHash=whatif.SOURCE,
                status="pending" if missing or not books else "pass",
                limitation="Mercado histórico e execuções simuladas. Comparação contábil sem inferência de vantagem.")
