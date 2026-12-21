"""Bind explicit Monitor margin sizing independently of backtest order size."""

import re
from decimal import Decimal
from fractions import Fraction

from execution.store import ExecutionError, fixed_slot_margin
from .roi_terms import sizing_clause


QUESTION = ("Como dimensionar as entradas do Monitor? Escolha “margem por vaga” para dividir "
            "toda a margem dedicada igualmente pelo limite de posições e aplicar a alavancagem "
            "de cada contrato, ou “nominal” para manter o limite por ordem em USDT.")
QUESTION_MARKER = "como dimensionar as entradas do monitor"
BINGX_QUESTION = ("Como dimensionar as entradas do Monitor? Informe a margem fixa em USDT por posição e "
                  "o máximo de posições, ou escolha “margem por vaga” para dividir a margem dedicada "
                  "em parcelas iguais ou “nominal” para manter o limite por ordem.")
DIVIDE = re.compile(r"\b(?:divid\w*|divisao|distribu\w*|repart\w*|ratei\w*|fracion\w*|split|divide)\b")
MARGIN = re.compile(r"\b(?:margem|margin)\b")
MONITOR_BUDGET = re.compile(r"\b(?:monitor|dedicad[ao]|reservad[ao]|alocad[ao])\b")
SLOTS = re.compile(r"\b(?:posic(?:ao|oes)|vagas?|slots?|positions?|entradas?|ordem|ordens|parcelas iguais)\b")
MARGIN_MODE = re.compile(r"\b(?:margem por vaga|margin per slot)\b")
NOMINAL = re.compile(r"\b(?:nominal (?:fixo|por|de)|(?:dimensionamento|limite) nominal|notional per|valor fixo por)\b")
# Discard only a directly refused method, never a later affirmative instruction.
REFUSED_NOMINAL = re.compile(
    r"\b(?:nao\s+(?:use|usar|utilize|utilizar|adote|aplique|quero)|sem)\s+"
    r"(?:(?:um|o)\s+)?(?:valor\s+)?nominal\s+fixo\b"
)
EQUAL_PARTS = re.compile(r"\b(?:em|entre)\s+(?P<value>\d+)\s+parcelas\s+iguais\b")
SLOT_EQUIVALENCE = re.compile(
    r"\b(?:uma|1)\s+parcela(?:\s+de\s+margem)?\s+por\s+(?:posicao|vaga)\s*,?\s+"
    r"equivalente\s+a\s+(\d+(?:[.,]\d+)?)\s*%\s+da\s+margem\s+(?:total\s+)?dedicada\s+ao\s+monitor\b"
)
NO_REALLOCATION = re.compile(
    r"\s*nao\s+redistribua\s+a\s+margem\s+das\s+vagas\s+(?:desocupadas|livres)"
    r"\s+entre\s+as\s+posicoes\s+(?:existentes|abertas)\s*"
)
MARGIN_SHARE = re.compile(
    r"(?<![\w.,/])(?P<numerator>[-+−]?\d+)\s*/\s*(?P<value>[-+−]?\d+)\s+da\s+margem\b"
)
UNCERTAIN = re.compile(r"\b(?:nao|nunca|sem|exceto|talvez|evite|ignore|ignorar|se|caso|exemplo|"
                       r"poderia|posso|considere|desativ\w*|dispens\w*|ou|"
                       r"hipoteticamente|metade|terco|quarto|parcela|parte|fracao|restante|remanescente|"
                       r"desigual\w*|ponderad\w*|proporcional\w*|apenas uma fracao|do not|without|half)\b")
REMAINING_BALANCE = re.compile(r"\b(?:a cada (?:nova )?(?:entrada|ordem|posicao)|"
                               r"(?:apos|depois de) cada|em tempo real|naquele momento|no momento)\b")
FIXED_AMOUNT = re.compile(r"\b(?:\d[\d.,]*\s*(?:de\s+)?usdt|usdt\s*\d)\b")
PER_SLOT = re.compile(r"\b(?:por|em|para)\s+(?:cada\s+)?(?:entrada|ordem|posicao|vaga)\b"
                      r"|\b(?:cada|por)\s+(?:posicao|vaga|entrada|ordem)\b")
PERCENT = re.compile(r"([-+−]?\d+(?:[.,]\d+)?)\s*(?:%|por cento\b|percent\b)")
CLAUSES = re.compile(r"[;\n]|\.(?!\d)")
OTHER_SCOPE = re.compile(r"\b(?:manual|backtest|simulacao|simule|simular)\b")
MARGIN_VALUE = r"(?<![\w.,+−-])(?P<amount>[+−-]?\d+(?:[.,]\d+)?)\s*(?:de\s+)?usdt\b"
MARGIN_UNIT = r"(?:margem(?:\s+fixa)?|(?:fixed\s+)?margin)"
SLOT = r"(?:entrada|ordem|posicao|vaga|slot|position|order|entry)"
EACH_SLOT = (rf"(?:(?:por|em|para|de)\s+(?:cada\s+)?{SLOT}|per\s+{SLOT}|"
             rf"(?:cada|each)(?:\s+{SLOT}|(?=\s*(?:[,.;!?]|$))))")
FIXED_MARGIN = (
    re.compile(rf"{MARGIN_VALUE}\s+(?:(?:de|of)\s+)?{MARGIN_UNIT}\s+{EACH_SLOT}\b"),
    re.compile(rf"\b{MARGIN_UNIT}\s*(?:(?:de|of|em)\s+|[:=]\s*)?{MARGIN_VALUE}\s+{EACH_SLOT}\b"),
    re.compile(rf"\b{MARGIN_UNIT}\s+{EACH_SLOT}\b\s*(?:(?:de|of|em)\s+|[:=]\s*)?{MARGIN_VALUE}"),
)
SLOT_VALUE = re.compile(rf"{MARGIN_VALUE}\s+{EACH_SLOT}\b")


def sizing_clauses(message):
    # A line wrap after "no máximo," must keep the fraction with its position.
    message = re.sub(r"(?<=,)[ \t]*\n\s*(?=\d+\s*/)", " ", message)
    message = re.sub(r"(?<=parcelas)[ \t]*\n[ \t]*(?=iguais\b)", " ", message)
    message = re.sub(r"(?<=,)[ \t]*\n[ \t]*(?=equivalente a\b)", " ", message)
    message = re.sub(r"\b(desocupadas|livres)[ \t]*\n[ \t]*(?=entre as posicoes\b)", r"\1 ", message)
    return [sizing_clause(part) for part in CLAUSES.split(REFUSED_NOMINAL.sub("", message))]


def fixed_margin_text(amount):
    value = format(amount, "f")
    return value.rstrip("0").rstrip(".") if "." in value else value


def equal_budget(text):
    totals = re.findall(r"\bdedique\s+" + MARGIN_VALUE + r"\s+de\s+margem\s+total\s+ao\s+monitor\b", text)
    if not totals:
        return None
    values = {Decimal(v.replace(",", ".").replace("−", "-")) for v in totals}
    if len(values) != 1 or min(values) <= 0:
        raise ValueError(QUESTION)
    return values.pop()


def requested_fixed_margin(text, answers):
    """Return explicitly fixed USDT per slot. Ambiguous amounts or sizing directives raise ValueError."""
    clarification = next((answer for question, answer in reversed(answers) if QUESTION_MARKER in question), None)
    messages = [clarification] if clarification is not None else [text, *(answer for _, answer in answers)]
    clauses = [clause for message in messages for clause in sizing_clauses(message)]
    amounts, unqualified = set(), set()
    for clause in clauses:
        scope = OTHER_SCOPE.search(clause)
        if scope and not re.search(r"\blive\b", clause):
            continue
        fixed = {Decimal(m["amount"].replace(",", ".").replace("−", "-"))
                 for pattern in FIXED_MARGIN for m in pattern.finditer(clause)}
        if fixed and (scope or "?" in clause or UNCERTAIN.search(re.sub(r"\bou seja\b", "", clause))):
            raise ValueError(QUESTION)
        amounts.update(fixed)
        unqualified.update(Decimal(m["amount"].replace(",", ".").replace("−", "-"))
                           for m in SLOT_VALUE.finditer(clause))
    if not amounts:
        return None
    # An explicit total, an equal partition and an identical per-slot cap can
    # describe a single allocation. Recheck every number before accepting it.
    budget = equal_budget(text)
    shares = {int(m["value"]) for m in EQUAL_PARTS.finditer(text)}
    if budget and len(shares) == 1 and len(amounts | unqualified) == 1:
        slots, cap = next(iter(shares)), next(iter(amounts))
        if slots * cap != budget:
            raise ValueError(QUESTION)
        for value in re.findall(r"equivalentes?\s+a\s+(\d+(?:[.,]\d+)?)\s*%\s+da\s+margem", text):
            if Decimal(value.replace(",", ".")) * slots != 100:
                raise ValueError(QUESTION)
        clauses = [EQUAL_PARTS.sub("", clause) if DIVIDE.search(clause) and not UNCERTAIN.search(clause)
                   else clause for clause in clauses]
    if len(amounts | unqualified) != 1 or any(
        NOMINAL.search(clause) or MARGIN_SHARE.search(clause) or
        (MARGIN.search(clause) and (EQUAL_PARTS.search(clause) or (DIVIDE.search(clause) and SLOTS.search(clause))))
        for clause in clauses if not OTHER_SCOPE.search(clause)
    ):
        raise ValueError(QUESTION)
    amount = amounts.pop()
    try:
        fixed_slot_margin(fixed_margin_text(amount))
    except ExecutionError:
        raise ValueError(QUESTION) from None
    return amount


def requested_sizing_terms(text, answers, *, allow_fixed_margin=False):
    """Return the sizing mode and the optional fixed margin in USDT per slot."""
    try:
        fixed = requested_fixed_margin(text, answers) if allow_fixed_margin else None
        if fixed is not None:
            return "margin_per_slot", fixed
        return requested_position_sizing(text, answers), None
    except ValueError:
        raise ValueError(BINGX_QUESTION if allow_fixed_margin else QUESTION) from None


def requested_position_sizing(text, answers):
    """Inputs are accent-folded. A sizing clarification supersedes the original choice."""
    clarification = next((answer for question, answer in reversed(answers) if QUESTION_MARKER in question), None)
    if clarification is not None:
        if clarification.strip(" .") == "nominal":
            return None
        text, answers = clarification, []
    split_margin = nominal = margin_directive = previous_margin = False
    equal_shares = set()
    for clause in sizing_clauses("\n".join([text, *(answer for _, answer in answers)])):
        if split_margin and NO_REALLOCATION.fullmatch(clause):
            continue
        if MARGIN.search(clause) and not OTHER_SCOPE.search(clause):
            equal_shares.update(int(m["value"]) for m in EQUAL_PARTS.finditer(clause))
            share = SLOT_EQUIVALENCE.search(clause)
            if share:
                # A redundant percentage may only restate one exact slot of the declared budget.
                if len(equal_shares) != 1 or Fraction(share[1].replace(",", ".")) * next(iter(equal_shares)) != 100:
                    raise ValueError(QUESTION)
                clause = clause[:share.start()] + "margem por posicao" + clause[share.end():]
        # One equal share per position is the existing margin-per-slot operation.
        clause = re.sub(r"\bou seja\b", "", clause)
        clause = re.sub(r"\bpositionsizing\s*[:=]\s*margin_per_slot\b", "margem por vaga", clause)
        clause = re.sub(r"\b(?:uma|1) parcela por (?:posicao|vaga)\b", "uma vaga por posicao", clause)
        # Keep the margin scope. An equal division still has to be specified.
        clause = re.sub(r"\b(?:uma|1)\s+parcela\s+de\s+margem\s+por\s+(posicao|vaga)\b",
                        r"margem por \1", clause)
        if not clause.strip():
            continue
        if OTHER_SCOPE.search(clause):
            if re.search(r"\blive\b", clause) and MARGIN.search(clause) and DIVIDE.search(clause):
                raise ValueError(QUESTION)
            previous_margin = False
            continue
        nominal |= bool(NOMINAL.search(clause) or (FIXED_AMOUNT.search(clause) and PER_SLOT.search(clause)))
        divide, slots = DIVIDE.search(clause), SLOTS.search(clause)
        shares = list(MARGIN_SHARE.finditer(clause))
        # A fraction of the *total* budget must never be treated as a per-position limit.
        if shares and (not PER_SLOT.search(clause) or any(
                m["numerator"] != "1" or not re.fullmatch(r"[1-9]\d*", m["value"]) for m in shares)):
            raise ValueError(QUESTION)
        divided_slots = (divide and slots) or EQUAL_PARTS.search(clause)
        margin = MARGIN.search(clause)
        margin_reference = (margin or (previous_margin and divided_slots) or
                            (margin_directive and re.search(r"\b(?:dela|desse saldo|desse valor|do saldo|por vaga)\b", clause)))
        previous_margin = bool(margin and MONITOR_BUDGET.search(clause))
        if not margin_reference:
            continue
        per_slot = MARGIN_MODE.search(clause) or bool(shares)
        has_percentage = bool(re.search(r"%|\b(?:por cento|percent)\b", clause))
        if not (divide or divided_slots or per_slot or slots or margin_directive or
                (previous_margin and (has_percentage or FIXED_AMOUNT.search(clause) or UNCERTAIN.search(clause)
                                      or REMAINING_BALANCE.search(clause)))):
            continue
        margin_directive = True
        fractions = PERCENT.findall(clause)
        if ("?" in clause or UNCERTAIN.search(clause) or FIXED_AMOUNT.search(clause)
                or ("disponivel" in clause and (not MONITOR_BUDGET.search(clause) or REMAINING_BALANCE.search(clause)))
                or re.search(r"\b(?:por cento|percent)\b", PERCENT.sub("", clause).replace("cem por cento", ""))
                or any(Decimal(p.replace(",", ".").replace("−", "-")) != 100 for p in fractions)):
            raise ValueError(QUESTION)
        if per_slot or divided_slots:
            split_margin = True
    if (margin_directive or clarification is not None) and (not split_margin or nominal):
        raise ValueError(QUESTION)
    return "margin_per_slot" if split_margin else None
