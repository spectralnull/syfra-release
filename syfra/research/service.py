"""Durable research request broker for the local Factory and signal-producing Monitor."""

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from threading import Lock

from .admission import AdmissionNotice, check_destination, check_submission, guard_dispatch
from .legacy_campaigns import import_saved
from .agent_settings import host_availability, saved_config, validate_config
from .controller import Controller
from . import backtest_leverage as leverage_policy
from . import campaigns as campaign_catalog
from . import stock_universe as stocks
from . import stock_mixed
from . import destination as destination_replay, roi_terms, composition, mining, occ, omex_study, position_policy, whatif_terms
from .interpreter import run_agent
from .journal import ResearchError, folder, get, public, session, submit, valid_id
from .mcp import endpoint
from .mss import BACKTEST_SIZING, ENTRY_WINDOW_SECONDS, INITIAL_USDT, MAX_POSITIONS, MONITOR_TERMS, is_mss, paper_orders_requested
from .sizing_terms import requested_sizing_terms
from .targets import PAPER, TargetIssue, allocated_destination, matches, paper_wallet, public_target, resolve_target
from .paper_terms import check_paper_terms, requested_reward, wallet_budget
from .validation import requested_equity, requested_venue_leverage, SMA_EXIT_MODE, SMA_PRESET, V6_PRESET, check_profile, leverage_terms, plain, position_slot_values, text_guard


def comparable_profile(profile):
    if is_mss(profile):
        return profile
    if not isinstance(profile, dict):
        return None
    result = {"oosDays": 30, "entryWindowSeconds": 30, "timeframe": "15m", **profile}
    if "backtestSizing" not in result:
        result.setdefault("fixedQuoteUsdt", 250)
    return result


def paper_destination(row):
    return (json.loads(row["resolved_target"] or "null") or PAPER)["venue"] == "paper"


def needs_paper_wallet(profile):
    return "paperExecution" in profile or profile.get("timeframe") == "2h" or stocks.FIELD in profile


def ground_monitor_slots(row, profile, explicit, fields):
    """Use a stated Monitor slot count even if the agent leaves the native optional field out."""
    if "maxPositions" not in fields or not isinstance(profile, dict) or not isinstance(explicit, list) or is_mss(profile):
        return profile, explicit
    target = json.loads(row["resolved_target"] or row["selected_target"] or "null") or {}
    if target.get("venue") not in ("bingx", "bybit"):
        return profile, explicit
    answers = json.loads(row["answers"])
    text = row["body"]
    try:
        sizing, _ = requested_sizing_terms(plain(text), [(plain(a["question"]), plain(a["answer"])) for a in answers],
                                                 allow_fixed_margin=target["venue"] == "bingx")
    except ValueError:
        return profile, explicit  # The destination validator will report the sizing conflict.
    if "maxPositions" in explicit and "maxPositions" in profile:
        return profile, explicit  # text_guard must reject an explicit conflicting count.
    if not sizing:
        return profile, explicit
    values = position_slot_values(text, answers)
    if len(values) == 1:
        value, = values
        if value >= 1 and value == int(value):
            fields = explicit if "maxPositions" in explicit else [*explicit, "maxPositions"]
            return {**profile, "maxPositions": int(value)}, fields
    return profile, explicit


def receipt_info(body, ident, revision, period, profile, *, paper=True, wallet_id=None, require_mss_paper=False):
    last = body.get("lastCommand") or {}
    mss_paper = is_mss(profile) and body.get("mssPaperExecution") is True
    if (
        last.get("action") != "research"
        or last.get("requestId") != ident
        or type(last.get("revision")) is not int
        or last["revision"] != revision + 1
        or body.get("revision") != last["revision"]
        or body.get("periodEnd") != period
        or last.get("periodEnd") != period
        or comparable_profile(body.get("researchProfile")) != comparable_profile(profile)
        or ("whatIf" in profile and (not isinstance(body.get("whatIf"),dict)
            or body["whatIf"].get("version") != "whatif@1" or body["whatIf"].get("executor") != "Factory.closed_net"
            or not re.fullmatch("[0-9a-f]{64}", str(body["whatIf"].get("sourceHash")))))
        or body.get("paperEntries", True) is not paper
        or (needs_paper_wallet(profile) and (not paper or not wallet_id or body.get("paperWalletId") != wallet_id))
        or (require_mss_paper and not mss_paper)
        or (mss_paper and (not paper or not wallet_id or body.get("paperWalletId") != wallet_id))
    ):
        return None
    ref = destination_replay.pointer(profile.get("exitPolicy")) or leverage_policy.snapshot(profile)
    return {"requestId": ident, "revision": last["revision"], "campaignId": body.get("campaignId"),
            **({"stockRevision": profile[stocks.FIELD]["revision"]} if stocks.FIELD in profile else {}),
            **({"backtestLeverage": profile["backtestLeverage"]} if "backtestLeverage" in profile
               else {"defaultBacktestLeverage": 1}),
            **({"distanceReference": ref} if ref and ("exitPolicy" not in profile or destination_replay.distance_only(profile["exitPolicy"]))
               else {"destinationReference": ref} if ref else {}),
            **({"exitPolicy":profile["exitPolicy"], "exitSource":roi_terms.runtime().SOURCE} if "exitPolicy" in profile else {}),
            **({"whatIf":body["whatIf"]} if "whatIf" in profile else {}),
            **({"paperWalletId": wallet_id} if mss_paper else {})}


def finish(root, ident, version, status, message=None, receipt=None, *, start_live=False):
    with session(root) as db:
        if status == "accepted" and receipt:
            compiled = db.execute("SELECT model FROM native_models WHERE request_id=?", (ident,)).fetchone()
            if compiled:
                receipt = {**receipt, "model": json.loads(compiled[0])}
        if status == "accepted" and get(db, ident)["status"] == "accepted":
            if receipt and receipt["campaignId"]:
                db.execute(
                    "UPDATE requests SET receipt=? WHERE id=? AND version=?",
                    (json.dumps(receipt), ident, version),
                )
            return public(get(db, ident))
        db.execute(
            """UPDATE requests SET status=?,message=?,receipt=? WHERE id=? AND version=?
                   AND status IN ('received','interpreting','interpreted','failed','blocked')""",
            (status, message, json.dumps(receipt) if receipt else None, ident, version),
        )
        if start_live and get(db, ident)["status"] == "accepted" and not (
            receipt and (receipt.get("destinationReference") or receipt.get("distanceReference"))
        ):
            db.execute("INSERT OR IGNORE INTO research_live_starts VALUES(?,'pending')", (ident,))
        return public(get(db, ident))


def recover(root, row, controller, *, before_retry=False):
    if row["profile"]:
        if omex_study.is_study(json.loads(row["profile"])):
            return None
        code, body = controller("receipt", {"requestId": row["id"]})
        if code != 200:
            if before_retry and code != 404:
                raise ResearchError(
                    "Diário do controlador indisponível. Consulte o recibo antes de retomar.", 503
                )
            return None
        # A response can arrive after the operator has resumed with a newer observed
        # revision. Only accept receipts for a dispatch actually recorded for this UUID.
        with session(root) as db:
            revisions = {r[0] for r in db.execute("SELECT revision FROM dispatches WHERE id=?", (row["id"],))}
        revision = body.get("revision")
        receipt = (
            receipt_info(
                body,
                row["id"],
                revision - 1,
                row["period_end"],
                json.loads(row["profile"]),
                paper=paper_destination(row),
                wallet_id=(json.loads(row["resolved_target"])["accountId"]
                           if row["resolved_target"] else None),
            )
            if type(revision) is int and revision - 1 in revisions
            else None
        )
        if receipt:
            return finish(
                root,
                row["id"],
                row["version"],
                "accepted",
                "Perfil aceito pelo controlador de pesquisa.",
                receipt,
                start_live=row["status"] != "accepted" and not paper_destination(row),
            )
        if before_retry:
            return finish(
                root, row["id"], row["version"], "blocked", "O UUID já possui um recibo de outra seleção."
            )
    return None


def read_request(root, ident, controller):
    if not valid_id(ident):
        raise ResearchError("UUID de pesquisa inválido.")
    with session(root) as db:
        row = get(db, ident)
        stored = row["resolved_target"] if row["status"] == "accepted" else row["selected_target"]
        check_destination(json.loads(stored or "null") or PAPER)
    if row["status"] == "accepted" and not json.loads(row["receipt"])["campaignId"]:
        return recover(root, row, controller) or public(row)
    if row["status"] in ("interpreting", "interpreted", "failed", "blocked"):
        recovered = recover(root, row, controller)
        if recovered:
            return recovered
        if row["status"] in ("interpreting", "interpreted"):
            study = omex_study.is_study(json.loads(row["profile"] or "null"))
            with (folder(root) / (ident + ".lock")).open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    record = public(row)
                    if study and row["status"] == "interpreted":
                        record.setdefault("message", "Consultando o histórico do OMEX para os ativos do estudo.")
                    return record
                return finish(
                    root,
                    ident,
                    row["version"],
                    "failed",
                    "O estudo histórico OMEX foi interrompido e pode ser retomado." if study else
                    "Interpretação interrompida sem recibo do controlador.",
                )
    return public(row)


SIZING_REJECTIONS = {
    "The running controller must load available_equity sizing.",
    "The running paper Monitor must load available_equity sizing.",
}


def dispatch_research(root, row, controller, manifest, profile, explicit, evidence=None, *, compiled=None,
                      retry_without_receipt=False):
    ident, version = row["id"], row["version"]
    readiness = (leverage_policy.preflight(profile, manifest) or roi_terms.preflight(profile, manifest)
                 or whatif_terms.preflight(profile, manifest) or position_policy.preflight(profile, manifest))
    if readiness:
        return finish(root, ident, version, *readiness)
    profile, explicit = ground_monitor_slots(row, profile, explicit, manifest["profileSchema"]["properties"])
    check_profile(profile, explicit, manifest)
    if stocks.FIELD in profile:
        try:
            target = resolve_target(root, row, evidence, destination_only=True)
            stocks.verify(root, profile[stocks.FIELD], target, stocks.now_ms())
        except (ValueError, ImportError) as exc:
            return finish(root, ident, version, "blocked", str(exc))
    mss = is_mss(profile)
    if mss and (profile.get("backtestSizing") != BACKTEST_SIZING
                or profile.get("initialCapitalUsdt") != INITIAL_USDT
                or profile.get("entryWindowSeconds") != ENTRY_WINDOW_SECONDS
                or profile.get("maxPositions") != MAX_POSITIONS
                or profile.get("timeframe") != "15m"
                or profile.keys() & {"fixedQuoteUsdt", "technicalSearch", "paperExecution",
                                     "riskRewardMultiple", "requireLeverage10x", "exitMode"}):
        raise ResearchError("Use os parâmetros publicados para o preset independente MSS.")
    distance = None
    if leverage_policy.snapshot(profile) or destination_replay.pointer(profile.get("exitPolicy")):
        destination_replay.readiness(manifest, require_replay="exitPolicy" in profile and not destination_replay.distance_only(profile["exitPolicy"]))
        # No venue I/O inside a journal transaction or an execution lock.
        if retry_without_receipt:
            destination_replay.verify(root, profile, json.loads(row["resolved_target"]), row["period_end"], refresh=True)
    with session(root) as db:
        current = get(db, ident)
        if current["version"] != version:
            raise ResearchError("A versão deste pedido mudou.", 409)
        pinned_profile = json.loads(current["profile"]) if current["profile"] else None
        # The journal owns run identity. Codex only supplies strategy parameters.
        run_id = pinned_profile.get("runId") if pinned_profile else (
            ident if manifest.get("campaignRunVersion") == 1 else None
        )
        selection = {**profile, "runId": run_id} if run_id else profile
        if pinned_profile and comparable_profile(pinned_profile) != comparable_profile(selection):
            raise ResearchError("UUID já vinculado a outro perfil.", 409)
        if current["status"] != "interpreting":
            return public(current)
        answers = json.loads(row["answers"])
        if omex_study.mentions_study(row["body"]):
            db.execute("UPDATE requests SET status='unsupported',message=? WHERE id=?",
                       ("Use o preset histórico OMEX para combinar heatmap e Position Flow com MSS.", ident))
            return public(get(db, ident))
        exit_spec = manifest["profileSchema"]["properties"].get("exitMode", {})
        guard = text_guard(
            row["body"], answers, profile,
            timeframes=manifest["profileSchema"]["properties"].get("timeframe", {}).get("enum", ("15m",)),
            supports_strict_dd="drawdownComparison" in manifest["profileSchema"]["properties"],
            supports_max_positions="maxPositions" in manifest["profileSchema"]["properties"],
            supports_wick_exit=(exit_spec.get("const") == "sweep_wick_3r" or
                                "sweep_wick_3r" in exit_spec.get("enum", ())),
        )
        if guard:
            db.execute("UPDATE requests SET status=?,message=? WHERE id=?", (*guard, ident))
            return public(get(db, ident))
        prior = json.loads(current["resolved_target"] or "null")
        pinned = prior and (current["profile"] or prior["accountId"] is not None)
        try:
            fields = manifest["profileSchema"]["properties"]
            supports_paper = "paperExecution" in fields
            target = resolve_target(root, current, evidence, sweep_bracket=profile.get("exitMode") == "sweep_wick_3r",
                                    paper_execution=supports_paper, mss=mss)
            if position_policy.selected(profile) and target["venue"] != "paper":
                raise TargetIssue("unsupported", "Stop and Reverse exige uma carteira Paper.", target)
            if mss and target["venue"] == "bybit":
                raise TargetIssue("unsupported", "Selecione Paper ou BingX para este preset MSS.", target)
            if mss and target["venue"] == "bingx":
                if target.get("bingxEntrySpreadCapBps", MONITOR_TERMS["bingxEntrySpreadCapBps"]) != MONITOR_TERMS["bingxEntrySpreadCapBps"]:
                    raise TargetIssue("unsupported", "O Monitor BingX do preset MSS usa spread máximo de 15 bps.", target)
                target.update(MONITOR_TERMS)
            try:
                check_destination(target)
            except AdmissionNotice as notice:
                raise TargetIssue("blocked", str(notice), target) from None
            paper = target["venue"] == "paper"
            mss_orders = paper and mss and paper_orders_requested(row["body"], answers)
            if mss_orders and manifest.get("registeredStrategies", {}).get(profile["preset"], {}).get("paperExecutionVersion") != 1:
                raise TargetIssue("blocked", "O runtime do Monitor precisa carregar a execução simulada do MSS.", target)
            sma = profile.get("preset") == SMA_PRESET
            v6 = profile.get("preset") == V6_PRESET
            if v6 and not paper:
                if target["venue"] != "bingx":
                    raise TargetIssue("unsupported", "Selecione Paper ou BingX para o Sweep V6-A.", target)
                capabilities = manifest.get("registeredStrategies", {}).get(V6_PRESET, {})
                if "bingx" not in capabilities.get("destinations", ()) or not run_id or not profile.get("livePolicyVersion"):
                    raise TargetIssue("blocked", "Atualize o Factory e o Monitor para Sweep V6-A na BingX.", target)
                if profile.get("sweepExits", "all") == "all":
                    raise TargetIssue("clarification", "Na BingX, escolha T8 e T16 por tempo ou 3R com stop no pavio. Cada campanha usa uma política de saída.", target)
                if (profile["sweepExits"] == "3R") != (profile.get("exitMode") == "sweep_wick_3r"):
                    raise ResearchError("A saída 3R da V6-A na BingX exige exitMode=sweep_wick_3r.")
            if v6 and paper and not profile.get("paperExecution"):
                raise ResearchError("Inclua os métodos de entrada e saída em paperExecution para a V6-A.")
            if sma and not paper:
                raise TargetIssue("unsupported", "A SMA Crossover 1.0.0 com proteção no fechamento seguinte está disponível em Paper.", target)
            if not profile.get("nativeStrategy") and roi_terms.unsupported_protection(
                [plain(row["body"]), *(plain(a["answer"]) for a in answers)], profile, allow_atr=sma
            ):
                message = {
                    "bingx": (
                        "O TP da campanha aceita um percentual de ROI bruto sobre a margem inicial. "
                        "Stop por ROI ou proteção por ATR só podem ser configurados em Actions com o "
                        "Monitor BingX pausado e valem apenas para novas posições live."
                    ),
                    "bybit": "A saída protegida desta pesquisa Bybit usa stop no pavio do sweep e alvo de 3R.",
                    "paper": ("A SMA Crossover Paper 1.0.0 usa a saída original por ATR com alvo de 3R." if sma else
                              "A saída protegida do sweep Paper usa stop no pavio e alvo configurável em R."),
                }[target["venue"]]
                raise TargetIssue("unsupported", message, target)
            if profile.get("timeframe") == "2h" and not paper:
                raise TargetIssue("unsupported", "O sweep em 2h está disponível para campanhas Paper.", target)
            simulated = paper and supports_paper
            maximum = (fields["paperExecution"].get("properties", {}).get("leverage", {}).get("maximum")
                       if simulated else manifest.get("inherited", {}).get("maxLeverage"))
            leverage, guard = leverage_terms(row["body"], answers, maximum, paper=simulated)
            if guard:
                raise TargetIssue(*guard, target)
            venue_requested = requested_venue_leverage(row["body"], answers)
            # Old interpreters omitted the explicit flag before the sizing protocol rejection.
            # Reconstruct just that expectation, then run every normal binding check below.
            expected_sizing = prior
            if (retry_without_receipt and row["message"] in SIZING_REJECTIONS and not current["receipt"]
                    and v6 and profile.get("backtestSizing") == "available_equity"
                    and prior and prior.get("venue") == "bingx" and prior.get("positionSizing") == "margin_per_slot"
                    and not prior.keys() & {"useVenueLeverage", "marginPerSlotUsdt", "exactLeverage"}
                    and venue_requested and requested_venue_leverage(row["body"], [], explicit_only=True)):
                expected_sizing = {**prior, "useVenueLeverage": True}
            if not mss and venue_requested and not (pinned_profile and prior and "useVenueLeverage" not in expected_sizing):
                if manifest.get("positionSizingVersion") != 1:
                    if "usevenueleverage" in plain(row["body"]):
                        raise TargetIssue("blocked", "Atualize o Factory para a alavancagem vigente da conta.", target)
                elif not paper:
                    if leverage.get("exactLeverage") or profile.get("requireLeverage10x"):
                        raise TargetIssue("clarification", "Escolha alavancagem vigente por lado ou alavancagem exata.", target)
                    target["useVenueLeverage"] = True
                elif "usevenueleverage" in plain(row["body"]):
                    raise TargetIssue("unsupported", "useVenueLeverage exige uma conta live.", target)
            if (not mss and not paper and (target.get("useVenueLeverage") or profile.get("backtestSizing"))
                    and target.get("positionSizing") != "margin_per_slot"):
                raise TargetIssue("clarification", "Como dividir a margem do Monitor? Informe margem por vaga e o máximo de posições.", target)
            if mss and leverage:
                raise TargetIssue("unsupported", "O Monitor BingX do MSS usa a alavancagem vigente por contrato e lado.", target)
            if not paper and ("paperExecution" in profile or "riskRewardMultiple" in profile):
                raise TargetIssue("unsupported", "Os parâmetros de execução paper exigem uma carteira simulada.", target)
            capital = None
            try:
                reward = requested_reward(row["body"], answers)
                if reward is not None:
                    if not simulated and reward != 3:
                        if target["venue"] == "bingx":
                            raise TargetIssue(
                                "unsupported",
                                "Configure o múltiplo de risco em Actions com o Monitor BingX pausado. "
                                "O backtest do sweep com stop no pavio usa alvo de 3R.",
                                target,
                            )
                        raise TargetIssue("unsupported", "O múltiplo de R solicitado exige o motor de execução paper configurável.", target)
                    if sma and (profile.get("exitMode") != SMA_EXIT_MODE or reward != 3):
                        raise TargetIssue("unsupported", "A versão 1.0.0 da SMA Crossover usa alvo fixo de 3R.", target)
                    if v6 and (profile.get("sweepExits", "all") not in ("all", "3R") or reward != 3):
                        raise ResearchError("A V6-A usa alvo fixo de 3R sobre o risco até o pavio.")
                    if not sma and not v6 and (profile.get("exitMode") != "sweep_wick_3r" or reward != Decimal(str(profile.get("riskRewardMultiple", 3)))):
                        raise ResearchError(f"Preserve o stop no extremo do sweep e o alvo de {reward}R no perfil.")
                if simulated:
                    check_paper_terms(row["body"], answers, profile, leverage)
                    capital = wallet_budget(root, target["accountId"], row["body"], answers, profile)
            except (ResearchError, TargetIssue):
                raise
            except ValueError as exc:
                raise TargetIssue("clarification", str(exc), target) from None
            if (simulated and needs_paper_wallet(profile)) or mss_orders:
                if profile.get("requireLeverage10x"):
                    raise ResearchError("Use paperExecution.leverage para a carteira simulada e remova requireLeverage10x.")
                if not target["accountId"] and stocks.FIELD not in profile:
                    raise TargetIssue("blocked", "Crie ou retome uma carteira paper em Settings para receber as ordens simuladas.", target)
            if profile.get("exitMode") == "sweep_wick_3r" and not simulated:
                if target["venue"] == "paper":
                    raise TargetIssue("unsupported", "A saída pelo pavio com alvo de 3R requer execução live Bybit ou BingX.", target)
                if target.get("bybitEntryMode") or target.get("bingxEntryMode") == "passive_gtc_chase":
                    raise TargetIssue("unsupported", "Para o stop anexado à entrada 3R, use limite IOC na Bybit ou Market ou Limit sem Chase passivo na BingX.", target)
            elif target.get("bingxExitMode"):
                raise TargetIssue("unsupported", "O Chase contínuo na saída exige o alvo de 3R do sweep.", target)
            if leverage and paper and not simulated:
                raise TargetIssue("clarification", "A qual conta live se aplica a alavancagem solicitada?")
            if (leverage or target.get("positionSizing")) and profile.get("requireLeverage10x") and leverage != {
                "maxLeverage": "10", "exactLeverage": True,
            }:
                raise ResearchError("Remova requireLeverage10x do perfil para preservar a alavancagem solicitada.")
            if leverage and not paper:
                # A retry must keep the destination already paired with the native profile.
                if not (pinned_profile and prior) or "maxLeverage" in prior:
                    target.update(leverage)
            if pinned and (
                not matches(prior, target)
                or (prior.get("identity") and prior["identity"] != target.get("identity"))
            ):
                raise TargetIssue(
                    "blocked",
                    "O destino deste pedido já foi fixado. Envie um novo pedido para outra conta.",
                    prior,
                )
            if current["profile"] and prior and any(
                prior.get(key) != target.get(key) for key in ("bingxEntrySpreadCapBps", "bybitEntrySpreadCapBps")
            ):
                raise TargetIssue("blocked", "O spread deste pedido já foi fixado. Envie uma nova pesquisa para alterá-lo.", prior)
            if current["profile"] and prior and any(
                prior.get(key) != target.get(key) for key in ("bingxEntryMode", "bybitEntryMode")
            ):
                raise TargetIssue("blocked", "O modo de entrada deste pedido já foi fixado.", prior)
            if current["profile"] and prior and prior.get("bingxExitMode") != target.get("bingxExitMode"):
                raise TargetIssue("blocked", "O modo de saída deste pedido já foi fixado.", prior)
            if current["profile"] and prior and any(
                expected_sizing.get(key) != target.get(key) for key in ("positionSizing", "useVenueLeverage", "marginPerSlotUsdt")
            ):
                raise TargetIssue("blocked", "O dimensionamento deste pedido já foi fixado. Envie uma nova pesquisa para alterá-lo.", prior)
            if target.get("positionSizing") and not mss and "maxPositions" not in explicit:
                question = ("Qual é o máximo de posições simultâneas do Monitor?" if "marginPerSlotUsdt" in target else
                            "Em quantas posições simultâneas deve ser dividida a margem do Monitor?")
                raise TargetIssue("clarification", question, target)
            if current["profile"] and prior and any(
                prior.get(key) != target.get(key) for key in ("maxLeverage", "exactLeverage")
            ):
                raise TargetIssue("blocked", "A alavancagem deste pedido já foi fixada.", prior)
            if target["venue"] != "paper" and manifest.get("executionRoutingVersion") != 1:
                raise TargetIssue(
                    "blocked", "Atualize o runtime de pesquisa para selecionar uma conta live.", target
                )
            if manifest.get("algoMakerPolicyVersion") != 1:
                raise TargetIssue(
                    "blocked",
                    "Atualize o Factory para preparar a pesquisa no AlgoMaker e publicar a política da campanha.",
                    target,
                )
            if "exitPolicy" in profile or leverage_policy.snapshot(profile):
                distance = destination_replay.verify(root, selection, target, row["period_end"])
                if distance:
                    target["destinationReference"] = destination_replay.pointer(profile.get("exitPolicy")) or leverage_policy.snapshot(profile)
                    target["destinationCoverage"] = destination_replay.coverage(distance)
                    if distance.get("replayGap"):
                        target["destinationReplayGap"] = distance["replayGap"]
                elif destination_replay.automatic([plain(row["body"]), *(plain(a["answer"]) for a in answers)]):
                    raise TargetIssue("blocked", "Falta a captura verificada da conta de execução.", target)
        except TargetIssue as issue:
            if issue.target and not pinned:
                pending = public_target(issue.target)
                if issue.target.get("identity"):
                    pending["identity"] = issue.target["identity"]
                db.execute(
                    "UPDATE request_targets SET resolved=? WHERE request_id=?",
                    (json.dumps(pending), ident),
                )
            db.execute("UPDATE requests SET status=?,message=? WHERE id=?", (issue.state, str(issue), ident))
            return public(get(db, ident))
        db.execute("UPDATE request_targets SET resolved=? WHERE request_id=?", (json.dumps(target), ident))
        db.execute(
            "UPDATE requests SET status='interpreted',profile=?,explicit=? WHERE id=?",
            (json.dumps(selection, sort_keys=True), json.dumps(sorted(set(explicit))), ident),
        )
    # Compile the same native strategy variants that the Factory will evaluate,
    # outside the SQLite transaction. This operation never starts a campaign.
    code, prepared = compiled if compiled is not None else controller("prepare", {"profile": profile})
    if code != 200:
        return finish(
            root,
            ident,
            version,
            "blocked",
            prepared.get("error") or "AlgoMaker não confirmou o perfil da pesquisa.",
        )
    model = prepared.get("model")
    if (
        comparable_profile(prepared.get("profile")) != comparable_profile(profile)
        or ("backtestLeverage" in profile and prepared.get("backtestLeverage") != leverage_policy.CAPABILITY)
        or ("exitPolicy" in profile and prepared.get("exitPolicy") != manifest.get("exitPolicy"))
        or ("whatIf" in profile and prepared.get("whatIf") != manifest["whatIf"])
        or not isinstance(model, dict)
        or set(model) != ({"engine", "version", "signals", "ruleHash", "modelsHash"}
                          | ({"provenance"} if position_policy.selected(profile) else set()))
        or (position_policy.selected(profile) and not position_policy.valid_model(model))
        or (profile["preset"] == occ.PRESET and not occ.valid_model(model, profile))
        or model["engine"] != "AlgoMaker"
        or (not composition.valid_model(model,profile) if profile["preset"]==composition.PRESET
            else model["signals"] != "QuantInsight")
        or not isinstance(model["version"], str)
        or not re.fullmatch(r"\d+\.\d+\.\d+", model["version"])
        or any(
            not isinstance(model[k], str) or not re.fullmatch(r"[0-9a-f]{64}", model[k])
            for k in ("ruleHash", "modelsHash")
        )
    ):
        return finish(
            root,
            ident,
            version,
            "blocked",
            "O modelo preparado pelo AlgoMaker não corresponde ao perfil solicitado.",
        )
    with session(root) as db:
        current = get(db, ident)
        if current["version"] != version or current["status"] != "interpreted":
            return public(current)
        previous = db.execute("SELECT model FROM native_models WHERE request_id=?", (ident,)).fetchone()
        if previous and json.loads(previous[0]) != model:
            db.execute(
                "UPDATE requests SET status='blocked',message=? WHERE id=?",
                ("O modelo do AlgoMaker mudou. Envie um novo pedido para usar a nova versão.", ident),
            )
            return public(get(db, ident))
        db.execute("INSERT OR IGNORE INTO native_models VALUES(?,?)", (ident, json.dumps(model)))
        preview = ""
        if position_policy.selected(profile):
            present = {occ.PRESET:occ.preview, composition.PRESET:composition.preview}.get(
                profile["preset"],position_policy.preview)
            preview = present(profile, model, target["accountId"], row["period_end"])
        if ("whatIf" in profile or "exitPolicy" in profile or "backtestLeverage" in profile) and not preview:
            destination = ("Paper" if target["venue"] == "paper" else
                           f"Live · {target['venue']} · {target.get('environment') or ''}")
            preview = (f"{profile['preset']} · {destination} · {target['accountId']} · {row['period_end']} UTC · "
                       f"{model['modelsHash'][:12]}. Responda confirmo para iniciar esta pesquisa.")
        if "whatIf" in profile:
            preview = whatif_terms.preview(profile, prepared["whatIf"]) + "\n" + preview
        if "exitPolicy" in profile:
            preview = roi_terms.preview(profile) + "\n" + preview
        if distance:
            preview = destination_replay.preview(profile, distance, manifest) + "\n" + preview
        if "backtestLeverage" in profile:
            preview = leverage_policy.preview(profile) + "\n" + preview
        elif preview and not distance and not position_policy.selected(profile):
            preview = "Factory · alavancagem padrão de 1× no backtest.\n" + preview
        if stocks.FIELD in profile:
            universe = profile[stocks.FIELD]
            note = stocks.preview(universe, profile["oosDays"])
            terms = profile.get("paperExecution", {})
            if capital is not None and terms.get("positionSizing") == "margin_per_slot":
                n = profile["maxPositions"]
                note += (f"\nCarteira Paper {target['accountId']} · capital inicial de {capital} USDT · "
                         f"{n} vagas de {capital / n} USDT iniciais · {terms.get('leverage', 1)}×. "
                         "A margem efetiva depende do saldo, das reservas, das taxas e do lote.")
            if universe["destination"] != universe["source"]:
                note += "\nA confirmação inicia apenas o estudo na origem. O Paper cruzado precisa do replay do livro de destino."
            elif not profile.get("paperExecution"):
                note += "\nSem política de execução Paper. Esta seleção não abre novas posições."
            if not target["accountId"]:
                db.execute("UPDATE requests SET status='blocked',message=? WHERE id=?",
                           (note + "\nSelecione a carteira Paper para criar uma nova prévia.", ident))
                return public(get(db, ident))
            preview = note + "\n" + (preview or f"{profile['preset']} · {model['modelsHash'][:12]} · "
                                       "Responda confirmo para iniciar esta pesquisa em Paper.")
        if preview:
            if not any(a["question"] == preview and plain(a["answer"]).strip() == "confirmo" for a in answers):
                db.execute("UPDATE requests SET status='clarification',message=? WHERE id=?", (preview, ident))
                return public(get(db, ident))
        db.execute("INSERT OR IGNORE INTO dispatches VALUES(?,?)", (ident, row["revision"]))
    cmd = {
        "requestId": ident,
        "expectedRevision": row["revision"],
        "periodEnd": row["period_end"],
        "profile": selection,
    }
    if position_policy.selected(profile):
        cmd["modelHash"] = model["modelsHash"]
    if "whatIf" in profile:
        cmd["whatIfSource"] = prepared["whatIf"]["sourceHash"]
    paper = target["venue"] == "paper"
    if not paper:
        cmd["paperEntries"] = False
    elif needs_paper_wallet(selection) or mss_orders:
        cmd["paperWalletId"] = target["accountId"]
    try:
        if "paperWalletId" in cmd:
            paper_wallet(root, cmd["paperWalletId"])
        with allocated_destination(root, target):
            code, body = controller("research", cmd)
    except TargetIssue as issue:
        return finish(root, ident, version, "blocked", str(issue))
    return submit_profile(root, row, cmd, code, body, controller)


def submit_profile(root, row, cmd, code, body, controller):
    ident, version = row["id"], row["version"]
    receipt = receipt_info(body, ident, cmd["expectedRevision"], cmd["periodEnd"], cmd["profile"],
                           paper=cmd.get("paperEntries", True), wallet_id=cmd.get("paperWalletId"),
                           require_mss_paper=is_mss(cmd["profile"]) and bool(cmd.get("paperWalletId")))
    if receipt and "whatIf" in cmd["profile"] and receipt["whatIf"]["sourceHash"] != cmd.get("whatIfSource"):
        receipt = None
    if code in (200, 202) and receipt:
        return finish(
            root, ident, version, "accepted", "Perfil aceito pelo controlador de pesquisa.", receipt,
            start_live=not cmd.get("paperEntries", True),
        )
    with session(root) as db:
        current = get(db, ident)
    saved = recover(root, current, controller)
    if saved:
        return saved
    return finish(
        root,
        ident,
        version,
        "blocked" if code == 409 else "failed",
        body.get("error") or "O controlador não confirmou o início da pesquisa.",
    )


def interpret(root, ident, version, controller, model=None, *, runtime=None):
    if not valid_id(ident):
        raise ResearchError("UUID de pesquisa inválido.")
    with (folder(root) / (ident + ".lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with session(root) as db:
            row = get(db, ident)
            if row["version"] != version or row["status"] != "received":
                return
            db.execute("UPDATE requests SET status='interpreting',message=NULL WHERE id=?", (ident,))
            saved = db.execute("SELECT * FROM campaign_restores WHERE request_id=?", (ident,)).fetchone()
        try:
            recovered = recover(root, row, controller, before_retry=True)
            if recovered:
                return recovered
            if saved:
                return campaign_catalog.activate(root, row, saved, controller, runtime=runtime)
            code, manifest = controller("capabilities")
            if code != 200 or manifest.get("version") != 1:
                raise ResearchError(
                    "O runtime do Factory e Monitor precisa publicar o manifesto de pesquisa v1.", 503
                )
            serial = Lock()
            schema = manifest["profileSchema"]
            composable = "technicalSearch" in schema["properties"] or "nativeComposition" in manifest
            supports_study = omex_study.PRESET in manifest.get("registeredStrategies", {})
            instructions = [row["body"], *(a["answer"] for a in json.loads(row["answers"]))]
            messages = [plain(text) for text in instructions]
            if stocks.REQUEST.search(messages[0]) and "estudo nativo offline" in messages[0]:
                from .stock_native import request_registered
                command = re.fullmatch(
                    r"(?:/pesquisa\s+)?perpetuos (de acoes|tradfi)\.?\s+estudo nativo offline ([0-9a-f]{64})\.?",
                    stocks.fold(instructions[0]).strip())
                if not command or len(instructions) != 1:
                    return finish(root, ident, version, "blocked",
                                  "Use o comando completo do plano registrado. Alterações exigem nova revisão.")
                target = json.loads(row["selected_target"] or "null") or PAPER
                if target["venue"] != "paper":
                    return finish(root, ident, version, "blocked",
                                  "Estudos offline usam apenas históricos locais, sem conta Live.")
                try:
                    result = request_registered(root, command[2], stocks.now_ms())
                    expected = stocks.ASSET if command[1] == "de acoes" else stocks.TRADFI
                    if any(u["assetClass"] != expected for u in result["stockStudies"]):
                        raise ValueError("A classe do estudo arquivado diverge da solicitação.")
                except ValueError as exc:
                    return finish(root, ident, version, "blocked", str(exc))
                return finish(root, ident, version, "studied", result.pop("message"), result)
            historical = leverage_policy.requested(messages)
            by_side = historical and historical["mode"] == leverage_policy.VENUE
            if historical:
                readiness = leverage_policy.preflight({"backtestLeverage": historical}, manifest)
                if readiness:
                    return finish(root, ident, version, *readiness)
            # A stale process is a recoverable operational block. Do not let an
            # exploratory MCP error turn it into a model verdict of "unsupported".
            if not row["profile"] and any("roi" in line and ("take profit" in line or "tp " in line) for line in messages):
                readiness = roi_terms.preflight({"exitPolicy":{}}, manifest)
                if readiness:
                    return finish(root, ident, version, *readiness)
            if not row["profile"] and whatif_terms.requested(messages):
                readiness = whatif_terms.readiness(manifest)
                if readiness:
                    return finish(root, ident, version, *readiness)
            if row["profile"] and version > 1:
                # A controller retry already has an immutable interpreted profile.
                parameters = json.loads(row["profile"])
                parameters.pop("runId", None)
                if omex_study.is_study(parameters):
                    omex_study.queue(root, row, parameters, json.loads(row["explicit"] or "[]"))
                    with session(root) as db:
                        pending = get(db, ident)
                    return complete_omex(root, pending)
                # recover(before_retry=True) has verified there is no controller receipt.
                return dispatch_research(root, row, controller, manifest, parameters,
                                         json.loads(row["explicit"] or "[]"),
                                         retry_without_receipt=True)

            capture = None
            choices = stocks.intent(instructions)
            universe = None
            if choices:
                capability = manifest.get(stocks.FIELD, {})
                if capability.get("version") != stocks.VERSION or not capability.get("catalog"):
                    return finish(root, ident, version, "blocked",
                                  "O worker precisa carregar o catálogo stock_perpetuals@1 do QuantInsight Lite.")
                if by_side or destination_replay.automatic(messages):
                    return finish(root, ident, version, "blocked",
                                  "A captura de alavancagem da carteira cripto não identifica as listagens de ações. "
                                  "Preserve a referência por contrato e lado para esta modalidade.")
                target = resolve_target(root, row, destination_only=True)
                check_destination(target)
                selections, gaps = [], []
                if any(c.get("marketClass") == "mixed" for c in choices):
                    if (target["venue"] != "paper" or capability["sources"]["bybit"].get("mixedPaper")
                            != stock_mixed.MIXED):
                        return finish(root, ident, version, "blocked",
                                      "A combinação exige o worker com catálogo misto e uma carteira Paper Bybit.")
                if target["venue"] == "paper":
                    for choice in choices:
                        try:
                            stocks.catalogs.refresh_native(root, stocks.now_ms(), exchange=choice["source"], bootstrap=True)
                        except (ValueError, OSError) as exc:
                            gaps.append(str(exc))
                at = stocks.now_ms()
                for choice in choices:
                    try:
                        selections.append(stocks.resolve(root, choice, target, at))
                    except (ValueError, ImportError) as exc:
                        gaps.append(f"{choice['source']} · {exc}")
                if not selections:
                    return finish(root, ident, version, "blocked", "\n".join(gaps))
                universe = selections[0]
                unavailable = [u for u in selections if not capability["sources"][u["source"]]["factory"]]
                if len(choices) > 1 or not universe["symbols"] or unavailable or target["venue"] != "paper":
                    if len(choices) > 1:
                        gaps.append("Os estudos têm livros separados. O controlador mantém uma fonte por campanha.")
                    if not universe["symbols"]:
                        gaps.append("Nenhum instrumento elegível neste recorte.")
                    for selection in unavailable:
                        gaps.append(capability["sources"][selection["source"]].get("reason") or
                                    "Fonte sem adaptador nativo do Factory.")
                    if target["venue"] != "paper":
                        gaps.append("Live de perpétuos TradFi sem homologação de identidade, limites e proteção por conta.")
                    return finish(root, ident, version, "blocked",
                                  "\n".join([*(stocks.preview(u) for u in selections), *gaps]),
                                  {"stockStudies": selections, "authorization": "none"})
            if not destination_replay.automatic(messages) and any(
                    "replay" in line and "bingx" in line and "destination_distance" in line for line in messages):
                return finish(root, ident, version, "blocked",
                              "O replay exige captura da conta. Para declaração manual use exitReferences sem o replay de carteira.")
            if destination_replay.automatic(messages) or by_side:
                try:
                    capture = destination_replay.capture(root, row, messages, manifest)
                except TargetIssue:
                    raise
                except Exception:
                    return finish(root, ident, version, "blocked",
                                  "Captura BingX indisponível. Verifique a API, identidade, modo One-way e margem do Monitor.")
            equity_requested = (bool(historical) or requested_equity(row["body"], json.loads(row["answers"]))
                                or bool(universe and any(re.search(r"\breinvestimento a 1[x×]", line)
                                                         for line in messages)))

            def effective(profile):
                if not isinstance(profile, dict):
                    raise ResearchError("Informe o plano como objeto.")
                if stocks.FIELD in profile:
                    raise ResearchError("Somente o host pode vincular a revisão de instrumentos ao plano.")
                if universe:
                    if omex_study.is_study(profile) or not composable:
                        raise ResearchError("Este motor não publicou suporte ao catálogo de ações.", 409)
                    if "symbols" in profile and sorted(profile["symbols"]) not in (universe["requested"], universe["symbols"]):
                        raise ResearchError("A lista proposta diverge dos símbolos nativos solicitados.")
                    profile = {k: v for k, v in profile.items() if k not in ("symbols", "symbolUniverse")}
                    profile[stocks.FIELD] = universe
                    profile["symbolUniverse"] = stock_mixed.profile_class(universe)
                    profile["venue"] = universe["source"] + "_linear"
                if supports_study and omex_study.is_study(profile):
                    if historical or "backtestLeverage" in profile:
                        raise ResearchError("O estudo OMEX não publica o livro individual para alavancagem.")
                    if "whatIf" in profile or whatif_terms.requested(messages):
                        raise ResearchError("O estudo OMEX não publica um livro de operações para WhatIf.")
                    return omex_study.normalize_profile(profile)
                if not composable:
                    return profile
                preset = profile.get("preset", manifest["defaults"]["preset"])
                if not isinstance(preset, str):
                    raise ResearchError("Informe um preset publicado no manifesto do Factory.")
                defaults = manifest.get("presetDefaults", {}).get(preset, {})
                base = manifest["defaults"]
                if not is_mss(profile) and equity_requested:
                    profile = {"backtestSizing": BACKTEST_SIZING, **profile}
                base = {**base, **defaults}
                # Only an explicit historical instruction may change the Factory multiplier.
                base.pop(leverage_policy.FIELD, None)
                if historical is None and profile.get(leverage_policy.FIELD) == {"mode": leverage_policy.UNLEVERAGED}:
                    # A model may restate the ordinary 1× default. Keep the original
                    # sizing and exits, including profiles outside the isolated ledger.
                    profile = profile.copy()
                    del profile[leverage_policy.FIELD]
                if is_mss(profile) or position_policy.selected(defaults) or "backtestSizing" in profile:
                    base.pop("fixedQuoteUsdt", None)
                result = {**base, **profile}
                if preset==composition.PRESET and "exitMode" not in profile:
                    raise ResearchError("Declare a saída da estratégia composta para preservar a intenção.")
                mining.configure(result, manifest)
                composition.validate(result,manifest)
                if preset == occ.PRESET:
                    values = occ.periods(result.get("strategyParameters"))
                    result["strategyParameters"] = {"ema_period": values[0] if len(values) == 1 else values}
                if position_policy.selected(defaults) and isinstance(result.get("paperExecution"), dict):
                    result["paperExecution"] = {**defaults["paperExecution"], **result["paperExecution"]}
                if preset == V6_PRESET and "exitMode" in profile and "sweepExits" not in profile:
                    result["sweepExits"] = "3R"
                if preset == V6_PRESET and result.get("sweepExits") == "3R" and "paperExecution" not in result:
                    result.setdefault("exitMode", "sweep_wick_3r")
                if isinstance(result.get("symbols"), list) and all(isinstance(s, str) for s in result["symbols"]):
                    result["symbols"] = sorted(result["symbols"])
                if capture:
                    result, _ = ground_monitor_slots(row, result, list(profile), schema["properties"])
                sizing_only = bool(by_side and not roi_terms.parse(messages) and not destination_replay.automatic(messages))
                refs = destination_replay.bind(root, capture, result, manifest, sizing_only=sizing_only) if capture else None
                roi_terms.ground(messages, result, originals=instructions, captured=None if sizing_only else refs)
                if capture and not sizing_only and not result.get("exitPolicy"):
                    raise TargetIssue("blocked", "Defina o gatilho de ROI para a equivalência com o destino.")
                ref = refs if sizing_only else destination_replay.pointer(result.get("exitPolicy"))
                leverage_policy.ground(result, historical, ref)
                return result

            def policy_check(proposed):
                return (roi_terms.preflight(proposed, manifest) or whatif_terms.preflight(proposed, manifest)
                        or whatif_terms.guard(messages, proposed)
                        or position_policy.preflight(proposed, manifest)
                        or position_policy.guard(messages, proposed)
                        or composition.guard(messages,proposed)
                        or (occ.guard(messages, proposed) if proposed.get("preset") == occ.PRESET else None))

            def explore(*, profile=None, grammar=False, codes=None):
                if type(grammar) is not bool or (
                    codes is not None and (not grammar or not isinstance(codes, list) or len(codes) > 32
                                           or any(not isinstance(code, str) or len(code) > 96 for code in codes))
                ) or (grammar and profile is not None):
                    raise ResearchError("Consulte a gramática ou informe um plano para compilar.")
                if grammar:
                    code, body = controller("grammar", {"codes": codes or []})
                elif profile is not None:
                    proposed = effective(profile)
                    if supports_study and omex_study.is_study(proposed):
                        code, body = 200, {"profile": proposed, "evaluation": manifest["registeredStrategies"][omex_study.PRESET]}
                    else:
                        issue = policy_check(proposed)
                        if issue:
                            raise ResearchError(issue[1])
                        check_profile(proposed, list(proposed), manifest)
                        code, body = controller("prepare", {"profile": proposed})
                else:
                    return manifest
                if code != 200:
                    raise ResearchError(body.get("error") or "O motor não confirmou a consulta.")
                return body

            def dispatch(profile, explicit, execution_clause=None):
                with serial:
                    try:
                        proposed = effective(profile)
                    except TargetIssue as exc:
                        return finish(root, ident, version, "blocked", str(exc))
                    if universe and isinstance(explicit, list):
                        explicit = [k for k in explicit if k not in ("symbols", "symbolUniverse")] + [stocks.FIELD]
                    if supports_study and omex_study.is_study(proposed):
                        if not omex_study.mentions_study(row["body"]):
                            raise ResearchError("O texto precisa solicitar o preset OMEX ou a combinação de heatmap e Position Flow.")
                        if execution_clause:
                            raise ResearchError("O preset OMEX executa um estudo histórico na seleção Paper.")
                        return omex_study.queue(root, row, proposed, explicit)
                    if (not is_mss(proposed) and proposed.get("backtestSizing") == BACKTEST_SIZING
                            and isinstance(explicit, list) and "backtestSizing" not in explicit
                            and equity_requested):
                        explicit = [*explicit, "backtestSizing"]
                    proposed, explicit = ground_monitor_slots(row, proposed, explicit, schema["properties"])
                    if "exitPolicy" in proposed and "exitPolicy" not in explicit:
                        explicit = [*explicit, "exitPolicy"]
                    if "backtestLeverage" in proposed and "backtestLeverage" not in explicit:
                        explicit = [*explicit, "backtestLeverage"]
                    elif (isinstance(explicit, list) and "backtestLeverage" not in proposed
                          and "backtestLeverage" in profile):
                        explicit = [key for key in explicit if key != "backtestLeverage"]
                    issue = policy_check(proposed)
                    if issue:
                        return finish(root, ident, version, *issue)
                    compiled = None
                    if composable:
                        check_profile(proposed, explicit, manifest)
                        compiled = controller("prepare", {"profile": proposed})
                        if compiled[0] in (400, 422):
                            # A translation can be repaired before binding the request ID.
                            raise ResearchError(compiled[1].get("error") or "O motor recusou a composição.")
                    return dispatch_research(
                        root, row, controller, manifest, proposed, explicit, execution_clause, compiled=compiled
                    )

            with endpoint(schema, dispatch, explore if composable or supports_study else None,
                          require_motor=model is None) as (url, token):
                output = (model or run_agent)(manifest, row, url, token)
            if (
                output.get("outcome") in ("clarification", "unsupported")
                and isinstance(output.get("message"), str)
                and output["message"].strip()
            ):
                status, message = output["outcome"], output["message"][:2000]
            else:
                status, message = "failed", "O agente encerrou sem um recibo da ferramenta de pesquisa."
        except (TargetIssue, ResearchError) as exc:
            status, message = "blocked" if isinstance(exc, TargetIssue) or exc.status == 409 else "failed", str(exc)
        except Exception:  # noqa: BLE001 -- recover independently committed receipts
            status, message = "failed", "Falha na interpretação. Consulte o pedido para retomar."
        with session(root) as db:
            current = get(db, ident)
        if current["status"] == "interpreted" and omex_study.is_study(json.loads(current["profile"] or "null")):
            return complete_omex(root, current)
        if current["status"] not in ("interpreting", "interpreted"):
            return public(current)
        return recover(root, current, controller) or finish(root, ident, version, status, message)


def complete_omex(root, row):
    try:
        return omex_study.run_pending(root, row)
    except ResearchError as exc:
        status = "blocked" if exc.status in (409, 503) else "failed"
        return finish(root, row["id"], row["version"], status, str(exc))
    except (OSError, sqlite3.Error, TypeError, ValueError, KeyError):
        return finish(root, row["id"], row["version"], "failed", "Falha ao materializar o estudo histórico OMEX.")


def read_json_command():
    raw = sys.stdin.buffer.read(32769)
    if len(raw) > 32768:
        raise ResearchError("Pedido de pesquisa muito longo.", 413)
    return json.loads(raw)


def research_settings(root, *, update=False):
    if update:
        command = read_json_command()
        try:
            config = validate_config(command)
        except ValueError as exc:
            raise ResearchError(str(exc)) from exc
    with session(root) as db:
        if update:
            db.execute("INSERT INTO research_settings VALUES(1,?) ON CONFLICT(id) DO UPDATE SET config=excluded.config",
                       (json.dumps(config),))
        else:
            config = saved_config(db)
    return {"config": config, "availability": host_availability()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("action", choices=("submit", "read", "interpret", "campaigns", "restore", "start-live",
                                           "rename", "delete", "export", "study-report", "settings", "save-settings"))
    parser.add_argument("ident", nargs="?")
    parser.add_argument("version", nargs="?", type=int)
    args = parser.parse_args()
    os.umask(0o077)
    root, runtime = args.state_dir.resolve(), args.runtime.resolve()
    controller = Controller(root, runtime)
    base = Path(os.environ.get("SYFRA_CAMPAIGN_BASE") or root).resolve()
    scope = os.environ.get("SYFRA_CAMPAIGN_SCOPE")
    if scope:
        controller = guard_dispatch(base, root, scope, controller)
    try:
        if args.action in ("settings", "save-settings"):
            body = research_settings(base, update=args.action == "save-settings")
            print(json.dumps({"status": 200, "body": body}, ensure_ascii=False))
            return
        if args.action == "study-report":
            body = omex_study.read_report(root, args.ident)
            print(json.dumps({"status": 200, "body": body}, ensure_ascii=False, separators=(",", ":")))
            return
        if args.action == "start-live":
            from .live_start import start_for_research
            start_for_research(root, args.ident)
            return
        if args.action == "interpret":
            result = interpret(root, args.ident, args.version, controller, runtime=runtime)
            if (result and result["status"] == "accepted" and not result.get("destinationReference")
                    and (result.get("target") or PAPER)["venue"] != "paper"):
                from .live_start import start_for_research
                start_for_research(root, result["requestId"])
            return
        if scope and args.action in ("campaigns", "rename", "delete", "export", "restore"):
            import_saved(base, root, scope)
        if args.action in ("campaigns", "rename", "delete", "export"):
            if args.action != "campaigns" and not valid_id(args.ident):
                raise ResearchError("Identificador de campanha inválido.")
            if args.action == "campaigns":
                body = campaign_catalog.campaigns(root)
            elif args.action == "rename":
                cmd = read_json_command()
                if not isinstance(cmd, dict) or set(cmd) != {"name"}:
                    raise ResearchError("Envie o nome da campanha.")
                body = campaign_catalog.rename_campaign(root, args.ident, cmd["name"])
            elif args.action == "delete":
                body = campaign_catalog.delete_campaign(root, args.ident)
            else:
                body = campaign_catalog.export_campaign(root, args.ident)
            print(json.dumps({"status": 200, "body": body}, ensure_ascii=False))
            return
        if args.action in ("submit", "restore"):
            cmd = read_json_command()
            if scope:
                check_submission(base, root, scope, cmd, restore=args.action == "restore",
                                 confirmation=os.environ.get("SYFRA_CPU_CONFIRMATION"))
            if isinstance(cmd, dict) and cmd.get("version") and valid_id(cmd.get("requestId")):
                read_request(root, cmd["requestId"], controller)
            confirmed = bool(scope and isinstance(cmd, dict) and os.environ.get("SYFRA_CPU_CONFIRMATION")
                             and os.environ["SYFRA_CPU_CONFIRMATION"] == cmd.get("requestId"))
            if args.action == "restore":
                if isinstance(cmd, dict) and "importedRevision" in cmd:
                    from .imported_campaigns import start
                    result = start(root, cmd, runtime)
                    print(json.dumps({"status": 202, "body": result}))
                    return
                record = campaign_catalog.queue_restore(root, cmd, confirm_cpu=confirmed)
            else:
                record = submit(root, cmd, settings_root=base, confirm_cpu=confirmed)
        else:
            try:
                record = read_request(root, args.ident, controller)
            except ResearchError as exc:
                if not scope or root == base or exc.status != 404:
                    raise
                import_saved(base, root, scope, request_id=args.ident)
                record = read_request(root, args.ident, controller)
        live_start = None
        if record["status"] == "accepted" and (record.get("target") or PAPER)["venue"] != "paper":
            with session(root) as db:
                live_start = db.execute("SELECT status FROM research_live_starts WHERE request_id=?",
                                        (record["requestId"],)).fetchone()
            if live_start:
                record["executorStart"] = live_start[0]
        if record["status"] == "received" or (live_start and live_start[0] == "pending"):
            # A GET after a crash between commit and spawn can finish the handoff.
            # The per-request file lock and version check ensure just one interpretation.
            subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "research.service",
                    "--state-dir",
                    str(root),
                    "--runtime",
                    str(runtime),
                    "interpret" if record["status"] == "received" else "start-live",
                    record["requestId"],
                    str(record["version"]),
                ],
                cwd=Path(__file__).resolve().parent.parent,
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        reply = {
            "status": 202 if record["status"] in ("received", "interpreting", "interpreted") else 200,
            "body": record,
        }
    except AdmissionNotice as exc:
        reply = {"status": exc.status, "body": exc.reply}
    except ResearchError as exc:
        reply = {"status": exc.status, "body": {"error": str(exc)}}
    except (OSError, sqlite3.Error):
        reply = {"status": 503, "body": {"error": "Não foi possível consultar o estado das campanhas. Tente novamente."}}
    except (ValueError, UnicodeError):
        reply = {"status": 400, "body": {"error": "JSON de pesquisa inválido."}}
    print(json.dumps(reply, ensure_ascii=False))


if __name__ == "__main__":
    main()
