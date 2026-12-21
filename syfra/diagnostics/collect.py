"""Read operational artifacts without importing workers. Only the syfra diagnostics journal is writable."""

import hashlib
import json
import os
import re
import sqlite3
import sys
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from research.account_runtime import existing_scopes

from diagnostics.history import PAGE, read_events, search_text
from diagnostics.messages import (
    ACCOUNT_STATES, HYPOTHETICAL_ORDER_TYPES, NO_SETUP_REASONS, PAPER_REASONS, only_reasons, public_reason, signal_message,
)
from diagnostics.retention import prepare_journal, rotate_if_needed
from diagnostics.system_journal import system_journal
from execution.quote_retries import PENDING as QUOTE_WAITS
from execution.spread_audit import BINGX_SPREAD_WARNING_BPS

BATCH = PAGE
SIGNAL_REPAIR_BATCH = 100
CONTEXT = {
    "account": r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
    "campaign": r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,190}",
    "strategy": r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}",
    "symbol": r"[A-Z0-9][A-Z0-9-]{0,35}USDT",
}


def utc(value=None):
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)
            if dt.tzinfo is not None:
                return dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        except (ValueError, OverflowError):
            pass
    if type(value) is int and 946684800000 <= value <= 4102444800000:
        return utc(datetime.fromtimestamp(value / 1000, UTC).isoformat())
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def key(*parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


@contextmanager
def readonly(path, *, timeout=0.3):
    # Never create an operational database or change its journaling mode.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=timeout)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        yield db


def table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


class Journal:
    def __init__(self, db):
        self.db = db
        self.unavailable = set()
        self.runtime_scope = ""
        self.runtime_account = None
        db.executescript("""
        CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, stamp TEXT NOT NULL, payload TEXT NOT NULL, search_text TEXT);
        CREATE INDEX IF NOT EXISTS event_cursor ON events(stamp DESC,id DESC);
        CREATE INDEX IF NOT EXISTS event_source ON events(json_extract(payload,'$.source') COLLATE NOCASE,stamp DESC,id DESC);
        CREATE INDEX IF NOT EXISTS event_level ON events(json_extract(payload,'$.level') COLLATE NOCASE,stamp DESC,id DESC);
        DROP INDEX IF EXISTS event_time;
        CREATE TABLE IF NOT EXISTS progress(source TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        if not any(row[1] == "search_text" for row in db.execute("PRAGMA table_info(events)")):
            db.execute("ALTER TABLE events ADD COLUMN search_text TEXT")

    @contextmanager
    def campaign_scope(self, prefix, account):
        self.runtime_scope, self.runtime_account = prefix, account
        try:
            yield
        finally:
            self.runtime_scope, self.runtime_account = "", None

    def event_id(self, source, code, identity):
        return key(source, code, [self.runtime_scope, identity] if self.runtime_scope else identity)

    def get(self, source, default=None):
        source = self.runtime_scope + source
        row = self.db.execute("SELECT value FROM progress WHERE source=?", (source,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, source, value):
        source = self.runtime_scope + source
        self.db.execute(
            """INSERT INTO progress VALUES(?,?)
            ON CONFLICT(source) DO UPDATE SET value=excluded.value WHERE progress.value<>excluded.value""",
            (source, json.dumps(value)),
        )

    def event(self, identity, at, source, level, code, message, **context):
        ident = self.event_id(source, code, identity)
        if self.runtime_account and source in ("Factory", "Monitor", "Supervisor", "Research", "Signals"):
            context["account"] = self.runtime_account
        stamp = utc(at)
        item = {
            "id": ident,
            "timestamp": stamp,
            "source": source,
            "level": level,
            "code": code,
            "message": message,
        }
        for name, val in context.items():
            if isinstance(val, str) and re.fullmatch(CONTEXT[name], val):
                item[name] = val
        self.db.execute(
            "INSERT OR IGNORE INTO events(id,stamp,payload,search_text) VALUES(?,?,?,?)",
            (ident, stamp, json.dumps(item, ensure_ascii=False), search_text(item)),
        )

    def episodes(self, scope, stamp, items):
        # Snapshot counters and heartbeats change even while the same condition persists.
        current = []
        previous = set(self.get("active/" + scope, []))
        for source, severity, code, message, context in items:
            fingerprint = key(source, code, message, context)
            if fingerprint not in previous:
                self.event([scope, fingerprint, stamp], stamp, source, severity, code, message, **context)
            current.append(fingerprint)
        self.set("active/" + scope, sorted(set(current)))

    def snapshot(self, path, source, process):
        try:
            info = path.stat()
            marker = [info.st_ino, info.st_size, info.st_mtime_ns]
            if marker == self.get(str(path)):
                return
            if info.st_size > 64 * 1024 * 1024:
                raise ValueError("Snapshot exceeds limit")
            data = json.loads(path.read_bytes())
            if not isinstance(data, dict):
                raise TypeError("Invalid snapshot")
            process(data)
            self.set(str(path), marker)
        except FileNotFoundError:
            # A missing optional source is normal in a fresh installation.
            if self.get(str(path)) is not None:
                self.unavailable.add(source)
        except (OSError, ValueError, TypeError, AttributeError):
            self.unavailable.add(source)

    def batch_rows(self, db, scope, name, columns, overlap=0):
        if not table(db, name):
            return
        end = db.execute(f"SELECT max(rowid) FROM {name}").fetchone()[0] or 0
        last = self.get(scope + "/" + name)
        if last is None or end < last:
            last = max(0, end - BATCH)
            overlap = 0
        start = max(0, last - overlap)
        rows = db.execute(
            f"SELECT rowid AS rid, {columns} FROM {name} WHERE rowid>? ORDER BY rowid LIMIT ?",
            (start, BATCH + overlap),
        )
        return last, rows

    def record_rows(self, scope, name, last, rows, visit):
        for row in rows:
            try:
                visit(row)
            except (ValueError, TypeError, KeyError, AttributeError):
                self.event(
                    [scope, name, row["rid"]],
                    utc(),
                    "Diagnostics",
                    "warning",
                    "invalid_record",
                    "An operational record could not be decoded.",
                )
            last = max(last, row["rid"])
        self.set(scope + "/" + name, last)

    def batch(self, db, scope, name, columns, visit, overlap=0):
        batch = self.batch_rows(db, scope, name, columns, overlap)
        if batch is not None:
            self.record_rows(scope, name, *batch, visit)

    def result(self):
        return read_events(self.db, self.unavailable)


def factory(j, data):
    campaign = data.get("campaign_id")
    for row in data.get("recent") or []:
        if not isinstance(row, dict) or row.get("status") not in ("error", "unavailable"):
            continue
        status = row["status"]
        at = row.get("processed_at") or data.get("updated_at")
        j.event(
            [campaign, row.get("symbol"), at],
            at,
            "Factory",
            "error" if status == "error" else "warning",
            "evaluation_" + status,
            public_reason(row.get("reason"), "The Factory could not evaluate the contract."),
            symbol=row.get("symbol"),
            campaign=campaign,
        )
    if data.get("status") == "completed_with_errors":
        j.event(
            [campaign, data.get("started_at")],
            data.get("updated_at"),
            "Factory",
            "warning",
            "campaign_completed_with_errors",
            "The campaign completed with evaluation errors.",
            campaign=campaign,
        )


def monitor(j, data):
    issues = []
    campaign, wallet = data.get("campaign_id"), data.get("wallet_id")
    for raw in data.get("errors") or []:
        if not isinstance(raw, str):
            continue
        symbol = re.match(r"^([A-Z0-9]{1,35}USDT):", raw)
        issues.append(
            (
                "Monitor",
                "error",
                "monitor_error",
                public_reason(raw, "The Monitor reported a processing error."),
                {"campaign": campaign, "account": wallet, "symbol": symbol[1] if symbol else None},
            )
        )
    if data.get("status") == "degraded" and not issues:
        issues.append(
            (
                "Monitor",
                "warning",
                "monitor_degraded",
                "The Monitor reports degraded operation.",
                {"campaign": campaign, "account": wallet},
            )
        )
    if data.get("pending_funding_count", 0):
        issues.append(
            (
                "Paper",
                "warning",
                "pending_funding",
                "Funding reconciliation is pending.",
                {"campaign": campaign, "account": wallet},
            )
        )
    j.episodes("monitor", data.get("heartbeat_at"), issues)


def controller(j, data):
    items = []
    errors = data.get("errors") or {}
    for role in ("factory", "monitor", "supervisor"):
        if errors.get(role):
            items.append(
                (
                    role.capitalize(),
                    "error",
                    "worker_failed",
                    public_reason(errors[role], "The local worker controller reported a failure."),
                    {},
                )
            )
    j.episodes("workers", data.get("heartbeat"), items)


def signal(j, signal, campaign, symbol, bar, entry_key):
    if not isinstance(signal, dict) or signal.get("side") in ("long", "short"):
        return
    receipts = signal.get("receipts") or {}
    if not isinstance(receipts, dict):
        return
    reason = signal_message(receipts)
    if reason:
        code, message, level = reason
        stamps = [
            r.get("available_at")
            for r in receipts.values()
            if isinstance(r, dict) and type(r.get("available_at")) is int
        ]
        j.event(
            [campaign, symbol, bar, entry_key],
            max(stamps) if stamps else bar,
            "Signals",
            level,
            code,
            message,
            campaign=campaign,
            symbol=symbol,
        )


def repair_signal_messages(j, rows):
    for _, campaign, symbol, bar, entry_key, original in rows:
        identity = [campaign, symbol, bar, entry_key]
        ids = [j.event_id("Signals", code, identity) for code in ("signal_unavailable", "signal_not_qualified")]
        saved = j.db.execute("SELECT id,payload FROM events WHERE id IN (?,?)", ids).fetchall()
        if not saved:
            continue
        try:
            decision = json.loads(original)
        except (ValueError, TypeError):
            continue
        if not isinstance(decision, dict) or decision.get("side") in ("long", "short"):
            continue
        receipts = decision.get("receipts")
        if not isinstance(receipts, dict):
            continue
        reason = signal_message(receipts)
        for ident, payload in saved:
            item = json.loads(payload)
            if reason and item["code"] == reason[0]:
                _, message, level = reason
            elif item["code"] == "signal_not_qualified" and all(
                isinstance(rec := receipts.get(side), dict) and rec.get("outcome") == "FAIL"
                and only_reasons(rec, NO_SETUP_REASONS) for side in ("long", "short")
            ):
                message, level = item["message"], "info"
            else:
                continue
            if item["message"] != message or item["level"] != level:
                item.update(message=message, level=level)
                j.db.execute(
                    "UPDATE events SET payload=?,search_text=? WHERE id=?",
                    (json.dumps(item, ensure_ascii=False), search_text(item), ident),
                )


def signals(j, db, scope):
    def visit(row):
        sig = json.loads(row["original"])
        signal(j, sig, row["campaign"], row["symbol"], row["bar_end"], row["entry_key"])

    # Read new decisions and the resumable repair page from the same snapshot.
    # Release its rollback-journal lock before decoding receipts or writing logs.
    columns = "campaign,symbol,bar_end,entry_key,original"
    marker = scope + "/signal-reasons-v3"
    upper = j.get(marker)
    if upper is None:
        upper = j.get(scope + "/decisions", 0)
    batch = j.batch_rows(db, scope, "decisions", columns)
    if batch is None:
        if not upper:
            j.set(marker, 0)
        return
    last, cursor = batch
    rows = cursor.fetchall()
    repairs = []
    if upper:
        repairs = db.execute(
            f"SELECT rowid,{columns} FROM decisions WHERE rowid<=? ORDER BY rowid DESC LIMIT ?",
            (upper, SIGNAL_REPAIR_BATCH),
        ).fetchall()
    db.commit()
    repair_signal_messages(j, repairs)
    j.set(marker, repairs[-1][0] - 1 if len(repairs) == SIGNAL_REPAIR_BATCH else 0)
    j.record_rows(scope, "decisions", last, rows, visit)


def paper(j, db, scope, wallet, imported=0):
    # Original workers store observations and fills in the same commit. Correlate using the
    # selected side receipt, not the symbol alone (several variants can share the same receipt).
    pending = []

    def visit(row):
        obs = json.loads(row["value"])
        if not isinstance(obs, dict):
            return
        side = obs.get("side")
        if side not in ("long", "short"):
            signal(
                j, obs, obs.get("campaign_id"), obs.get("symbol"), obs.get("bar_end"), obs.get("entry_key")
            )
            return
        receipt = (obs.get("receipts") or {}).get(side, {})
        if receipt.get("outcome") == "PASS" and isinstance(receipt.get("id"), str):
            pending.append((obs, receipt["id"]))

    if imported and j.get(scope + "/observations") is None:
        j.set(scope + "/observations", imported)
    j.batch(db, scope, "observations", "value", visit)
    legacy = []
    for obs, receipt in pending:
        reason = obs.get("paper_entry_reason")
        if not reason and isinstance(obs.get("paper_order_id"), str) and obs["paper_order_id"]:
            # Admitted GTC orders can legitimately rest in the book before any fill.
            continue
        if not isinstance(reason, str) or reason not in PAPER_REASONS:
            legacy.append((obs, receipt))
            continue
        j.event(
            [wallet, obs.get("campaign_id"), obs.get("strategy_id"), receipt],
            obs.get("time"),
            "Paper",
            "warning",
            reason,
            PAPER_REASONS[reason],
            account=wallet,
            campaign=obs.get("campaign_id"),
            symbol=obs.get("symbol"),
            strategy=obs.get("strategy_id"),
        )
    if not legacy or not table(db, "fills"):
        return
    ids = list({r for _, r in legacy})
    sql = (
        "SELECT json_extract(value,'$.receipt_id'),json_extract(value,'$.strategy_id') FROM fills WHERE json_extract(value,'$.action')='open' AND json_extract(value,'$.receipt_id') IN ("
        + ",".join("?" for _ in ids)
        + ")"
    )
    filled = {tuple(row) for row in db.execute(sql, ids)}
    for obs, receipt in legacy:
        if (receipt, obs.get("strategy_id")) in filled:
            continue
        j.event(
            [wallet, obs.get("campaign_id"), obs.get("strategy_id"), receipt],
            obs.get("time"),
            "Paper",
            "warning",
            "paper_entry_not_opened",
            "The signal passed, but the paper ledger recorded no opening fill. The worker did not record the admission reason.",
            account=wallet,
            campaign=obs.get("campaign_id"),
            symbol=obs.get("symbol"),
            strategy=obs.get("strategy_id"),
        )


UNKNOWN_ADMISSION = "The executor recorded an unclassified admission failure."


def repair_admission_reasons(j, db, scope):
    # Recover the approved public explanation from the original decision for
    # older journal entries. Only update existing entries with a generic reason.
    marker = scope + "/admission-reasons-v1"
    upper = j.get(marker)
    if upper is None:
        upper = j.get(scope + "/decisions", 0)
        j.set(marker, upper)
    if not upper or not table(db, "decisions"):
        return
    batch = 100
    rows = db.execute("SELECT rowid,account,seq,time,reason FROM decisions WHERE rowid<=? "
                      "ORDER BY rowid DESC LIMIT ?", (upper, batch)).fetchall()
    for rid, account, seq, at, raw in rows:
        message = public_reason(raw, None)
        if not message:
            continue
        for code, prefix in (("entry_declined", ""), ("observation_declined", "Observe simulation: ")):
            ident = key("Execution", code, [account, seq])
            old = j.db.execute(
                "SELECT payload FROM events WHERE id=? AND stamp=? AND json_extract(payload,'$.message')=?",
                (ident, utc(at), prefix + UNKNOWN_ADMISSION),
            ).fetchone()
            if old:
                item = dict(json.loads(old[0]), message=prefix + message)
                j.db.execute("UPDATE events SET payload=?,search_text=? WHERE id=?",
                             (json.dumps(item, ensure_ascii=False), search_text(item), ident))
    j.set(marker, rows[-1][0] - 1 if len(rows) == batch else 0)


def live(j, db, scope):
    repair_admission_reasons(j, db, scope)

    def decision(row):
        reason = row["reason"]
        if reason in ("entry dispatched", "entry reserved", *QUOTE_WAITS) or reason in HYPOTHETICAL_ORDER_TYPES:
            return
        message = public_reason(reason, UNKNOWN_ADMISSION)
        if row["observed"]:
            code, message = "observation_declined", "Observe simulation: " + message
        else:
            code = "entry_declined"
        j.event(
            [row["account"], row["seq"]],
            row["time"],
            "Execution",
            "warning",
            code,
            message,
            account=row["account"],
            symbol=row["symbol"],
            strategy=row["strategy"],
        )

    observed = (
        "EXISTS(SELECT 1 FROM observation_details o WHERE o.account=decisions.account AND o.seq=decisions.seq)"
        if table(db, "observation_details")
        else "0"
    )
    j.batch(
        db,
        scope,
        "decisions",
        "account,seq,time,symbol,strategy,reason," + observed + " AS observed",
        decision,
        overlap=16,
    )

    def spread_advisory(row):
        if row["warning"] == 0:
            return
        raw = row["spread_bps"]
        if (row["warning"] != 1 or not isinstance(raw, str)
                or not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,40})?", raw)):
            raise ValueError("Invalid spread observation")
        spread = Decimal(raw)
        if not BINGX_SPREAD_WARNING_BPS < spread <= 20_000:
            raise ValueError("Inconsistent spread advisory")
        shown = f"{spread:.4f}"
        if Decimal(shown) == BINGX_SPREAD_WARNING_BPS:
            shown = raw  # Preserve the difference for measurements just over the threshold.
        entry = "manual entry" if row["attempt"].startswith(("test:", "ticket:")) else "signal entry"
        j.event(
            [row["account"], row["campaign"], row["attempt"]], row["at"], "Execution", "warning",
            "bingx_spread_advisory",
            f"BingX {entry} bid/ask spread observed {shown} bps, above the advisory threshold of {BINGX_SPREAD_WARNING_BPS} bps.",
            account=row["account"], campaign=row["campaign"], symbol=row["symbol"],
        )

    j.batch(db, scope, "bingx_entry_spreads", "account,campaign,attempt,at,symbol,spread_bps,warning", spread_advisory)

    def chase_incident(row):
        order = db.execute("SELECT account,symbol,campaign FROM orders WHERE client_id=?", (row["root"],)).fetchone()
        if row["kind"] == "late_fill":
            level, message = "warning", "A BingX registrou um fill da GTC após o prazo de entrada."
        elif row["kind"] == "cancel_pending":
            level, message = "error", "Cancelamento pendente. " + public_reason(row["reason"], "Aguardando a BingX.")
        else:
            raise ValueError("Unknown Monitor Chase incident")
        j.event([scope, row["root"], row["rid"]], row["at"], "Execution", level,
                "monitor_chase_" + row["kind"], message, **dict(order))

    j.batch(db, scope, "monitor_chase_incidents", "root,at,kind,reason", chase_incident)

    if table(db, "manual_tickets"):
        # Admission can finish in a later poll. Keep tracking a queued ticket
        # until it fails locally or the orders ledger takes over after dispatch.
        pending = set()
        columns = "id,account,created,symbol,status,reason,client_id"

        def ticket(row):
            if row["status"] == "failed" and not row["client_id"]:
                j.event([scope, row["account"], row["id"]], row["created"], "Execution", "warning",
                        "manual_ticket_declined", public_reason(row["reason"], "Manual order blocked before dispatch."),
                        account=row["account"], symbol=row["symbol"])
            if row["status"] == "queued":
                pending.add(row["id"])

        for ticket_id in j.get(scope + "/pending_tickets", []):
            row = db.execute("SELECT " + columns + " FROM manual_tickets WHERE id=?", (ticket_id,)).fetchone()
            if row:
                ticket(row)
        j.batch(db, scope, "manual_tickets", columns, ticket)
        j.set(scope + "/pending_tickets", sorted(pending))

    def account_issue(reason):
        level, code = ACCOUNT_STATES.get(reason, ("error", "account_error"))
        return "Execution", level, code, public_reason(reason, "The executor reported an account error.")

    durable = table(db, "account_errors")
    if durable:
        def incident(row):
            identity = [scope, row["account"], row["time"], row["rid"]]
            j.event(identity, row["time"], *account_issue(row["reason"]), account=row["account"])

        j.batch(db, scope, "account_errors", "account,time,reason", incident)

    if table(db, "accounts"):
        issues = []
        # A newly upgraded database may still contain snapshot errors from a previous worker.
        last_recorded = ("(SELECT reason FROM account_errors WHERE account=accounts.id ORDER BY id DESC LIMIT 1)"
                         if durable else "NULL")
        query = f"SELECT id,error,{last_recorded} AS recorded FROM accounts WHERE error IS NOT NULL AND error<>''"
        for row in db.execute(query):
            issue = account_issue(row["error"])
            if issue[3] != row["recorded"]:
                issues.append((*issue, {"account": row["id"]}))
        if table(db, "history_backfill"):
            for row in db.execute(
                "SELECT account,symbol,error FROM history_backfill WHERE error IS NOT NULL AND error<>''"
            ):
                issues.append(
                    (
                        "Execution",
                        "warning",
                        "history_backfill",
                        public_reason(row["error"], "Order or fill history is incomplete."),
                        {"account": row["account"], "symbol": row["symbol"]},
                    )
                )
        j.episodes(scope, utc(), issues)
    if table(db, "orders"):
        # Order states may change long after insertion. Check active orders as well as the new rows.
        def order(row):
            status = row["status"]
            if status in ("cancelled", "rejected", "unknown", "awaiting-fills"):
                message = {
                    "cancelled": "The order was cancelled before full execution.",
                    "rejected": (
                        "The venue rejected the order." if row["venue_id"]
                        else "The executor recorded a rejected order without a confirmed venue order ID."
                    ),
                    "unknown": "Order dispatch is unconfirmed; reconciliation is required.",
                    "awaiting-fills": "Order reconciliation is waiting for fills.",
                }[status]
                j.event(
                    [row["client_id"], status],
                    utc(),
                    "Execution",
                    "error" if status in ("unknown", "rejected") else "warning",
                    "order_" + status,
                    message,
                    account=row["account"],
                    symbol=row["symbol"],
                    strategy=row["strategy"],
                    campaign=row["campaign"],
                )
            return status not in ("filled", "cancelled", "rejected")

        columns = "client_id,status,account,symbol,strategy,campaign"
        has_venue_id = any(r[1] == "venue_id" for r in db.execute("PRAGMA table_info(orders)"))
        columns += ",venue_id" if has_venue_id else ",NULL AS venue_id"
        watched = set()
        for ident in j.get(scope + "/pending", []):
            row = db.execute("SELECT " + columns + " FROM orders WHERE client_id=?", (ident,)).fetchone()
            if row and order(row):
                watched.add(ident)

        def track(row):
            if order(row):
                watched.add(row["client_id"])

        j.batch(db, scope, "orders", columns, track)
        j.set(scope + "/pending", sorted(watched))


def research(j, db, scope):
    if not table(db, "requests"):
        return
    # The request body, model output and answers are intentionally not selected.
    active = []
    previous = set(j.get(scope + "/request_states", []))
    for row in db.execute("SELECT id,version,status,message FROM requests ORDER BY rowid DESC LIMIT 500"):
        status = row["status"]
        if status not in ("blocked", "failed", "unsupported"):
            continue
        episode = key(row["id"], row["version"], row["status"])
        active.append(episode)
        if episode in previous:
            continue
        msg = public_reason(
            row["message"],
            {
                "blocked": "The research request was blocked.",
                "failed": "The research request failed.",
                "unsupported": "The research request requires an unsupported capability.",
            }[status],
        )
        j.event(
            episode,
            utc(),
            "Research",
            "error" if status == "failed" else "warning",
            "research_" + status,
            msg,
        )
    j.set(scope + "/request_states", active)


def db_source(j, path, source, process, *, timeout=0.3):
    if not path.is_file():
        return
    # Save the cursor and all events from this source atomically. A malformed row in one
    # source must not prevent collecting the others.
    j.db.execute("SAVEPOINT collect_source")
    try:
        with readonly(path, timeout=timeout) as db:
            db.execute("BEGIN")
            process(db, str(path) + ":" + str(path.stat().st_ino))
        j.db.execute("RELEASE collect_source")
    except (ValueError, TypeError, AttributeError, KeyError, OSError, sqlite3.Error):
        j.db.execute("ROLLBACK TO collect_source")
        j.db.execute("RELEASE collect_source")
        j.unavailable.add(source)


def collect_campaign(j, root, livedir, runtime):
    j.snapshot(root / "factory.json", "Factory", lambda d: factory(j, d))
    j.snapshot(root / "monitor/status.json", "Monitor", lambda d: monitor(j, d))
    j.snapshot(root / "control-runtime.json", "Supervisor", lambda d: controller(j, d))

    def factory_issue(d):
        issues = (
            [
                (
                    "Factory",
                    "error",
                    "campaign_error",
                    public_reason(d["reason"], "The Factory could not run the campaign."),
                    {},
                )
            ]
            if d.get("reason")
            else []
        )
        j.episodes("factory-control", d.get("at"), issues)

    j.snapshot(root / "control-factory-error.json", "Factory", factory_issue)
    monitor_dir = root / "monitor"
    # SQLite's busy handler waits through short Monitor commits on this source.
    db_source(j, monitor_dir / "signals.sqlite3", "Signals", lambda db, scope: signals(j, db, scope),
              timeout=1.5)
    imported = {}
    marker = monitor_dir / "imported-observations.json"
    try:
        if marker.is_file():
            imported = json.loads(marker.read_text())
            if not isinstance(imported, dict):
                raise ValueError("Invalid paper wallet migration cursors.")
    except (OSError, ValueError):
        j.unavailable.add("Paper")
    else:
        db_source(j, monitor_dir / "paper.sqlite3", "Paper",
                  lambda db, scope: paper(j, db, scope, "default", imported.get("paper.sqlite3", 0)))
        for path in (monitor_dir / "wallets").glob("*.sqlite3"):
            if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", path.stem) and not path.is_symlink():
                def collect_wallet(db, scope, path=path):
                    paper(j, db, scope, path.stem, imported.get("wallets/" + path.name, 0))
                db_source(j, path, "Paper", collect_wallet)
    db_source(j, root / "research/requests.sqlite3", "Research", lambda db, scope: research(j, db, scope))
    if runtime is not None and (not j.runtime_scope or (root / "control.sqlite3").is_file()
                                or (root / "control-supervisor.lock").is_file()):
        # Merely viewing another account creates no units to read from journald.
        system_journal(j, root, livedir, runtime)


def collect(root, livedir, runtime=None):
    archive = root / "syfra-diagnostics"
    archive.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(archive / "journal.sqlite3", timeout=2)) as out, out:
        prepare_journal(out)
        # Searching a large archive must not hold up ingestion of new diagnostics.
        out.execute("PRAGMA journal_mode=WAL")
        j = Journal(out)
        for target, state in existing_scopes(root):
            if state != root and not any((state / name).is_file() for name in (
                "control.sqlite3", "monitor/status.json", "research/requests.sqlite3", "factory.json",
                "monitor/paper.sqlite3", "monitor/signals.sqlite3", "control-factory-error.json", "control-runtime.json",
            )):
                continue
            # Legacy IDs/cursors keep their original keys. Distinct scoped workers
            # may legitimately emit identical signals and errors at the same time.
            prefix = str(state.relative_to(root)) + "/" if state != root else ""
            with j.campaign_scope(prefix, target.get("accountId")):
                collect_campaign(j, state, livedir, runtime)
        for env in ("mainnet", "vst"):

            def catalog(d, env=env):
                issues = (
                    [
                        (
                            "Execution",
                            "error",
                            "catalog_unavailable",
                            "BingX "
                            + env
                            + ": "
                            + public_reason(d["lastError"], "Contract coverage refresh failed."),
                            {},
                        )
                    ]
                    if d.get("lastError")
                    else []
                )
                j.episodes("catalog/" + env, utc(d.get("lastAttemptMs")), issues)

            j.snapshot(livedir / "catalog" / ("bingx-" + env + ".json"), "Catalog", catalog)
        db_source(j, livedir / "execution.sqlite3", "Execution", lambda db, scope: live(j, db, scope))
        j.episodes(
            "collector/sources",
            utc(),
            [
                ("Diagnostics", "warning", "source_unavailable", source + " could not be read.", {})
                for source in sorted(j.unavailable)
            ],
        )
        out.commit()
        rotate_if_needed(out)
        return j.result()


if __name__ == "__main__":
    os.umask(0o077)
    root = Path(sys.argv[1])
    if sys.argv[3] == "history":
        # Archive users can wait through a short writer/schema lock. Operational
        # source probes keep their shorter timeout so they do not delay ingestion.
        with readonly(root / "syfra-diagnostics/journal.sqlite3", timeout=2.0) as ledger:
            result = read_events(ledger, query=json.loads(sys.stdin.buffer.read(4096) or "{}"))
    else:
        result = collect(root, Path(sys.argv[2]), Path(sys.argv[4]))
    print(json.dumps(result, separators=(",", ":")))
