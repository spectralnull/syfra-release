"""Validate the worker manifest and preserve explicit numeric semantics across interpretation."""

import re
import unicodedata
from decimal import Decimal

from . import backtest_leverage, composition, occ, position_policy, whatif_terms
from .journal import ResearchError
from .sizing_terms import EQUAL_PARTS, MARGIN, MARGIN_SHARE, OTHER_SCOPE, sizing_clauses
from .mss import PRESET as MSS_PRESET, is_mss

V6_PRESET = "zustmme.bybit.pivot_sweep.v6"
SMA_PRESET = "sma_crossover_long_rsima@1.0.0"
SMA_EXIT_MODE = "sma_atr_delayed_v1"


def check_profile(profile, explicit, manifest):
    spec = manifest["profileSchema"]
    fields = spec["properties"]
    required = set(spec.get("required", fields))
    if not isinstance(profile, dict) or not required <= profile.keys() <= fields.keys():
        raise ResearchError("O perfil não corresponde ao manifesto do Factory.")
    composition.validate(profile,manifest)
    from . import stock_universe
    from . import stock_mixed
    if (profile.get("symbolUniverse") in (*stock_universe.ASSETS, stock_mixed.MIXED)) != ("stockUniverse" in profile):
        raise ResearchError("A classe de ações exige uma seleção local vinculada ao catálogo.")
    try:
        backtest_leverage.validate(profile)
        if "stockUniverse" in profile:
            universe = stock_universe.validate(profile["stockUniverse"])
            if (profile["symbolUniverse"] != stock_mixed.profile_class(universe)
                    or "crypto" in universe and manifest["stockUniverse"]["sources"]["bybit"].get("mixedPaper") != stock_mixed.MIXED
                    or profile.get("venue") != universe["source"] + "_linear"
                    or not manifest["stockUniverse"]["sources"][universe["source"]]["factory"]):
                raise ValueError("A classe ou a fonte diverge do catálogo nativo do Factory.")
            if (universe["source"] == "bingx" and profile.get("preset") not in
                    manifest["stockUniverse"]["sources"]["bingx"]["strategies"]):
                raise ValueError("O produtor não publica um contrato nativo de LAST 15m na BingX.")
            if ("symbols" in profile or profile.get("timeframe", "15m") != "15m"
                    or profile.get("preset") not in manifest["stockUniverse"]["strategies"]):
                raise ValueError("O produtor precisa declarar suporte a LAST 15m e usar a seleção de ações.")
        elif profile.get("venue") == "bingx_linear":
            raise ValueError("Fonte BingX exige uma seleção TradFi local.")
    except ValueError as exc:
        raise ResearchError(str(exc)) from exc
    if position_policy.selected(profile):
        position_policy.validate(profile)
    if profile.get("preset") == occ.PRESET:
        occ.validate(profile)
    if "backtestSizing" in profile and not is_mss(profile):
        if (profile["backtestSizing"] != "available_equity"
                or manifest.get("positionSizingVersion") != 1):
            raise ResearchError("O Factory precisa publicar available_equity para este preset.")
        if "fixedQuoteUsdt" in profile:
            raise ResearchError("Escolha patrimônio disponível ou nominal fixo no backtest.")
    if not isinstance(explicit, list) or any(not isinstance(k, str) or k not in profile for k in explicit):
        raise ResearchError("Origem dos parâmetros de pesquisa inválida.")
    for field, value in profile.items():
        rule = fields[field]
        if "const" in rule:
            if type(value) is not type(rule["const"]) or value != rule["const"]:
                raise ResearchError(f"Valor inválido para {field}.")
        elif "enum" in rule:
            if not any(type(value) is type(choice) and value == choice for choice in rule["enum"]):
                raise ResearchError(f"Valor inválido para {field}.")
        elif rule["type"] == "array":
            if (not isinstance(value, list) or not rule.get("minItems", 0) <= len(value) <= rule["maxItems"]
                    or any(not isinstance(item, str) or not re.fullmatch(rule["items"]["pattern"], item)
                           for item in value) or len(set(value)) != len(value)):
                raise ResearchError(f"Lista inválida para {field}.")
        elif rule["type"] == "object":
            # The Factory compiles the contents of the search plan in its own runtime.
            if not isinstance(value, dict):
                raise ResearchError(f"{field} exige um objeto.")
        elif rule["type"] == "boolean":
            if type(value) is not bool:
                raise ResearchError(f"{field} exige um booleano.")
        else:
            if type(value) not in (int, float) or (rule["type"] == "integer" and type(value) is not int):
                raise ResearchError(f"{field} exige um número válido.")
            n = Decimal(str(value))
            if (
                not n.is_finite()
                or ("minimum" in rule and n < Decimal(str(rule["minimum"])))
                or ("exclusiveMinimum" in rule and n <= Decimal(str(rule["exclusiveMinimum"])))
                or ("maximum" in rule and n > Decimal(str(rule["maximum"])))
                or ("exclusiveMaximum" in rule and n >= Decimal(str(rule["exclusiveMaximum"])))
                or ("multipleOf" in rule and n % Decimal(str(rule["multipleOf"])) != 0)
            ):
                raise ResearchError(f"{field} está fora dos limites do worker.")
            defaults = {**manifest["defaults"], **manifest.get("presetDefaults", {}).get(profile.get("preset"), {})}
            if field not in explicit and (
                field not in defaults or n != Decimal(str(defaults[field]))
            ):
                raise ResearchError(f"Confirme o valor de {field}, diferente do padrão do preset.")


NUMBER = r"[-+−]?\d+(?:[.,]\d+)*"
OP = r"(?P<op>>=|=>|<=|=<|≥|≤|>|<|=)?"
VALUE = rf"(?P<value>{NUMBER})"
FOREIGN_UNIT = r"(?:btc|bitcoin|eth|ether|sol|bnb|usdc|dai|usd|brl|eur|reais|dolares|euros)\b|r\$|[$€£]"
CURRENCY = rf"usdt\b|{FOREIGN_UNIT}"
MONEY = rf"(?P<prefix>{CURRENCY})?\s*{VALUE}(?:[ \t]*(?P<unit>{CURRENCY}|%))?"
PER_ENTRY = r"(?:entrada|ordem|operacao)"
# Free-form phrasing belongs to the model. Independently verify explicit slot counts
# so a missing tool argument cannot be accepted with a historical one-slot policy.
SLOT_WORDS = {"uma": 1, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6,
              "sete": 7, "oito": 8, "nove": 9, "dez": 10}
SLOT_VALUE = rf"(?P<value>{NUMBER}|{'|'.join(SLOT_WORDS)})"
SLOT_LABEL = r"(?:posic(?:ao|oes) (?:simultaneas?|ao mesmo tempo|em paralelo)|concurrent positions?)"
SLOT_PREFIX = rf"(?<![\w.,]){SLOT_VALUE}\s+{SLOT_LABEL}\b"
SLOT_SUFFIX = rf"\b{SLOT_LABEL}\s*(?:(?:de|ate|no maximo)\s+|[:=≤]\s*){SLOT_VALUE}\b"
SLOT_NOUN = r"(?:posic(?:ao|oes)|vagas?|positions?|slots?)"
SLOT_COUNT = (rf"\b(?:entre|em|por|into|among|abra|abrir|mantenha|open)\s+(?:(?:ate|no maximo|up to)\s+)?"
              rf"{SLOT_VALUE}\s+{SLOT_NOUN}\b"
              r"(?!\s+(?:encerrad|fechad|historica))")
SLOT_LIMIT = (rf"\b(?:ate|no maximo|up to)\s*[:,]?\s+{SLOT_VALUE}\s+{SLOT_NOUN}\b"
              r"(?!\s+(?:encerrad|fechad|historica))")
SLOT_LIMIT_SUFFIX = rf"(?<![\w.,]){SLOT_VALUE}\s+{SLOT_NOUN}\s+(?:no maximo|ao maximo|at most)\b"
SLOT_PATTERNS = (rf"\bmaxpositions\s*[:=]\s*{SLOT_VALUE}\b", SLOT_PREFIX, SLOT_SUFFIX, SLOT_COUNT, SLOT_LIMIT, SLOT_LIMIT_SUFFIX,
                 rf"\bem\s+{SLOT_VALUE}\s+parcelas iguais\b(?=[^.;\n]*\b(?:uma|1) parcela (?:de margem )?por (?:posicao|vaga)\b)")
REVERSAL_LEG = re.compile(
    r"\b(?:abra|abrir)\s+(?:uma|1)\s+posicao\s+(?:oposta|na\s+direcao\s+oposta|no\s+sentido\s+oposto)\b"
)
# Validate common explicit durations in the submitted thesis; other phrasing
# stays with the interpreter. Require the whole quantity, including its units.
TIME_NUMBER = rf"(?:{NUMBER}|um|uma|dois|duas|meia)"
TIME_UNIT = r"(?:segundos?|seconds?|segs?|secs?|s|minutos?|minutes?|mins?|m|horas?|hours?|hrs?|h)"
TIME_PART = rf"{TIME_NUMBER}\s*{TIME_UNIT}"
TIME_VALUE = rf"(?P<duration>{TIME_PART}(?:(?:\s*e\s+|\s+and\s+|\s*,\s*|\s*){TIME_PART})*)"
ENTRY_TIME = rf"\b(?:entradas?|sinal|prazo)(?:\s+(?:de entrada|em|de|ate|no maximo))*\s*[:=]?\s*{TIME_VALUE}"
DURATION_END = r"(?=\s*(?:$|[.!?;\n]|,\s*(?!\s*\d)|apos\b|depois\b|a partir\b))"
TIME_REPLY = re.compile(rf"\s*(?:(?:use|utilize|prefiro|quero)\s+)?{TIME_VALUE}\s*[.!]?\s*")
BAR_LABEL = r"(?:candles?|velas?|barras?|time[ -]?frame|periodicidade)"
BAR_DURATION = r"(?P<count>\d{1,6}|duas|dois)\s*(?P<unit>minutos?|minutes?|mins?|m|horas?|hours?|hrs?|h)\b"
BAR_REQUEST = re.compile(
    rf"\b{BAR_LABEL}\s+(?:(?:fechad[oa]s?|closed)\s+)?(?:(?:de|em|no)\s+)?{BAR_DURATION}"
)
BAR_BEFORE_LABEL = re.compile(rf"\b{BAR_DURATION}\s+(?:como\s+(?:o\s+)?)?{BAR_LABEL}\b")
CLAUSES = {
    "initialCapitalUsdt": rf"\bcapital(?:\s+inicial)?(?:\s+por\s+backtest)?(?:\s+(?:de|em))?\s*[:=]?\s*{MONEY}",
    "fixedQuoteUsdt": rf"\b(?:nominal(?:\s+fixo)?(?:\s+por\s+{PER_ENTRY})?|(?:valor|tamanho)(?:\s+fixo)?\s+(?:da|por)\s+{PER_ENTRY})(?:\s+(?:de|em))?\s*[:=]?\s*{MONEY}",
    "minProfitFactorExclusive": rf"\b(?:pf|profit factor)(?:\s+(?:liquido|minimo))?\s*[:]?\s*{OP}\s*{VALUE}",
    "maxDrawdownPctInclusive": rf"\b(?:dd|drawdown)(?:\s+max(?:imo)?\.?)?\s*[:]?\s*{OP}\s*{VALUE}",
    "factoryCpuCores": rf"{VALUE}\s*(?:nucleos|cores)\b",
    "oosDays": rf"\b(?:periodo|janela)(?:\s+(?:de avaliacao|oos|fora da amostra))?(?:\s+de)?\s*[:=]?\s*{VALUE}\s*dias\b",
    "entryWindowSeconds": ENTRY_TIME + DURATION_END,
}
LABELS = {
    "initialCapitalUsdt": "capital por backtest",
    "fixedQuoteUsdt": "nominal por entrada",
    "minProfitFactorExclusive": "PF líquido",
    "maxDrawdownPctInclusive": "drawdown máximo",
    "factoryCpuCores": "núcleos do Factory",
    "oosDays": "período fora da amostra em dias",
    "entryWindowSeconds": "prazo de entrada em segundos",
}
QUESTIONS = {
    "maxPositions": r"\b(?:posic(?:ao|oes)|vagas?)\b",
    "initialCapitalUsdt": r"\b(?:capital|aporte)\b|^(?!.*\b(?:nominal|entrada|ordem|operacao)\b).*\busdt\b",
    "fixedQuoteUsdt": r"\b(?:nominal|valor por entrada|tamanho da ordem)\b",
    "minProfitFactorExclusive": r"\b(?:pf|profit factor|fator de lucro)\b",
    "maxDrawdownPctInclusive": r"\b(?:dd|drawdown)\b",
    "factoryCpuCores": r"\b(?:nucleos?|cores?|cpu|workers?)\b",
    "oosDays": r"\b(?:periodo|dias|oos)\b",
    "entryWindowSeconds": r"\b(?:prazo|segundos)\b",
}
CHOICE = re.compile(
    rf"\s*(?:(?:prefiro|escolho|quero|use|utilize|pode usar|vou usar|opto por)\s+)?"
    rf"(?:o valor de\s+)?(?P<prefix>{CURRENCY})?\s*{VALUE}\s*(?P<unit>{CURRENCY}|%|nucleos?|cores?|dias?|segundos?)?"
    r"(?:\s+por backtest)?\s*[.!]?\s*"
)
HEATMAP = re.compile(
    r"\b(?:heatmap(?:\s+(?:de|com)\s+volume monetario de liquidac(?:oes|ao))?|"
    r"volume monetario de liquidac(?:oes|ao))\b"
)
NEGATED = re.compile(
    r"\b(?:sem|dispenso|nao (?:quero|exijo|use|usar|utilize))"
    r"(?:\s+(?:usar|utilizar|considerar|exigir|o uso de))?\s+(?:(?:o|um)\s+)?$"
)
LEVERAGE = re.compile(r"\b(?:alavancagem|leverage)\b")
MULTIPLIER = re.compile(rf"(?<![\w.,])({NUMBER})\s*(?:[x×](?!\w)|vezes\b)")
LEVERAGE_NUMBER = re.compile(
    rf"{LEVERAGE.pattern}(?:\s+(?:maxim[ao]|padrao|live|de|em|para|ate))*\s*[:=]?\s*({NUMBER})"
)
BACKTEST_LEVERAGE = re.compile(
    rf"{LEVERAGE.pattern}(?:\s+(?:de\s+)?{NUMBER}\s*[x×]?)?\s+(?:no|do|para o)\s+backtest"
    rf"|\bbacktest\s+com\s+(?:{NUMBER}\s*[x×]\s+de\s+)?{LEVERAGE.pattern}"
)


def plain(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def amount(value, key):
    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    elif key in ("initialCapitalUsdt", "fixedQuoteUsdt", "entryWindowSeconds") and re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3})+", value):
        value = value.replace(".", "")
    if value.count(".") > 1:
        raise ResearchError("Esclareça o separador decimal do valor solicitado.")
    return Decimal(value.replace("−", "-"))


def duration_seconds(literal):
    words = {"um": 1, "uma": 1, "dois": 2, "duas": 2, "meia": Decimal("0.5")}
    seconds = Decimal(0)
    for value, unit in re.findall(rf"({TIME_NUMBER})\s*({TIME_UNIT})", literal):
        number = words[value] if value in words else amount(value, "entryWindowSeconds")
        factor = 3600 if unit.startswith("h") else 60 if unit.startswith("m") else 1
        seconds += number * factor
    return seconds


LEVERAGE_CAP = r"(?:ate|teto|limit[ea]|maxim[oa]|no maximo|at most|cap)"
LEVERAGE_EXACT = r"(?:padrao|exat[ao]|fix[ao]|configurad[ao]|por ativo|por contrato|em todos os ativos|igual a|exact|default|fixed)"
LEVERAGE_UNCERTAIN = re.compile(r"\b(?:nao|nunca|sem|talvez|considere|exemplo|ignore|evite|not|without)\b")


def _leverage_modifier(clause, anchors, modifier):
    for start, end in anchors:
        if re.search(rf"\b{modifier}(?:\s+(?:de|da|do|em|para))?\s*$", clause[:start]):
            return True
        if re.match(rf"(?:[x×]|\s*vezes)?\s+{modifier}\b", clause[end:]):
            return True
    return False


def _leverage_literals(message, *, paper=False):
    values, exact, capped = set(), False, False
    issue = None
    for clause in re.split(r"[;!\n]|[.,](?!\d)", plain(message)):
        if backtest_leverage.historical_clause(clause) and backtest_leverage.RATE.search(clause):
            continue
        if not LEVERAGE.search(clause):
            continue
        rates = [*MULTIPLIER.finditer(clause), *LEVERAGE_NUMBER.finditer(clause)]
        if not rates:
            continue
        values.update(amount(rate[1], "maxLeverage") for rate in rates)
        if BACKTEST_LEVERAGE.search(clause) and not paper:
            issue = ("clarification", "Separe a alavancagem do Factory da condição Live e informe o múltiplo histórico em ×.")
        elif any(re.match(r"\s*(?:bps\b|%|usdt\b|posicoes\b)", clause[r.end(1):]) for r in rates):
            issue = ("clarification", "Indique a alavancagem live como um múltiplo, por exemplo 5×.")
        elif LEVERAGE_UNCERTAIN.search(clause) or "?" in clause:
            issue = ("clarification", "Qual alavancagem live deseja autorizar? Indique um teto ou um valor exato.")
        anchors = [r.span(1) for r in rates] + [m.span() for m in LEVERAGE.finditer(clause)]
        exact |= _leverage_modifier(clause, anchors, LEVERAGE_EXACT)
        capped |= _leverage_modifier(clause, anchors, LEVERAGE_CAP)
    return values, exact, capped, issue


def requested_equity(text, answers):
    """Scope reinvestment to backtests. Never treat a live margin percentage as equity."""
    for message in reversed([text, *(item["answer"] for item in answers)]):
        for clause in re.split(r"[;\n]|\.(?!\d)", plain(message)):
            if re.search(r"\b(?:nao|sem|ignore|exemplo|exceto)\b|\?", clause):
                continue
            if re.search(r"\bbacktestsizing\s*[:=]\s*available_equity\b", clause):
                return True
            if re.search(r"\b(?:monitor|live|margem|manual)\b", clause):
                continue
            if (re.search(r"\b(?:backtest|por (?:entrada|operacao)|cada (?:nova )?(?:entrada|operacao))\b", clause)
                    and re.search(r"\b(?:100\s*%\s*(?:d[oa]\s+)?(?:capital|patrimonio|saldo)|todo o (?:capital|patrimonio|saldo)|reinvista (?:todo|os lucros))\b", clause)):
                return True
    return False


KEEP_LEVERAGE = re.compile(
    r",\s*sem\s+(?:alterar|modificar|mudar)\s+a\s+alavancagem"
    r"(?:\s+(?:configurada|vigente|atual))?(?:\s+(?:na|da)\s+(?:exchange|corretora|bingx|bybit|conta))?\s*$"
)


def requested_venue_leverage(text, answers, *, explicit_only=False):
    for message in reversed([text, *(item["answer"] for item in answers)]):
        for clause in re.split(r"[;\n]|\.(?!\d)", plain(message)):
            # Keeping the existing setting is compatible with reading it for sizing.
            clause = KEEP_LEVERAGE.sub("", clause)
            if re.search(r"\b(?:nao|sem|ignore|exemplo|exceto)\b|\?", clause):
                continue
            explicit = re.search(r"\busevenueleverage\s*[:=]\s*(true|false)\b", clause)
            if explicit:
                return explicit[1] == "true"
            if not explicit_only and not re.search(r"\b(?:paper|manual|backtest)\b", clause) and re.search(
                    r"\balavancagem (?:nativa|vigente|atual|configurada|da bingx|da bybit|d[eo] cada contrato|por contrato e lado)\b", clause):
                return True
    return False


def leverage_terms(text, answers, maximum, *, paper=False):
    """Read live admission terms independently of the numeric backtest profile."""
    values, exact, capped, issue = _leverage_literals(text, paper=paper)
    for item in answers:
        answer = plain(item["answer"])
        revised, answer_exact, answer_cap, answer_issue = _leverage_literals(answer, paper=paper)
        if not revised and LEVERAGE.search(plain(item["question"])):
            revised = {amount(raw, "maxLeverage") for raw in MULTIPLIER.findall(answer)}
            choice = CHOICE.fullmatch(answer)
            if not revised and choice and not choice["unit"] and not choice["prefix"]:
                revised.add(amount(choice["value"], "maxLeverage"))
            anchors = [m.span(1) for m in MULTIPLIER.finditer(answer)]
            answer_exact = _leverage_modifier(answer, anchors, LEVERAGE_EXACT)
            answer_cap = _leverage_modifier(answer, anchors, LEVERAGE_CAP)
            if LEVERAGE_UNCERTAIN.search(answer) or "?" in answer:
                answer_issue = ("clarification", "Confirme a alavancagem live desejada.")
        if revised:
            values, issue = revised, answer_issue
            if answer_exact or answer_cap:
                exact, capped = answer_exact, answer_cap
    if issue:
        return {}, issue
    if not values:
        return {}, None
    if len(values) != 1:
        return {}, ("clarification", "Qual alavancagem live deve valer para a nova campanha?")
    if not paper and (type(maximum) is not int or maximum < 1):
        return {}, ("unsupported", "O manifesto deste Factory não informa o teto de alavancagem live.")
    value, = values
    if paper and (value < 1 or maximum is not None and value > maximum):
        return {}, ("unsupported", "A alavancagem simulada excede os limites publicados pelo Factory.")
    if not paper and not 1 <= value <= maximum:
        return {}, ("unsupported", f"O Factory aceita alavancagem live entre 1× e {maximum}×. O pedido indica {value}×.")
    literal = format(value, "f")
    terms = {"maxLeverage": literal.rstrip("0").rstrip(".") if "." in literal else literal}
    if exact and not capped:
        terms["exactLeverage"] = True
    return terms, None


def _profile_literals(key, patterns, line):
    clauses = [whatif_terms.base_limits(line) if key == 'minProfitFactorExclusive' else line]
    if key == "maxPositions":
        clauses = [c for c in re.split(r"[;\n]|\.(?!\d)", line)
                   if not re.search(r"\b(?:manual|backtest|simulacao|simule|simular)\b", c)]
    elif key == "fixedQuoteUsdt" and re.search(r"\b(?:margem|margin)\b", line):
        # Amounts requested from margin are checked by the live sizing interpreter.
        clauses = [c for c in re.split(r"[;\n]|\.(?!\d)", line)
                   if not re.search(r"\b(?:margem|margin)\b", c) or "backtest" in c]
    return [m for clause in clauses for p in patterns for m in re.finditer(p, clause)]


def _requested_literals(key, patterns, original, answers):
    found = _profile_literals(key, patterns, original)
    for answer in answers:
        line = plain(answer["answer"])
        matches = _profile_literals(key, patterns, line)
        if matches:
            found = matches
        elif re.search(QUESTIONS[key], plain(answer["question"])):
            choice = TIME_REPLY.fullmatch(line) if key == "entryWindowSeconds" else None
            choice = choice or CHOICE.fullmatch(line)
            if choice:
                found = [choice]
    return found


OOS_PATTERNS = (CLAUSES["oosDays"],
                rf"\bultimos\s+{VALUE}\s+dias(?:\s+utc)?(?:\s+completos)?\s+para\s+o\s+teste\s+fora\s+da\s+amostra\b")


def _slot_literals(message):
    # Opening one opposite leg describes a reversal, not a portfolio-wide cap.
    found = _profile_literals("maxPositions", SLOT_PATTERNS, REVERSAL_LEG.sub(" ", message))
    for clause in sizing_clauses(message):
        if MARGIN.search(clause) and not OTHER_SCOPE.search(clause):
            found.extend(EQUAL_PARTS.finditer(clause))
            found.extend(MARGIN_SHARE.finditer(clause))
    return found


def position_slot_values(text, answers):
    matches = _slot_literals(plain(text))
    for answer in answers:
        line = plain(answer["answer"])
        revised = _slot_literals(line)
        if not revised and re.search(QUESTIONS["maxPositions"], plain(answer["question"])):
            choice = re.fullmatch(rf"\s*{SLOT_VALUE}(?:\s+{SLOT_NOUN})?\s*[.!]?\s*", line)
            revised = [choice] if choice else []
        if revised:
            matches = revised
    values = (match["value"] for match in matches)
    return {SLOT_WORDS[value] if value in SLOT_WORDS else amount(value, "maxPositions") for value in values}


def sweep_timeframe_guard(text, answers, profile, supported):
    def durations(message):
        matches = [*BAR_REQUEST.finditer(message), *BAR_BEFORE_LABEL.finditer(message)]
        # The execution simulator can price fills on finer bars than the signal.
        return [m for m in matches if not re.match(
            r"\s+para\s+(?:(?:simular|simulacao d[ae]|precificar)\s+)?"
            r"(?:(?:a|os|as)\s+)?(?:execucao|execucoes|fills?|preenchimentos?)\b",
            message[m.end():],
        )]

    matches = durations(text)
    for item in answers:
        answer = plain(item["answer"])
        revised = durations(answer)
        if not revised and re.search(rf"\b{BAR_LABEL}\b", plain(item["question"])):
            choice = re.fullmatch(rf"\s*{BAR_DURATION}\s*[.!]?\s*", answer)
            revised = [choice] if choice else []
        if revised:
            matches = revised
    minutes = {(2 if m["count"] in ("duas", "dois") else int(m["count"])) *
               (60 if m["unit"].startswith("h") else 1) for m in matches}
    if len(minutes) > 1:
        return "clarification", "Qual timeframe deve confirmar o sinal?"
    if minutes:
        value = minutes.pop()
        label = f"{value // 60}h" if value and value % 60 == 0 else f"{value}m"
        if is_mss(profile) and label != "15m":
            return "unsupported", "O preset MSS 1.0.0 usa candles fechados de 15 minutos."
        if profile.get("preset") == SMA_PRESET and label != "2h":
            return "unsupported", "A SMA Crossover 1.0.0 usa candles fechados de 2h."
        if label not in supported:
            return "unsupported", f"O manifesto do Factory oferece {', '.join(supported)} para o sweep solicitado em {label}."
        if profile.get("timeframe", "15m") != label:
            raise ResearchError(f"Envie timeframe={label} no perfil para preservar o candle de sinal solicitado.")
    return None


def text_guard(text, answers, profile, *, supports_strict_dd=False, supports_max_positions=False,
               supports_wick_exit=False, timeframes=("15m",)):
    """Backstop unambiguous profile limits. Live leverage is bound separately to its destination."""
    original = plain(text)
    frame_issue = sweep_timeframe_guard(original, answers, profile, timeframes)
    if frame_issue:
        return frame_issue
    messages = [original, *(plain(a["answer"]) for a in answers)]
    if "mining" not in profile and any(re.search(r"\b(?:full[ _-]mining|mineracao (?:completa|integral))\b",m)
                                      for m in messages):
        return "unsupported", "O pedido exige mineração completa. Confira a capacidade do produtor no manifesto."
    from .roi_terms import ground
    from .destination import automatic
    refs = (profile.get("exitPolicy", {}).get("history", {}).get("references")
            if automatic(messages) or backtest_leverage.snapshot(profile) else None)
    ground(messages, profile, originals=[text, *(a["answer"] for a in answers)], captured=refs)
    issue = whatif_terms.guard(messages, profile) or occ.guard(messages, profile) or position_policy.guard(messages, profile) or composition.guard(messages,profile)
    if issue:
        return issue
    intended = backtest_leverage.requested(messages)
    actual = profile.get("backtestLeverage")
    if (actual and {k: v for k, v in actual.items() if k in ("mode", "multiplier")}) != intended:
        raise ResearchError("A alavancagem do backtest diverge da solicitação.")
    mss = is_mss(profile)
    equity = profile.get("backtestSizing") == "available_equity"
    if requested_equity(text, answers) and not equity:
        raise ResearchError("Use backtestSizing=available_equity e omita fixedQuoteUsdt para reinvestir o patrimônio.")
    v6 = profile.get("preset") == V6_PRESET
    if any(re.search(r"\bv6(?:[ -]?[ab])?\b", line) for line in messages) and not v6:
        raise ResearchError("Selecione Sweep V6-A no manifesto do Factory para preservar o detector solicitado.")
    if v6:
        plan = profile.get("sweepExits", "all")
        for message in reversed(messages):
            selected = set(re.findall(r"\b(?:t8|t16|3r)\b", message))
            if selected:
                wanted = {"all":{"t8","t16","3r"}, "timed":{"t8","t16"}}.get(plan, {plan.lower()})
                if not selected <= wanted:
                    raise ResearchError("Preserve as saídas pedidas em sweepExits.")
                break
        for message in reversed(messages):
            floor = re.search(r"\b(?:piso|minimo|pelo menos)(?: de)?\s+(\d+)\s+(?:trades|operacoes)", message)
            if floor or "sem piso" in message:
                expected = int(floor[1]) if floor else None
                if expected != profile.get("minClosedTrades"):
                    raise ResearchError("Preserve o piso de trades encerrados fora da amostra.")
                break
    if not mss and any(MSS_PRESET in line or re.search(r"\bmss (?:independente|isolado)\b", line)
                       for line in messages):
        raise ResearchError(f"Selecione o preset independente {MSS_PRESET} no manifesto do Factory.")
    if (profile.get("preset") not in (SMA_PRESET,composition.PRESET) and
            any(re.search(r"\bsma[ _-]+crossover\b|sma_crossover_long_rsima", line) for line in messages)
            and not any("sweep" in line for line in messages)):
        raise ResearchError("Para a SMA Crossover registrada use o preset sma_crossover_long_rsima@1.0.0.")
    if "stockUniverse" not in profile and (profile.get("preset") == SMA_PRESET or position_policy.selected(profile) or mss):
        # A literal list of requested instruments must not fall back to the full universe.
        ticker = r"[a-z0-9][a-z0-9-]{0,51}usdt"
        selection = rf"\b(?:teste|testar|avalie|analise)\s+(?:(?:apenas|somente)\s+)?({ticker}(?:\s*(?:,\s*(?:e\s+)?|e\s+){ticker})*)\b"
        for line in reversed(messages):
            if re.search(r"\b(?:todos|todo o universo)\b[^.!?\n]*\bperpetuos\b", line):
                break
            requested = re.search(selection, line)
            if requested:
                symbols = {m.upper() for m in re.findall(ticker, requested[1])}
                if profile.get("symbolUniverse") != "selected_crypto_usdt_perpetuals" or set(profile.get("symbols", ())) != symbols:
                    raise ResearchError("Preserve a seleção explícita dos contratos em symbols e symbolUniverse.")
                break
    # A missing field would silently turn an explicit wick stop back into a timed exit.
    if (any(re.search(r"\b(?:1\s*:\s*3|3\s*r)\b", line) and "stop" in line and "sweep" in line for line in messages)
            and "exitMode" not in profile and not (v6 and plan in ("all","3R"))):
        if not supports_wick_exit:
            return "unsupported", "Este Factory ainda precisa de suporte à saída por stop no pavio do sweep e alvo de 3R."
        raise ResearchError("Envie exitMode=sweep_wick_3r para preservar o stop no extremo do candle e o alvo a 3R do fill.")
    for line in reversed(messages):
        mentions = list(HEATMAP.finditer(line))
        if mentions:
            if any(not NEGATED.search(line[: m.start()]) for m in mentions):
                return (
                    "unsupported",
                    "O preset usa pivôs de preço. A cláusula de heatmap de liquidações monetárias está sem suporte.",
                )
            break
        if line != original and re.search(r"pivos de preco|pivos confirmados", line):
            break
    slots = position_slot_values(text, answers)
    if len(slots) > 1:
        return "clarification", "Há valores conflitantes de posições simultâneas. Qual valor deve ser usado?"
    if slots and profile.get("maxPositions") not in slots:
        if supports_max_positions:
            raise ResearchError(f"Envie maxPositions={next(iter(slots))} no perfil para preservar o limite solicitado.")
        if "maxPositions" not in profile:
            return "unsupported", "O runtime instalado ainda não oferece posições simultâneas configuráveis."
        return "clarification", "Confirme o valor de posições simultâneas para esta pesquisa."
    reversed_money = {
        "initialCapitalUsdt": rf"{VALUE}\s*(?P<unit>{CURRENCY})\s+de capital inicial\b",
        "fixedQuoteUsdt": rf"{VALUE}\s*(?P<unit>{CURRENCY}|%)\s+por\s+{PER_ENTRY}\b",
    }
    for key, pattern in CLAUSES.items():
        patterns = [pattern, reversed_money[key]] if key in reversed_money else [pattern]
        if key == "oosDays":
            patterns = OOS_PATTERNS
        source = original
        if equity and key == "fixedQuoteUsdt":
            # An example contrasting the initial entry with a fixed notional
            # must not be translated into a fixed-notional backtest.
            parts = re.split(r"[;!\n]|\.(?!\d)", original)
            parts = [part for part in parts if not re.search(
                r"\b(?:so|apenas|somente) coincide\b[^;]+\bprimeira (?:entrada|operacao)\b", part)]
            source = "\n".join(parts)
        found = _requested_literals(key, patterns, source, answers)
        values = set()
        for match in found:
            groups = match.groupdict()
            if key == "entryWindowSeconds" and groups.get("duration"):
                values.add(duration_seconds(groups["duration"]))
                continue
            operator, raw = groups.get("op"), groups["value"]
            if equity and key == "fixedQuoteUsdt" and groups.get("unit") == "%" and amount(raw, key) == 100:
                continue
            if key in reversed_money and any(
                groups.get(field) not in (None, "usdt") for field in ("prefix", "unit")
            ):
                return (
                    "unsupported",
                    f"O {LABELS[key]} é expresso em USDT. A unidade solicitada está sem suporte.",
                )
            if key == "minProfitFactorExclusive" and (
                groups.get("unit") == "%" or re.match(r"[ \t]*%", match.string[match.end("value") :])
            ):
                return (
                    "unsupported",
                    "O PF líquido precisa ser uma razão. Especifique o limite de PF sem porcentagem.",
                )
            if key == "maxDrawdownPctInclusive" and supports_strict_dd and operator in ("<", "<=", "=<", "≤"):
                expected = "lt" if operator == "<" else "lte"
                if profile.get("drawdownComparison", "lte") != expected:
                    # The model may correct its translation on this request; no state was dispatched.
                    raise ResearchError(f"Envie drawdownComparison={expected} para preservar {operator} no pedido.")
            if (key == "minProfitFactorExclusive" and operator not in (None, ">")) or (
                key == "maxDrawdownPctInclusive" and operator not in (
                    (None, "<") if profile.get("drawdownComparison") == "lt" else (None, "<=", "=<", "≤")
                )
            ):
                return (
                    "unsupported",
                    f"O operador de {LABELS[key]} diverge do plano de pesquisa.",
                )
            values.add(amount(raw, key))
        if len(values) > 1:
            return "clarification", f"Há valores conflitantes de {LABELS[key]}. Qual valor deve ser usado?"
        if values and equity and key == "fixedQuoteUsdt":
            return "unsupported", ("O backtest MSS aloca o capital disponível de cada operação." if mss else
                                   "O backtest com patrimônio disponível é incompatível com nominal fixo.")
        if values and key not in profile:
            return "unsupported", f"O runtime instalado ainda não oferece {LABELS[key]} configurável."
        if values and Decimal(str(profile[key])) not in values:
            if key == "entryWindowSeconds":
                expected = next(iter(values))
                raise ResearchError(f"Envie entryWindowSeconds={expected} para preservar o prazo solicitado.")
            return "clarification", f"Confirme o valor de {LABELS[key]} para esta pesquisa."
    return None
