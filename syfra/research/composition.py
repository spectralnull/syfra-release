"""Admission and human-readable confirmation of the worker's declarative signal contract."""
from datetime import date, timedelta
from hashlib import sha256
import json
import re

from . import mining
from .entry_terms import requests_live_execution
from .journal import ResearchError

PRESET = "algomaker.native@1.0.0"
SIGNAL_EXIT = "signal_exit"


def validate(p, manifest):
    if p.get("preset")!=PRESET:
        if "nativeStrategy" in p or p.get("exitMode")==SIGNAL_EXIT:
            raise ResearchError("Use a composição publicada pelo Factory para regras independentes.")
        return
    contract = manifest.get("nativeComposition",{})
    if contract.get("version")!=1 or contract.get("preset")!=PRESET:
        raise ResearchError("O worker precisa publicar a composição nativa v1.",409)
    if (p.get("exitMode") not in ("stop_and_reverse",SIGNAL_EXIT) or p.get("timeframe")!="15m"
            or not isinstance(p.get("nativeStrategy"),dict) or "mining" not in p
            or p.keys() & {"technicalSearch","fixedQuoteUsdt","riskRewardMultiple","sweepExits","requireLeverage10x"}):
        raise ResearchError("Declare a estratégia, a modalidade e a saída em LAST 15m, sem filtro herdado.")


def guard(messages,p):
    text = " ".join(messages)
    if p.get("preset")!=PRESET:
        if (str(p.get("preset","")).startswith("zustmme.bybit.pivot_sweep.") and (
                re.search(r"\b(?:sem|nao use|nao utilize) (?:o )?(?:liquidity )?sweep\b",text)
                or ("sweep" not in text and re.search(r"\b(?:estrategia independente|catalogo nativo|estrategia nativa)\b",text)))):
            raise ResearchError("A tese independente exige composição sem o filtro de Sweep.")
        return
    if requests_live_execution(messages, profile=p):
        return "unsupported", "A composição nativa permite execução somente na carteira Paper."
    # A directly excluded option is not a request to activate it. Keep any
    # independent instructions in the same message for the checks below.
    options = re.sub(
        r"\b(?:sem|(?:nao|nunca)\s+(?:use|utilize|ative|habilite|inclua|exija))\s+"
        r"(?:(?:um|uma|o|a)\s+)?(?:piramidagem|stop loss|take profit|trailing stop)\b", "", text)
    if re.search(r"\b(?:piramidagem ativa|(?:use|utilize|ative|habilite|com|inclua) (?:a )?piramidagem)\b", options):
        return "unsupported", "A composição nativa não aceita piramidagem."
    if re.search(r"\b(?:somente|apenas|only) (long|short)\b",text):
        for side in ("long","short"):
            if re.search(r"\b(?:somente|apenas|only) "+side+r"\b",text):
                other = "short" if side=="long" else "long"
                if "entry_"+other in p["nativeStrategy"]:
                    raise ResearchError("Preserve a direção solicitada na declaração.")
    for literal in re.findall(r"\b(\d+|dois|tres|quatro)\s+workers?\b",text):
        if int({"dois":2,"tres":3,"quatro":4}.get(literal,literal))!=p["factoryCpuCores"]:
            raise ResearchError("Preserve o número de workers.")
    for literal in re.findall(r"\b(?:aquecimento de|janela movel com) (\d+) (?:barras|candles)",text):
        if int(literal)!=p["nativeStrategy"].get("warmupBars",384):
            raise ResearchError("Preserve o aquecimento solicitado em nativeStrategy.warmupBars.")
    for literal in re.findall(r"\b(\d+(?:[.,]\d+)?) usdt por (?:backtest|teste)\b",text):
        if float(literal.replace(",","."))!=p["initialCapitalUsdt"]:
            raise ResearchError("Preserve o capital por teste.")
    if re.search(r"\b(?:use|utilize|ative|com|coloque|inclua|incluir|exija) (?:um )?(?:stop loss|take profit|trailing stop|alvo de \d+(?:[.,]\d+)?r)\b",options):
        return "unsupported","O contrato nativo atual aceita saídas por predicado no fechamento ou reversão. Proteções intrabar exigem um contrato de execução compatível."
    return mining.guard(text,p,[])


def valid_model(model,p):
    proof = model["provenance"]
    plan = proof.get("mining",{})
    wire = json.dumps([p["nativeStrategy"],p["exitMode"]],sort_keys=True,allow_nan=False,separators=(",",":"))
    return (model.get("signals")=="AlgoMaker" and model.get("ruleHash")==sha256(wire.encode()).hexdigest()
            and proof.get("exitMode")==p["exitMode"] and plan.get("version")=="parametric@1"
            and plan.get("criteria")==p["mining"] and plan.get("paper")== (p["mining"]["mode"]=="full_mining")
            and proof.get("warmupBars")==p["nativeStrategy"].get("warmupBars",384)
            and proof.get("signalEngine")=="AlgoMaker.compute_indicators + evaluate"
            and set(proof.get("catalog",{}))=={d["code"] for d in p["nativeStrategy"]["indicators"]}
            and all(k in proof["sources"] for k in ("native_signal.py","factory/native_research.py","monitor/native_market.py")))


def expression(node):
    kind = node["kind"]
    if kind in ("and","or"):
        return "(" + (" e " if kind=="and" else " ou ").join(map(expression,node["children"])) + ")"
    if kind=="not":
        return "negação de "+expression(node["child"])
    if kind=="const":
        return str(node["value"])
    if kind in ("series","time","ref"):
        label = node["id"]+"."+node.get("output","value") if kind=="ref" else node["field"]
        return label + (f'[-{node["shift"]}]' if node.get("shift") else "")
    if kind in ("crossover","crossunder","cmp","arith"):
        op = {"crossover":"cruza acima de","crossunder":"cruza abaixo de"}.get(kind,node.get("op"))
        return f'({expression(node["left"])} {op} {expression(node["right"])})'
    return json.dumps(node,sort_keys=True)


def preview(p, model, wallet, end):
    proof = model["provenance"]
    spec = p["nativeStrategy"]
    label = {"entry_long":"Entrada LONG","entry_short":"Entrada SHORT","exit_long":"Saída LONG","exit_short":"Saída SHORT"}
    rules = [f"{title} quando {expression(spec[k])}." for k,title in label.items() if k in spec]
    indicators = []
    for decl in spec["indicators"]:
        params = {f["name"]:f["default"] for f in proof["catalog"][decl["code"]]["params"]}
        params.update(decl.get("params",{}))
        for key in params:
            params[key] = p["strategyParameters"].get(decl["id"]+"."+key,params[key])
        indicators.append(f'{decl["id"]} = {decl["code"]} {json.dumps(params,sort_keys=True)}.')
    dd = "<" if p["drawdownComparison"]=="lt" else "≤"
    cut = date.fromisoformat(end)-timedelta(days=p["oosDays"])
    return " ".join([
        f'Composição nativa · AlgoMaker {model["version"]} · modelo {model["modelsHash"]}.',
        f'Bybit Linear USDT · {", ".join(p.get("symbols") or ["catálogo completo"])} · LAST 15m fechado.',
        *indicators,*rules,
        "Saída por regra, sem reentrada no mesmo candle." if p["exitMode"]==SIGNAL_EXIT else
        "Stop and Reverse com nova admissão após o fechamento confirmado.",
        f'Janela móvel de {proof["warmupBars"]} barras anteriores e a barra de decisão. {p["factoryCpuCores"]} workers.',
        f'Até {proof["mining"]["signalDecisionsPerContract"]} avaliações de sinal por contrato.',
        mining.describe(p,model,end),
        "Janela final reservada e não avaliada." if p["mining"]["mode"]=="robustness" else
        f'Teste de {cut} até {end} exclusivo UTC. PF líquido > {p["minProfitFactorExclusive"]}, DD {dd} {p["maxDrawdownPctInclusive"]}%.',
        f'{p["initialCapitalUsdt"]} USDT por teste a 1× com reinvestimento. Taxa {p["feeBps"]} bps e slippage {p["slippageBps"]} bps por perna, funding Bybit.',
        f'Carteira Paper {wallet}, a mercado 1×, margem por vaga, limite de posições ({p["maxPositions"]}), spread máximo {p["paperExecution"]["maxSpreadBps"]} bps, entrada em {p["entryWindowSeconds"]} s.',
        "Responda confirmo para iniciar esta pesquisa Paper."])
