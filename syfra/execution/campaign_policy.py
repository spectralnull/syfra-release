"""Read AlgoMaker's published campaign terms and bind consent to a particular venue account."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from decimal import Decimal, ROUND_DOWN, localcontext
from pathlib import Path

from research.validation import V6_PRESET
from research.mss import BACKTEST_SIZING, ENTRY_WINDOW_SECONDS, MAX_POSITIONS, MONITOR_TERMS, is_mss

from .allocation import bucket_room, require_allocation
from .monitor_methods import validate as validate_monitor_methods
from .research_binding import (
    SelectionChanged,
    require_selection,
    research_target,
    selection_lock,
    selection_policy,
)
from .store import (
    ExecutionError,
    account_binding,
    encode,
    external_db,
    factory_header,
    fixed_slot_margin,
    money,
    validate_policy,
)


def selected_request(factory):
    """Select the controller's campaign-changing command across intervening starts/pauses."""
    try:
        with closing(external_db(Path(factory).parent / "control.sqlite3")) as db:
            active = db.execute("SELECT policy FROM commands ORDER BY revision DESC LIMIT 1").fetchone()
            row = db.execute(
                """SELECT request_id, command FROM commands
                   WHERE json_extract(command, '$.action') IN ('research','period','reset')
                   ORDER BY revision DESC LIMIT 1"""
            ).fetchone()
        declared_paper = json.loads(active[0]).get("paperEntries", True) if active else True
        if row and json.loads(row[1])["action"] == "reset":
            raise SelectionChanged("Factory reiniciado. Selecione uma nova pesquisa.", 409)
        selected_paper = json.loads(row[1]).get("paperEntries", True) if row else True
        if type(declared_paper) is not bool or selected_paper is not declared_paper:
            raise ValueError()
        if row:
            return row[0], not selected_paper
    except SelectionChanged:
        raise
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
        raise ExecutionError("Seleção de campanha do controlador indisponível.", 409) from None
    return None, False


def read_proposal(factory, account):
    identity = account_binding(account)
    if not identity:
        raise ExecutionError("Conecte a conta para consultar a política de execução.", 409)
    try:
        campaign, profile = factory_header(factory)
        if not isinstance(profile, dict):
            raise ValueError()
    except (KeyError, TypeError, ValueError, OSError):
        raise ExecutionError(
            "Aguardando a política de execução do AlgoMaker para esta campanha.", 409
        ) from None
    research = profile.get("research_profile", {})
    if isinstance(research, dict) and "stockUniverse" in research:
        raise ExecutionError("O Live de ações requer autorização e homologação próprias por conta.", 409)
    if "execution_policy" not in profile:
        raise ExecutionError("Aguardando a política de execução do AlgoMaker para esta campanha.", 409)
    native = profile["execution_policy"]
    mss = is_mss(research)
    equity = not mss and isinstance(research, dict) and research.get("backtestSizing") == BACKTEST_SIZING
    if not mss and isinstance(research, dict) and (
            ("backtestSizing" in research and not equity)
            or ("backtest_sizing" in profile and not equity)):
        raise ExecutionError("Dimensionamento de backtest incompatível com o perfil publicado.", 409)
    if isinstance(research, dict) and ("paperExecution" in research or "riskRewardMultiple" in research):
        raise ExecutionError("A política desta campanha pertence à carteira paper selecionada.", 409)
    try:
        if (
            not isinstance(campaign, str)
            or not campaign
            or campaign != profile["campaign_id"]
            or type(native["version"]) is not int
            or native["version"] != 1
            or native["source"] != "algomaker"
            or native["campaignId"] != campaign
            or native["sizing"] != ("margin_per_slot" if mss or equity else "fixed_quote")
            or native["balanceCap"] != "availableAtAuthorization"
            or native["universe"] != "bybit_linear_usdt_perpetuals"
            or not isinstance(native["preset"], str)
            or not native["preset"]
            or not isinstance(research, dict)
            or research.get("preset", native["preset"]) != native["preset"]
        ):
            raise ValueError()
        limits = native["limits"]
        local_terms = {"symbols", "universe", "splitPositionBudget", "bingxEntryMode", "bybitEntryMode", "bingxExitMode",
                       "exactLeverage", "positionSizing", "reviewedMarginUsdt", "marginPerSlotUsdt", "useVenueLeverage"}
        if not isinstance(limits, dict) or local_terms & limits.keys():
            raise ValueError()
        if ("exitMode" in research or "exitMode" in limits) and (
            research.get("exitMode") != "sweep_wick_3r" or limits.get("exitMode") != research["exitMode"]
        ):
            raise ValueError()
        if "maxPositions" in research:
            slots = research["maxPositions"]
            if (type(slots) is not int or not 1 <= slots <= 256
                    or type(limits.get("maxPositions")) is not int or slots != limits["maxPositions"]):
                raise ValueError()
        exact = research.get("requireLeverage10x", False)
        if type(exact) is not bool or exact is not limits.get("requireLeverage10x", False):
            raise ValueError()
        universe = {"bingx": "intersection", "bybit": "campaign"}[account["venue"]]
        if native["preset"] == V6_PRESET:
            exits = research.get("sweepExits")
            if (universe != "intersection" or V6_PRESET not in campaign or profile.get("rule_version") != V6_PRESET
                    or research.get("livePolicyVersion") != 2 or not research.get("runId")
                    or exits not in ("timed", "T8", "T16", "3R")
                    or (exits == "3R") != ("exitMode" in limits)):
                raise ValueError()
        if mss:
            if (universe != "intersection" or research.get("backtestSizing") != BACKTEST_SIZING
                    or research.get("entryWindowSeconds") != ENTRY_WINDOW_SECONDS
                    or research.get("maxPositions") != MAX_POSITIONS or exact
                    or set(limits) != {"maxPositions", "maxSlippageBps", "maxSpreadBps", "maxBasisBps", "maxQuoteAgeMs"}):
                raise ValueError()
            # This proposal becomes executable only after with_execution_terms
            # binds the research receipt and materializes the reviewed allocation.
            policy = {**limits, **MONITOR_TERMS, "symbols": [], "universe": universe}
        elif equity:
            required = {"maxPositions", "maxLeverage", "maxSlippageBps", "maxSpreadBps", "maxBasisBps", "maxQuoteAgeMs"}
            if (profile.get("backtest_sizing") != BACKTEST_SIZING or "fixed_quote_usdt" in profile
                    or "fixedQuoteUsdt" in research or "maxPositions" not in research
                    or limits.keys() - {"exitMode", "requireLeverage10x"} != required):
                raise ValueError()
            # The Factory publishes no live cash amount for an equity backtest.
            policy = {**limits, "positionSizing": "margin_per_slot", "symbols": [], "universe": universe}
        else:
            if money(profile["fixed_quote_usdt"], positive=True) != money(limits["orderCapUsdt"], positive=True):
                raise ValueError()
            if research.get("maxPositions", 1) > 1:
                limits = {**limits, "splitPositionBudget": True}
            policy = validate_policy({**limits, "symbols": [], "universe": universe}, venue=account["venue"])
            if policy.get("splitPositionBudget"):
                policy = funded_policy(policy, policy["budgetUsdt"])
    except (KeyError, ValueError, TypeError, ExecutionError):
        raise ExecutionError(
            "Política AlgoMaker inválida ou incompatível com a campanha observada.", 409
        ) from None
    if "exitPolicy" in research:
        from .roi_protection import validated
        policy["exitPolicy"] = validated(research["exitPolicy"])
        if policy["exitPolicy"]["history"]["mode"] == "destination_distance":
            from research.destination import distance_only, runtime
            if distance_only(policy["exitPolicy"]):
                raise ExecutionError("Replay BingX pendente para o Live. A mineração na Bybit segue independente.", 409)
            try:
                contract = runtime()
                snapshot = contract.frozen(Path(factory).parent, research)
                if snapshot:
                    report = json.loads(Path(factory).read_bytes())
                    if (snapshot["account"] != account["id"] or snapshot["environment"] != account["env"]
                            or snapshot["binding"] != identity or account["venue"] != "bingx"
                            or report["campaign_id"] != campaign or report["status"] != "completed"
                            or not contract.certified(report.get("destinationReplay"), research, report["approved"])
                            or not contract.verify_evidence(Path(factory).parent, report)):
                        raise ValueError()
            except (ValueError, TypeError, KeyError, OSError, EOFError):
                raise ExecutionError("A conta ou o replay BingX não confirma a equivalência. Entradas bloqueadas.", 409) from None
    request_id, live = selected_request(factory)
    if equity and not live:
        raise ExecutionError("Vincule a campanha a uma pesquisa live antes de dimensionar o Monitor.", 409)
    if native["preset"] == V6_PRESET and not live:
        raise ExecutionError("O Sweep V6-A exige uma pesquisa live vinculada à conta BingX.", 409)
    reference = hashlib.sha256(
        encode([identity, request_id, live, native, research, profile.get("catalog_id")]).encode()
    ).hexdigest()
    return {
        **({"publishedWindow": research.get("entryWindowSeconds", 30)} if live and not mss else {}),
        "source": native["source"],
        "campaignId": campaign,
        "policyRef": reference,
        "balanceCap": native["balanceCap"],
        "policy": policy,
    }, request_id if live else None


def passive_chase_proposal(proposal):
    # Version identifies the strategy's passive offset, own-side tracking and signal expiry.
    policy = validate_policy({**proposal["policy"], "bingxEntryMode": "passive_gtc_chase"}, venue="bingx")
    reference = hashlib.sha256(encode([proposal["policyRef"], "bingx-passive-gtc-chase-v1"]).encode()).hexdigest()
    return {**proposal, "policy": policy, "policyRef": reference}


def bybit_market_proposal(proposal, environment):
    policy = validate_policy({**proposal["policy"], "bybitEntryMode": "market"}, venue="bybit")
    if not money(policy["maxSlippageBps"]):
        raise ExecutionError("A entrada a mercado na Bybit exige slippage autorizado maior que zero.", 409)
    if environment == "mainnet" and not money(policy["maxBasisBps"]):
        raise ExecutionError("A política exige diferença zero em relação à referência Bybit. Use a entrada limite IOC.", 409)
    reference = hashlib.sha256(encode([proposal["policyRef"], "bybit-market-entry-v1"]).encode()).hexdigest()
    return {**proposal, "policy": policy, "policyRef": reference}


def bingx_limit_proposal(proposal, mode):
    if mode not in ("limit_gtc", "fok"):
        raise ExecutionError("Validade de entrada inválida na BingX.", 409)
    policy = validate_policy({**proposal["policy"], "bingxEntryMode": mode}, venue="bingx")
    reference = hashlib.sha256(encode([proposal["policyRef"], f"bingx-{mode}-entry-v1"]).encode()).hexdigest()
    return {**proposal, "policy": policy, "policyRef": reference}


def bingx_market_proposal(proposal):
    policy = validate_policy({**proposal["policy"], "bingxEntryMode": "market"}, venue="bingx")
    reference = hashlib.sha256(encode([proposal["policyRef"], "bingx-market-entry-v1"]).encode()).hexdigest()
    return {**proposal, "policy": policy, "policyRef": reference}


def with_execution_terms(proposal, receipt, preferred_ref=None, *, environment, reviewed_margin=None):
    """The review binds venue-specific terms to the selected request and Factory policy."""
    mss = proposal["policy"].get("useVenueLeverage") is True
    if mss and (not receipt or any(receipt.get(key) != value for key, value in MONITOR_TERMS.items())
                or "maxLeverage" in receipt or "exactLeverage" in receipt):
        raise ExecutionError("O dimensionamento e o spread do recibo não correspondem ao preset MSS.", 409)
    proposal = dict(proposal)
    published_window = proposal.pop("publishedWindow", None)
    venue_requested = not mss and receipt is not None and "useVenueLeverage" in receipt
    needs_margin = "budgetUsdt" not in proposal["policy"]
    if (needs_margin or venue_requested) and (not receipt or receipt.get("positionSizing") != "margin_per_slot"):
        raise ExecutionError("A campanha exige margem por vaga vinculada ao recibo do Monitor.", 409)
    if venue_requested and (receipt["useVenueLeverage"] is not True or published_window is None
                            or proposal["policy"].get("requireLeverage10x") or "exactLeverage" in receipt):
        raise ExecutionError("A alavancagem vigente exige uma campanha por margem sem alavancagem exata.", 409)
    fixed = receipt and "marginPerSlotUsdt" in receipt
    if fixed and (proposal["policy"].get("universe") != "intersection" or receipt.get("positionSizing") != "margin_per_slot"):
        raise ExecutionError("A margem fixa por posição exige uma campanha BingX dimensionada por margem.", 409)
    if receipt and "positionSizing" in receipt:
        if receipt["positionSizing"] != "margin_per_slot" or reviewed_margin is None:
            raise ExecutionError("Revise o dimensionamento e a margem disponível para o Monitor.", 409)
        margin = money(reviewed_margin, positive=True)
        if fixed:
            amount = receipt["marginPerSlotUsdt"]
            slot = fixed_slot_margin(amount)
            margin = min(margin, slot * proposal["policy"]["maxPositions"])
        # Decimal equality must also mean identical consent references (100 and 100.00).
        ceiling = format(margin, "f")
        if "." in ceiling:
            ceiling = ceiling.rstrip("0").rstrip(".")
        terms = {**proposal["policy"], "positionSizing": "margin_per_slot", "reviewedMarginUsdt": ceiling,
                 "budgetUsdt": ceiling, "orderCapUsdt": ceiling}
        consent = [proposal["policyRef"], "monitor-margin-per-slot-v1", ceiling]
        if fixed:
            terms.update(marginPerSlotUsdt=amount, orderCapUsdt=amount)
            consent = [proposal["policyRef"], "monitor-fixed-margin-per-slot-v1", ceiling, amount]
        if venue_requested:
            terms["useVenueLeverage"] = True
            consent.append("venue-leverage-v1")
        if not mss and (needs_margin or venue_requested):
            terms["authorizedEntryWindowSeconds"] = published_window
            consent.extend(["authorized-margin-v1", published_window])
        policy = funded_policy(terms, margin)
        if fixed or venue_requested or needs_margin:
            policy = validate_policy(policy, venue="bingx" if terms["universe"] == "intersection" else "bybit")
        reference = hashlib.sha256(encode(consent).encode()).hexdigest()
        proposal = {**proposal, "policy": policy, "policyRef": reference}
    if receipt and ("maxLeverage" in receipt or "exactLeverage" in receipt):
        ceiling = proposal["policy"]["maxLeverage"]
        raw = receipt.get("maxLeverage")
        if (not isinstance(raw, str) or len(raw) > 64
                or ("exactLeverage" in receipt and receipt["exactLeverage"] is not True)):
            raise ExecutionError("Alavancagem inválida no recibo da pesquisa.", 409)
        leverage = money(raw, positive=True)
        if not 1 <= leverage <= money(ceiling):
            raise ExecutionError(f"A alavancagem da pesquisa deve estar entre 1× e o teto de {ceiling}× do Factory.", 409)
        limits = proposal["policy"]
        if limits.get("requireLeverage10x") and leverage != 10:
            raise ExecutionError("O Factory exige alavancagem exata de 10× para esta campanha.", 409)
        policy = {**limits, "maxLeverage": format(leverage, "f")}
        if receipt.get("exactLeverage"):
            policy["exactLeverage"] = True
        reference = hashlib.sha256(encode([
            proposal["policyRef"], "research-leverage-v1", policy["maxLeverage"], bool(receipt.get("exactLeverage")),
        ]).encode()).hexdigest()
        proposal = {**proposal, "policy": policy, "policyRef": reference}
    if proposal["policy"].get("universe") == "campaign":
        receipt = receipt or {}
        if "bybitEntrySpreadCapBps" in receipt:
            cap = receipt["bybitEntrySpreadCapBps"]
            if not isinstance(cap, str) or len(cap) > 64:
                raise ExecutionError("Spread Bybit inválido no recibo da pesquisa.", 409)
            policy = validate_policy({**proposal["policy"], "maxSpreadBps": cap}, venue="bybit")
            reference = hashlib.sha256(
                encode([proposal["policyRef"], "bybit-entry-spread-v1", policy["maxSpreadBps"]]).encode()
            ).hexdigest()
            proposal = {**proposal, "policy": policy, "policyRef": reference}
        market_requested = receipt.get("bybitEntryMode") == "market"
        if market_requested or (proposal["policy"].get("exitMode") != "sweep_wick_3r" and preferred_ref not in (None, proposal["policyRef"])):
            market = bybit_market_proposal(proposal, environment)
            if market_requested or preferred_ref == market["policyRef"]:
                return market
        return proposal
    if not receipt or proposal["policy"].get("universe") != "intersection":
        return proposal
    if "bingxEntrySpreadCapBps" in receipt:
        policy = validate_policy({**proposal["policy"], "bingxEntrySpreadCapBps": receipt["bingxEntrySpreadCapBps"]}, venue="bingx")
        reference = hashlib.sha256(encode([proposal["policyRef"], policy["bingxEntrySpreadCapBps"]]).encode()).hexdigest()
        proposal = {**proposal, "policy": policy, "policyRef": reference}
    if "bingxExitMode" in receipt:
        policy = validate_policy({**proposal["policy"], "bingxExitMode": receipt["bingxExitMode"]}, venue="bingx")
        reference = hashlib.sha256(encode([proposal["policyRef"], "bingx-sweep-target-gtc-chase-v1"]).encode()).hexdigest()
        proposal = {**proposal, "policy": policy, "policyRef": reference}
    if receipt.get("bingxEntryMode") in ("limit_gtc", "fok"):
        return bingx_limit_proposal(proposal, receipt["bingxEntryMode"])
    if receipt.get("bingxEntryMode") == "market":
        return bingx_market_proposal(proposal)
    if "bingxEntryMode" in receipt and receipt["bingxEntryMode"] != "passive_gtc_chase":
        raise ExecutionError("Modo de entrada inválido no recibo da pesquisa.", 409)
    if not receipt.get("bingxEntryMode") and preferred_ref not in (None, proposal["policyRef"]):
        for mode in ("limit_gtc", "fok"):
            candidate = bingx_limit_proposal(proposal, mode)
            if candidate["policyRef"] == preferred_ref:
                return candidate
        market = bingx_market_proposal(proposal)
        if market["policyRef"] == preferred_ref:
            return market
    if receipt.get("bingxEntryMode") or (proposal["policy"].get("exitMode") != "sweep_wick_3r" and
                                         preferred_ref not in (None, proposal["policyRef"])):
        chase = passive_chase_proposal(proposal)
        if receipt.get("bingxEntryMode") or chase["policyRef"] == preferred_ref:
            return chase
    return proposal


def proposal_for_account(db, factory, account, *, expected_ref=None, research_id=None, preferred_ref=None,
                         monitor_room=None, preview=False):
    """Used for both the read-only preview and the two checks surrounding account preflight."""
    proposal, live_request = read_proposal(factory, account)
    receipt = None
    request = research_id or live_request
    if request:
        receipt = research_target(factory, request, account)
        selection = (factory, request, receipt["campaignId"], receipt["revision"])
        if preview:
            control = selection_policy(*selection)
            if control["intent"] == "pause" or control.get("monitorPaused"):
                proposal["paused"] = True
            methods = control.get("monitorExecution")
        else:
            methods = require_selection(*selection)
        if request != live_request or receipt["campaignId"] != proposal["campaignId"]:
            raise SelectionChanged("A campanha ativa difere do pedido de pesquisa.", 409)
        if methods is not None:
            proposal["monitorExecution"] = validate_monitor_methods(methods, venue=account["venue"])
    reviewed_margin = None
    if receipt and "positionSizing" in receipt:
        if preferred_ref and account["mode"] == "live" and account["campaign"] == proposal["campaignId"]:
            reviewed_margin = json.loads(account["policy"] or "{}").get("reviewedMarginUsdt")
        if reviewed_margin is None:
            if monitor_room is None:
                snap = json.loads(account["snapshot"] or "{}")
                if snap.get("available") is None or snap.get("equity") is None:
                    raise ExecutionError("Aguardando conciliação da margem disponível para o Monitor.", 409)
                monitor_room = bucket_room(db, account, snap, "monitor")
            if monitor_room <= 0:
                raise ExecutionError("A conta precisa de margem disponível para o Monitor.", 409)
            fixed = "marginPerSlotUsdt" in receipt
            reviewed_margin = (require_allocation(db, account, "monitor")
                               if fixed or receipt.get("useVenueLeverage") or proposal["policy"].get("useVenueLeverage") else monitor_room)
    requested_ref = expected_ref or preferred_ref
    if account["mode"] == "observe" and proposal.get("monitorExecution") is not None:
        # Saved methods replace the optional native entry choices for new consent.
        # An alternate ref from an older preview cannot authorize these methods.
        requested_ref = None
    proposal = with_execution_terms(proposal, receipt, requested_ref,
                                    environment=account["env"], reviewed_margin=reviewed_margin)
    rule = proposal["policy"].get("exitPolicy", {})
    if rule.get("history", {}).get("mode") == "destination_distance":
        from research.destination import runtime
        ref = runtime().pointer(rule)
        if ref:
            terms = proposal["policy"]
            frozen = runtime().load_snapshot(Path(factory).parent, ref)
            if (not receipt or receipt.get("destinationReference") != ref or not terms.get("useVenueLeverage")
                    or terms.get("bingxEntryMode", "ioc") != frozen["entryMode"]
                    or terms.get("marginPerSlotUsdt") != frozen["perSlot"]
                    or terms.get("bingxEntrySpreadCapBps") != frozen["spread"]
                    or money(terms["budgetUsdt"]) != money(frozen["budget"])):
                raise ExecutionError("A política de admissão diverge da carteira simulada.", 409)
    if expected_ref is not None and proposal["policyRef"] != expected_ref:
        raise SelectionChanged(
            "A política do AlgoMaker ou a seleção da conta mudou. Revise e confirme novamente.", 409
        )
    return proposal, receipt


def funded_policy(policy, available):
    available = money(available)
    if available <= 0:
        raise ExecutionError("A conta precisa de margem disponível em USDT para esta campanha.", 409)
    budget = min(money(policy["budgetUsdt"], positive=True), available)
    if "marginPerSlotUsdt" in policy:
        slot = fixed_slot_margin(policy["marginPerSlotUsdt"])
        if budget < slot:
            raise ExecutionError(f"A margem disponível do Monitor precisa cobrir uma vaga de {slot:f} USDT.", 409)
        return {**policy, "budgetUsdt": format(budget, "f"), "orderCapUsdt": format(slot, "f")}
    order_cap = min(money(policy["orderCapUsdt"], positive=True), budget)
    per_slot = policy.get("splitPositionBudget") or policy.get("positionSizing") == "margin_per_slot"
    if per_slot:
        # Round the division downward to keep all cash-backed reservations inside the total.
        with localcontext() as ctx:
            ctx.prec = max(ctx.prec, budget.adjusted() + 12)
            ctx.rounding = ROUND_DOWN
            slot_budget = money(policy["reviewedMarginUsdt"]) if policy.get("useVenueLeverage") else budget
            share = slot_budget / Decimal(policy["maxPositions"])
            if share >= Decimal("0.00000001"):
                share = share.quantize(Decimal("0.00000001")).normalize()
        order_cap = min(order_cap, share)
    return {**policy, "budgetUsdt": str(budget), "orderCapUsdt": format(order_cap, "f") if per_slot else str(order_cap)}


@contextmanager
def bound_selection(db, account, factory, *, bar_end=None, already_admitted=False):
    bound = db.execute("SELECT policy_ref FROM policy_subscriptions WHERE account=?", (account,)).fetchone()
    research = db.execute("SELECT * FROM research_subscriptions WHERE account=?", (account,)).fetchone()
    legacy = bound is None and research is None
    controller_db = Path(factory).parent / "control.sqlite3"
    if legacy and not controller_db.exists():
        # Older installations could operate without a research controller.
        yield
        return
    # The supervisor also takes this lock while inspecting its services.
    with selection_lock(factory, wait_seconds=0.2):
        if legacy:
            with closing(external_db(controller_db)) as controller:
                latest = controller.execute(
                    "SELECT json_extract(policy, '$.lastResetRevision') FROM commands ORDER BY revision DESC LIMIT 1"
                ).fetchone()
            if latest and latest[0]:
                raise SelectionChanged("O reset do Factory encerrou a autorização anterior.", 409)
        if bound:
            row = db.execute("SELECT * FROM accounts WHERE id=?", (account,)).fetchone()
            proposal, live_request = read_proposal(factory, row)
            receipt = research_target(factory, live_request, row) if live_request else None
            proposal = with_execution_terms(proposal, receipt, bound["policy_ref"], environment=row["env"],
                                            reviewed_margin=json.loads(row["policy"] or "{}").get("reviewedMarginUsdt"))
            if proposal["policyRef"] != bound["policy_ref"]:
                raise SelectionChanged("A autorização não corresponde à política atual do AlgoMaker.", 409)
        methods = None
        if research:
            methods = require_selection(
                factory,
                research["request_id"],
                research["campaign"],
                research["control_revision"],
                bar_end=bar_end,
                **({"already_admitted": True} if already_admitted else {}),
            )
        yield methods
