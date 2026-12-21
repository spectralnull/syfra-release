"""Preserve explicit removal amounts and proof-specific PF limits across translation."""
from decimal import Decimal
import re

from .journal import ResearchError

NAME = re.compile(r"\bwhat[ -]?if\b")
TOP = re.compile(r"(?<![\w.,-])(\d+(?:[.,]\d+)?)\s*(%)?\s*(?:d[oa]s?\s+)?"
                 r"(?:melhor(?:es)?|maior(?:es)?|mais lucrativ[oa]s?)\s+(?:trades?|operacoes|negocios|ganhos)\b")
PF = re.compile(r"\b(?:pf|profit factor|fator de lucro)(?:\s+(?:liquido|minimo|de|apos a remocao))*"
                r"\s*[:=]?\s*(>=|≥|>|maior que|acima de|pelo menos|<|<=|≤)?\s*(-?\d+(?:[.,]\d+)?)\s*(%)?")
MODE = re.compile(r"\b(eliminatori[ao]|obrigatori[ao]|informativ[ao])s?\b")
REMOVAL = re.compile(r"\b(removecount|removepct)\s*=\s*(\d+(?:[.,]\d+)?)\b")
OPTION = re.compile(r"\b(mode|minprofitfactor|comparison)\s*=\s*(eliminatory|informative|gt|gte|\d+(?:[.,]\d+)?)\b")


def requested(messages):
    return any(NAME.search(line) or TOP.search(line) or REMOVAL.search(line) for line in messages)


def preflight(profile, manifest):
    if "whatIf" not in profile:
        return
    return readiness(manifest)


def readiness(manifest):
    cap = manifest.get("whatIf", {})
    if (not isinstance(cap,dict) or cap.get("version") != "whatif@1" or cap.get("executor") != "Factory.closed_net"
            or not re.fullmatch("[0-9a-f]{64}", str(cap.get("sourceHash")))):
        return "blocked", "Atualize o Factory para publicar WhatIf e o executor do livro líquido."
    if manifest.get("whatIfIssues"):
        return "blocked", ("WhatIf disponível no Factory. " + " ".join(manifest["whatIfIssues"])
                           + " Após a atualização dos processos desta conta, retome o pedido. "
                             "A pesquisa não foi iniciada.")


def check_assignments(messages, rules):
    """Check explicit profile fields even when the prose spells out the trade counts."""
    text = "\n".join(messages)
    matches = list(REMOVAL.finditer(text))
    if not matches:
        return
    if len(matches) != len(rules):
        raise ResearchError("Preserve as provas WhatIf declaradas por removeCount ou removePct.")
    for i, (match, rule) in enumerate(zip(matches, rules)):
        key = "removeCount" if match[1] == "removecount" else "removePct"
        if type(rule.get(key)) not in (int,float) or Decimal(str(rule[key])) != Decimal(match[2].replace(",",".")):
            raise ResearchError(f"Preserve {key} na prova WhatIf {i+1}.")
        end = matches[i+1].start() if i+1 < len(matches) else len(text)
        for field,value in OPTION.findall(text, match.end(), end):
            if field == "minprofitfactor":
                actual = rule.get("minProfitFactor")
                same = (type(actual) in (int,float) and value[0].isdigit()
                        and Decimal(str(actual)) == Decimal(value.replace(",",".")))
            else:
                same = rule.get(field,"gte" if field == "comparison" else None) == value
            if not same:
                raise ResearchError(f"Preserve {field} na prova WhatIf {i+1}.")


def clauses(line):
    for part in re.split(r"[;\n]|\.(?!\d)", line):
        matches = list(TOP.finditer(part))
        for i, match in enumerate(matches):
            tail = part[match.end():matches[i+1].start() if i+1 < len(matches) else None]
            yield match, tail, part[:match.start()] if i == 0 else ""


def base_limits(line):
    # Mask only the PF associated with a removal, leaving the base PF untouched.
    if not TOP.search(line):
        return line
    return " ".join(_base_part(part) for part in re.split(r"[;\n]|\.(?!\d)",line))


def _base_part(line):
    for match, tail, _ in reversed(list(clauses(line))):
        limit = PF.search(tail)
        if limit and not re.search(r"\b(?:base|original|principal|oos)\b", tail[:limit.start()]):
            start, end = match.end()+limit.start(), match.end()+limit.end()
            line = line[:start] + " " * (end-start) + line[end:]
    return line


def guard(messages, profile):
    cfg = profile.get("whatIf")
    found = [item for line in messages for item in clauses(line)]
    if not requested(messages):
        if cfg is None:
            return
        raise ResearchError("Omitir whatIf quando a pesquisa não solicitar essa prova.")
    if not cfg:
        raise ResearchError("Preserve as provas pedidas em whatIf.tests ou esclareça os valores e modos.")
    rules = cfg.get("tests") if isinstance(cfg, dict) else None
    if not isinstance(rules, list) or not rules or not all(isinstance(r, dict) for r in rules):
        raise ResearchError("Informe a lista de provas em whatIf.tests.")
    check_assignments(messages,rules)
    if not found:
        return  # Free-form requests still undergo compilation and an explicit preview.
    if len(found) != len(rules):
        raise ResearchError("Preserve a quantidade de provas WhatIf independentes.")
    for (match, tail, prefix), rule in zip(found, rules):
        field = "removePct" if match[2] else "removeCount"
        if type(rule.get(field)) not in (int,float) or Decimal(str(rule[field])) != Decimal(match[1].replace(",", ".")):
            raise ResearchError("Preserve a quantidade e a unidade de cada remoção WhatIf, na ordem pedida.")
        mode = MODE.search(prefix) or MODE.search(tail)
        if mode and rule.get("mode") != ("informative" if mode[1].startswith("inf") else "eliminatory"):
            raise ResearchError("Preserve o modo eliminatório ou informativo de cada prova WhatIf.")
        limit = PF.search(tail)
        if not limit or re.search(r"\b(?:base|original|principal|oos)\b", tail[:limit.start()]):
            continue
        if limit[3] or limit[1] in ("<", "<=", "≤"):
            return "unsupported", "O WhatIf exige um PF mínimo expresso como razão."
        comparison = "gt" if limit[1] in (">", "maior que", "acima de") else "gte"
        value = rule.get("minProfitFactor")
        if (type(value) not in (float,int) or Decimal(str(value)) != Decimal(limit[2].replace(",","."))
                or rule.get("comparison","gte") != comparison):
            raise ResearchError("Preserve o PF mínimo e o operador de cada prova WhatIf.")


def preview(profile, cap):
    result = [f"WhatIf · {cap['executor']} · {cap['version']} · livro líquido original por prova",
              "Validações internas agrupadas" if profile.get("mining",{}).get("mode") == "robustness"
              else "Operações encerradas no OOS final"]
    for r in profile["whatIf"]["tests"]:
        n = f"{r['removePct']}% (arredondar para cima)" if "removePct" in r else f"exatamente {r['removeCount']}"
        mode = "eliminatória" if r["mode"] == "eliminatory" else "informativa"
        op = ">" if r.get("comparison") == "gt" else "≥"
        limit = f"PF {op} {r['minProfitFactor']}" if "minProfitFactor" in r else "sem limite de PF"
        result.append(f"Remover {n} dos melhores trades · {mode} · {limit}")
    return "\n".join(result)
