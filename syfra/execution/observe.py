"""Read-only operational inputs. Optional passive public quotes run in the isolated service."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from research.account_runtime import base_root, target_key

from . import strategy_health as health
from .campaign_runtime import sequence_offset
from .store import ExecutionError, external_db

DIRECTORY = Path(__file__).resolve().parents[1] / ".state" / "strategy-observe"


def binding(live, account):
    return health.digest([str(Path(live).resolve()), health.live_scope(account), account["campaign"]])


def path_for(live, account):
    return DIRECTORY / (binding(live, account) + ".sqlite3")


def query(path):
    db = external_db(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    return db


def read_status(live, account, at):
    """Return the separate observer only for this exact ledger, exchange UID and campaign."""
    path = path_for(live, account)
    if not path.is_file() or path.is_symlink():
        return None
    with closing(query(path)) as db:
        meta = health.read(db, "SELECT body FROM observation WHERE id=1", ())
        if not meta or meta["binding"] != binding(live, account) or meta["started"] > at:
            return None
        status = health.report(db, health.live_scope(account), at, account["campaign"])
        if status and status["risk"]["policy"] == health.DEFAULT:
            status["observation"] = {
                k: meta[k] for k in ("started", "sampled", "gaps", "unknown", "captured")
            }
            status["historicalTerms"] = meta.get("terms")
            return status
    return None


def capture(db, src, root, account, meta, now):
    """Freeze the preceding sample before refreshing. Never project current P&L into earlier signals."""
    from .engine import eligible

    last = meta["cursor"]
    high = account["cursor"]
    if high < last:
        raise ValueError("Outbox cursor regressed")
    if high == last:
        return
    offset = sequence_offset(root)
    with closing(query(root / "monitor/signals.sqlite3")) as tape:
        for seq, stamp, receipt in src.execute(
            "SELECT seq,time,receipt FROM decisions WHERE account=? AND seq>? AND seq<=? ORDER BY seq",
            (account["id"], last, high),
        ):
            row = tape.execute(
                "SELECT payload FROM live_signal_events WHERE seq=?", (seq - offset,)
            ).fetchone()
            if not row:
                meta["unknown"] += 1
                continue
            event = json.loads(row[0])
            when = event["available_at_ms"]
            if event.get("campaign_id") != account["campaign"] or when < meta["started"]:
                continue
            if (
                event.get("entry_receipt_id") != receipt
                or not meta["sampled"] <= when <= stamp <= now
                or stamp - meta["reconciled"] > health.DEFAULT["maxAgeMs"]
            ):
                meta["unknown"] += 1
                continue
            try:
                spec = eligible(event, account, when)
            except ExecutionError:
                meta["unknown"] += 1
                continue
            sid, bar = spec["strategy_id"], event["bar_end_ms"]
            health._guard(db, account, sid, bar, when, "select", event, seq, None, 0)
            signal = health.read(
                db,
                "SELECT body FROM health_signal WHERE scope=? AND campaign=? AND strategy=? AND bar=?",
                (health.live_scope(account), account["campaign"], sid, bar),
            )
            if signal.get("seq") != seq:
                meta["unknown"] += 1
            else:
                meta["captured"] += 1
    meta["cursor"] = high


def collect(root, live, target, expected, now):
    gate = base_root(root) / "syfra-power.json"
    if gate.exists() and json.loads(gate.read_bytes()).get("phase") != "on":
        return "paused"
    with closing(query(live / "execution.sqlite3")) as src:
        if target.get("_dedicatedBybit"):
            from .account_worker import current_feature

            if not current_feature(src, dict(target, id=target["accountId"]), "account_runtime_worker", now, max_age_ms=15000):
                return "paused"
        else:
            row = src.execute("SELECT heartbeat FROM account_runtime_worker WHERE id=1").fetchone()
            if not row or not row[0] or not 0 <= now - row[0] <= 15000:
                return "paused"
        account = src.execute(
            "SELECT * FROM accounts WHERE id=? AND venue=? AND env=?",
            (target["accountId"], target["venue"], target["environment"]),
        ).fetchone()
        if (
            not account
            or not account["campaign"]
            or not account["uid"]
            or binding(live, account) != expected
            or json.loads(account["snapshot"] or "{}").get("accountId") != account["uid"]
        ):
            return "binding-changed"
        key = health.live_scope(account), account["campaign"]
        if health.exists(src) and (
            health.policy(src, key) != health.DEFAULT
            or src.execute("SELECT 1 FROM health_wallet WHERE scope=? AND campaign=?", key).fetchone()
        ):
            return "native"
        reconciled = account["reconciled"]
        if not reconciled or not 0 <= now - reconciled <= health.DEFAULT["maxAgeMs"]:
            return "stale"
        factory = root / "factory.json"
        campaign, _, approved = health.factory_rows(factory, factory.stat().st_mtime_ns)
        if not approved or campaign != key[1]:
            return "factory-mismatch"
        path = path_for(live, account)
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        if path.is_symlink() or path.parent.resolve() != path.parent:
            raise ValueError("Invalid observation directory")
        if not path.exists():
            path.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(path, isolation_level=None, timeout=1)) as db, health.atomic(db):
            db.execute("CREATE TABLE IF NOT EXISTS observation(id INTEGER PRIMARY KEY, body TEXT)")
            meta = health.read(db, "SELECT body FROM observation WHERE id=1", ())
            if not meta:
                meta = dict(
                    binding=expected,
                    started=now,
                    cursor=account["cursor"],
                    gaps=0,
                    unknown=0,
                    captured=0,
                    policy=health.digest(health.DEFAULT),
                    protocol=health.PERSISTENCE_VERSION,
                )
            if "terms" not in meta:
                from .health_capture import fields, POLICY

                policy = json.loads(account["policy"] or "{}")
                meta["terms"] = dict(since=now, revision=health.digest(policy), policy=fields(policy, POLICY))
            elif meta["terms"]["revision"] != health.digest(json.loads(account["policy"] or "{}")):
                meta["terms"]["changed"] = True
            if (
                meta["binding"] != expected
                or meta["policy"] != health.digest(health.DEFAULT)
                or meta["protocol"] != health.PERSISTENCE_VERSION
                or health.exists(db)
                and health.policy(db, key) != health.DEFAULT
            ):
                return "policy-changed"
            if "sampled" in meta:
                if now < meta["sampled"] or reconciled < meta["reconciled"]:
                    return "stale"
                if now - meta["reconciled"] > health.DEFAULT["maxAgeMs"]:
                    meta["gaps"] += 1
                if reconciled == meta["reconciled"] and account["cursor"] == meta["cursor"]:
                    return "current"
                capture(db, src, root, account, meta, now)
            health.live_checkpoint(src, account, factory, now, observer=db)
            risk = health.read(db, "SELECT body FROM health_wallet WHERE scope=? AND campaign=?", key)
            if risk.get("reconciled") != reconciled or risk["policy"] != health.DEFAULT:
                raise ValueError("No valid checkpoint")
            meta.update(sampled=now, reconciled=reconciled)
            db.execute("INSERT OR REPLACE INTO observation VALUES(1,?)", (health.encode(meta),))
            return "observing"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--live", type=Path)
    parser.add_argument("--target")
    parser.add_argument("--binding", required=True)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--passive", action="store_true", help="Allow rate-limited public market samples")
    parser.add_argument(
        "--new-segment", action="store_true", help="Retain prior evidence and await a fresh flat base"
    )
    option = parser.add_mutually_exclusive_group()
    for name in ("service", "preflight", "install"):
        option.add_argument("--" + name, action="store_true")
    args = parser.parse_args()
    from .health_service import path, enroll

    if args.service:
        cfg = json.loads(path(args.binding, "enabled").read_bytes())
        args.runtime, args.live, args.target = Path(cfg["runtime"]), Path(cfg["live"]), cfg["target"]
        args.watch = args.passive = True
    if not all([args.runtime, args.live, args.target]):
        parser.error("Runtime, live and target are required")
    target = target_key(args.target)
    if target["venue"] == "paper":
        parser.error("Use the native Paper checkpoint")
    if args.preflight or args.install:
        return enroll(args, target)
    from .health_service import watch

    try:
        return watch(args, target)
    except BlockingIOError:
        print("Observation binding already held", flush=True)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
