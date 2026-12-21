"""Validate the published OCC V1 contract and bind the Paper preview to its receipt."""
import re
from decimal import Decimal
from . import mining
from .entry_terms import requests_live_execution
from .journal import ResearchError
from .position_policy import EXIT, VERSION

PRESET = "open_close_cross_ema_15m@1.0.0"

# A line wrap can occur anywhere in a list. Only list separators carry the
# negation to the next option. A new instruction starts its own scope.
_OPTION = re.compile(
    r"\b(?:piramidagem|atr\d*|t8|t16|3r|tp|sl|take[\s-]+profit|stop[\s-]+loss|saida\s+temporal|sweep)\b"
)
_ITEM = rf"(?:(?:[oa]s?|um|uma)\s+)?(?:{_OPTION.pattern}|indicadores?\s+adicionais|filtros?|prazo)\b"
_OPTIONS = re.compile(
    r"\b(?P<exclude>(?:sem|nenhuma?|dispenso|desativ\w*|deslig\w*|"
    r"nao\s+(?:use|usar|utilize|utilizar|inclua|incluir|ative|habilite|quero))"
    r"(?:\s+(?:usar|utilizar|incluir))?(?:\s*:\s*|\s+))?"
    rf"{_ITEM}(?:(?:\s*[,/]\s*|\s+(?:e|ou|nem)\s+){_ITEM})*"
    r"(?P<off>\s+(?:desativad[oa]s?|desligad[oa]s?)\b)?"
)


def _requested_option(messages):
    for message in messages:
        for group in _OPTIONS.finditer(message):
            if not group["exclude"] and not group["off"]:
                option = _OPTION.search(group[0])
                if option:
                    return " ".join(option[0].split())


def periods(params):
    if not isinstance(params, dict) or set(params) != {"ema_period"}:
        raise ResearchError("OCC EMA V1 aceita apenas o parâmetro ema_period.")
    value = params["ema_period"]
    values = value if isinstance(value, list) else [value]
    if not values or any(type(n) is not int or not 1 <= n <= 2000 for n in values):
        raise ResearchError("Informe períodos EMA inteiros de 1 a 2000.")
    return list(dict.fromkeys(values))


def validate(profile):
    periods(profile.get("strategyParameters"))
    policy = profile.get("paperExecution")
    if (profile.get("timeframe") != "15m" or profile.get("exitMode") != EXIT
            or profile.get("backtestSizing") != "available_equity" or not isinstance(policy, dict)
            or any(policy.get(k) != v for k, v in dict(entryMode="market", exitMode="market", leverage=1,
                                                       positionSizing="margin_per_slot").items())
            or "stopMode" in policy or profile.keys() & {"technicalSearch", "riskRewardMultiple", "sweepExits",
                                                         "requireLeverage10x", "fixedQuoteUsdt"}):
        raise ResearchError("OCC EMA V1 usa LAST 15m, patrimônio disponível e reversão a mercado em Paper 1×.")


def guard(messages, profile):
    text = "\n".join(messages)
    requested = re.search(r"\bocc\b|qi_occ_ema|open_close_cross_ema", text)
    if not requested and profile.get("preset") != PRESET:
        return
    if re.search(r"\b(?:smma|histerese|hysteresis|v2)\b|open_close_cross_smma", text):
        return "unsupported", "OCC SMMA e OCC EMA V2 são estratégias distintas da OCC EMA Original."
    if not requested or profile.get("preset") != PRESET:
        raise ResearchError(f"Use {PRESET} somente para pedidos de OCC EMA V1 da QuantInsight.")
    if requests_live_execution(messages, profile=profile):
        return "unsupported", "OCC EMA V1 está disponível somente em carteira Paper."
    if re.search(r"\b(?:apenas|somente|only) (?:long|short)\b|\b(?:long|short) only\b", text):
        return "unsupported", "OCC EMA V1 exige LONG e SHORT."
    if re.search(r"\b(?:candles?|sinais?|ema|fonte|serie) (?:de |por )?(?:mark|index|indice)\b", text):
        return "unsupported", "A fonte de sinal da OCC EMA V1 é LAST."
    for amount, unit in re.findall(r"\b(\d+)\s*(minutos?|min|m|h|horas?)\b", text):
        if int(amount) != 15 or unit.startswith("h"):
            return "unsupported", "OCC EMA V1 exige candles LAST fechados de 15 minutos."
    option = _requested_option(messages)
    if option:
        return "unsupported", f"“{option}” é incompatível com a OCC EMA V1. A saída ocorre por sinal contrário."
    for match in re.finditer(r"(?<![\d.,])([0-9]+(?:[.,][0-9]+)?)\s*[x×](?!\s*\d)", text):
        if Decimal(match[1].replace(",", ".")) != 1:
            return "unsupported", ("O backtest da OCC V1 usa 1× e não simula liquidação nem margem de manutenção. "
                                   "O contrato Paper da OCC V1 também admite somente 1×.")
    found = []
    for part in re.findall(r"\b(?:emas?|ema_period|periodos? (?:da )?ema)\s*(?:de|=|:)?\s*\[?(\d+(?:\s*(?:,|e|/)\s*\d+)*)", text):
        found.extend(map(int, re.findall(r"\d+", part)))
    if re.search(r"\b121\s*[x×*]\s*6\b", text):
        found = [726 if n == 121 else n for n in found] or [726]
    issue = mining.guard(text,profile,found)
    if issue:
        return issue
    if "mining" not in profile and re.search(r"\bema\s+(?:de\s+)?\d+\s*(?:a|ate|-)\s*\d+", text):
        return "unsupported", "Informe uma lista explícita de períodos EMA, sem intervalos."
    expected = list(dict.fromkeys(found)) or [726]
    if "mining" not in profile and periods(profile["strategyParameters"]) != expected:
        raise ResearchError(f"Preserve os períodos EMA solicitados em ema_period {expected}.")
    for key, pattern in {
        "oosDays": r"(\d+)\s+dias\b[^.\n]*\s+fora\s+da\s+amostra",
        "initialCapitalUsdt": r"([\d.,]+)\s*usdt por backtest",
        "factoryCpuCores": r"(\d+|dois|quatro)\s+workers?\b",
        "feeBps": r"taxas?(?: de)?\s+([\d.,]+)\s*bps",
        "slippageBps": r"slippage(?: de)?\s+([\d.,]+)\s*bps",
    }.items():
        for literal in re.findall(pattern, text):
            number = {"dois": "2", "quatro": "4"}.get(literal, literal)
            if Decimal(number.replace(",", ".")) != Decimal(str(profile[key])):
                raise ResearchError(f"Preserve o valor solicitado de {key} no perfil OCC.")


def valid_model(model, profile):
    proof = model.get("provenance")
    values = periods(profile["strategyParameters"])
    if not isinstance(proof,dict):
        return False
    if "mining" in profile:
        plan = proof.get("mining") or {}
        if (plan.get("version")!="parametric@1" or plan.get("criteria")!=profile["mining"]
                or plan.get("grid")!=[{"ema_period":n} for n in values]
                or proof.get("grid")!="Factory.canonical_grid"
                or proof.get("selection")!=("frozen_per_contract" if profile["mining"]["mode"]=="full_mining" else "diagnostic_only")):
            return False
    elif proof.get("grid")!="worker.explicit_periods" or proof.get("selection")!="first_requested_period_only":
        return False
    return (isinstance(proof, dict) and proof.get("indicator") == "QI_OCC_EMA"
            and proof.get("signalEngine") == "AlgoMaker.compute_indicators" and model.get("version") == "0.0.219"
            and proof.get("periods") == values
            and proof.get("simulator") == "Factory" and proof.get("accounting") == "stop_and_reverse@1.0.0"
            and proof.get("metrics") == "Factory.ledger.campaign_screen"
            and all(isinstance(proof.get(k), dict) and proof[k] for k in ("sources", "paths", "dependencies"))
            and "plotly" in proof["dependencies"] and proof.get("warmupBars") == 5 * max(values))


def preview(p, model, wallet, end):
    values = periods(p["strategyParameters"])
    warm = model["provenance"]["warmupBars"]
    dd = "<" if p["drawdownComparison"] == "lt" else "≤"
    selection = (mining.describe(p,model,end) if "mining" in p else f"Somente EMA {values[0]} pode ir à carteira Paper {wallet}. ")
    paper_label = f"Carteira Paper {wallet}" if "mining" in p else "Paper"
    return (f"OCC EMA V1 · {VERSION} · modelo {model['modelsHash']} · AlgoMaker {model['version']} · QI_OCC_EMA · Bybit Linear USDT · LAST 15m fechado. "
            f"{', '.join(p.get('symbols') or ['Catálogo completo'])}. EMA {values} sobre abertura e fechamento. "
            f"{selection}LONG e SHORT com Stop and Reverse "
            f"sem piramidagem, prazo, TP ou SL. Factory com {p['factoryCpuCores']} workers. "
            f"{warm} candles de aquecimento + {p['oosDays']} dias UTC fora da amostra até {end} exclusivo. "
            f"{p['initialCapitalUsdt']} USDT por teste a 1×, patrimônio disponível após custos. "
            f"Taxa {p['feeBps']} bps e slippage {p['slippageBps']} bps por perna, funding Bybit. "
            f"PF líquido > {p['minProfitFactorExclusive']} e DD {dd} {p['maxDrawdownPctInclusive']}%. "
            f"{paper_label} a mercado 1×, margem por vaga, até {p['maxPositions']} posições, "
            f"spread até {p['paperExecution']['maxSpreadBps']} bps e entrada em {p['entryWindowSeconds']} s. "
            "A entrada oposta exige fechamento confirmado e nova admissão. "
            "Responda confirmo para iniciar esta pesquisa Paper.")
