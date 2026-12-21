"""Capabilities advertised by the worker that actually consumes a venue account."""
import json

from .store import ExecutionError


BYBIT_FEATURES = frozenset({
    "account_runtime_worker", "allocation_worker", "bybit_chase_worker", "bybit_entry_spread_cap_worker",
    "monitor_methods_worker", "bybit_market_entry_worker", "manual_gtc_worker", "monitor_margin_worker", "policy_worker",
    "net_drag_worker", "position_close_worker", "position_sizing_worker", "position_slots_worker", "research_leverage_worker", "research_worker",
    "sweep_bracket_worker", "technical_worker", "ticket_worker",
})


def publish_account_heartbeat(db, config, at):
    if config["venue"] != "bybit" or not config.get("_dedicatedBybit"):
        raise ExecutionError("Invalid dedicated worker registration.", 409)
    key = config["id"], config["venue"], config["environment"]
    if at is None:
        db.execute("DELETE FROM account_worker_status WHERE account=? AND venue=? AND environment=?", key)
    else:
        db.execute("""INSERT OR REPLACE INTO account_worker_status(account,venue,environment,heartbeat,features)
                      VALUES(?,?,?,?,?)""", (*key, at, json.dumps(sorted(BYBIT_FEATURES))))


def account_heartbeat(db, config):
    if not config or not config.get("_dedicatedBybit"):
        return db.execute("SELECT heartbeat FROM meta WHERE id=1").fetchone()[0]
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='account_worker_status' AND type='table'").fetchone():
        return None
    row = db.execute("SELECT heartbeat FROM account_worker_status WHERE account=? AND venue=? AND environment=?",
                     (config["id"], config["venue"], config["environment"])).fetchone()
    return row[0] if row else None


def worker_feature(db, table, heartbeat, *, account=None):
    if heartbeat is None:
        return False
    if account and account.get("_dedicatedBybit"):
        return account["venue"] == "bybit" and table in BYBIT_FEATURES and bool(db.execute(
            """SELECT 1 FROM account_worker_status w, json_each(w.features) f
               WHERE w.account=? AND w.venue=? AND w.environment=? AND w.heartbeat=? AND f.value=?""",
            (account["id"], account["venue"], account["environment"], heartbeat, table)).fetchone())
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
                and db.execute(f"SELECT 1 FROM {table} WHERE id=1 AND heartbeat=?", (heartbeat,)).fetchone())


def current_feature(db, config, table, at, *, max_age_ms=119_999):
    heartbeat = account_heartbeat(db, config)
    return (heartbeat is not None and 0 <= at - heartbeat <= max_age_ms
            and worker_feature(db, table, heartbeat, account=config))
