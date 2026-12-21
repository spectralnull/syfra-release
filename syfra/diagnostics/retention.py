"""Size-based rotation for syfra's private SQLite log journal."""

from pathlib import Path


MAX_BYTES = 1_000_000_000
DELETE_BATCH = 500


def prepare_journal(db):
    """Enable reclamation on commit. Existing pre-rotation journals need one migration."""
    if db.execute("PRAGMA main.auto_vacuum").fetchone()[0] == 0:
        populated = db.execute("SELECT 1 FROM main.sqlite_schema LIMIT 1").fetchone()
        db.execute("PRAGMA main.auto_vacuum=FULL")
        if populated:
            db.execute("VACUUM main")


def _checkpoint_if_needed(db, image_size, limit):
    # A WAL can contain many superseded copies of a page. Reclaim it instead of
    # deleting events to compensate for temporary copies or a slow reader.
    if db.execute("PRAGMA main.journal_mode").fetchone()[0] != "wal":
        return
    path = db.execute("PRAGMA database_list").fetchone()[2]
    wal = Path(path + "-wal")
    try:
        large = image_size + wal.stat().st_size > limit
    except FileNotFoundError:
        return
    if large:
        db.execute("PRAGMA main.wal_checkpoint(TRUNCATE)").fetchall()


def rotate_if_needed(db, limit=MAX_BYTES):
    """Remove at most one oldest-first batch per collector cycle, after ingestion commits."""
    page_size = db.execute("PRAGMA main.page_size").fetchone()[0]
    size = db.execute("PRAGMA main.page_count").fetchone()[0] * page_size
    _checkpoint_if_needed(db, size, limit)
    if size <= limit:
        return 0

    with db:
        # Two collectors can serve the same directory (e.g. dev and preview).
        # Check again under the writer lock before deleting anything.
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA main.freelist_count").fetchone()[0]:
            db.execute("PRAGMA main.incremental_vacuum").fetchall()
        size = db.execute("PRAGMA main.page_count").fetchone()[0] * page_size
        if size <= limit:
            return 0
        deleted = db.execute(
            """DELETE FROM main.events WHERE id IN (
                SELECT id FROM main.events ORDER BY stamp ASC, id ASC LIMIT ?
            )""",
            (DELETE_BATCH,),
        ).rowcount
        if db.execute("PRAGMA main.auto_vacuum").fetchone()[0] == 2:
            db.execute("PRAGMA main.incremental_vacuum").fetchall()

    _checkpoint_if_needed(db, size, limit)
    return deleted
