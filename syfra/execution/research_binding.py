"""Correlate an operator-authorized live subscription with the local research receipt."""

import fcntl
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from time import monotonic, sleep

from research import journal

from .store import ExecutionError, account_binding, campaign, external_db, fixed_slot_margin


class SelectionChanged(ExecutionError):
    """Confirmed change of campaign, distinct from a temporarily unavailable controller."""


class ResearchPaused(ExecutionError):
    """The controller explicitly paused new entries for the bound campaign."""


def research_target(factory, request_id, account):
    if not journal.valid_id(request_id):
        raise ExecutionError("Invalid research request ID.")
    try:
        binding = journal.execution_binding(Path(factory).parent, request_id)
    except (journal.ResearchError, sqlite3.Error, OSError, ValueError):
        raise ExecutionError("Research execution destination unavailable.", 409) from None
    target = binding.get("target") or {}
    if (
        target.get("accountId") != account["id"]
        or target.get("venue") != account["venue"]
        or target.get("environment") != account["env"]
        or not target.get("identity")
        or target["identity"] != account_binding(account)
    ):
        raise ExecutionError("Research is not bound to this connected venue account and environment.", 409)
    receipt = binding.get("receipt") or {}
    if (
        binding.get("status") != "accepted"
        or receipt.get("requestId") != request_id
        or type(receipt.get("revision")) is not int
        or not isinstance(receipt.get("campaignId"), str)
        or not receipt["campaignId"]
    ):
        raise ExecutionError("Waiting for the accepted research campaign to be observed.", 409)
    terms = {key: target[key] for key in ("bingxEntrySpreadCapBps", "bingxEntryMode", "bingxExitMode") if key in target}
    if terms:
        if account["venue"] != "bingx":
            raise ExecutionError("As condições de entrada pertencem à conta BingX da pesquisa.", 409)
    if "bybitEntrySpreadCapBps" in target:
        if account["venue"] != "bybit":
            raise ExecutionError("O spread da pesquisa pertence ao livro da Bybit.", 409)
        terms["bybitEntrySpreadCapBps"] = target["bybitEntrySpreadCapBps"]
    if "bybitEntryMode" in target:
        if account["venue"] != "bybit" or target["bybitEntryMode"] != "market":
            raise ExecutionError("Modo de entrada incompatível com a conta Bybit da pesquisa.", 409)
        terms["bybitEntryMode"] = target["bybitEntryMode"]
    for key in ("maxLeverage", "exactLeverage"):
        if key in target:
            terms[key] = target[key]
    if "positionSizing" in target:
        if target["positionSizing"] != "margin_per_slot":
            raise ExecutionError("Modo de dimensionamento inválido no destino da pesquisa.", 409)
        terms["positionSizing"] = target["positionSizing"]
    if "marginPerSlotUsdt" in target:
        if account["venue"] != "bingx" or terms.get("positionSizing") != "margin_per_slot":
            raise ExecutionError("A margem fixa por posição exige uma campanha BingX dimensionada por margem.", 409)
        fixed_slot_margin(target["marginPerSlotUsdt"])
        terms["marginPerSlotUsdt"] = target["marginPerSlotUsdt"]
    if target.get("destinationReplayGap") or "distanceReference" in receipt:
        raise ExecutionError("A pesquisa Bybit não comprova a execução na BingX. Replay pendente para o Live.", 409)
    if "destinationReference" in target:
        if receipt.get("destinationReference") != target["destinationReference"]:
            raise ExecutionError("A captura da BingX diverge do recibo da campanha.", 409)
        terms["destinationReference"] = target["destinationReference"]
    if "useVenueLeverage" in target:
        if target["useVenueLeverage"] is not True or terms.get("positionSizing") != "margin_per_slot":
            raise ExecutionError("Modo de alavancagem inválido no destino da pesquisa.", 409)
        terms["useVenueLeverage"] = True
    return {"requestId": request_id, "revision": receipt["revision"], "campaignId": receipt["campaignId"], **terms}


@contextmanager
def selection_lock(factory, *, exclusive=False, wait_seconds=0):
    """Coordinate campaign changes, execution consent and startup of the shared live worker."""
    try:
        lock = (Path(factory).parent / "control.lock").open("rb")
    except OSError:
        raise ExecutionError("Research controller lock unavailable.", 409) from None
    with lock:
        access = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        deadline = monotonic() + wait_seconds
        while True:
            try:
                fcntl.flock(lock, access | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise ExecutionError("A research campaign selection is in progress.", 409) from None
                sleep(min(0.02, remaining))
        yield


def selection_policy(factory, request_id, campaign_id, revision):
    """Read the policy of the observed research selection under selection_lock."""
    if campaign(factory) != campaign_id:
        raise SelectionChanged("The observed Factory campaign differs from the research receipt.", 409)
    try:
        with closing(external_db(Path(factory).parent / "control.sqlite3")) as db:
            rows = db.execute(
                "SELECT revision,request_id,command,policy FROM commands WHERE revision>=? ORDER BY revision",
                (revision,),
            )
            first = rows.fetchone()
            if not first or first[:2] != (revision, request_id):
                raise ValueError()
            original = json.loads(first[2])
            if (
                original["action"] != "research"
                or original["requestId"] != request_id
                or original["expectedRevision"] + 1 != revision
                or original.get("paperEntries") is not False
            ):
                raise ValueError()
            policy = json.loads(first[3])
            for _, _, command, latest in rows:
                # The same profile and period may be selected again for another destination.
                if json.loads(command)["action"] in ("research", "period", "reset"):
                    raise SelectionChanged(
                        "A newer campaign selection superseded this research request.", 409
                    )
                policy = json.loads(latest)
            if (
                policy.get("periodEnd") != original["periodEnd"]
                or policy.get("researchProfile") != original["profile"]
                or policy.get("paperEntries") is not False
            ):
                raise SelectionChanged("The research selection changed. Authorize the current campaign.", 409)
            if policy.get("intent") not in ("pause", "start"):
                raise ValueError()
            return policy
    except ExecutionError:
        raise
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        raise ExecutionError("Research controller receipt or current selection unavailable.", 409) from None


def require_selection(factory, request_id, campaign_id, revision, *, bar_end=None, already_admitted=False):
    policy = selection_policy(factory, request_id, campaign_id, revision)
    if policy["intent"] == "pause":
        raise ResearchPaused("Resume the research campaign before opening new live positions.", 409)
    if not already_admitted and policy.get("monitorPaused"):
        raise ResearchPaused("Monitor paused for this campaign.", 409)
    try:
        cutoff = policy["resumeAfterMs"]
        if not already_admitted:
            cutoff = max(cutoff, policy.get("monitorResumeAfterMs", 0))
        if bar_end is not None and bar_end <= cutoff:
            raise ExecutionError("Signal closed before research admission resumed.", 409)
    except (KeyError, TypeError):
        raise ExecutionError("Research controller receipt or current selection unavailable.", 409) from None
    return policy.get("monitorExecution")
