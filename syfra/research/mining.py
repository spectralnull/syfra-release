"""Ground user requests against the worker's published parameter domains before admission."""
import re
from decimal import Decimal, InvalidOperation
from datetime import date, timedelta
from .journal import ResearchError


def expand(value, rule):
    if rule.get("type")=="number":
        if isinstance(value,dict):
            args = [value.get(k) for k in ("min","max","step")]
            extras = value.get("extra",[])
            if (value.keys()-{"min","max","step","extra"} or not isinstance(extras,list)
                    or any(type(x) not in (int,float) for x in args)):
                raise ResearchError("O eixo exige limites, passo e extras numéricos.")
            a,b,s = map(Decimal,map(str,args))
            try:
                if not all(x.is_finite() for x in (a,b,s)) or s<=0 or a>b or (b-a)>1999*s or (b-a)%s:
                    raise ResearchError("A faixa precisa alcançar o máximo em até 2.000 pontos.")
                value = [float(a+i*s) for i in range(int((b-a)/s)+1)]+extras
            except InvalidOperation:
                raise ResearchError("Precisão incompatível com a grade.") from None
        values = value if isinstance(value,list) else [value]
        if not values or any(type(x) not in (int,float) or not Decimal(str(x)).is_finite() for x in values):
            raise ResearchError("Valores inválidos no eixo de pesquisa.")
        return sorted({int(x) if int(x)==x else x for x in values})
    if isinstance(value, dict):
        a,b,s = (value.get(k) for k in ("min","max","step"))
        extras = value.get("extra",[])
        if (value.keys() - {"min","max","step","extra"} or not isinstance(extras,list)
                or any(type(n) is not int for n in (a,b,s)) or s <= 0
                or not rule["minimum"] <= a <= b <= rule["maximum"] or (b-a)%s):
            raise ResearchError("A faixa inclusiva precisa de limites válidos e passo que alcance o máximo.")
        value = [*range(a,b+1,s),*extras]
    numbers = value if isinstance(value,list) else [value]
    if not numbers or any(type(n) is not int or not rule["minimum"] <= n <= rule["maximum"] for n in numbers):
        raise ResearchError("Valor fora do domínio publicado para a estratégia.")
    return sorted(set(numbers))


def configure(p, manifest):
    if "mining" not in p:
        return
    cfg = p["mining"]
    contract = manifest.get("registeredStrategies",{}).get(p["preset"],{}).get("mining")
    if not contract or contract.get("version")!="parametric@1":
        raise ResearchError("Este produtor ainda não declarou suporte à mineração paramétrica.",409)
    if not isinstance(cfg,dict) or not isinstance(cfg.get("mode"),str) or cfg["mode"] not in contract["modes"]:
        raise ResearchError("Escolha uma modalidade publicada no manifesto.")
    params = p.get("strategyParameters")
    if not isinstance(params,dict) or (not contract.get("dynamicAxes") and params.keys()!=contract["parameters"].keys()):
        raise ResearchError("Confira os parâmetros pesquisáveis da estratégia.")
    fields = {k:{"type":"number"} for k in params} if contract.get("dynamicAxes") else contract["parameters"]
    p["strategyParameters"] = {k:values[0] if len(values)==1 else values for k,rule in fields.items()
                               for values in [expand(params[k],rule)]}
    p["mining"] = {**contract["defaults"], **cfg}


def guard(text, p, found):
    cfg = p.get("mining")
    text = " ".join(text.split())
    if re.search(r"(?:nativ[ao]\w* (?:exclusiv|apenas)|algomaker exclusiv|(?:apenas|somente) (?:apis? )?nativ|(?:somente|exclusivamente|apenas) (?:o |a )?(?:algomaker|motor nativo|api nativa)|100% (?:nativo|algomaker))",text):
        return "unsupported", "O AlgoMaker calcula os sinais. A política de posição exige a contabilidade do Factory."
    modes = (("full_mining",r"full[ _-]mining|mineracao (?:completa|integral)"),
             ("optimization",r"optimization|otimizacao|otimiz[ae]r?"),
             ("backtest",r"(?:modo|execute|rodar|faca) (?:um |o )?backtest|^(?:/pesquisa )?backtest"),
             ("robustness",r"robustness|robustez"))
    requested = next((mode for mode,pattern in modes if re.search(r"\b(?:"+pattern+r")\b",text)),None)
    if requested and (cfg or {}).get("mode")!=requested:
        raise ResearchError("Preserve a modalidade solicitada em mining.mode.")
    if re.search(r"\b(?:sensibilidade|estabilidade) parametrica\b",text) and (cfg or {}).get("mode")!="full_mining":
        return "unsupported", "A comparação entre vizinhos exige mineração completa com vários períodos."
    if re.search(r"\b(?:monte ?carlo|stress|estresse|atraso de execucao|sensibilidade parametrica)\b",text) and (
            not cfg or cfg["mode"] not in ("robustness","full_mining")):
        return "unsupported", "Use robustez ou mineração completa para executar os testes de resistência."
    if re.search(r"\bwalk[ -]?forward\b",text) and (not cfg or cfg["mode"]=="backtest"):
        return "unsupported", "O pedido exige janelas de validação interna."
    if not cfg:
        return
    if cfg["mode"] == "full_mining" and not requested:
        raise ResearchError("A admissão Paper exige um pedido explícito de mineração completa.")
    if re.search(r"\b(?:use|execute|ative) (?:o )?(?:generator|gerador)\b",text):
        return "unsupported", "O Generator acrescenta regras. A grade declarada preserva a tese de sinal."
    if re.search(r"\b(?:somente|exclusivamente) (?:execucao|simulador|backtest|otimizador) nativ[ao]",text):
        return "unsupported","As etapas de seleção e execução exigem o Factory."
    if "nativeStrategy" in p:
        return check_limits(text,p,cfg)
    span = re.search(r"\b(?:de |ema |periodos? )?(\d+)\s*(?:a|ate|-)\s*(\d+)\s*(?:inclusive)?[,; ]+"
                     r"(?:com )?(?:passo|incremento)(?: de)?\s+(\d+)",text)
    if span:
        extra = re.search(r"(?:inclu\w*|adicion\w*|extra)(?: tambem)?(?: a)?(?: ema)?\s*[:=]?\s*(\d+(?:\s*(?:,|e)\s*\d+)*)",text[span.end():])
        values = dict(zip(("min","max","step"),map(int,span.groups())))
        values["extra"] = list(map(int,re.findall(r"\d+",extra[1]))) if extra else []
        found = expand(values,dict(minimum=1,maximum=2000))
    elif re.search(r"\b(?:ema|pesquise|faixa) (?:de )?\d+\s*(?:a|ate|-)\s*\d+",text):
        return "clarification","Informe os limites inclusivos, o passo e os períodos adicionais."
    actual = p["strategyParameters"]["ema_period"]
    if (actual if isinstance(actual,list) else [actual]) != sorted(set(found or [726])):
        raise ResearchError("A grade compilada diverge dos períodos EMA solicitados.")
    return check_limits(text,p,cfg)


def check_limits(text,p,cfg):
    for key,pattern in {
        "trainDays":r"treino(?: inicial)? (?:de )?(\d+) dias",
        "validationDays":r"validacoes?(?: cronologicas)? de (\d+) dias",
        "folds":r"(\d+|duas|tres|quatro) validacoes",
        "seed":r"semente (\d+)",
        "simulations":r"(?<![\w.,])([-+−]?\d+(?:[.,]\d+)*) simulacoes\b",
        "blockDays":r"blocos de (\d+) dias",
        "oosDays":r"ultimos (\d+) dias(?: utc)? completos",
        "formation":r"(\d+) dias anteriores ao oos",
    }.items():
        for literal in re.findall(pattern,text):
            if key == "simulations":
                if not re.fullmatch(r"\d+|[1-9]\d{0,2}(?:\.\d{3})+", literal):
                    raise ResearchError("Informe a quantidade de simulações como um inteiro, por exemplo 1000.")
                literal = literal.replace(".", "")
            value = int({"duas":2,"tres":3,"quatro":4}.get(literal,literal))
            effective = dict(cfg,oosDays=p["oosDays"],formation=cfg["trainDays"]+cfg["folds"]*cfg["validationDays"])
            if effective[key]!=value:
                raise ResearchError("A janela ou o orçamento diverge do pedido em "+key+".")


def describe(p, model, end):
    plan = model["provenance"]["mining"]
    c, budget = plan["criteria"], plan["budget"]
    cut = date.fromisoformat(end)-timedelta(days=p["oosDays"])
    native = "nativeStrategy" in p
    message = (f'{plan["version"]} · {plan["mode"]} · orçamento de contratos ({budget["contracts"]}) × '
               f'configurações ({len(plan["grid"])}) = {budget["candidates"]} pares. Limite de testes finais ({budget["final"]}). '
               'Sinais AlgoMaker. Livro e validação Factory. Sem Generator. ')
    if plan["trainingDays"]:
        message += (f'Formação UTC de {cut-timedelta(days=plan["trainingDays"])} até {cut} exclusivo, '
                    f'treino expansivo de {c["trainDays"]} dias + {c["folds"]} × {c["validationDays"]} dias. '
                    f'Até {budget["training"]} treinos e {budget["validation"]} validações. '
                    f'Mínimos de operações por treino ({c["minTrainTrades"]}), nas validações ({c["minTrades"]}) '
                    f'e de janelas positivas ({c["minPositive"]}). Maior mediana dos retornos líquidos, menor pior DD e parâmetros em ordem crescente. '
                    'Janelas começam sem posição e usam o histórico anterior ao corte. ')
    if budget["stresses"]:
        message += (f'Até {budget["stresses"]} estresses separados de taxa +{c["feeStressBps"]} bps, '
                    f'slippage +{c["slippageStressBps"]} bps e atraso em barras ({c["delayBars"]}) '
                    + ('com mediana positiva obrigatória. ' if c["requireStress"] else 'informativos. ')
                    + f'Monte Carlo Factory com reinvestimento, {c["simulations"]} simulações por configuração '
                    f'({budget["simulations"]} no total), blocos de {c["blockDays"]} dias, semente {c["seed"]}, '
                    f'DD p95 ≤ {c["maxMcDrawdownPct"]}%. Diagnóstico aditivo AlgoMaker de até '
                    f'{budget["diagnosticSimulations"]} simulações e vizinhança informativos quando disponíveis. ')
    if plan.get("diagnosticUnavailable"):
        message += "Diagnóstico aditivo nativo indisponível. "
    return message + (("Até uma configuração" if native else "Até uma EMA") + " por contrato congelada antes do OOS, sem substituição. " if plan["paper"]
                      else "Somente diagnóstico, sem admissão no Monitor. ")
