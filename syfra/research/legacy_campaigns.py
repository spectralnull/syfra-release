"""Bring saved, accepted research receipts into the owning account's catalog on first use."""

import gzip
import json
import os
import re
import shutil
import tempfile
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path

from .account_runtime import readonly
from .admission import scope_key
from .journal import ResearchError, folder, session


def tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def has_source(db, ident):
    return ('legacy_sources' in tables(db)
            and db.execute("SELECT 1 FROM legacy_sources WHERE id=?", (ident,)).fetchone() is not None)


def import_saved(base, root, scope, *, request_id=None):
    base, root = Path(base), Path(root)
    path = folder(base) / "requests.sqlite3"
    if root == base or not path.is_file():
        return
    with closing(readonly(path)) as old, session(root) as db:
        old.execute("BEGIN")
        present = tables(old)
        if "requests" not in present:
            return
        db.execute("CREATE TABLE IF NOT EXISTS legacy_sources (id TEXT PRIMARY KEY)")
        join = "LEFT JOIN request_targets t ON t.request_id=r.id" if "request_targets" in present else ""
        binding = "t.resolved" if join else "NULL"
        query = f"SELECT r.id,{binding} FROM requests r {join} WHERE r.status='accepted' AND r.profile IS NOT NULL"
        if request_id is not None:
            query += " AND r.id=?"
        for ident, target_json in old.execute(query, (request_id,) if request_id is not None else ()):
            target = json.loads(target_json or "null") or {"venue": "paper"}
            if scope_key(target) != scope or db.execute("SELECT 1 FROM requests WHERE id=?", (ident,)).fetchone():
                continue
            for table, key in (("requests", "id"), ("request_targets", "request_id"),
                               ("native_models", "request_id"), ("saved_campaign_metadata", "source_id"),
                               ("dispatches", "id")):
                if table not in present:
                    continue
                if table == "saved_campaign_metadata":
                    db.execute("""CREATE TABLE IF NOT EXISTS saved_campaign_metadata(
                                  source_id TEXT PRIMARY KEY,name TEXT,hidden INTEGER NOT NULL)""")
                # Legacy journals can predate optional request columns.
                available = {col[1] for col in old.execute(f"PRAGMA table_info({table})")}
                columns = [col[1] for col in db.execute(f"PRAGMA table_info({table})") if col[1] in available]
                names, values = ",".join(columns), ",".join("?" for _ in columns)
                rows = old.execute(f"SELECT {names} FROM {table} WHERE {key}=?", (ident,))
                db.executemany(f"INSERT INTO {table}({names}) VALUES({values})", rows)
            db.execute("INSERT INTO legacy_sources VALUES(?)", (ident,))


def copy_once(source, dest):
    if dest.exists():
        return
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent) as temp, source.open("rb") as src:
        shutil.copyfileobj(src, temp)
        temp.flush()
        try:
            os.link(temp.name, dest)
        except FileExistsError:
            pass


def restore_artifacts(base, root, period, campaign):
    """Copy only the original run's published checkpoints; keep independent writable state."""
    if date.fromisoformat(period).isoformat() != period:
        raise ResearchError("Data do catálogo inválida.")
    if not isinstance(campaign, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,254}", campaign):
        raise ResearchError("A campanha histórica ainda não possui um identificador do Factory.", 409)
    archive = base / "campaigns" / campaign
    scoped_archive = root / "campaigns" / campaign
    dated = Path("catalogs") / (period + ".json.gz")
    source = next((p for p in (archive / "catalog.json.gz", base / dated, base / "catalog.json.gz") if p.is_file()), None)

    def snapshot(path):
        with gzip.open(path, "rt") as file:
            wire = json.load(file)
        return wire["snapshot_id"], datetime.fromtimestamp(wire["available_at_ms"] / 1000, UTC).date().isoformat()

    if source is None:
        raise ResearchError("Catálogo histórico da campanha indisponível.", 409)
    original = snapshot(source)
    if original[1] != period:
        raise ResearchError("O catálogo histórico pertence a outro período.", 409)
    dest = root / dated
    copy_once(source, dest)
    if snapshot(dest) != original:
        raise ResearchError("Esta conta já tem outro catálogo fixado para o período desta campanha.", 409)
    copy_once(source, scoped_archive / "catalog.json.gz")
    files = [archive / "factory.json", *archive.glob("results/*.json"), *archive.glob("evidence/*.json.gz")]
    if (archive / "mining-plan.json").is_file():
        files.extend([archive / "mining-plan.json", archive / "occ-model.json", archive / "position-model.json",
                      *archive.glob("selection/*.json"), *archive.glob("mining/*.json.gz"),
                      *archive.glob("public_data/*.json.gz")])
    for path in files:
        if path.is_file() and path.resolve().is_relative_to(archive):
            copy_once(path, scoped_archive / path.relative_to(archive))
