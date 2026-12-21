"""Read a venue's live entry spread independently of the costs of the native backtest."""

import re
from decimal import Decimal


RATE = re.compile(r"(?<![\w.,+-])([0-9]+(?:[.,][0-9]+)?)\s*(?:bps?\b|pontos?[- ]base\b)")
MAXIMUM = re.compile(r"\b(?:maxim[oa]|max|teto|limite|ate)\b|<=|≤")
BLOCK = re.compile(r"\b(?:acima|superior|exced\w*)\b")
OTHER_COST = re.compile(r"\b(?:slippage|funding|basis|desvio|diferenca|taxas?|entre (?:as )?corretoras|entre (?:os )?mercados)\b")
ADVISORY = re.compile(
    r"\b(?:(?:apenas|somente) (?:registr\w*|avis\w*|alert\w*)|informativ\w*|sem (?:teto|limite|bloqueio)"
    r"|nao (?:deve )?bloque\w*|(?:avis\w*|alert\w*) (?:se|quando|acima))\b"
)
QUESTIONS = {
    "bingx": "Qual spread máximo do livro da BingX (em bps) deve bloquear novas entradas? Para apenas registrar, responda “apenas registrar”.",
    "bybit": "Qual spread máximo do livro da Bybit (em bps) deve valer para as entradas do Monitor? Para usar o valor do preset, responda “padrão”.",
}
VENUES = re.compile(r"\b(bybit|bingx)\b")
OTHER_SCOPE = re.compile(r"\b(?:manual|manuais|backtests?|teste (?:fora|dentro) da amostra)\b")
EXIT = re.compile(r"\b(?:saidas?|encerramentos?|fechamento (?:da|de|das) posic\w*)\b")
CLAUSES = re.compile(r"[;!?\n]|\.(?!\d)|,\s+(?=(?:use|utilize|aplique|considere|spread|slippage|funding|taxas?)\b)")
BOOK = re.compile(r"\b(?:livro|book|bid/ask)\b")
SHORT_LIMIT = re.compile(r"\s*(?:(?:use|prefiro|quero)\s+)?(?:(?:ate|teto de|maximo de)\s+)?"
                         r"(?P<rate>[0-9]+(?:[.,][0-9]+)?)(?:\s*(?:bps?|pontos?[- ]base))?"
                         r"(?:\s+(?:n[ao]|pel[ao])\s+(?:bybit|bingx))?\s*")


def requested_maximum(text, answers=(), *, venue="bingx", paper=False):
    """Return a canonical decimal string. A later answer can resolve a conflicting request."""
    clarify = QUESTIONS[venue]
    messages = [(False, text), *(("spread" in question, answer) for question, answer in answers)]
    for answering, message in reversed(messages):
        if answering and message.strip(" .") in ("padrao", "usar o padrao", "usar o preset"):
            return None
        values = set()
        for clause in CLAUSES.split(message):
            rates = RATE.findall(clause)
            maximum = MAXIMUM.search(clause)
            other_cost = OTHER_COST.search(clause)
            short = SHORT_LIMIT.fullmatch(clause) if answering else None
            advisory_reply = answering and re.fullmatch(r"\s*(?:(?:apenas|somente) registrar|informativo)\s*", clause)
            if ("spread" not in clause and not (rates and maximum and BOOK.search(clause) and not other_cost)
                    and not short and not advisory_reply):
                continue
            if OTHER_SCOPE.search(clause):
                if re.search(r"\bmonitor\b", clause):
                    raise ValueError(clarify)
                continue
            informational = ADVISORY.search(clause)
            if other_cost:
                if informational and not (maximum and rates):
                    continue
                raise ValueError(clarify)
            named = set(VENUES.findall(clause))
            if named and named != {venue}:
                raise ValueError("O livro indicado no texto difere da execução selecionada. " + clarify)
            if EXIT.search(clause):
                if informational or "sem filtro" in clause:
                    continue
                raise ValueError(clarify)
            if informational:
                if venue == "bybit" or maximum and rates:
                    raise ValueError(clarify)
                values.add(None)
                continue
            if not (answering or maximum or BLOCK.search(clause)):
                if rates:
                    # "Considere 20 bps de spread" supplies a ceiling for Bybit entries.
                    if venue != "bybit" or not re.search(
                        r"\b(?:considere|considerar|use|usar|utilize|aplique)\b", clause
                    ):
                        raise ValueError(clarify)
                else:
                    continue
            if short and not rates:
                rates = [short["rate"]]
            if not rates or re.search(r"\b(?:nao|sem)\b", clause) and not re.search(r"nao (?:abra|entre|envi\w*)", clause):
                raise ValueError(clarify)
            for raw in rates:
                value = Decimal(raw.replace(",", "."))
                if not paper and value >= 10_000:
                    raise ValueError(clarify)
                fixed = format(value, "f")
                values.add(fixed.rstrip("0").rstrip(".") if "." in fixed else fixed)
        if len(values) > 1:
            raise ValueError(clarify)
        if values:
            return values.pop()
    return None
