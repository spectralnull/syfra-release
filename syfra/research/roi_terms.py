"""Ground explicit margin-ROI instructions without changing any signal model."""
from decimal import Decimal
import json
import re

PROFIT = re.compile(r"\b(?:take[ -]?profit|tp)\b")
ROI = re.compile(r"\broi\b|sobre a margem inicial")
ATR = re.compile(r"\batr\s*\d*\b")
STOP = re.compile(r"\b(?:stop|sl)\b")
EXIT = re.compile(r"\b(?:alvo|saidas?|fech[ea]\w*|encerre)\b")
EDITOR_MARKERS = {"saida por roi do syfra", "fim da saida por roi"}


def sizing_clause(clause):
    """Exclude only the TP basis. Preserve independent allocation directives."""
    if PROFIT.search(clause) and ROI.search(clause):
        return re.sub(r"\b(?:sobre (?:a )?|da )margem inicial\b", "base do tp", clause)
    return clause


def unsupported_protection(messages, profile, *, allow_atr=False):
    """Run after ground(). A verified TP never grants permission for a stop or ATR."""
    policy = profile.get("exitPolicy") or {}
    enabled = any(rule.get("takeProfit", {}).get("enabled")
                  for rule in (policy, *policy.get("variants", {}).values()))
    for message in messages:
        for clause in re.split(r"[\n;!?]|\.(?!\d)", message):
            clause = clause.strip()
            if not (PROFIT.search(clause) or STOP.search(clause) or EXIT.search(clause)):
                continue
            if ATR.search(clause) and not allow_atr:
                return True
            if not re.search(r"\broi\b", clause):
                continue
            if enabled and (clause in EDITOR_MARKERS or PROFIT.search(clause) and not STOP.search(clause)):
                continue
            return True
    return False


def runtime():
    from .alg_runtime import link
    link()
    import exit_policy
    return exit_policy


def preflight(profile, manifest):
    if "exitPolicy" not in profile:
        return None
    if manifest.get("exitPolicy") != runtime().CAPABILITY or manifest.get("exitPolicyIssues"):
        return "blocked", "O controlador e o Monitor precisam carregar a mesma revisão da saída por ROI."


def parse(messages):
    from .journal import ResearchError
    result = {}
    for message in messages:
        message = re.sub(r"\s+", " ", message)
        for clause in re.split(r"[.;](?!\d)|(?=\bpara t\d+\b)", message):
            clause = clause.strip()
            label = re.search(r"\bt(\d+)\b", clause)
            name = label[0] if label else "*"
            profit = PROFIT.search(clause)
            if re.search(r"(?:exclusivamente|apenas|somente)(?: a)?(?: saida)? temporal|(?:sem|desative) (?:take profit|tp)\b", clause):
                if label:
                    result[name] = {"takeProfit": {"enabled": False}}
                continue
            if not profit or not ROI.search(clause):
                continue
            if re.search(r"(?:preco do ativo|patrimonio total|capital dedicado|risco.retorno|[\d]\s*(?:usdt|r)\b)", clause):
                raise ResearchError("Separe ROI da margem inicial dos demais objetivos de lucro.")
            values = re.findall(r"(\d+(?:[.,]\d+)?)\s*%", clause)
            if (len(values) != 1 or re.search(r"[-−]\s*\d", clause)
                    or re.search(r"\bmark\b", clause) and re.search(r"\blast\b", clause)):
                raise ResearchError("Informe um único percentual de ROI sobre margem por modalidade.")
            only = re.search(r"(?:somente|exclusivamente|apenas) (?:por |o )?(?:tp|take profit)|sem (?:a )?saida temporal", clause)
            tp = dict(enabled=True, roiPct=float(values[0].replace(",", ".")),
                      triggerPrice="mark" if re.search(r"\bmark\b", clause) else "last")
            timer = {"enabled": not only}
            if label and not only:
                timer["bars"] = int(label[1])
            result[name] = dict(takeProfit=tp, timeExit=timer)
    if not any(x["takeProfit"]["enabled"] for x in result.values()):
        return {}
    base = result.pop("*", {})
    return dict(base, variants=result) if result else base


def ground(messages, profile, *, originals=None, captured=None):
    from .journal import ResearchError
    declared = [m[1] for text in (originals or messages)
                for m in re.finditer(r"(?im)^\s*exitpolicy\s*=\s*([^\r\n]*)", text)]
    intended = parse(messages)
    if declared:
        if intended or len(declared) != 1:
            raise ResearchError("Declare uma política de saída única por texto ou por exitPolicy.")
        try:
            intended = runtime().validate(json.loads(declared[0]))
        except (ValueError, TypeError) as exc:
            raise ResearchError("Política de saída declarada inválida.") from exc
    if not intended and "exitPolicy" not in profile:
        return
    if not intended:
        raise ResearchError("O pedido precisa identificar o Take Profit por ROI sobre margem inicial.")
    engine = runtime()
    try:
        wanted = engine.validate(intended)
        supplied = engine.validate(profile.get("exitPolicy", intended))
    except (TypeError, ValueError) as exc:
        raise ResearchError(str(exc)) from exc
    def comparable(config):
        # Naming a timer already fixes its duration. An explicit bars field can repeat it.
        def normalized(name, rule):
            if not rule.get("takeProfit", {}).get("enabled"):
                return None
            timer = dict(rule["timeExit"])
            if timer["enabled"] and re.fullmatch(r"t\d+", name):
                timer.setdefault("bars", int(name[1:]))
            return rule["takeProfit"], timer
        return normalized("", config), {name:normalized(name,r) for name,r in config.get("variants",{}).items()
                                        if r["takeProfit"]["enabled"] or config.get("takeProfit",{}).get("enabled")}
    if comparable(wanted) != comparable(supplied):
        raise ResearchError("Preserve o ROI, fonte de preço e prazo solicitados por modalidade.")
    # References come from the original declaration or a host capture, never the model.
    snapshot = next((match[1] for m in reversed(originals or messages)
                     if (match := re.search(r"\bexitreferences\s*=\s*([^\r\n]*)", m, re.I))), None)
    if captured is not None:
        if snapshot is not None or declared:
            raise ResearchError("Escolha a captura ou a declaração manual de referências.")
        if supplied["history"].get("references", captured) != captured:
            raise ResearchError("A referência de alavancagem diverge da captura da conta.")
        supplied = engine.validate(dict(supplied, history=dict(mode="destination_distance", references=captured)))
    elif snapshot is not None:
        try:
            refs = json.loads(snapshot)
            references = {}
            for key, lev in refs.items():
                sym, side = key.rsplit(":", 1)
                normalized = sym.upper()+":"+side.lower()
                if normalized in references:
                    raise ValueError("Duplicate reference")
                if "observedms" in lev and "observedMs" not in lev:
                    lev["observedMs"] = lev.pop("observedms")
                references[normalized] = lev
            supplied = engine.validate(dict(supplied, history=dict(mode="destination_distance", references=references)))
        except (ValueError, KeyError, AttributeError, TypeError) as exc:
            raise ResearchError("Snapshot de alavancagem inválido.") from exc
    elif declared and wanted["history"] != supplied["history"]:
        raise ResearchError("Preserve a referência histórica declarada.")
    elif not declared and (supplied["history"]["mode"] == "destination_distance" or any(
        re.search(r"destination_distance|equivalencia com o destino|alavancagem de referencia", m) for m in messages
    )):
        raise ResearchError("A equivalência exige exitReferences com origem, versão e horário por contrato e lado.")
    profile["exitPolicy"] = supplied


def preview(profile):
    cfg = profile["exitPolicy"]
    lines = []
    for label, spec in [("Padrão", cfg), *sorted(cfg.get("variants", {}).items())]:
        if "takeProfit" not in spec:
            continue
        tp = spec["takeProfit"]
        if not tp["enabled"]:
            lines.append(f"{label} · somente temporal")
            continue
        timer = "primeiro entre alvo e prazo" if spec["timeExit"]["enabled"] else "sem prazo"
        lines.append(f"{label} · TP {Decimal(str(tp['roiPct']))}% ROI bruto da margem inicial · "
                     f"{tp['triggerPrice'].upper()} · {timer} · redução total a mercado")
    if cfg["history"]["mode"] == "destination_distance":
        if (profile.get("backtestLeverage") or {}).get("mode") == "venue_snapshot":
            lines.append("A mesma captura determina o nominal simulado e a distância do alvo.")
        else:
            lines.append("Distância contrafactual. O histórico conserva a economia da margem simulada.")
    return "\n".join(lines + [cfg["history"]["mode"] + " · Live nativo requer autorização separada."])
