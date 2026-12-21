"""Extract explicit live order instructions separately from the strategy model."""

import re
from decimal import Decimal


QUESTION = ("Como o Monitor deve entrar? Escolha “A mercado”, “Limite IOC” ou, na BingX, "
            "“Limite GTC”, “Limite FOK” ou “GTC passiva com Chase” (compra 0,20% abaixo do bid, venda 0,20% acima do ask).")
BYBIT_QUESTION = "Como o Monitor deve entrar na Bybit? Escolha “A mercado” ou “Limite IOC”."
EXIT_QUESTION = ("Como executar o alvo de 3R na BingX? Escolha “GTC com Chase contínuo” ou "
                 "“limite fixo”. O stop no extremo do candle dispara a mercado.")
MARKET = re.compile(r"\b(?:a mercado|market (?:orders?|entry|entries)|(?:ordem|ordens|entradas?) market(?! structure))\b")
ENTRY = re.compile(r"\b(?:entradas?|entrar?|entre|abra|abrir|aberturas?|open|entry|entries)\b")
MARKET_ORDERS = re.compile(r"\b(?:use|usar|utilize|envie|enviar|execute)\s+(?:as?\s+)?(?:ordem|ordens)\s+a mercado\b")
EXIT = re.compile(r"\b(?:saidas?|feche|fechar|fechamento (?:de |da |das )?posic\w*|close|exits?|take[ -]?profit|alvo|tp|stop(?: loss)?)\b")
STYLE = re.compile(r"\b(?:chase|gtc)\b")
NON_DIRECTIVE = re.compile(
    r"\b(?:desativ\w*|desabilit\w*|deslig\w*|ignor\w*|evit\w*|remov\w*|dispens\w*|"
    r"suspend\w*|considere|considerar|explique|explicar|entender|mencione|opcional|"
    r"talvez|possivel|se|disable|without|never|not)\b"
)

# Only a refusal attached to this particular destination can exclude it. A later
# affirmative instruction, even on the same line, still has to be checked.
LIVE_EXECUTION = re.compile(
    r"\b(?P<refused>(?:sem|(?:nao|nunca)\s+(?:use|usar|utilize|utilizar|opere|operar|"
    r"execute|executar|envie|enviar|ative|habilite|quero))\s+"
    r"(?:(?:[ao]s?|uma?|em|n[ao]s?|para|via)\s+)?)?"
    r"(?:(?:(?:contas?|modo|execucao)\s+)?live|conta\s+real|contas\s+reais|"
    r"ordem\s+real|ordens\s+reais|dinheiro\s+real|ao\s+vivo|(?:contas?\s+(?:da\s+)?)?bingx)\b"
)


def requests_live_execution(messages, *, profile=None):
    """Check folded instructions individually. Destination binding remains mandatory."""
    universe = (profile or {}).get("stockUniverse") or {}
    # In a locally resolved Paper selection the venue also names the source of prices.
    # Explicit account instructions and every other Live marker still apply.
    native_paper = (universe.get("mode") == "paper" and
                    "bingx" in (universe.get("source"), universe.get("destination")))
    return any(not match["refused"] and not (native_paper and match[0] == "bingx")
               for message in messages for match in LIVE_EXECUTION.finditer(message))


def clauses(text):
    # Split paired directives (entry and exit) without splitting 0.20% or "GTC e Chase".
    return re.split(
        r"[;\n]|(?<!\d)\.|\.(?!\d)|(?:,\s*|\s+(?:e|and)\s+)"
        r"(?=(?:(?:use|usar|utilize|utilizar)\s+)?(?:[oa]s?\s+)?"
        r"(?:saidas?|entradas?|exits?|entries|fechamento|alvo|take[ -]?profit|tp|stop|"
        r"(?:(?:gtc (?:com |\+ )?|com )?chase (?:continuo )?(?:no alvo|no take[ -]?profit)))\b)",
        text,
    )


def requested_exit_mode(text, answers, *, bingx_bracket=False):
    for question, answer in reversed(answers):
        if "como executar o alvo de 3r" in question:
            if answer.strip(" .") == "limite fixo":
                return None
            if answer.strip(" .") == "gtc com chase continuo":
                return "gtc_chase"
            raise ValueError(EXIT_QUESTION)
    modes = set()
    for clause in clauses("\n".join([text, *(a for _, a in answers)])):
        if not EXIT.search(clause) or re.search(r"\b(?:manual|backtest)\b", clause):
            continue
        if re.search(r"\b(?:alvo|take[ -]?profit|tp)(?: (?:de |a )?3\s*r)? a mercado\b", clause):
            modes.add("market_target")
        if "chase" not in clause and re.search(r"\b(?:limite|gtc) fix[oa]\b", clause):
            modes.add("fixed")
            continue
        if not STYLE.search(clause):
            continue
        if (ENTRY.search(clause) or "chase" not in clause
                or ("gtc" not in clause and not re.search(r"\b(?:alvo|take[ -]?profit|tp)\b", clause))
                or "?" in clause or NON_DIRECTIVE.search(clause)
                or re.search(r"\b(?:sem|nao|nunca|unico|uma vez|unica vez|pontual|stop|ioc|mercado|market|ou|or)\b", clause)):
            raise ValueError(EXIT_QUESTION)
        modes.add("gtc_chase")
    if len(modes) > 1 or (bingx_bracket and "market_target" in modes):
        raise ValueError(EXIT_QUESTION)
    return "gtc_chase" if "gtc_chase" in modes else None


def requested_entry_mode(text, answers):
    for question, answer in reversed(answers):
        if "como o monitor deve entrar" in question:
            normalized = answer.strip(" .")
            if normalized in ("ioc", "limite ioc", "limit ioc"):
                return None
            if normalized in ("a mercado", "mercado", "market", "market order"):
                return "market"
            if "bybit" in question:
                raise ValueError(BYBIT_QUESTION)
            if normalized in ("gtc", "limit gtc", "limite gtc"):
                return "limit_gtc"
            if normalized in ("fok", "limit fok", "limite fok"):
                return "fok"
            if STYLE.search(answer):
                return requested_chase_mode(answer, [])
            raise ValueError(QUESTION)
    answers = [(q, a) for q, a in answers if "como executar o alvo de 3r" not in q]
    market = False
    ioc = False
    limits = set()
    for clause in clauses("\n".join([text, *(a for _, a in answers)])):
        if re.search(r"\b(?:manual|backtest|simule|simular)\b", clause):
            continue
        if not EXIT.search(clause) and "chase" not in clause and re.search(r"\b(?:gtc|fok)\b", clause):
            if (not ENTRY.search(clause) or "?" in clause or NON_DIRECTIVE.search(clause)
                    or re.search(r"\b(?:sem|nao|nunca|passiv\w*|ou|or|market|mercado)\b", clause)):
                raise ValueError(QUESTION)
            limits.update(re.findall(r"\b(?:gtc|fok)\b", clause))
        if not EXIT.search(clause) and re.search(r"\bioc\b", clause):
            ioc = True
        if not MARKET.search(clause):
            continue
        if not ENTRY.search(clause) and (EXIT.search(clause) or not MARKET_ORDERS.search(clause)):
            continue
        if EXIT.search(clause) or "?" in clause or NON_DIRECTIVE.search(clause) or re.search(r"\b(?:sem|nao|nunca)\b", clause):
            raise ValueError(QUESTION)
        market = True
    chase = requested_chase_mode(text, answers)
    if len(limits) + int(bool(chase)) + int(market) + int(ioc) > 1:
        raise ValueError(QUESTION)
    if limits:
        return "fok" if "fok" in limits else "limit_gtc"
    return "market" if market else chase


def requested_chase_mode(text, answers):
    for _, answer in reversed(answers):
        if STYLE.search(answer):
            text += "\n" + answer
    if not STYLE.search(text):
        return None
    modes = set()
    for clause in clauses(text):
        if EXIT.search(clause) and not ENTRY.search(clause):
            continue
        if not STYLE.search(clause):
            if re.search(r"\bioc\b", clause) and "slippage" not in clause:
                modes.add("ioc")
            continue
        if "chase" not in clause and ENTRY.search(clause) and "gtc" in clause:
            continue
        if re.search(r"\bmanual\b", clause):
            continue
        if re.search(r"\b(?:sem|nao|nunca)\b", clause):
            if re.search(r"\b(?:sem|nao (?:use|usar|utilize|ativar?)) (?:o )?chase\b", clause) and "gtc" not in clause:
                modes.add("ioc")
                continue
            raise ValueError(QUESTION)
        if ("chase" not in clause or "gtc" not in clause or "passiv" not in clause or "?" in clause
                or NON_DIRECTIVE.search(clause)
                or re.search(r"\b(?:ioc|saida|fechamento da posicao)\b", clause)):
            raise ValueError(QUESTION)
        percents = re.findall(r"(?<![\w.,])([0-9]+(?:[.,][0-9]+)?)\s*%", clause)
        if any(Decimal(p.replace(",", ".")) != Decimal("0.20") for p in percents):
            raise ValueError(QUESTION)
        if re.search(r"\bcompra\b(?:(?!\bvenda\b).)*?\bacima\b|\bvenda\b(?:(?!\bcompra\b).)*?\babaixo\b", clause):
            raise ValueError(QUESTION)
        modes.add("passive_gtc_chase")
    if len(modes) > 1:
        raise ValueError(QUESTION)
    return "passive_gtc_chase" if "passive_gtc_chase" in modes else None
