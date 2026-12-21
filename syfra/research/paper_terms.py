"""Verify explicit simulated execution terms against the profile prepared for the Factory."""

import re
import sqlite3
from decimal import Decimal
from pathlib import Path

from .journal import ResearchError
from .sizing_terms import requested_position_sizing
from .spread_terms import requested_maximum
from .validation import SMA_PRESET, V6_PRESET, amount, plain


AMOUNT = r"[0-9]+(?:[.,][0-9]+)?"
PAPER_CAPITAL = re.compile(
    rf"\b(?:carteira|capital(?: inicial)?) paper(?: (?:bybit|bingx))?\s*(?:de |com |[:=]\s*)?({AMOUNT})\s*usdt\b")
INITIAL_SLOT = re.compile(
    rf"\b(?:({AMOUNT})\s*usdt iniciais por vaga|margem inicial por vaga\s*(?:de |[:=]\s*)?({AMOUNT})\s*usdt)\b")


def wallet_budget(root, wallet, text, answers, profile):
    """Verify explicit Paper capital without changing the ledger or allocating a second pool."""
    message = plain("\n".join([text, *(a["answer"] for a in answers)]))
    amounts = {amount(n, "initialCapitalUsdt") for n in PAPER_CAPITAL.findall(message)}
    slots = {amount(a or b, "initialCapitalUsdt") for a, b in INITIAL_SLOT.findall(message)}
    if not (amounts or slots):
        return
    if not wallet:
        raise ValueError("Selecione a carteira Paper para conferir o capital solicitado.")
    from .alg_runtime import link
    link()
    from monitor.wallets import db_path, wallet_data, WalletError
    try:
        info, _ = wallet_data(db_path(Path(root) / "monitor", wallet), wallet)
        capital = Decimal(info["initialCapitalUsdt"])
    except (OSError, WalletError, sqlite3.Error, ArithmeticError, KeyError, ValueError) as exc:
        raise ValueError("Não foi possível verificar o capital da carteira Paper selecionada.") from exc
    if amounts and amounts != {capital}:
        raise ValueError(f"A carteira Paper selecionada tem capital inicial de {capital} USDT. "
                         "Selecione a carteira com o capital pedido ou ajuste o texto da pesquisa.")
    if slots and (profile.get("paperExecution", {}).get("positionSizing") != "margin_per_slot"
                  or not profile.get("maxPositions") or slots != {capital / profile["maxPositions"]}):
        raise ValueError("A margem inicial por vaga deve corresponder ao capital Paper dividido pelo limite de posições.")
    return capital


REWARD = re.compile(
    rf"\b(?:risco[/ -](?:retorno|beneficio)|risk[/ -]reward|r/?r|alvo|target)"
    rf"(?:\s+(?:fix[oa]|de|em|a|igual))*\s*[:=]?\s*1\s*:\s*({AMOUNT})(?![\w:])|"
    rf"\b(?:alvo|target|take[ -]?profit)(?:\s+(?:fixo|a|de|em))?\s+({AMOUNT})\s*r\b|"
    rf"\b(?:entrada|entry)\s*[+−-]\s*({AMOUNT})\s*[x×*]\s*1\s*r\b"
)
STYLE = (r"(?P<style>chase(?: order)?\s+(?:continu[oa]|unic[oa]|pontual|once|continuous)|"
         r"(?:ordem\s+)?a mercado|market(?: order)?|(?:limit(?:e| order)?\s+)?\(?gtc\)?)")
LEG = r"(?P<leg>entradas?|entry|abertura|saidas?|exit|alvo|take[ -]?profit|fechamento da posicao|stop(?:[ -]?loss)?)"
ORDER_TERMS = (
    re.compile(rf"\b{LEG}\s*(?:(?:use|por|via|com|usando|em|de|do tipo|uma? ordem)\s+|[:=]\s*)*{STYLE}\b"),
    re.compile(rf"\b{STYLE}\s+(?:para|na|no|nas|nos|de|como)\s+(?:[oa]s?\s+)?{LEG}\b"),
)
EDITOR_BOUNDARY = re.compile(
    r"(?im)^\s*(?:configuracao de execucao paper \(substitui escolhas anteriores\):|"
    r"fim da configuracao de execucao paper\.)[ \t]*$"
)


def order_instructions(text, answers):
    for message in [text, *(answer["answer"] for answer in answers)]:
        yield from EDITOR_BOUNDARY.split(plain(message))


def requested_reward(text, answers):
    for message in reversed(list(order_instructions(text, answers))):
        values = {Decimal(raw.replace(",", ".")) for groups in REWARD.findall(message)
                  for raw in groups if raw}
        if len(values) > 1:
            raise ValueError("O múltiplo da relação risco/retorno e as fórmulas devem indicar o mesmo alvo em R.")
        if values:
            return values.pop()
    return None


def explicit_order_modes(text, answers):
    modes = {}
    for message in reversed(list(order_instructions(text, answers))):
        found = {}
        for pattern in ORDER_TERMS:
            for match in pattern.finditer(message):
                role, style = match["leg"], match["style"]
                if role.startswith("stop"):
                    key = "stopMode"
                elif role.startswith(("entr", "abertura")):
                    key = "entryMode"
                else:
                    key = "exitMode"
                if key in modes:
                    continue
                if "chase" in style:
                    mode = "chase_continuous" if "continu" in style else "chase_once"
                else:
                    mode = "limit_gtc" if "gtc" in style else "market"
                if key in found and found[key] != mode:
                    raise ValueError("Escolha um método para cada ordem paper: entrada, realização e stop.")
                found[key] = mode
        modes.update(found)
    return modes


def check_paper_terms(text, answers, profile, leverage):
    """Free-form interpretation can supply methods. Check clear literals before binding the UUID."""
    folded = plain(text)
    replies = [(plain(a["question"]), plain(a["answer"])) for a in answers]
    expected = explicit_order_modes(text, answers)
    spread = requested_maximum(folded, replies, venue="bybit", paper=True)
    if spread is not None:
        expected["maxSpreadBps"] = Decimal(spread)
    if leverage:
        expected["leverage"] = Decimal(leverage["maxLeverage"])
    sizing = requested_position_sizing(INITIAL_SLOT.sub("margem por vaga", folded),
                                       [(q, INITIAL_SLOT.sub("margem por vaga", a)) for q, a in replies])
    if sizing:
        expected["positionSizing"] = sizing
    options = profile.get("paperExecution", {})
    bracket = profile.get("preset") == V6_PRESET and profile.get("sweepExits", "all") in ("3R","all")
    if not bracket and ("stopMode" in expected or options.get("stopMode", "market") != "market") and not profile.get("exitMode"):
        raise ValueError("Para usar um método no stop da carteira Paper, defina o stop no extremo do sweep "
                         "e informe o alvo em R.")
    if (expected or profile.get("exitMode") and profile.get("preset") != SMA_PRESET
            or "riskRewardMultiple" in profile) and not options:
        raise ResearchError("Inclua paperExecution no perfil para enviar os métodos de entrada e saída da carteira paper.")
    for key, value in expected.items():
        actual = options.get(key, "market" if key == "stopMode" else None)
        if isinstance(value, Decimal):
            if type(actual) in (int, float) and Decimal(str(actual)) == value:
                continue
        elif actual == value:
            continue
        raise ResearchError(f"Envie paperExecution.{key}={value} para preservar a execução simulada solicitada.")
    if options.get("positionSizing") == "margin_per_slot" and "maxPositions" not in profile:
        raise ResearchError("Informe maxPositions para dividir a margem paper entre as vagas.")
