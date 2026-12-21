"""Contract read by /pesquisa. A direction pair alone never opts in to reversal."""
import re

from .journal import ResearchError
from .composition import SIGNAL_EXIT

EXIT = "stop_and_reverse"
VERSION = EXIT + "@1.1.0"
QUESTION = ("Ao receber o sinal contrário, deseja apenas encerrar e aguardar ou encerrar e solicitar "
            "a entrada oposta com Stop and Reverse?")


def selected(profile):
    return profile.get("exitMode") in (EXIT,SIGNAL_EXIT)


def guard(messages, profile):
    reverse = re.compile(r"\b(?:stop[ _-]+and[ _-]+reverse|inverta|inverter|inversao|reverta|reverter)\b")
    close = re.compile(r"\b(?:fech\w*|encerr\w*|zer\w*|saia|saida)\b.{0,60}\bsinal (?:contrario|oposto)\b")
    only = re.compile(r"\b(?:aguard\w*|apenas (?:fech|encerr|zer)\w*|sem (?:reentrada|inver\w*|reversao)|"
                      r"nao (?:inverta|reverta|use stop and reverse))\b")
    for text in reversed(messages):
        text = " ".join(text.split())
        invert, leave = reverse.search(text), close.search(text)
        no_reentry = (re.search(r"\bsem (reentrada|inversao|reversao)\b", text)
                      or re.match(r"apenas (fech|encerr|zer)", text))
        if not (invert or leave or selected(profile) and no_reentry):
            continue
        if only.search(text) or leave and not invert:
            if profile.get("exitMode")==SIGNAL_EXIT:
                return
            if selected(profile):
                if invert and not re.search(r"\b(?:nao|sem)\b.{0,15}" + reverse.pattern, text):
                    return "clarification", QUESTION
                if leave and not only.search(text):
                    return "clarification", QUESTION
                return "unsupported", "Apenas encerrar e aguardar exige uma saída sem reentrada. Esta estratégia exige inversão."
            if leave and profile.get("exitMode") != "opposite_signal":
                return "unsupported", "Esta estratégia não declarou a saída por sinal contrário sem reentrada."
            return
        if invert and profile.get("exitMode")!=EXIT:
            return "unsupported", "A estratégia selecionada não declarou Stop and Reverse para este perfil."
        return


def preflight(profile, manifest):
    if not selected(profile):
        return
    mode = profile["exitMode"]
    contract = manifest.get("positionPolicies", {}).get(mode, {})
    if not isinstance(contract, dict) or contract.get("version") != VERSION or contract.get("protocol") != 2:
        return "blocked", f"Atualize o controlador e o Monitor Paper. Confira {VERSION} no manifesto e retome o pedido."
    strategy = manifest.get("registeredStrategies", {}).get(profile["preset"], {})
    if "nativeStrategy" in profile and manifest.get("compositionIssues"):
        return "blocked", " ".join(manifest["compositionIssues"])
    if ("paper" not in contract.get("destinations", ()) or contract.get("reenter") is not (mode==EXIT)
            or contract.get("requiresFlat") is not True or contract.get("entryMode") != "market"
            or contract.get("exitMode") != "market" or contract.get("backtestLeverage") != 1
            or profile["preset"] not in contract.get("strategies", ())
            or mode not in strategy.get("exitModes",[strategy.get("exitIntent")])
            or "paper" not in strategy.get("destinations", ())):
        return "unsupported", "Esta estratégia não declarou compatibilidade com Stop and Reverse em Paper."
    if "mining" in profile:
        if not strategy.get("mining"):
            return "blocked", "O worker ainda não publica mineração para esta estratégia."
        if manifest.get("miningIssues"):
            return "blocked", " ".join(manifest["miningIssues"])
    issues = manifest.get("positionPolicyIssues")
    if issues:
        return "blocked", " ".join(issues)


def validate(profile):
    methods = profile.get("paperExecution") or {}
    if (methods.get("entryMode") != "market" or methods.get("exitMode") != "market"
            or methods.get("positionSizing") != "margin_per_slot" or "stopMode" in methods
            or profile.get("backtestSizing") != "available_equity"):
        raise ResearchError("Stop and Reverse exige Paper a mercado, margem por vaga e patrimônio disponível.")


def valid_model(model):
    proof = model.get("provenance") or {}
    return (proof.get("positionPolicy") == VERSION and proof.get("backtestLeverage") == 1
            and proof.get("accounting") == "stop_and_reverse@1.0.0"
            and all(k in proof.get("sources", {}) for k in ("position_policy.py", "position_size.py",
                                                            "position_producers.py")))


def preview(profile, model, wallet, end):
    return (f"{profile['preset']} · {profile['strategyParameters']} · {VERSION} · {model['modelsHash']}. "
            f"Factory 1×, {profile['initialCapitalUsdt']} USDT, {profile['oosDays']} dias até {end} exclusivo. "
            f"Taxa {profile['feeBps']} bps e slippage {profile['slippageBps']} bps por perna. "
            f"Paper {wallet} a mercado, {profile['paperExecution']['leverage']}×, {profile['maxPositions']} vagas. "
            "A abertura oposta exige saída confirmada e nova admissão. Responda confirmo para iniciar.")
