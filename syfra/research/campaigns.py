"""Manage saved research campaigns and restore their pinned period and destination."""

import json
import os
import sqlite3
import unicodedata
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from textwrap import shorten
from time import monotonic, sleep

from execution.research_binding import selection_lock
from execution.store import ExecutionError, external_db, factory_header

from .account_runtime import base_root
from .admission import check_destination, scope_key
from .legacy_campaigns import has_source, restore_artifacts
from .controller import Controller
from .journal import ResearchError, digest, folder, get, session, submission_record, valid_id
from .targets import PAPER, TargetIssue, allocated_destination, capture_selection, paper_wallet, public_target


TERM_FIELDS = ('bingxEntrySpreadCapBps', 'bybitEntrySpreadCapBps', 'bingxEntryMode', 'marginPerSlotUsdt',
               'bybitEntryMode', 'bingxExitMode', 'maxLeverage', 'exactLeverage', 'positionSizing', 'useVenueLeverage')


def _has_table(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _selection(root):
    """The last campaign-changing command remains selected across starts and pauses."""
    controller = Path(root) / "control.sqlite3"
    if controller.exists():
        with closing(external_db(controller)) as db:
            command = None
            if _has_table(db, "commands"):
                command = db.execute("""SELECT request_id,json_extract(command,'$.action'),
                    json_extract(command,'$.importedCampaign.source') FROM commands
                    WHERE json_extract(command,'$.action') IN ('research','reset','period')
                    ORDER BY revision DESC LIMIT 1""").fetchone()
        if command:
            # A reset/period selection releases the old saved research even while
            # the last Factory snapshot still contains its completed campaign.
            return (command[0], None) if command[1] == 'research' else (command[2], None)
    snapshot = Path(root) / "factory.json"
    return (None, factory_header(snapshot)[0] if snapshot.is_file() else None)


@dataclass
class _Saved:
    summary: dict
    sources: list
    row: sqlite3.Row | None
    terms: dict
    hidden: bool = False


def _catalog(db, selected=(None, None)):
    routed = _has_table(db, "request_targets")
    named = _has_table(db, "saved_campaign_metadata")
    target_column = "t.resolved" if routed else "NULL AS resolved"
    meta_columns = "m.name,m.hidden" if named else "NULL AS name,0 AS hidden"
    routes = "LEFT JOIN request_targets t ON t.request_id=r.id" if routed else ""
    metadata = "LEFT JOIN saved_campaign_metadata m ON m.source_id=r.id" if named else ""
    rows = db.execute(f"""SELECT r.id,r.body,r.answers,r.period_end,r.profile,r.receipt,{target_column},{meta_columns}
        FROM requests r {routes} {metadata} WHERE r.status='accepted' AND r.profile IS NOT NULL
        ORDER BY json_extract(r.receipt,'$.revision') DESC,r.id""")
    groups = {}
    for row in rows:
        binding = json.loads(row["resolved"] or "null") or PAPER
        scope = os.environ.get("SYFRA_CAMPAIGN_SCOPE")
        if scope and scope_key(binding) != scope:
            continue
        target = public_target(binding)
        terms = {k: binding[k] for k in TERM_FIELDS if k in binding}
        receipt, profile = json.loads(row["receipt"]), json.loads(row["profile"])
        if "omexStudy" in receipt:
            continue
        campaign = receipt.get("campaignId")
        key = digest([campaign or profile, row["period_end"], target, terms])
        if key not in groups:
            summary = dict(sourceId=row["id"], campaignId=campaign, periodEnd=row["period_end"],
                           title=shorten(row["body"], width=150, placeholder="…"), target=target,
                           name=None, active=False, days=profile.get("oosDays", 30),
                           cores=profile["factoryCpuCores"], minProfitFactor=profile["minProfitFactorExclusive"],
                           maxDrawdown=profile["maxDrawdownPctInclusive"],
                           strictDrawdown=profile.get("drawdownComparison") == "lt")
            summary.update({k: binding.get(k) for k in TERM_FIELDS if k in binding or k.endswith(("CapBps", "Mode"))})
            if "stockUniverse" in profile:
                choice = profile["stockUniverse"]
                summary["stockUniverse"] = {k: choice[k] for k in (
                    "assetClass", "source", "destination", "filter", "environment", "revision", "symbols", "counts",
                    "marketClass", "aliases") if k in choice}
            groups[key] = _Saved(summary, [], row, terms)
        item = groups[key]
        item.sources.append(row["id"])
        if row["name"] and item.summary["name"] is None:
            item.summary["name"] = row["name"]
        if row["hidden"]:
            item.hidden = True
        if row["id"] == selected[0] or (campaign and campaign == selected[1]):
            item.summary["active"] = True
    return groups.values()


def _listing(items):
    return {"campaigns": [item.summary for item in items if not item.hidden]}


def _find(items, source_id, *, include_hidden=False):
    if not valid_id(source_id):
        raise ResearchError("Identificação de campanha inválida.")
    for item in items:
        if source_id in item.sources and (include_hidden or not item.hidden):
            return item
    raise ResearchError("Campanha salva inexistente.", 404)


def _combined(root, db, selected):
    from .imported_campaigns import summaries

    items = list(_catalog(db, selected)) if db is not None else []
    meta = db is not None and _has_table(db, "saved_campaign_metadata")
    for summary in summaries(root, selected[0]):
        source = summary["sourceId"]
        row = db.execute("SELECT name,hidden FROM saved_campaign_metadata WHERE source_id=?", (source,)).fetchone() if meta else None
        if row and row[0]:
            summary["name"] = row[0]
        items.append(_Saved(summary, [source], None, {}, bool(row and row[1])))
    return items


@contextmanager
def _read_catalog(root, *, selection=True):
    path = folder(root) / "requests.sqlite3"
    if not path.is_file():
        yield _combined(root, None, _selection(root) if selection else (None, None))
        return
    with closing(external_db(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        yield _combined(root, db, _selection(root) if selection else (None, None))


def campaigns(root):
    with _read_catalog(root) as items:
        return _listing(items)


def _update(root, source_id, name, *, delete=False):
    lock = Path(root) / "control.lock"
    # Catalog writes never stop a worker. Serialize deletion with changes of
    # selection and with restores queued by a second tab.
    selection_guard = (selection_lock(Path(root) / 'factory.json', wait_seconds=1)
                       if delete and (lock.exists() or (Path(root) / 'control.sqlite3').exists()) else nullcontext())
    try:
        with selection_guard, session(root) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS saved_campaign_metadata(
                          source_id TEXT PRIMARY KEY, name TEXT, hidden INTEGER NOT NULL)""")
            items = _combined(root, db, _selection(root))
            item = _find(items, source_id, include_hidden=delete)
            if delete:
                if item.hidden:
                    return _listing(items)
                if item.summary["active"]:
                    raise ResearchError("A campanha selecionada pelo Factory está ativa. Selecione outra antes de excluir.", 409)
                pending = db.execute("""SELECT 1 FROM campaign_restores s JOIN requests r ON r.id=s.request_id
                    WHERE s.source_id IN (SELECT value FROM json_each(?)) AND r.status IN ('received','interpreting','interpreted')
                    LIMIT 1""", (json.dumps(item.sources),)).fetchone()
                if pending:
                    raise ResearchError("A campanha está em processo de restauração.", 409)
                item.hidden = True
            else:
                item.summary["name"] = name
            # Save against every accepted alias so metadata follows restores and
            # survives late assignment of a pending receipt's Factory ID.
            db.executemany("""INSERT INTO saved_campaign_metadata VALUES(?,?,?)
                ON CONFLICT(source_id) DO UPDATE SET name=excluded.name,hidden=excluded.hidden""",
                           [(ident, item.summary["name"], int(item.hidden)) for ident in item.sources])
            return _listing(items)
    except (ExecutionError, sqlite3.Error, OSError) as exc:
        raise ResearchError("Não foi possível atualizar as campanhas salvas. Tente novamente.", 503) from exc


def rename_campaign(root, source_id, name):
    if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 80
            or any(unicodedata.category(char) in {'Cc', 'Cs', 'Cf', 'Zl', 'Zp'} for char in name)):
        raise ResearchError("Informe um nome de 1 a 80 caracteres, em uma linha.")
    return _update(root, source_id, name.strip())


def delete_campaign(root, source_id):
    return _update(root, source_id, None, delete=True)


def export_campaign(root, source_id):
    from .campaign_results import export_results

    with _read_catalog(root, selection=False) as items:
        item = _find(items, source_id)
        summary, row = item.summary, item.row
        if row is None:
            from .imported_campaigns import accepted
            revision, _, _ = accepted(base_root(root), source_id)
            return dict(schemaVersion=1, kind='syfra.campaign', name=summary["name"], sourceId=source_id,
                        campaignId=summary["campaignId"], periodEnd=summary["periodEnd"], target=PAPER,
                        revision=revision["revision"], sha256=revision["sha256"], profile=revision["policy"])
        receipt = json.loads(row["receipt"])
        document = dict(schemaVersion=1, kind='syfra.campaign', name=summary["name"] or summary["title"],
                        sourceId=summary["sourceId"], campaignId=summary["campaignId"], periodEnd=summary["periodEnd"],
                        researchText=row["body"], profile=json.loads(row["profile"]), target=summary["target"],
                        executionTerms=item.terms)
        answers = json.loads(row["answers"] or "[]")
        if answers:
            document["answers"] = [{k: a[k] for k in ("question", "answer") if k in a} for a in answers]
        if receipt.get("exitSource"):
            document["exitSource"] = receipt["exitSource"]
        if receipt.get("whatIf"):
            document["whatIf"] = receipt["whatIf"]
        if receipt.get("model"):
            document["model"] = {k: receipt["model"][k] for k in ('engine', 'version', 'signals', 'ruleHash', 'modelsHash', 'provenance')
                                 if k in receipt["model"]}
    document["results"] = export_results(root, document["campaignId"])
    if document["results"] is None and base_root(root) != Path(root):
        with session(root) as db:
            imported = has_source(db, row["id"])
        if imported:
            document["results"] = export_results(base_root(root), document["campaignId"])
    return document


def queue_restore(root, cmd, *, confirm_cpu=False):
    if (not isinstance(cmd, dict) or set(cmd) != {"requestId", "expectedRevision", "sourceId", "resetId"}
            or not all(valid_id(cmd[k]) for k in ("requestId", "sourceId", "resetId"))
            or len({cmd["requestId"], cmd["sourceId"], cmd["resetId"]}) != 3
            or type(cmd["expectedRevision"]) is not int or not 0 <= cmd["expectedRevision"] < 2**53):
        raise ResearchError("Seleção de campanha inválida.")
    ident, source = cmd["requestId"], cmd["sourceId"]
    with session(root) as db:
        previous = db.execute("SELECT original_hash FROM requests WHERE id=?", (ident,)).fetchone()
        if previous:
            if previous[0] != digest(cmd):
                raise ResearchError("UUID já utilizado em outro pedido.", 409)
            return submission_record(db, ident, confirm_cpu)
        old = get(db, source)
        if old["status"] != "accepted" or not old["receipt"] or not old["profile"]:
            raise ResearchError("Escolha uma campanha com perfil aceito pelo controlador.", 409)
        saved = _find(_catalog(db), source)
        binding = old["resolved_target"] or json.dumps(PAPER)
        db.execute("""INSERT INTO requests(id,body,original_hash,period_end,revision,version,status,
            answers,profile,explicit,agent_config) VALUES(?,?,?,?,?,1,'received',?,?,?,?)""",
                   (ident, old["body"], digest(cmd), old["period_end"], cmd["expectedRevision"],
                    old["answers"], old["profile"], old["explicit"], old["agent_config"]))
        db.execute("INSERT INTO request_targets VALUES(?,?,?)", (ident, binding, binding))
        db.execute("INSERT INTO native_models SELECT ?,model FROM native_models WHERE request_id=?", (ident, source))
        db.execute("INSERT INTO campaign_restores VALUES(?,?,?)", (ident, source, cmd["resetId"]))
        if saved.summary["name"]:
            db.execute("INSERT INTO saved_campaign_metadata VALUES(?,?,0)", (ident, saved.summary["name"]))
        return submission_record(db, ident, confirm_cpu)


def activate(root, row, selection, controller, *, runtime=None):
    """Validate the saved receipt before releasing a different running selection."""
    from .service import comparable_profile, needs_paper_wallet, receipt_info, submit_profile
    from .position_policy import selected as reversal_selected, preflight, valid_model
    from .validation import SMA_PRESET

    ident, version = row["id"], row["version"]
    target = json.loads(row["resolved_target"])
    check_destination(target)
    paper = target["venue"] == "paper"
    with session(root) as db:
        # A failed restore may be retried after its source was removed from the catalog.
        _find(_catalog(db), selection["source_id"])
        original = get(db, selection["source_id"])
        receipt = json.loads(original["receipt"])
        imported = has_source(db, original["id"])
    profile = json.loads(row["profile"])
    if "stockUniverse" in profile:
        from . import stock_universe
        try:
            stock_universe.verify(root, profile["stockUniverse"], target, stock_universe.now_ms())
            if receipt.get("stockRevision") != profile["stockUniverse"]["revision"]:
                raise ValueError("O recibo salvo não confirma esta revisão de instrumentos.")
        except (ValueError, ImportError) as exc:
            raise ResearchError(str(exc), 409) from exc
    if not paper and (needs_paper_wallet(profile) or "riskRewardMultiple" in profile):
        raise ResearchError("Esta campanha simulada requer a carteira paper original.", 409)
    wallet_required = needs_paper_wallet(profile) or bool(receipt.get("paperWalletId"))
    wallet_id = target.get("accountId") if wallet_required else None
    if wallet_required and not wallet_id:
        raise ResearchError("O registro da campanha não identifica a carteira paper original.", 409)
    proof_controller = Controller(base_root(root), runtime) if imported and runtime else controller
    code, proof = proof_controller("receipt", {"requestId": original["id"]})
    if code != 200 or not receipt_info(proof, original["id"], receipt["revision"] - 1,
                                       row["period_end"], profile, paper=paper, wallet_id=wallet_id,
                                       require_mss_paper=bool(receipt.get("paperWalletId"))):
        raise ResearchError("O controlador não confirmou o perfil salvo.", 409)
    if "backtestLeverage" in profile:
        from . import backtest_leverage, destination
        code, manifest = controller("capabilities")
        issue = backtest_leverage.preflight(profile, manifest if code == 200 else {})
        if issue or profile["backtestLeverage"] != receipt.get("backtestLeverage"):
            raise ResearchError(issue[1] if issue else "Alavancagem divergente do recibo.", 409)
        if backtest_leverage.snapshot(profile) and "exitPolicy" not in profile:
            destination.verify(root, profile, target, row["period_end"], refresh=True)
    if "exitPolicy" in profile:
        from .roi_terms import preflight as exit_preflight, runtime as roi_runtime
        code, manifest = controller("capabilities")
        from . import destination
        if destination.pointer(profile["exitPolicy"]):
            destination.readiness(manifest, require_replay=not destination.distance_only(profile["exitPolicy"]))
            destination.verify(root, profile, target, row["period_end"], refresh=True)
        issue = exit_preflight(profile, manifest if code == 200 else {})
        if issue or receipt.get("exitSource") != roi_runtime().SOURCE:
            raise ResearchError(issue[1] if issue else "A revisão de saída diverge da campanha salva.", 409)
    if "whatIf" in profile:
        from .whatif_terms import preflight as proof_preflight
        code, manifest = controller("capabilities")
        issue = proof_preflight(profile, manifest if code == 200 else {})
        if issue or proof["whatIf"] != receipt.get("whatIf") or receipt["whatIf"] != manifest["whatIf"]:
            raise ResearchError(issue[1] if issue else "A versão da prova WhatIf diverge da salva.", 409)
    if reversal_selected(profile):
        code, manifest = controller("capabilities")
        issue = preflight(profile, manifest if code == 200 else {})
        if issue:
            raise ResearchError(issue[1], 409)
        if not valid_model(receipt.get("model") or {}):
            raise ResearchError("A versão da política salva exige o worker original para reprodução.", 409)
    if receipt.get("model"):
        code, compiled = controller("prepare", {"profile": profile})
        reviewed = profile.get("timeframe", "15m") == "15m" or profile.get("preset") == SMA_PRESET
        compatible = compiled.get("compatibleModels", []) if reviewed else []
        if (code != 200 or (compiled.get("model") != receipt["model"] and receipt["model"] not in compatible) or
                comparable_profile(compiled.get("profile")) != comparable_profile(profile)):
            raise ResearchError("O motor instalado não reproduziu o modelo salvo. Abra uma nova pesquisa.", 409)
    if imported:
        restore_artifacts(base_root(root), Path(root), row["period_end"], receipt["campaignId"] or proof.get("campaignId"))
    expected = row["revision"]
    cmd = dict(requestId=ident, expectedRevision=expected, periodEnd=row["period_end"], profile=profile)
    if reversal_selected(profile):
        cmd["modelHash"] = receipt["model"]["modelsHash"]
    if "whatIf" in profile:
        cmd["whatIfSource"] = receipt["whatIf"]["sourceHash"]
    if not paper:
        cmd["paperEntries"] = False
    elif wallet_id:
        cmd["paperWalletId"] = wallet_id

    def submit():
        if paper:
            paper_wallet(root, target.get("accountId"))
        elif not target.get("identity") or capture_selection(root, public_target(target)) != {
            **public_target(target), "identity": target["identity"]
        }:
            raise ResearchError("Conecte a conta original desta campanha antes de iniciá-la.", 409)
        with session(root) as db:
            db.execute("UPDATE requests SET revision=?,status='interpreted' WHERE id=? AND version=?",
                       (cmd["expectedRevision"], ident, version))
            db.execute("INSERT OR IGNORE INTO dispatches VALUES(?,?)", (ident, cmd["expectedRevision"]))
        try:
            with allocated_destination(root, target):
                return controller("research", cmd)
        except TargetIssue as issue:
            raise ResearchError(str(issue), 409) from None

    code, body = submit()
    busy = {"Factory is busy with another research selection.",
            "Factory reset in progress. Wait for the previous worker to stop."}
    if code == 409 and body.get("error") in busy:
        if body["error"].startswith("Factory is busy"):
            try:
                with allocated_destination(root, target):
                    code, reset = controller("command", dict(action="reset", expectedRevision=expected,
                                                             requestId=selection["reset_id"]))
            except TargetIssue as issue:
                raise ResearchError(str(issue), 409) from None
            if code != 202:
                raise ResearchError(reset.get("error", "A seleção mudou."), 409)
            cmd["expectedRevision"] = reset["revision"]
        deadline = monotonic() + 120
        while monotonic() < deadline:
            code, state = controller("status")
            if code != 200 or not state.get("available") or state["revision"] != cmd["expectedRevision"]:
                raise ResearchError("A seleção mudou ou o controlador ficou indisponível.", 409)
            if state["factory"]["state"] != "resetting":
                break
            sleep(0.5)
        code, body = submit()
    return submit_profile(root, row, cmd, code, body, controller)
