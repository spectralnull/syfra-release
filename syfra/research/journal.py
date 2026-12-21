"""Durable, versioned operator requests. The controller keeps its own acceptance journal."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from .agent_settings import request_config, saved_config
from .targets import PAPER, capture_selection, public_target


class ResearchError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def valid_id(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def folder(root):
    return Path(root) / "research"


@contextmanager
def session(root):
    path = folder(root)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(path / "requests.sqlite3", timeout=10)
    try:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS requests (
            id TEXT PRIMARY KEY, body TEXT NOT NULL, original_hash TEXT NOT NULL,
            period_end TEXT NOT NULL, revision INTEGER NOT NULL, version INTEGER NOT NULL,
            status TEXT NOT NULL, message TEXT, answers TEXT NOT NULL DEFAULT '[]',
            profile TEXT, explicit TEXT, receipt TEXT, agent_config TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS cpu_confirmations (
            id TEXT NOT NULL, version INTEGER NOT NULL, PRIMARY KEY(id,version))""")
        db.execute("""CREATE TABLE IF NOT EXISTS continuations (
            id TEXT NOT NULL, version INTEGER NOT NULL, hash TEXT NOT NULL, PRIMARY KEY(id,version))""")
        db.execute("""CREATE TABLE IF NOT EXISTS dispatches (
            id TEXT NOT NULL, revision INTEGER NOT NULL, PRIMARY KEY(id,revision))""")
        db.execute("""CREATE TABLE IF NOT EXISTS request_targets (
            request_id TEXT PRIMARY KEY, selected TEXT NOT NULL, resolved TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS system_intent (
            request_id TEXT PRIMARY KEY, received INTEGER NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS native_models (
            request_id TEXT PRIMARY KEY, model TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS campaign_restores (
            request_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, reset_id TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS research_live_starts (
            request_id TEXT PRIMARY KEY, status TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS research_settings (
            id INTEGER PRIMARY KEY CHECK(id=1), config TEXT NOT NULL)""")
        db.execute("BEGIN IMMEDIATE")
        if "agent_config" not in {col[1] for col in db.execute("PRAGMA table_info(requests)")}:
            db.execute("ALTER TABLE requests ADD COLUMN agent_config TEXT")
        yield db
        db.commit()
    finally:
        db.close()


def get(db, ident, *, include_system=True):
    # Trade authorization also reads legacy, read-only journals without a System table.
    received = "(SELECT received FROM system_intent WHERE request_id=requests.id)" if include_system else "NULL"
    row = db.execute(
        f"""SELECT requests.*, t.selected AS selected_target, t.resolved AS resolved_target,
                        {received} AS system_received FROM requests
                        LEFT JOIN request_targets t ON t.request_id=requests.id WHERE id=?""",
        (ident,),
    ).fetchone()
    if row is None:
        raise ResearchError("Pedido de pesquisa inexistente.", 404)
    return row


def public(row):
    agent = request_config(row)
    result = {
        "requestId": row["id"],
        "text": row["body"],
        "version": row["version"],
        "periodEnd": row["period_end"],
        "status": row["status"],
        "agent": {key: agent[key] for key in ("provider", "model", "mcpMode")},
    }
    if "system_received" in row.keys() and row["system_received"] is not None:
        result["system"] = dict(received=row["system_received"], defaultMode="observe", authorization="none")
    if row["message"] and row["status"] != "received":
        result["message"] = row["message"]
    result["selectedTarget"] = (
        public_target(json.loads(row["selected_target"])) if row["selected_target"] else PAPER
    )
    if row["resolved_target"]:
        binding = json.loads(row["resolved_target"])
        result["target"] = public_target(binding)
        if "positionSizing" in binding:
            result["positionSizing"] = binding["positionSizing"]
        for term in ("bybitEntrySpreadCapBps", "bingxEntrySpreadCapBps", "bingxEntryMode", "bingxExitMode",
                     "useVenueLeverage", "marginPerSlotUsdt"):
            if term in binding:
                result[term] = binding[term]
        if "maxLeverage" in binding:
            result["maxLeverage"] = binding["maxLeverage"]
            if binding.get("exactLeverage") is True:
                result["exactLeverage"] = True
    elif not row["selected_target"]:
        result["target"] = PAPER
    for key, target in (("profile", "profile"), ("explicit", "explicitFields"), ("receipt", "receipt")):
        if row[key] is not None:
            result[target] = json.loads(row[key])
    if row["status"] != "accepted" and (result.get("receipt") or {}).get("stockStudies"):
        studies = result.pop("receipt")
        result.update(stockStudies=studies["stockStudies"], authorization="none")
    if row["resolved_target"] and binding.get("destinationReference"):
        result["destinationReference"] = binding["destinationReference"]
        result["destinationCoverage"] = binding["destinationCoverage"]
        if binding.get("destinationReplayGap"):
            result["destinationReplayGap"] = binding["destinationReplayGap"]
        for obj in (result.get("profile"), result.get("receipt")):
            if obj and "exitPolicy" in obj:
                obj["exitPolicy"]["history"].pop("references", None)
    return result


def execution_binding(root, request_id):
    """Read the trusted destination and campaign for the independently authorized live executor."""
    path = folder(root) / "requests.sqlite3"
    if not valid_id(request_id) or not path.is_file():
        raise ResearchError("Pedido de pesquisa inexistente.", 404)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='request_targets'"
        ).fetchone():
            raise ResearchError("Este pedido histórico pertence ao modo paper.", 409)
        row = get(db, request_id, include_system=False)
        return {
            "status": row["status"],
            "target": json.loads(row["resolved_target"] or "null") or PAPER,
            "receipt": json.loads(row["receipt"] or "null"),
        }


def submission_record(db, ident, confirm_cpu):
    row = get(db, ident)
    if confirm_cpu:
        db.execute("INSERT OR IGNORE INTO cpu_confirmations VALUES(?,?)", (ident, row["version"]))
    return public(row)


def submit(root, cmd, *, settings_root=None, confirm_cpu=False):
    if not isinstance(cmd, dict):
        raise ResearchError("Pedido inválido.")
    ident, body, revision = (cmd.get(k) for k in ("requestId", "text", "expectedRevision"))
    version, answer = cmd.get("version"), cmd.get("answer")
    keys = {"requestId", "text", "expectedRevision"}
    if version is not None:
        keys.add("version")
    elif "target" in cmd:
        keys.add("target")
    if answer is not None:
        keys.add("answer")
    if (
        set(cmd) != keys
        or not valid_id(ident)
        or type(revision) is not int
        or not 0 <= revision < 2**53
        or not isinstance(body, str)
        or not body.strip()
        or len(body.encode()) > 12000
        or (version is not None and (type(version) is not int or version < 1))
        or (
            answer is not None
            and (
                version is None
                or not isinstance(answer, str)
                or not answer.strip()
                or len(answer.encode()) > 4000
            )
        )
    ):
        raise ResearchError("Informe texto, UUID e revisão válidos.")
    config = None
    if version is None and settings_root is not None and Path(settings_root).resolve() != Path(root).resolve():
        with session(settings_root) as settings:
            config = saved_config(settings)
    with session(root) as db:
        row = db.execute("SELECT * FROM requests WHERE id=?", (ident,)).fetchone()
        if version is None:
            if row is None:
                try:
                    selected = capture_selection(root, cmd.get("target", PAPER))
                except ValueError as exc:
                    raise ResearchError(str(exc)) from exc
                received = datetime.now(UTC)
                period = received.date().isoformat()
                db.execute("INSERT INTO system_intent VALUES(?,?)", (ident, int(received.timestamp() * 1000)))
                db.execute(
                    """INSERT INTO requests(id,body,original_hash,period_end,revision,version,status,agent_config)
                           VALUES(?,?,?,?,?,1,'received',?)""",
                    (ident, body, digest(cmd), period, revision, json.dumps(config or saved_config(db))),
                )
                db.execute(
                    "INSERT INTO request_targets(request_id,selected) VALUES(?,?)",
                    (ident, json.dumps(selected)),
                )
            elif row["original_hash"] != digest(cmd):
                raise ResearchError("UUID já utilizado com outro pedido ou revisão.", 409)
        else:
            row = get(db, ident)
            if row["body"] != body:
                raise ResearchError("O texto original mudou.", 409)
            prior = db.execute(
                "SELECT hash FROM continuations WHERE id=? AND version=?", (ident, version)
            ).fetchone()
            if prior is not None:
                if prior[0] != digest(cmd):
                    raise ResearchError("Já existe outra resposta para esta versão.", 409)
            else:
                if row["version"] != version or row["status"] not in ("clarification", "blocked", "failed", "unsupported"):
                    raise ResearchError("O estado deste pedido mudou. Consulte o recibo.", 409)
                if row["status"] == "clarification" and not answer:
                    raise ResearchError("Responda à pergunta pendente.")
                answers = json.loads(row["answers"])
                if answer:
                    if len(answers) >= 12:
                        raise ResearchError("Limite de esclarecimentos atingido.")
                    answers.append({"question": row["message"], "answer": answer})
                db.execute("INSERT INTO continuations VALUES(?,?,?)", (ident, version, digest(cmd)))
                # Keep the controller rejection for the broker's first retry check only.
                rejection = (row["message"] if row["status"] == "blocked" and not answer
                             and revision == row["revision"] else None)
                db.execute(
                    """UPDATE requests SET version=version+1,revision=?,status='received',message=?,
                           answers=? WHERE id=?""",
                    (revision, rejection, json.dumps(answers), ident),
                )
        return submission_record(db, ident, confirm_cpu)
