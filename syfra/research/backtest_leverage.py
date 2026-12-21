"""Versioned Factory-only policy. No venue credentials or live sizing parameters."""
from hashlib import sha256
from pathlib import Path
import re

FIELD = "backtestLeverage"
FIXED = "fixed_leverage"
VENUE = "venue_snapshot"
UNLEVERAGED = "unleveraged"
SCHEMA = dict(type="object", additionalProperties=False, required=["mode"], properties={
    "mode": {"type": "string", "enum": [UNLEVERAGED, FIXED, VENUE]},
    "multiplier": {"type": "integer", "minimum": 1},
})
SOURCE = sha256(b"\0".join(Path(__file__).with_name(name).read_bytes() for name in (
    "backtest_leverage.py", "leveraged_ledger.py", "leverage_worker.py"))).hexdigest()
CAPABILITY = dict(version="backtest-leverage@1", source=SOURCE, engine="AlgoMaker 0.0.219",
                  sizing="fixed_pct", liquidation="native_isolated_last", exits=["timer", "margin_roi"],
                  default=UNLEVERAGED, snapshotProvider="bingx")


def publish(manifest):
    manifest["profileSchema"]["properties"][FIELD] = SCHEMA
    manifest[FIELD] = CAPABILITY
    manifest["positionSizing"].update(backtestLeverage=CAPABILITY["version"], leveragedSizing="fixed_pct")
    manifest["sizing"] = (manifest.get("sizing", "").replace("a 1×,", "por padrão a 1×,")
                          + " backtestLeverage aceita fixed_leverage com multiplier ou venue_snapshot "
                            "por contrato e lado. Apenas no Factory.")
    return manifest


def snapshot(profile):
    return (profile.get(FIELD) or {}).get("snapshot")


def validate(profile):
    if FIELD not in profile:
        return
    policy = profile[FIELD]
    if not isinstance(policy, dict) or policy.get("source") != SOURCE:
        raise ValueError("A versão da alavancagem do Factory mudou. Recompile a pesquisa.")
    mode = policy.get("mode")
    keys = {"source", "mode"}
    if mode == FIXED:
        keys.add("multiplier")
        n = policy.get("multiplier")
        if type(n) is not int or n < 1:
            raise ValueError("Informe um multiplicador inteiro positivo no backtest.")
    elif mode == VENUE:
        keys.add("snapshot")
        ref = policy.get("snapshot")
        if (not isinstance(ref, dict) or set(ref) != {"id", "sha256"}
                or not all(isinstance(v,str) for v in ref.values())
                or not re.fullmatch("[a-f0-9]{32}", ref["id"])
                or not re.fullmatch("[a-f0-9]{64}", ref["sha256"])):
            raise ValueError("A simulação por contrato e lado exige uma captura da conta.")
    elif mode != UNLEVERAGED:
        raise ValueError("Modo de alavancagem histórica desconhecido.")
    if set(policy) != keys or profile.get("backtestSizing") != "available_equity" or "fixedQuoteUsdt" in profile:
        raise ValueError("A política exige available_equity sem nominal fixo ou parâmetros adicionais.")
    paper = profile.get("paperExecution", {})
    if (not isinstance(paper, dict) or profile.get("exitMode")
            or profile.get("sweepExits", "timed") not in ("timed", "T8", "T16")
            or any(paper.get(field, "market") != "market" for field in ("entryMode", "exitMode"))):
        raise ValueError("O livro alavancado exige entrada e saída a mercado por tempo ou ROI.")
    if mode == VENUE and paper:
        raise ValueError("A captura exige uma conta BingX selecionada.")


def preflight(profile, manifest):
    if FIELD in profile:
        if manifest.get(FIELD) != CAPABILITY:
            return "blocked", "O controlador precisa publicar a política de alavancagem do Factory."
        if manifest.get("backtestLeverageIssues"):
            return "blocked", manifest["backtestLeverageIssues"][0]


# Keep the source of authority in the user's text, even when the agent omits
# fields or supplies a multiplier found in the separate Live instructions.
MODE = re.compile(r"\bbacktestleverage(?:\.mode)?\s*[:=]\s*([a-z_0-9]+)")
RATE = re.compile(r"(?<![\w.,])([+-]?\d+(?:[.,]\d+)?)\s*[x×](?!\w)")
SCOPED = re.compile(r"\b(?:backtest|backtests|simulated_margin|backtestleverage|alavancagem historica)\b")


def historical_clause(clause):
    return bool(SCOPED.search(clause) and not re.search(r"\b(?:monitor|live|carteira paper)\b", clause))


def requested(messages):
    from .journal import ResearchError
    for message in reversed(messages):
        modes, values = set(), set()
        declared = MODE.search(message)
        for clause in re.split(r"[;!\n]|\.(?!\d|mode|multiplier)|,\s*(?=(?:no |na |para o )?(?:live|monitor|paper|backtest)\b)", message):
            if "?" in clause or re.search(r"\b(?:exemplo|ignore|exceto)\b", clause):
                continue
            explicit = MODE.search(clause)
            if explicit:
                modes.add(explicit[1])
            if declared or "backtestleverage.multiplier" in clause:
                for n in re.findall(r"\b(?:backtestleverage\.multiplier|backtestmultiplier|multiplier)\s*[:=]\s*([+-]?\d+(?:[.,]\d+)?)", clause):
                    values.add(n)
            if not historical_clause(clause):
                continue
            if re.search(r"\b(?:nao use|nao utilize|sem) alavancagem\b", clause):
                modes.add(UNLEVERAGED)
            elif re.search(r"\bvenue_snapshot\b|alavancagem (?:congelada|capturada|vigente|da bingx)", clause):
                modes.add(VENUE)
            if "alavancagem" in clause or "simulated_margin" in clause or explicit or re.search(r"\bbacktest\s+(?:a|em|use|com)\s+\d",clause):
                values.update(RATE.findall(clause))
            if "simulated_margin" in clause and not RATE.search(clause) and re.search(r"simulated_margin\s+(?:a|de)\s+\d", clause):
                raise ResearchError("Informe a alavancagem simulada como múltiplo, por exemplo 10×.")
        if not modes and not values:
            continue
        if len(values) > 1 or any(not n.isdigit() or not 0 < int(n) for n in values):
            raise ResearchError("Declare um único multiplicador inteiro positivo para o backtest.")
        n = int(values.pop()) if values else None
        if n and not modes:
            modes.add(UNLEVERAGED if n == 1 else FIXED)
        if len(modes) != 1 or not modes <= {FIXED, VENUE, UNLEVERAGED}:
            raise ResearchError("Escolha uma única política de alavancagem para o Factory.")
        mode = modes.pop()
        if mode == FIXED and n:
            return dict(mode=mode, multiplier=n)
        if mode == FIXED or n and (n != 1 or mode != UNLEVERAGED):
            raise ResearchError("Informe multiplier apenas em fixed_leverage e preserve o modo do backtest.")
        # Legacy 1x phrasing stays byte-identical unless the new field is explicit.
        if mode != UNLEVERAGED or declared:
            return dict(mode=mode)
        return None


def ground(profile, intent, ref=None):
    from .journal import ResearchError
    if FIELD in profile and (not intent or profile[FIELD] != intent):
        raise ResearchError("A alavancagem proposta diverge da solicitação do backtest.")
    if intent:
        profile[FIELD] = dict(intent, source=SOURCE)
        if intent["mode"] == VENUE:
            profile[FIELD]["snapshot"] = ref
        try:
            validate(profile)
        except ValueError as exc:
            raise ResearchError(str(exc)) from exc


def preview(profile):
    policy = profile[FIELD]
    label = ("captura BingX por contrato e lado" if snapshot(profile)
             else f"{policy.get('multiplier', 1)}×")
    return (f"Factory · {label} · patrimônio reinvestido após custos · margem isolada. "
            "Liquidação simulada pelo AlgoMaker sobre LAST da Bybit. "
            "Sem equivalência comprovada com a liquidação BingX. Vagas e alavancagem Live independentes.")
