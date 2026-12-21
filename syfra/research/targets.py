"""Resolve the console's execution destination locally. Account credentials never enter the model context."""

import json
import os
import re
import sqlite3
import unicodedata
from contextlib import closing, contextmanager
from pathlib import Path

from execution.store import (
    ExecutionError,
    account_binding,
    dispatch_lock,
    host_accounts,
    matches_registration,
    open_ledger,
)
from execution.allocation import require_allocation
from .spread_terms import requested_maximum
from .entry_terms import MARKET, requested_entry_mode, requested_exit_mode
from .sizing_terms import fixed_margin_text, requested_fixed_margin, requested_sizing_terms

PAPER = {"venue": "paper", "accountId": None}
ENVIRONMENTS = {"paper": (), "bybit": ("mainnet", "testnet"), "bingx": ("mainnet", "vst")}
ACCOUNT = re.compile(r"[A-Za-z0-9_-]{1,64}")
VENUE = re.compile(r"\b(bybit|bingx|paper)\b")
# A listing, candle or signal from Bybit is a source. A venue only routes orders
# when mentioned in an execution instruction or an answer to a destination question.
ROUTING = re.compile(
    r"\b(?:conta|subconta|carteira|corretora de execucao|destino|live|ao vivo|dinheiro real|"
    r"paper(?: trading)?|modo simulado|execut(?:e|ar|ando|aremos)|execucao|"
    r"oper(?:e|ar|ando|aremos)|negoci(?:e|ar)|(?:envi\w*|coloc\w*|rote\w*)\s+(?:as\s+)?ordens|"
    r"ordens\s+(?:n[ao]|pel[ao]|via|para))\b"
)
SOURCE = re.compile(r"\b(?:dados|sinais|candles|precos|perpetuos?|universo|catalogo|fonte|origem)\b")
MARKET_SOURCE = re.compile(
    r"\b(?:dados|sinais|candles|precos)(?:\s+de mercado)?\s+(?:vindos?\s+)?(?:d[ao]|n[ao])\s+bybit(?:\s+linear)?\b|"
    # "Execute ... com candles ... dos perpétuos da Bybit Linear" still describes data.
    # Only consume candle qualifiers, never an intervening account or order instruction.
    r"\b(?:candles|dados|precos|sinais|universo)(?:\s+(?:last|mark|fechados|de|dos?|todos|os|"
    r"\d+[mh]?|minutos?|horas?)){0,12}\s+perpetuos?(?:\s+cripto)?(?:\s+usdt)?\s+(?:da\s+)?bybit\s+linear\b|"
    r"\bbybit(?:\s+linear)?\s+(?:como|para)\s+(?:(?:a|os)\s+)?(?:fonte|dados|sinais|candles|precos|universo)\b"
)
DESTINATION = re.compile(
    r"\b(?:live|ao vivo|real|paper|simulad[ao]|carteira|conta|subconta|topbar|selecionada|destino|bybit|bingx|mainnet|testnet|vst)\b"
)
ROUTE_AFTER_SPREAD = re.compile(
    r"\b(?:(?:nao|nunca)\s+)?(?:execute|executar|opere|operar|envie|enviar|roteie|"
    r"(?:use|utilize|selecione|escolha)\s+(?:(?:a|o)\s+)?(?:conta|subconta|carteira|bybit|bingx|paper))\b"
)


class TargetIssue(ValueError):
    def __init__(self, state, message, target=None):
        super().__init__(message)
        self.state = state
        self.target = target


@contextmanager
def allocated_destination(root, target):
    """Serialize live campaign submission with changes to the selected account's split."""
    if target["venue"] == "paper":
        yield
        return
    live = Path(os.environ.get("SYFRA_EXECUTION_DIR") or (Path(root) / "live"))
    try:
        if not (live / "execution.sqlite3").is_file():
            raise ExecutionError("Conecte a conta e configure a divisão de saldo para esta campanha.", 409)
        with closing(open_ledger(live, read_only=True)) as db, dispatch_lock(db, target["accountId"]):
            row = db.execute("SELECT * FROM accounts WHERE id=?", (target["accountId"],)).fetchone()
            registry = host_accounts(live / "accounts.json")
            if (row is None or not matches_registration(row, registry.get(target["accountId"]))
                    or (row["venue"], row["env"]) != (target["venue"], target["environment"])
                    or not target.get("identity") or account_binding(row) != target["identity"]):
                raise ExecutionError("Conecte a conta original antes de iniciar a campanha live.", 409)
            require_allocation(db, row, "monitor")
            yield
    except ExecutionError as exc:
        raise TargetIssue("blocked", str(exc), target) from None


def public_target(target):
    return {k: target[k] for k in ("venue", "accountId", "environment") if k in target}


def validate_selection(value):
    if not isinstance(value, dict) or set(value) - {"venue", "accountId", "environment"}:
        raise ValueError("Seleção de execução inválida.")
    venue, account, env = value.get("venue"), value.get("accountId"), value.get("environment")
    if (
        not isinstance(venue, str)
        or venue not in ENVIRONMENTS
        or "accountId" not in value
        or (account is not None and (not isinstance(account, str) or not ACCOUNT.fullmatch(account)))
        or (env is not None and env not in ENVIRONMENTS[venue])
    ):
        raise ValueError("Conta, corretora ou ambiente inválidos.")
    return {"venue": venue, "accountId": account, **({"environment": env} if env else {})}


def live_accounts(root):
    live = Path(os.environ.get("SYFRA_EXECUTION_DIR") or (Path(root) / "live"))
    try:
        registry = host_accounts(live / "accounts.json")
        with closing(open_ledger(live, read_only=True)) as db:
            recorded = {r["id"]: r for r in db.execute("SELECT id,venue,env,uid FROM accounts")}
        result = []
        for ident, config in registry.items():
            row = recorded.get(ident)
            result.append(
                {
                    "venue": config["venue"],
                    "accountId": ident,
                    "environment": config["environment"],
                    "alias": config["alias"],
                    "identity": account_binding(row)
                    if row is not None and matches_registration(row, config)
                    else None,
                }
            )
        return result
    except (OSError, sqlite3.Error, ExecutionError) as exc:
        raise TargetIssue("blocked", "Não foi possível verificar o cadastro de contas live do host.") from exc


def capture_selection(root, value):
    selected = validate_selection(value)
    if selected["venue"] != "paper" and selected["accountId"]:
        try:
            rows = live_accounts(root)
        except TargetIssue:
            return selected
        for row in rows:
            if matches(selected, row) and row["identity"]:
                return {**selected, "environment": row["environment"], "identity": row["identity"]}
    return selected


def matches(selected, row):
    return (
        selected["venue"] == row["venue"]
        and selected["accountId"] == row["accountId"]
        and (not selected.get("environment") or selected["environment"] == row["environment"])
    )


def paper_wallet(root, requested=None):
    monitor = Path(root) / "monitor"
    registry = monitor / "wallet-registry.sqlite3"
    active = "default" if (monitor / "paper.sqlite3").is_file() else None
    if registry.is_file():
        try:
            with closing(sqlite3.connect(registry.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                active = db.execute("SELECT active FROM selection WHERE id=1").fetchone()[0]
        except (sqlite3.Error, TypeError) as exc:
            raise TargetIssue("blocked", "Não foi possível verificar a carteira paper.") from exc
    if requested and requested != active:
        raise TargetIssue(
            "blocked",
            f"Selecione a carteira paper {requested} nas configurações e retome o pedido.",
            {"venue": "paper", "accountId": requested},
        )
    return {"venue": "paper", "accountId": active}


def fold(value):
    return "".join(c for c in unicodedata.normalize("NFKD", value.casefold()) if not unicodedata.combining(c))


def mentioned(name, text):
    return bool(re.search(r"(?<![\w-])" + re.escape(fold(name)) + r"(?![\w-])", text))


def destination_clause(text, answers, evidence, *, market_entry):
    """Take only a grounded execution clause. Never treat the market universe as an account."""
    snippets = [text] + [v["answer"] for v in answers]
    if evidence and (
        not isinstance(evidence, str) or len(evidence) > 400 or not any(evidence in s for s in snippets)
    ):
        raise TargetIssue("clarification", "Em qual conta deseja executar esta pesquisa?")
    for i in range(len(snippets) - 1, -1, -1):
        chunks = re.split(
            r"[\n;!?]|(?<!\d)\.(?:\s+|$)|,\s*|\s+(?:mas|porém)\s+", snippets[i], flags=re.IGNORECASE
        )
        found = []
        for raw in chunks:
            part = fold(raw.strip())
            part = MARKET_SOURCE.sub("", part).strip()
            if "spread" in part:
                # Keep an independent routing instruction on either side of the book qualifier.
                before, _, after = part.partition("spread")
                following = ROUTE_AFTER_SPREAD.search(after)
                part = (before + " " + (after[following.start():] if following else "")).strip()
                if not DESTINATION.search(part):
                    continue
            marker = ROUTING.search(part)
            if not marker:
                if market_entry and not re.search(r"\b(?:manual|backtest|simule|simular)\b", part) and re.search(
                    r"\b(?:entradas?|aberturas?|ordens) a mercado (?:no monitor )?(?:na|da|pela|via) (?:bybit|bingx)\b", part
                ):
                    found.append(part)
                elif re.fullmatch(
                    r"(?:use|utilize)\s+(?:a\s+)?(?:bybit|bingx)(?:\s+(?:mainnet|testnet|vst))?", part
                ):
                    found.append(part)
                elif (
                    evidence
                    and fold(evidence.strip()) in part
                    and not SOURCE.search(part)
                    and re.search(r"\b(?:escolho|prefiro|quero usar|use|utilize|rodar|rode)\b", part)
                ):
                    found.append(part)  # Preserve the entire clause, including negation or qualifiers.
                continue
            if re.search(
                r"\b(?:dados|sinais|precos|candles)\s+(?:vindos?\s+)?d[ao]\s+(?:sub)?conta\b", part
            ) and not re.search(r"\b(?:execut\w*|oper\w*|ordens|negoci\w*)\b", part):
                continue
            # Both exchanges can occur in the same sentence with different roles.
            if (
                SOURCE.search(part[: marker.start()])
                and DESTINATION.search(part[marker.start() :])
                and not re.search(r"\b(?:nao|nunca|exceto|sem)\b", part[: marker.start()])
            ):
                part = part[marker.start() :]
                marker = ROUTING.search(part)
            if (
                SOURCE.search(part)
                and not VENUE.search(part[marker.start() :])
                and not re.search(r"\b(conta|carteira)\b", part)
            ):
                continue
            if DESTINATION.search(part) or re.search(
                r"\b(?:execute|opere|ordens|executar|operar)\s+(?:n[ao]|pela?|via|para)\s+", part
            ):
                found.append(part)
        if found:
            # An explicitly negated destination cannot implicitly select a different account.
            affirmed = [p for p in found if not re.search(r"\b(?:nao|nunca|exceto|sem)\b", p)]
            if not affirmed:
                raise TargetIssue(
                    "clarification", "Qual destino deseja usar para a execução, Paper, Bybit ou BingX?"
                )
            return " / ".join(affirmed)
        if i and re.search(r"conta|destino|corretora|ambiente", fold(answers[i - 1]["question"])):
            answer = fold(snippets[i].strip())
            if answer == "confirmo" and "responda confirmo" in fold(answers[i - 1]["question"]):
                continue
            return answer
    return None


def resolve_target(root, row, evidence=None, *, sweep_bracket=False, paper_execution=False, mss=False,
                   destination_only=False):
    text = MARKET_SOURCE.sub("", fold(row["body"]))
    answers = [(fold(a["question"]), MARKET_SOURCE.sub("", fold(a["answer"]))) for a in json.loads(row["answers"])]
    market = any(MARKET.search(s) for s in [text, *(a for _, a in answers)])
    target = _resolve_destination(root, row, evidence, market_entry=market)
    if destination_only or (target["venue"] == "paper" and paper_execution):
        return target
    try:
        entry_mode = requested_entry_mode(text, answers)
        if mss:
            fixed_margin = requested_fixed_margin(text, answers) if target["venue"] == "bingx" else None
            sizing = "margin_per_slot" if fixed_margin is not None else None
        else:
            sizing, fixed_margin = requested_sizing_terms(text, answers, allow_fixed_margin=target["venue"] == "bingx")
        exit_mode = requested_exit_mode(text, answers, bingx_bracket=sweep_bracket and target["venue"] == "bingx")
    except ValueError as exc:
        raise TargetIssue("clarification", str(exc)) from None
    if exit_mode:
        if target["venue"] != "bingx":
            raise TargetIssue("clarification", "O Chase contínuo do alvo de 3R exige uma conta live BingX. Qual conta deseja usar?")
        target["bingxExitMode"] = exit_mode
    if sizing:
        if target["venue"] == "paper":
            raise TargetIssue("clarification", "Qual conta live deve usar a margem dedicada ao Monitor?")
        target["positionSizing"] = sizing
        if fixed_margin is not None:
            target["marginPerSlotUsdt"] = fixed_margin_text(fixed_margin)
    if entry_mode:
        if target["venue"] == "paper" or (entry_mode in ("passive_gtc_chase", "limit_gtc", "fok") and target["venue"] != "bingx"):
            raise TargetIssue("clarification", "A entrada a mercado exige uma conta live Bybit ou BingX e os modos GTC, FOK e Chase passivo exigem BingX neste runtime.")
        target[target["venue"] + "EntryMode"] = entry_mode
    if target["venue"] != "paper":
        try:
            maximum = requested_maximum(text, answers, venue=target["venue"])
        except ValueError as exc:
            raise TargetIssue("clarification", str(exc)) from None
        if maximum is not None:
            target[target["venue"] + "EntrySpreadCapBps"] = maximum
    return target


def _resolve_destination(root, row, evidence, *, market_entry):
    selected = json.loads(row["selected_target"]) if row["selected_target"] else PAPER
    # Requests received before destination routing existed keep their paper-only authorization.
    clause = (
        destination_clause(row["body"], json.loads(row["answers"]), evidence, market_entry=market_entry)
        if row["selected_target"]
        else None
    )
    if clause is None and selected["venue"] == "paper":
        return paper_wallet(root, selected["accountId"])
    terms = clause or ""
    venues = set(VENUE.findall(terms))
    if re.search(r"\b(?:simulad[ao]|simulacao)\b", terms):
        venues.add("paper")
    if "paper" in venues and venues & {"bybit", "bingx"}:
        from .stock_universe import intent
        choices = intent([row["body"], *(a["answer"] for a in json.loads(row["answers"]))])
        if (choices and not re.search(r"\b(?:live|real|ao vivo)\b", terms)
                and venues - {"paper"} == {choices[0].get("destination")}):
            # In a stock study Paper is the wallet, the named venue supplies executable prices.
            venues = {"paper"}
            terms = re.sub(r"\b(?:bybit|bingx)\b", "", terms)
    if len(venues) > 1:
        raise TargetIssue("clarification", "Há mais de um destino no pedido. Em qual conta deseja executar?")
    if (not venues and selected["venue"] == "paper" and selected["accountId"] and
            re.search(r"\b(?:carteira|conta)\s+[\"'“]?" + re.escape(fold(selected["accountId"])) +
                      r"(?![\w-])", terms)):
        return paper_wallet(root, selected["accountId"])
    if venues == {"paper"}:
        named = re.search(r"\b(?:conta|carteira)\s+paper\s+(?:chamada\s+)?[\x22'“]?([a-z0-9_-]+)", terms)
        if not named:
            named = re.search(r"\b(?:conta|carteira)\s+[\x22'“]?([a-z0-9][a-z0-9_-]*-paper\b[a-z0-9_-]*)", terms)
        wallet = selected.get("accountId") if selected["venue"] == "paper" else None
        if named and named[1] not in {
            "de",
            "como",
            "para",
            "com",
            "da",
            "do",
            "na",
            "no",
            "e",
            "selecionada",
            "atual",
            "ativa",
        }:
            wallet = named[1]
        return paper_wallet(root, wallet)
    choices = live_accounts(root)
    names = [r for r in choices if mentioned(r["accountId"], terms) or mentioned(r["alias"], terms)]
    venue = next(iter(venues), None)
    envs = set(re.findall(r"\b(mainnet|testnet|vst)\b", terms))
    if len(envs) > 1:
        raise TargetIssue("clarification", "Escolha um único ambiente de execução para a conta.")
    environment = next(iter(envs), None)
    if clause and not names:
        # A named unknown account must not silently fall back to a configured account.
        account_name = re.search(
            r"\b(?:subconta|conta|carteira)\s+(?:(?:chamada|nomeada|de nome)\s+)?[\x22'“]?([\w-]+)", terms
        )
        if account_name and account_name[1] not in {
            "na",
            "no",
            "da",
            "do",
            "de",
            "atual",
            "selecionada",
            "exibida",
            "ativa",
            "live",
            "bybit",
            "bingx",
            "real",
            "configurada",
        }:
            raise TargetIssue("clarification", "Qual é o ID ou apelido cadastrado da conta de execução?")
        if (
            not venue
            and not environment
            and not re.search(
                r"\b(?:live|ao vivo|real|atual|selecionada|topbar|ativa)\b|barra superior", terms
            )
        ):
            raise TargetIssue(
                "clarification",
                "Qual conta de execução deve ser usada? Informe a corretora e o ID ou apelido cadastrado.",
            )
    candidates = [
        r
        for r in (names or choices)
        if (not venue or venue == r["venue"]) and (not environment or environment == r["environment"])
    ]
    preferred = next((r for r in candidates if matches(selected, r)), None)
    use_default = clause is None or (
        not names and not venue and not environment and not re.search(r"\b(?:live|ao vivo|real)\b", terms)
    )
    if use_default:
        if selected["venue"] == "paper":
            if clause and not re.search(r"\b(?:atual|selecionada|topbar|barra superior|ativa)\b", terms):
                raise TargetIssue(
                    "clarification", "Use o ID da conta ou indique o destino Paper, Bybit ou BingX."
                )
            return paper_wallet(root, selected["accountId"])
        chosen = preferred
        if not chosen:
            if not selected["accountId"]:
                raise TargetIssue(
                    "clarification",
                    "Qual conta live deve receber as ordens? Informe o ID ou apelido e a corretora.",
                )
            raise TargetIssue(
                "blocked",
                "A conta selecionada na barra superior não está cadastrada neste ambiente.",
                selected,
            )
    elif len(candidates) == 1:
        chosen = candidates[0]
    elif preferred and not names:
        chosen = preferred
    else:
        if not candidates:
            raise TargetIssue(
                "blocked",
                "Não há conta de execução cadastrada para o destino solicitado.",
                {"venue": venue, "accountId": None} if venue else None,
            )
        options = ", ".join(f"{r['accountId']} ({r['venue']} {r['environment']})" for r in candidates)
        raise TargetIssue("clarification", f"Qual conta deseja usar? {options}.")
    if not chosen["identity"]:
        raise TargetIssue(
            "blocked",
            f"Conecte a conta {chosen['accountId']} ({chosen['venue']} {chosen['environment']}) e retome o pedido.",
            chosen,
        )
    if matches(selected, chosen) and selected.get("identity") and selected["identity"] != chosen["identity"]:
        raise TargetIssue("blocked", "A identidade da conta selecionada mudou. Envie um novo pedido.", chosen)
    return {**public_target(chosen), "identity": chosen["identity"]}
