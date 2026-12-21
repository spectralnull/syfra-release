"""Account selection and the operator's CPU acknowledgement before queuing research."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from .account_runtime import active_other_accounts
from .journal import ResearchError, digest, folder, valid_id
from .targets import PAPER, TargetIssue, public_target, resolve_target, validate_selection


class AdmissionNotice(ResearchError):
    def __init__(self, code, message, **details):
        super().__init__(message, 409)
        self.reply = {"error": message, "code": code, **details}


def scope_key(target):
    if target.get("venue") == "paper":
        return "paper"
    return "/".join(str(target.get(key) or "") for key in ("venue", "environment", "accountId"))


def check_destination(target):
    scope = os.environ.get("SYFRA_CAMPAIGN_SCOPE")
    if scope and scope_key(target) != scope:
        raise AdmissionNotice("campaign_scope_changed",
                              "O destino do pedido pertence a outra conta. Confira a seleção da campanha.",
                              target=public_target(target))


def previous_submission(root, cmd):
    path = folder(root) / "requests.sqlite3"
    if not path.is_file():
        return False
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if "version" in cmd:
            row = db.execute("SELECT hash FROM continuations WHERE id=? AND version=?",
                             (cmd["requestId"], cmd["version"])).fetchone()
        else:
            row = db.execute("SELECT original_hash FROM requests WHERE id=?", (cmd["requestId"],)).fetchone()
    return bool(row and row[0] == digest(cmd))


def check_submission(base, root, scope, cmd, *, restore=False, confirmation=None):
    ident = cmd.get("requestId") if isinstance(cmd, dict) else None
    if not valid_id(ident):
        raise ResearchError("UUID de pesquisa inválido.")
    if scope == "paper":
        target = PAPER
    else:
        venue, environment, account = scope.split("/")
        target = {"venue": venue, "environment": environment, "accountId": account}

    if not restore and "version" not in cmd:
        selected = validate_selection(cmd.get("target", PAPER))
        check_destination(selected)
        if isinstance(cmd.get("text"), str):
            try:
                # Resolve the account before sizing or order terms can trigger a
                # clarification in the wrong campaign journal.
                resolved = resolve_target(root, {"body": cmd["text"], "selected_target": json.dumps(selected),
                                                 "answers": "[]"}, destination_only=True)
            except TargetIssue:
                # The interpreter can clarify incomplete instructions; it checks the final target again.
                pass
            else:
                check_destination(resolved)
    if scope == "paper" or confirmation == ident or previous_submission(root, cmd):
        return
    others = active_other_accounts(Path(base), target)
    if others:
        campaigns = [{**public_target(other), "cores": other["factoryCpuCores"]} for other in others]
        raise AdmissionNotice("cpu_confirmation_required",
                              "Outra conta tem uma campanha ativa. Revise a distribuição de CPUs antes de prosseguir.",
                              campaigns=campaigns)


def guard_dispatch(base, root, scope, controller):
    """Recheck after interpretation, under the same lock as the actual controller receipt."""
    from .account_runtime import admission_lock, target_key
    from .journal import session
    target = target_key(scope)

    def dispatch(action, payload=None):
        if action != "research" or target["venue"] == "paper":
            return controller(action, payload)
        with admission_lock(base):
            with session(root) as db:
                accepted = db.execute("""SELECT 1 FROM requests r JOIN cpu_confirmations a
                    ON r.id=a.id AND r.version=a.version WHERE r.id=?""", (payload["requestId"],)).fetchone()
            if not accepted and active_other_accounts(base, target):
                return 409, {"error": "Outra conta iniciou uma campanha durante a interpretação. "
                                      "Reavalie o pedido para confirmar a distribuição de CPUs."}
            return controller(action, payload)
    return dispatch
