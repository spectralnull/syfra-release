"""Durable Bybit decisions, shared by all execution accounts and paper wallets."""

import json
from decimal import Decimal, localcontext


from research_profile import MSS_PRESET, SMA_PRESET, V6_PRESET


SWEEP_BRACKET = "sweep_wick_3r"


def attach(db, root):
    if any(name == "live_signals" for _, name, _ in db.execute("PRAGMA database_list")):
        return
    folder = root / "monitor"
    folder.mkdir(parents=True, exist_ok=True)
    db.execute("ATTACH DATABASE ? AS live_signals", (str(folder / "signals.sqlite3"),))
    # The receipt, the exact eligible set and the event live in this same database.
    db.executescript("""
        CREATE TABLE IF NOT EXISTS live_signals.producer_enrollment (
            campaign TEXT, strategy TEXT, enrolled INTEGER NOT NULL,
            PRIMARY KEY (campaign, strategy));
        CREATE TABLE IF NOT EXISTS live_signals.live_signal_events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS live_signals.mss_emissions (
            campaign TEXT, symbol TEXT, bar_end INTEGER,
            PRIMARY KEY(campaign,symbol,bar_end)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS live_signals.decisions (
            campaign TEXT, symbol TEXT, bar_end INTEGER, entry_key TEXT,
            original TEXT NOT NULL, variants TEXT NOT NULL,
            PRIMARY KEY(campaign,symbol,bar_end,entry_key));
        CREATE TABLE IF NOT EXISTS live_signals.processed (
            campaign TEXT, strategy TEXT, bar_end INTEGER NOT NULL,
            PRIMARY KEY(campaign,strategy));
        CREATE TABLE IF NOT EXISTS live_signals.live_signal_producer (
            id INTEGER PRIMARY KEY, heartbeat_ms INTEGER NOT NULL, schema_version INTEGER NOT NULL);
    """)


def pending(db, campaign, approved, now, end):
    """Enroll once, independently of the paper balance and paper pause/resume boundary."""
    with db:
        db.execute("INSERT OR REPLACE INTO live_signals.live_signal_producer VALUES (1,?,1)", (now,))
        db.executemany(
            "INSERT OR IGNORE INTO live_signals.producer_enrollment VALUES (?,?,?)",
            ((campaign, spec["strategy_id"], now) for spec in approved),
        )
    enrolled = dict(
        db.execute(
            """
        SELECT e.strategy,e.enrolled FROM live_signals.producer_enrollment e
        LEFT JOIN live_signals.processed p ON p.campaign=e.campaign AND p.strategy=e.strategy
        WHERE e.campaign=? AND e.enrolled<? AND (p.bar_end IS NULL OR p.bar_end<?)
    """,
            (campaign, end, end),
        )
    )
    return [(s, enrolled[s["strategy_id"]]) for s in approved if s["strategy_id"] in enrolled]


def variant(spec, enrolled):
    with localcontext() as ctx:
        ctx.prec = 50
        pf = Decimal(str(spec["net_gains_usdt"])) / Decimal(str(spec["net_losses_usdt"]))
    return {
        "strategy_id": spec["strategy_id"],
        "hold_bars": spec["hold_bars"],
        **({"exit_mode": spec["exit_mode"]} if spec.get("exit_mode") is not None else {}),
        "net_gains_usdt": str(spec["net_gains_usdt"]),
        "net_losses_usdt": str(spec["net_losses_usdt"]),
        "profit_factor": str(pf),
        "enrolled_at_ms": enrolled,
        "rule_version": spec["rule_version"],
    }


def exit_terms(spec, signal, receipt, variants):
    mode = spec.get("exit_mode")
    if mode is None and all(v.get("exit_mode") is None for v in variants):
        return {}
    if (mode != SWEEP_BRACKET or spec["hold_bars"] is not None or not variants or
            any(v.get("exit_mode") != mode or v["hold_bars"] is not None for v in variants)):
        raise ValueError("Inconsistent exit model for this Bybit receipt.")
    features = receipt["features"]
    wick = features["sweep_stop_price"]
    if features.get("exit_mode") != mode or not isinstance(wick, str):
        raise ValueError("Missing sweep stop from the original decision.")
    stop, close, tick = (Decimal(str(n)) for n in (wick, signal["bybit_reference_price"], spec["tick_size"]))
    if not all(n.is_finite() and n > 0 for n in (stop, close, tick)) or stop % tick or close % tick:
        raise ValueError("Invalid closed candle price or stop tick for the Bybit receipt.")
    if not (stop < close if signal["side"] == "long" else stop > close):
        raise ValueError("Sweep stop is on the wrong side of the closed candle.")
    return {"exit_mode": mode, "sweep_stop_price": wick}


def record(db, spec, signal, variants):
    """Called within the transaction that inserts the original upstream receipt."""
    key = (spec["campaign_id"], spec["symbol"], signal["bar_end"], signal["entry_key"])
    stored = db.execute(
        "INSERT OR IGNORE INTO live_signals.decisions VALUES (?,?,?,?,?,?)",
        (*key, json.dumps(signal, allow_nan=False), json.dumps(variants, allow_nan=False)),
    )
    preset = spec.get("preset")
    v6 = preset == V6_PRESET
    if (stored.rowcount and preset != SMA_PRESET and "paper_execution" not in spec
            and (not v6 or (signal.get("paperEntries") is False and spec.get("rule_version") == V6_PRESET
                            and all(v.get("rule_version") == V6_PRESET for v in variants)))
            and not (preset == MSS_PRESET and signal.get("paperEntries") is True)
            and spec.get("sweep_minutes", 15) == 15):
        side = signal.get("side")
        receipt = signal["receipts"].get(side, {})
        at, end = receipt.get("available_at"), signal["bar_end"]
        window = spec.get("entry_window_seconds")
        if window is not None and (type(window) is not int or window < 1):
            raise ValueError("Invalid entry window for a Bybit receipt.")
        deadline = end + (window if window is not None else 30) * 1000
        expiry = receipt.get("valid_until", 0)
        if window is not None:
            expiry = min(expiry, deadline + 1)
        if (
            side in ("long", "short")
            and receipt.get("outcome") == "PASS"
            and (not v6 or receipt.get("features", {}).get("sweep_v6", {}).get("v6a") is True)
            and type(at) is int
            and end <= at <= deadline
            and expiry > at
            and signal.get("bybit_reference_price")
        ):
            event = {
                "schema_version": 1,
                "campaign_id": key[0],
                "signal_symbol": key[1],
                "bar_end_ms": end,
                "entry_key": key[3],
                "entry_receipt_id": signal["entry_receipt_id"],
                "side_receipt_id": receipt["id"],
                "signal_venue": "bybit",
                **({"execution_venue": "bingx", "rule_version": V6_PRESET} if v6 else {}),
                "signal_product": "linear_perpetual_usdt",
                "price_basis": "LAST",
                "perspective": "as_known",
                "side": side,
                **exit_terms(spec, signal, receipt, variants),
                "available_at_ms": at,
                "valid_until_ms": expiry,
                **({"entry_window_seconds": window} if window is not None else {}),
                "eligible_strategies": variants,
                "bybit_reference_price": signal["bybit_reference_price"],
                "bybit_reference_at_ms": end,
                "listing_version": signal.get("listing_version"),
                "zone_source": spec["zone_source"],
            }
            mss = preset == MSS_PRESET
            if not mss or db.execute("INSERT OR IGNORE INTO live_signals.mss_emissions VALUES (?,?,?)", key[:3]).rowcount:
                db.execute("INSERT INTO live_signals.live_signal_events(payload) VALUES (?)",
                           (json.dumps(event, allow_nan=False),))
    db.executemany(
        "INSERT OR REPLACE INTO live_signals.processed VALUES (?,?,?)",
        ((key[0], v["strategy_id"], key[2]) for v in variants),
    )


def original(db, key):
    row = db.execute(
        """SELECT original FROM live_signals.decisions
                        WHERE campaign=? AND symbol=? AND bar_end=? AND entry_key=?""",
        key,
    ).fetchone()
    return json.loads(row[0]) if row else None
