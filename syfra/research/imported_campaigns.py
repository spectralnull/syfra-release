"""Expose immutable, accepted Databank runs to the ordinary Paper campaign catalog."""

import json
import os
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from .account_runtime import base_root, isolated_path, PAPER
from .alg_campaign import folder
from .alg_contract import DAY, digest, verify, source_path
from .alg_market import sha
from .alg_runtime import WORKER, link
from .journal import ResearchError, valid_id


def paper_root(root):
    if os.environ.get("SYFRA_CAMPAIGN_SCOPE") != "paper":
        return False
    base = base_root(root)
    if Path(root).resolve() == isolated_path(base, PAPER):
        return True
    owner = base / "account-runtimes/legacy-owner.json"
    return Path(root).resolve() == base and owner.is_file() and json.loads(owner.read_bytes()) == PAPER


def accepted(base, source):
    if not valid_id(source):
        raise ValueError("Recibo de carteira inválido.")
    run = folder(base) / "runs" / source
    receipt = json.loads((run / "receipt.json").read_bytes())
    ident = receipt["period"]["revision"]
    if not isinstance(ident, str) or len(ident) != 64 or any(c not in '0123456789abcdef' for c in ident):
        raise ValueError("Revisão inválida.")
    rev = verify(json.loads((folder(base) / "revisions" / (ident + ".json")).read_bytes()))
    report = receipt["report"]
    members = [m for m in rev["members"] if m["index"] not in rev["policy"]["exclude"]]
    terms = json.loads((run / "instruments.json").read_bytes())
    if (receipt["requestId"] != source or rev["revision"] != ident or rev["issues"]
            or receipt["status"] != "completed" or report["approval"] or not report["paper"]
            or not members or receipt["processed"] != len(members) or receipt["total"] != len(members)
            or receipt["passed"] != len(members) or receipt["partial"] or receipt["failed"]
            or {m["key"] for m in members} != {r["key"] for r in receipt["results"] if r["parity"]}
            or any(receipt[k] != rev[k] for k in ("bankId", "recordId"))
            or digest(terms) != report["instrumentsHash"] or rev["policy"]["venue"] != "paper"):
        raise ValueError("Recibo sem aceite integral do Factory.")
    return rev, members, terms


def summaries(root, selected):
    if not paper_root(root):
        return
    base = base_root(root)
    runs = list((folder(base) / "runs").glob("*/receipt.json"))
    if not runs:
        return
    link()
    from monitor.wallets import selection, wallet_data, db_path, WalletError
    dest = Path(root) / "monitor"
    generation, wallet, names = selection(dest)
    cash = None
    if wallet in names:
        try:
            cash = wallet_data(db_path(dest, wallet), wallet)[0]["cashUsdt"]
        except WalletError:
            pass
    seen = set()
    for file in sorted(runs, key=lambda p: p.stat().st_mtime_ns, reverse=True):
        source = file.parent.name
        try:
            rev, members, _ = accepted(base, source)
            # A native get_revision (including the binary and license) is also required at start.
            sources = rev["engines"]["sources"]
            if any(sha(path) != sources.get(path.name) for path in (
                    *Path(__file__).parent.glob("alg_*.py"), Path(__file__).with_name("databank_native.py"),
                    Path(__file__).with_name("databank_factory.py"), WORKER / "monitor/market.py",
                    WORKER / "whatif.py", Path(__file__).parents[1] / "execution/strategy_health.py",
                    Path(__file__).parents[1] / "execution/alg_consolidation.py",
                    WORKER / "monitor/alg_portfolio.py", WORKER / "factory/alg_replay.py")):
                continue
            if sha(source_path(base, rev["sha256"])) != rev["sha256"]:
                continue
            campaign = "alg-" + rev["revision"]
            if campaign in seen and source != selected:
                continue
            seen.add(campaign)
            end = datetime.fromtimestamp(rev["end"] / 1000, timezone.utc).date().isoformat()
            intervals = sorted({m["interval"] for m in members}, key=lambda i: next(
                m["step"] for m in members if m["interval"] == i))
            yield dict(sourceId=source, campaignId=campaign, name=rev["name"], active=source == selected,
                       title=f'{len(members)} estratégias · {len({m["symbol"] for m in members})} contratos · '
                             + " / ".join(intervals),
                       periodEnd=end, days=(rev["end"] - rev["start"]) // DAY, cores=rev["policy"]["workers"],
                       target=dict(venue="paper", accountId=wallet if wallet in names else None),
                       imported=dict(revision=rev["revision"], setups=len(members), walletRevision=generation,
                                     cashUsdt=cash, sizing=rev["policy"]["sizing"]))
        except (ValueError, OSError, KeyError, TypeError, AttributeError, OverflowError):
            continue


def snapshot(summary, rev, members, policy):
    now = datetime.now(timezone.utc).isoformat()
    campaign = summary["campaignId"]
    rows = [dict(campaign_id=campaign, strategy_id=m["key"], symbol=m["symbol"], name=m["name"],
                 interval=m["interval"], outcome="PASS", rule_version=rev["protocol"]) for m in members]
    return dict(campaign_id=campaign, updated_at=now, status="completed", applied_revision=policy["revision"],
                profile=dict(source="AlgoMaker " + rev["engines"]["algomaker"], rule_version=rev["protocol"],
                             entry_rule_description=summary["name"], imported_revision=rev["revision"],
                             oos_end_exclusive=summary["periodEnd"]),
                approved=rows, candidates_tested=len(rows), completed=len({m["symbol"] for m in members}),
                universe_total=len({m["symbol"] for m in members}), approved_count=len(rows))


def monitor_installed(runtime):
    path = Path(runtime) / "monitor/paper.py"
    return path.is_file() and "from research.imported_monitor import cycle" in path.read_text()


def start(root, cmd, runtime):
    from .campaigns import _read_catalog, _find
    from .databank import databank_request
    from .scoped_control import load_control
    if (not paper_root(root) or set(cmd) != {"sourceId", "requestId", "expectedRevision", "importedRevision",
                                             "walletId", "walletRevision"}
            or not valid_id(cmd["requestId"]) or not valid_id(cmd["sourceId"])
            or type(cmd["expectedRevision"]) is not int or cmd["expectedRevision"] < 0
            or type(cmd["walletRevision"]) is not int or not isinstance(cmd["walletId"], str)):
        raise ResearchError("Seleção de campanha Paper inválida.")
    with _read_catalog(root) as items:
        item = _find(items, cmd["sourceId"]).summary
    if item.get("imported", {}).get("revision") != cmd["importedRevision"]:
        raise ResearchError("A revisão da campanha mudou. Atualize a lista.", 409)
    if Path(runtime).resolve() != WORKER or not monitor_installed(runtime):
        raise ResearchError("O Monitor instalado ainda não aceita campanhas importadas.", 409)
    base = base_root(root)
    rev, members, _ = accepted(base, cmd["sourceId"])
    databank_request(base, "portfolio", dict(op="revision", revision=rev["revision"]))
    control = load_control(runtime)
    from monitor.wallets import selection, selection_lock, wallet_data, db_path, WalletError
    dest = root / "monitor"
    wallet = cmd["walletId"]
    binding = dict(source=cmd["sourceId"], revision=rev["revision"], wallet=wallet, run=cmd["requestId"])
    command = dict(action="period", requestId=cmd["requestId"], expectedRevision=cmd["expectedRevision"],
                   periodEnd=item["periodEnd"], paperWalletId=wallet, importedCampaign=binding,
                   walletRevision=cmd["walletRevision"])

    def validate(old):
        if control.active_lock(root / "factory.lock"):
            return 409, "Pause o Factory e aguarde o fim do processamento atual."
        from .campaigns import _selection
        if _selection(root)[0] == cmd["sourceId"] and old["intent"] == "start":
            return 409, "A campanha já está selecionada. Use os controles do Monitor."
        if control.active_lock(dest / "monitor.lock") and control.read_json(dest / "status.json").get("imported_protocol") != 1:
            return 409, "O Monitor em execução precisa carregar a versão compatível com carteiras importadas."
        info, funding = wallet_data(db_path(dest, wallet), wallet)
        if info["positions"] or info.get("pendingEntries") or funding or Decimal(info["cashUsdt"]) <= 0:
            return 409, "A carteira precisa ter saldo positivo e estar sem posições ou pendências."
        return None

    def ensure():
        if os.name == "nt":
            from lifecycle import ensure_controller
            from paper_campaign import require_license
            require_license()
            ensure_controller(root, "control")
        else:
            issue = control.check_manager()
            if issue:
                raise ResearchError(issue, 503)
            control.ensure_unit(root, "control")

    def publish(policy):
        from .alg_contract import immutable
        report = snapshot(item, rev, members, policy)
        if not control.factory_ended(policy, report):
            raise ResearchError("O controlador não reconheceu a revisão importada.", 409)
        previous = root / "factory.json"
        if previous.is_file():
            immutable(root / "research/previous-factory" / (cmd["requestId"] + ".json"), previous.read_bytes())
        control.atomic_json(previous, report)
        return control.projection(root, policy)

    try:
        with selection_lock(dest, command=True):
            generation, active, names = selection(dest)
            if active != wallet or wallet not in names or generation != cmd["walletRevision"]:
                raise ResearchError("A carteira Paper mudou. Atualize as campanhas antes de iniciar.", 409)
            code, body = control.ControlGate(root).store(command, validate, ensure, publish)
    except WalletError as exc:
        raise ResearchError(str(exc), 409) from exc
    if code != 202:
        raise ResearchError(body["error"], code)
    return dict(campaignId=body["campaignId"], walletId=wallet, requestId=cmd["requestId"],
                revision=body["revision"])
