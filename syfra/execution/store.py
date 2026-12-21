"""Local execution ledger. Decimal amounts and venue identifiers are stored as text."""

import fcntl
import hashlib
import json
import re
import sqlite3
import time
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from uuid import UUID


class ExecutionError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class SignalOutboxBusy(ExecutionError):
    def __init__(self):
        super().__init__("Signal outbox remained locked during the read.", 409)


def now_ms():
    return time.time_ns() // 1_000_000


def encode(value):
    return json.dumps(value, default=str, allow_nan=False, sort_keys=True, separators=(",", ":"))


def money(value, *, positive=False):
    try:
        n = Decimal(str(value))
        if not n.is_finite() or n.adjusted() > 28 or n < 0 or (positive and n == 0):
            raise ValueError()
        return n
    except (ValueError, InvalidOperation, TypeError):
        raise ExecutionError("Invalid numeric value.") from None


BALANCE_AMOUNT_PATTERN = r"(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,12})?"


def fixed_slot_margin(value):
    if (not isinstance(value, str) or not re.fullmatch(BALANCE_AMOUNT_PATTERN, value)
            or ("." in value and value.endswith("0"))):
        raise ExecutionError("Margem fixa por posição inválida no recibo da pesquisa.", 409)
    return money(value, positive=True)


def validate_policy(raw, *, venue=None):
    fields = {
        "budgetUsdt",
        "orderCapUsdt",
        "maxPositions",
        "maxSpreadBps",
        "maxBasisBps",
        "maxSlippageBps",
        "maxQuoteAgeMs",
        "maxLeverage",
        "symbols",
    }
    if not isinstance(raw, dict):
        raise ExecutionError("Invalid execution policy.")
    universe = raw.get("universe")
    follow = universe in ("intersection", "campaign")
    if follow and (venue, universe) not in (("bingx", "intersection"), ("bybit", "campaign")):
        raise ExecutionError("The campaign universe does not match the execution venue.")
    optional = set()
    if "exitPolicy" in raw:
        from .roi_protection import validated
        if not follow or "exitMode" in raw:
            raise ExecutionError("A proteção ROI exige uma campanha sem outro bracket.")
        validated(raw["exitPolicy"])
        optional.add("exitPolicy")
    if "authorizedEntryWindowSeconds" in raw:
        window = raw["authorizedEntryWindowSeconds"]
        if (type(window) is not int or window < 1 or not follow or "maxLeverage" not in raw
                or raw.get("positionSizing") != "margin_per_slot" or "reviewedMarginUsdt" not in raw):
            raise ExecutionError("Janela ou margem por vaga inválida para a campanha.")
        optional.add("authorizedEntryWindowSeconds")
    if "useVenueLeverage" in raw:
        if (raw["useVenueLeverage"] is not True or not follow
                or ("authorizedEntryWindowSeconds" not in raw and venue != "bingx")
                or raw.get("positionSizing") != "margin_per_slot" or "reviewedMarginUsdt" not in raw
                or raw.keys() & {"exactLeverage", "requireLeverage10x"}
                or ("maxLeverage" in raw and "authorizedEntryWindowSeconds" not in raw)):
            raise ExecutionError("A alavancagem vigente exige uma campanha com margem por vaga.")
        if "maxLeverage" not in raw:
            fields.remove("maxLeverage")
        optional.add("useVenueLeverage")
    if "exitMode" in raw:
        if (venue not in ("bybit", "bingx") or raw["exitMode"] != "sweep_wick_3r"
                or "bybitEntryMode" in raw or raw.get("bingxEntryMode") == "passive_gtc_chase"):
            raise ExecutionError("Sweep 3R requires a protected IOC entry or a protected BingX market entry.")
        optional.add("exitMode")
    if "bingxExitMode" in raw:
        if venue != "bingx" or raw.get("exitMode") != "sweep_wick_3r" or raw["bingxExitMode"] != "gtc_chase":
            raise ExecutionError("Continuous GTC exits require a BingX sweep 3R target.")
        optional.add("bingxExitMode")
    if "positionSizing" in raw:
        if raw["positionSizing"] != "margin_per_slot":
            raise ExecutionError("Modo de dimensionamento de posições inválido.")
        optional.add("positionSizing")
        if "reviewedMarginUsdt" in raw:
            if money(raw["reviewedMarginUsdt"], positive=True) < money(raw.get("budgetUsdt"), positive=True):
                raise ExecutionError("A margem da campanha supera o valor revisado.")
            optional.add("reviewedMarginUsdt")
    if "marginPerSlotUsdt" in raw:
        if venue != "bingx" or raw.get("positionSizing") != "margin_per_slot" or "reviewedMarginUsdt" not in raw:
            raise ExecutionError("A margem fixa por posição exige uma campanha BingX dimensionada por margem.")
        slot_margin = fixed_slot_margin(raw["marginPerSlotUsdt"])
        optional.add("marginPerSlotUsdt")
    if "exactLeverage" in raw:
        if raw["exactLeverage"] is not True:
            raise ExecutionError("Invalid exact leverage admission.")
        optional.add("exactLeverage")
    if "bybitEntryMode" in raw:
        if venue != "bybit" or raw["bybitEntryMode"] != "market":
            raise ExecutionError("Invalid Bybit Monitor entry mode.")
        optional.add("bybitEntryMode")
    if "bingxEntryMode" in raw:
        if venue != "bingx" or raw["bingxEntryMode"] not in ("passive_gtc_chase", "market", "limit_gtc", "fok"):
            raise ExecutionError("Invalid BingX Monitor entry mode.")
        optional.add("bingxEntryMode")
    if "bingxEntrySpreadCapBps" in raw:
        cap = money(raw["bingxEntrySpreadCapBps"])
        if venue != "bingx" or cap >= 10000:
            raise ExecutionError("Invalid BingX entry spread cap.")
        optional.add("bingxEntrySpreadCapBps")
    if follow:
        optional.add("universe")
    if "splitPositionBudget" in raw:
        if raw["splitPositionBudget"] is not True or type(raw.get("maxPositions")) is not int or raw["maxPositions"] <= 1:
            raise ExecutionError("A shared budget requires multiple position slots.")
        optional.add("splitPositionBudget")
    if "requireLeverage10x" in raw:
        if raw["requireLeverage10x"] is not True or money(raw.get("maxLeverage")) != 10:
            raise ExecutionError("Expected a 10x leverage policy for exact leverage admission.")
        optional.add("requireLeverage10x")
    if set(raw) != fields | optional:
        raise ExecutionError("Supply a budget, order and market limits, and allowed contracts.")
    result = {f: str(money(raw[f], positive=not f.endswith("Bps"))) for f in fields - {"symbols"}}
    if "exitPolicy" in optional:
        result["exitPolicy"] = raw["exitPolicy"]
    if "exitMode" in optional:
        result["exitMode"] = raw["exitMode"]
    if "positionSizing" in optional:
        result["positionSizing"] = raw["positionSizing"]
    if "reviewedMarginUsdt" in optional:
        result["reviewedMarginUsdt"] = str(money(raw["reviewedMarginUsdt"], positive=True))
    if "authorizedEntryWindowSeconds" in optional:
        result["authorizedEntryWindowSeconds"] = raw["authorizedEntryWindowSeconds"]
    if "useVenueLeverage" in optional:
        result["useVenueLeverage"] = True
    if "bybitEntryMode" in raw:
        result["bybitEntryMode"] = raw["bybitEntryMode"]
    if "bingxEntryMode" in raw:
        result["bingxEntryMode"] = raw["bingxEntryMode"]
    if "bingxExitMode" in raw:
        result["bingxExitMode"] = raw["bingxExitMode"]
    if "bingxEntrySpreadCapBps" in raw:
        result["bingxEntrySpreadCapBps"] = str(cap)
    for f, maximum in (("maxPositions", 256), ("maxQuoteAgeMs", 60000)):
        n = Decimal(result[f])
        if n != n.to_integral_value() or n > maximum:
            raise ExecutionError("Invalid position count or quote age.")
        result[f] = int(n)
    if Decimal(result["orderCapUsdt"]) > Decimal(result["budgetUsdt"]):
        raise ExecutionError("Order cap exceeds the account budget.")
    if ("authorizedEntryWindowSeconds" in optional and "marginPerSlotUsdt" not in optional
            and Decimal(result["orderCapUsdt"]) * result["maxPositions"] > Decimal(result["reviewedMarginUsdt"])):
        raise ExecutionError("A ordem excede a margem autorizada por vaga.")
    if "marginPerSlotUsdt" in optional:
        if (Decimal(result["orderCapUsdt"]) != slot_margin
                or Decimal(result["reviewedMarginUsdt"]) > slot_margin * result["maxPositions"]):
            raise ExecutionError("A margem autorizada não corresponde ao valor fixo por posição.")
        result["marginPerSlotUsdt"] = raw["marginPerSlotUsdt"]
        result["orderCapUsdt"] = raw["marginPerSlotUsdt"]
        for field in ("budgetUsdt", "reviewedMarginUsdt"):
            result[field] = format(Decimal(result[field]), "f")
    if any(Decimal(result[k]) >= 10000 for k in ("maxSpreadBps", "maxBasisBps", "maxSlippageBps")):
        raise ExecutionError("Price limits must be less than 10000 bps.")
    if "maxLeverage" in result and Decimal(result["maxLeverage"]) < 1:
        raise ExecutionError("Maximum leverage must be at least one.")
    if "requireLeverage10x" in raw:
        result["requireLeverage10x"] = True
    if "exactLeverage" in raw:
        result["exactLeverage"] = True
    if "splitPositionBudget" in raw:
        result["splitPositionBudget"] = True
    symbols = raw["symbols"]
    if follow:
        if symbols != []:
            raise ExecutionError("Choose either the BingX intersection or an explicit contract list.")
        return {**result, "universe": universe, "symbols": []}
    if (
        not isinstance(symbols, list)
        or not 1 <= len(symbols) <= 256
        or any(not isinstance(s, str) or not re.fullmatch(r"[A-Z0-9]{1,25}USDT", s) for s in symbols)
        or len(set(symbols)) != len(symbols)
    ):
        raise ExecutionError("Invalid or duplicate Bybit contracts.")
    result["symbols"] = sorted(symbols)
    return result


DEDICATED_BYBIT = "_dedicatedBybit"
HANDOFF_REF = "SYFRA_BYBIT_HANDOFF_UNUSABLE"


def _registry(path):
    try:
        return parse_host_accounts(path.read_bytes())
    except FileNotFoundError:
        return {}
    except OSError:
        raise ExecutionError("Invalid host account registry.", 503) from None


def handoff_marker(config):
    return (config.get("venue") == "bybit" and
            config.get("api_key_ref") == config.get("secret_key_ref") == HANDOFF_REF)


def account_registries(path):
    shared = _registry(path)
    owned = _registry(path.with_name("accounts-bybit.json"))
    if shared.keys() & owned.keys() or any(c["venue"] != "bybit" or handoff_marker(c) for c in owned.values()):
        raise ExecutionError("Conflicting execution account registries.", 409)
    return shared, {k: {**v, DEDICATED_BYBIT: True} for k, v in owned.items()}


def worker_accounts(path, *, dedicated=False):
    shared = _registry(path)
    try:
        bybit = _registry(path.with_name("accounts-bybit.json"))
        if any(c["venue"] != "bybit" or handoff_marker(c) for c in bybit.values()):
            raise ExecutionError("Invalid dedicated Bybit registry.", 409)
    except ExecutionError:
        if dedicated:
            raise
        # A malformed Bybit file cannot disable reconciliation for BingX. Leave
        # shared Bybit accounts idle until ownership is verifiable again.
        return {k: v for k, v in shared.items() if v["venue"] != "bybit"}
    overlap = shared.keys() & bybit.keys()
    if dedicated:
        if overlap:
            raise ExecutionError("Conflicting execution account registries.", 409)
        return {k: {**v, DEDICATED_BYBIT: True} for k, v in bybit.items()}
    return {k: v for k, v in shared.items() if k not in overlap}


def host_accounts(path):
    shared, bybit = account_registries(path)
    return {**{k: v for k, v in shared.items() if not handoff_marker(v)}, **bybit}


def dedicated_account(path, ident):
    return ident in worker_accounts(path, dedicated=True)


def parse_host_accounts(content):
    try:
        data = json.loads(content)
        if not isinstance(data, list):
            raise ValueError()
        accounts = {}
        for row in data:
            ident = row["id"]
            if (
                not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", ident)
                or DEDICATED_BYBIT in row
                or ident in accounts
                or row["venue"] not in ("bybit", "bingx")
                or row["environment"] not in ("mainnet", "testnet" if row["venue"] == "bybit" else "vst")
                or not all(
                    re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", row[k]) for k in ("api_key_ref", "secret_key_ref")
                )
                or not isinstance(row["alias"], str)
                or not 1 <= len(row["alias"]) <= 80
            ):
                raise ValueError()
            accounts[ident] = row
        return accounts
    except (OSError, ValueError, TypeError, KeyError):
        raise ExecutionError("Invalid host account registry.", 503) from None


def open_ledger(root, *, read_only=False):
    root = Path(root)
    file = root / "execution.sqlite3"
    if read_only:
        try:
            file.stat()
        except FileNotFoundError:
            db = sqlite3.connect(":memory:", isolation_level=None)
        else:
            db = external_db(file)
            db.row_factory = sqlite3.Row
            return db
    else:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        db = sqlite3.connect(file, timeout=10, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS meta(id INTEGER PRIMARY KEY, revision INTEGER NOT NULL, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS account_worker_status(account TEXT PRIMARY KEY,venue TEXT NOT NULL,
      environment TEXT NOT NULL, heartbeat INTEGER NOT NULL,features TEXT NOT NULL);
    INSERT OR IGNORE INTO meta VALUES(1,0,NULL);
    CREATE TABLE IF NOT EXISTS research_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS account_runtime_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS position_slots_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS monitor_margin_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS fixed_margin_slot_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS destination_replay_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS position_sizing_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS mss_execution_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS net_drag_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS position_close_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS technical_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS bingx_spread_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS bingx_entry_spread_cap_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS bybit_entry_spread_cap_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS monitor_methods_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS monitor_passive_chase_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS bybit_market_entry_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS research_leverage_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS sweep_bracket_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS bingx_sweep_execution_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS bingx_protection_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS allocation_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS ticket_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS bingx_order_types_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS manual_gtc_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS chase_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS bybit_chase_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS policy_worker(id INTEGER PRIMARY KEY, heartbeat INTEGER);
    CREATE TABLE IF NOT EXISTS accounts(
      id TEXT PRIMARY KEY, venue TEXT NOT NULL, env TEXT NOT NULL, alias TEXT NOT NULL,
      uid TEXT, mode TEXT NOT NULL DEFAULT 'observe', boundary INTEGER, campaign TEXT,
      policy TEXT, snapshot TEXT, reconciled INTEGER, signal_ms INTEGER, cursor INTEGER DEFAULT 0,
      error TEXT, UNIQUE(venue,env,uid));
    CREATE TABLE IF NOT EXISTS account_errors(
      id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, time INTEGER NOT NULL, reason TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS balance_allocations(
      account TEXT PRIMARY KEY REFERENCES accounts(id), binding TEXT NOT NULL,
      manual TEXT NOT NULL, monitor TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS commands(id TEXT PRIMARY KEY, digest TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS orders(
      client_id TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES accounts(id), signal_symbol TEXT NOT NULL,
      symbol TEXT NOT NULL, campaign TEXT NOT NULL, receipt TEXT NOT NULL, strategy TEXT NOT NULL,
      bar INTEGER NOT NULL, due INTEGER NOT NULL, purpose TEXT NOT NULL, parent TEXT, side TEXT NOT NULL,
      qty TEXT NOT NULL, price TEXT, reserved TEXT NOT NULL, mapping TEXT NOT NULL, created INTEGER NOT NULL,
      status TEXT NOT NULL, venue_id TEXT, filled TEXT NOT NULL DEFAULT '0');
    CREATE UNIQUE INDEX IF NOT EXISTS one_entry ON orders(account,symbol,bar) WHERE purpose='entry' AND parent IS NULL;
    CREATE INDEX IF NOT EXISTS account_orders ON orders(account,symbol,status);
    CREATE INDEX IF NOT EXISTS venue_order_match ON orders(account,symbol,venue_id) WHERE venue_id IS NOT NULL;
    CREATE TABLE IF NOT EXISTS bybit_terminal_receipts(
      client_id TEXT PRIMARY KEY REFERENCES orders(client_id),
      status TEXT NOT NULL, venue_status TEXT NOT NULL, venue_id TEXT NOT NULL, filled TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS roi_targets(
      entry TEXT PRIMARY KEY REFERENCES orders(client_id), uid TEXT NOT NULL, terms TEXT NOT NULL,
      tick TEXT NOT NULL, multiplier TEXT NOT NULL, state TEXT NOT NULL, goal TEXT,
      child TEXT UNIQUE REFERENCES orders(client_id), generation INTEGER NOT NULL DEFAULT 0, updated INTEGER);
    CREATE TABLE IF NOT EXISTS roi_events(
      entry TEXT NOT NULL REFERENCES roi_targets(entry), observed INTEGER NOT NULL, state TEXT NOT NULL, goal TEXT);
    CREATE TABLE IF NOT EXISTS sweep_brackets(
      entry TEXT PRIMARY KEY REFERENCES orders(client_id), stop TEXT NOT NULL, tick TEXT NOT NULL,
      target TEXT, confirmed INTEGER);
    CREATE TABLE IF NOT EXISTS bingx_target_chases(
      entry TEXT PRIMARY KEY REFERENCES sweep_brackets(entry), last_action INTEGER NOT NULL,
      replacing TEXT REFERENCES orders(client_id));
    CREATE TABLE IF NOT EXISTS bingx_sweep_protection(
      entry TEXT PRIMARY KEY REFERENCES sweep_brackets(entry), exit_mode TEXT NOT NULL,
      stop_id TEXT, position_id TEXT, missing_since INTEGER, retired INTEGER);
    CREATE TABLE IF NOT EXISTS bingx_monitor_protection(
      entry TEXT PRIMARY KEY REFERENCES bingx_sweep_protection(entry), atr TEXT, leverage TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS bingx_sweep_targets(
      entry TEXT NOT NULL REFERENCES bingx_sweep_protection(entry),
      client_id TEXT UNIQUE NOT NULL REFERENCES orders(client_id), leg INTEGER NOT NULL,
      PRIMARY KEY(entry,leg));
    CREATE TABLE IF NOT EXISTS monitor_margin_entries(
      client_id TEXT PRIMARY KEY REFERENCES orders(client_id), notional TEXT NOT NULL,
      leverage TEXT NOT NULL, fee_rate TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS monitor_order_methods(
      entry TEXT PRIMARY KEY REFERENCES orders(client_id), methods TEXT NOT NULL, signal_deadline INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS monitor_exit_plans(
      entry TEXT PRIMARY KEY REFERENCES orders(client_id), leaf TEXT NOT NULL REFERENCES orders(client_id),
      uid TEXT NOT NULL, expires INTEGER, attempts INTEGER NOT NULL, state TEXT NOT NULL, updated INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS monitor_entry_validity(
      client_id TEXT PRIMARY KEY REFERENCES orders(client_id), tif TEXT NOT NULL CHECK(tif IN ('IOC','GTC','FOK')),
      chase INTEGER NOT NULL CHECK(chase IN (0,1)));
    CREATE TABLE IF NOT EXISTS monitor_exit_legs(
      client_id TEXT PRIMARY KEY REFERENCES orders(client_id), entry TEXT NOT NULL REFERENCES orders(client_id), tif TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS monitor_chase_plans(
      root TEXT PRIMARY KEY REFERENCES orders(client_id), leaf TEXT NOT NULL UNIQUE REFERENCES orders(client_id),
      uid TEXT NOT NULL, boundary INTEGER NOT NULL, policy TEXT NOT NULL, available INTEGER NOT NULL, expires INTEGER NOT NULL, bound TEXT NOT NULL,
      checked INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN ('following','replacing','stopping','done')),
      reason TEXT, late_fill_ms INTEGER, cancel_error TEXT, cancel_ack INTEGER NOT NULL DEFAULT 0);
    CREATE INDEX IF NOT EXISTS monitor_chase_due ON monitor_chase_plans(expires) WHERE state<>'done';
    CREATE INDEX IF NOT EXISTS monitor_chase_late_fills ON monitor_chase_plans(late_fill_ms) WHERE late_fill_ms IS NOT NULL;
    CREATE TABLE IF NOT EXISTS monitor_chase_legs(
      client_id TEXT PRIMARY KEY REFERENCES orders(client_id), root TEXT NOT NULL REFERENCES monitor_chase_plans(root));
    CREATE INDEX IF NOT EXISTS monitor_chase_chain ON monitor_chase_legs(root);
    CREATE TRIGGER IF NOT EXISTS monitor_chase_child BEFORE INSERT ON orders
      WHEN NEW.purpose='entry' AND NEW.parent IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM monitor_chase_plans p JOIN orders o ON o.client_id=p.root
        WHERE p.root=NEW.parent AND p.state='replacing' AND o.account=NEW.account AND o.symbol=NEW.symbol
        AND o.bar=NEW.bar AND o.campaign=NEW.campaign AND o.receipt=NEW.receipt AND o.side=NEW.side)
      BEGIN SELECT RAISE(ABORT,'Invalid Monitor Chase replacement'); END;
    CREATE TABLE IF NOT EXISTS manual_tickets(
      id TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES accounts(id), uid TEXT NOT NULL,
      action TEXT NOT NULL CHECK(action IN ('open','close')), symbol TEXT NOT NULL,
      side TEXT NOT NULL CHECK(side IN ('long','short')), notional TEXT, price TEXT, quantity TEXT,
      parent TEXT REFERENCES orders(client_id), created INTEGER NOT NULL, expires INTEGER NOT NULL,
      status TEXT NOT NULL, reason TEXT, client_id TEXT UNIQUE REFERENCES orders(client_id),
      time_in_force TEXT NOT NULL DEFAULT 'IOC' CHECK(time_in_force IN ('IOC','GTC','FOK')),
      margin_usdt TEXT, leverage TEXT, fee_rate TEXT);
    CREATE INDEX IF NOT EXISTS account_tickets ON manual_tickets(account,status,created);
    CREATE TABLE IF NOT EXISTS manual_chase_plans(
      root TEXT PRIMARY KEY REFERENCES manual_tickets(id), account TEXT NOT NULL, uid TEXT NOT NULL,
      leaf TEXT NOT NULL UNIQUE REFERENCES manual_tickets(id), mode TEXT NOT NULL, active INTEGER NOT NULL,
      bound TEXT NOT NULL, checked INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS manual_chase_steps(
      ticket TEXT PRIMARY KEY REFERENCES manual_tickets(id), previous TEXT NOT NULL REFERENCES manual_tickets(id),
      root TEXT NOT NULL REFERENCES manual_chase_plans(root), max_qty TEXT NOT NULL, cancel_started INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS bybit_chase_amends(
      root TEXT PRIMARY KEY REFERENCES manual_chase_plans(root), state TEXT NOT NULL CHECK(state IN ('idle','queued','sent')),
      maximum TEXT NOT NULL, expires INTEGER NOT NULL, target TEXT, reason TEXT,
      next_reserve TEXT, next_notional TEXT, fee TEXT);
    CREATE TABLE IF NOT EXISTS position_close_targets(
      ticket TEXT PRIMARY KEY REFERENCES manual_tickets(id), symbol TEXT NOT NULL, ref TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS user_market_closes(
      ticket TEXT PRIMARY KEY REFERENCES position_close_targets(ticket), account TEXT NOT NULL,
      uid TEXT NOT NULL, symbol TEXT NOT NULL, entry TEXT, origin TEXT NOT NULL,
      actor TEXT NOT NULL DEFAULT 'USER', method TEXT NOT NULL DEFAULT 'MARKET', intervention TEXT NOT NULL DEFAULT 'NET_DRAG');
    CREATE INDEX IF NOT EXISTS user_market_by_contract ON user_market_closes(account,uid,symbol);
    CREATE TABLE IF NOT EXISTS resting_position_closes(
      client_id TEXT PRIMARY KEY REFERENCES orders(client_id), venue_version TEXT);
    CREATE TABLE IF NOT EXISTS fills(account TEXT NOT NULL, symbol TEXT NOT NULL, id TEXT NOT NULL,
      order_id TEXT NOT NULL, time INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(account,symbol,id));
    CREATE INDEX IF NOT EXISTS fills_by_order ON fills(account,symbol,order_id,time);
    CREATE TABLE IF NOT EXISTS external_close_fills(
      account TEXT NOT NULL, symbol TEXT NOT NULL, fill_id TEXT NOT NULL,
      entry_id TEXT NOT NULL REFERENCES orders(client_id),
      PRIMARY KEY(account,symbol,fill_id),
      FOREIGN KEY(account,symbol,fill_id) REFERENCES fills(account,symbol,id));
    CREATE INDEX IF NOT EXISTS external_close_by_entry ON external_close_fills(entry_id);
    CREATE TRIGGER IF NOT EXISTS monitor_chase_fill_time AFTER INSERT ON fills
      BEGIN UPDATE monitor_chase_plans SET late_fill_ms=min(coalesce(late_fill_ms,NEW.time),NEW.time)
      WHERE NEW.time>=expires AND root IN (
        SELECT l.root FROM orders o JOIN monitor_chase_legs l USING(client_id)
        WHERE o.account=NEW.account AND o.symbol=NEW.symbol AND o.venue_id=NEW.order_id); END;
    CREATE TRIGGER IF NOT EXISTS monitor_chase_recovered_id AFTER UPDATE OF venue_id ON orders
      WHEN NEW.venue_id IS NOT NULL AND OLD.venue_id IS NOT NEW.venue_id
      BEGIN UPDATE monitor_chase_plans SET late_fill_ms=(
        SELECT min(time) FROM fills WHERE account=NEW.account AND symbol=NEW.symbol
          AND order_id=NEW.venue_id AND time>=expires)
      WHERE late_fill_ms IS NULL AND root=(SELECT root FROM monitor_chase_legs WHERE client_id=NEW.client_id); END;
    CREATE TABLE IF NOT EXISTS monitor_chase_incidents(
      id INTEGER PRIMARY KEY, root TEXT NOT NULL REFERENCES monitor_chase_plans(root),
      at INTEGER NOT NULL, kind TEXT NOT NULL, reason TEXT);
    CREATE TRIGGER IF NOT EXISTS monitor_chase_cancel_incident AFTER UPDATE OF cancel_error ON monitor_chase_plans
      WHEN NEW.cancel_error IS NOT NULL AND NEW.cancel_error IS NOT OLD.cancel_error
      BEGIN INSERT INTO monitor_chase_incidents(root,at,kind,reason)
        VALUES(NEW.root,NEW.checked,'cancel_pending',NEW.cancel_error); END;
    CREATE TRIGGER IF NOT EXISTS monitor_chase_late_incident AFTER UPDATE OF late_fill_ms ON monitor_chase_plans
      WHEN NEW.late_fill_ms IS NOT NULL AND OLD.late_fill_ms IS NULL
      BEGIN INSERT INTO monitor_chase_incidents(root,at,kind) VALUES(NEW.root,NEW.late_fill_ms,'late_fill'); END;
    CREATE TRIGGER IF NOT EXISTS monitor_chase_trim_incidents AFTER INSERT ON monitor_chase_incidents
      BEGIN DELETE FROM monitor_chase_incidents WHERE id<=NEW.id-500; END;
    CREATE TABLE IF NOT EXISTS funding(account TEXT NOT NULL,symbol TEXT NOT NULL,id TEXT NOT NULL,
      time INTEGER NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(account,symbol,id));
    CREATE TABLE IF NOT EXISTS history_cursor(account TEXT NOT NULL,symbol TEXT NOT NULL,until_ms INTEGER NOT NULL,
      PRIMARY KEY(account,symbol));
    CREATE TABLE IF NOT EXISTS funding_pending(
      account TEXT NOT NULL,symbol TEXT NOT NULL,since_ms INTEGER NOT NULL,fills_until_ms INTEGER NOT NULL,
      PRIMARY KEY(account,symbol), CHECK(since_ms<=fills_until_ms));
    CREATE TABLE IF NOT EXISTS history_backfill(
      account TEXT NOT NULL,symbol TEXT NOT NULL,turn INTEGER NOT NULL,error TEXT,
      PRIMARY KEY(account,symbol));
    CREATE TABLE IF NOT EXISTS decisions(account TEXT NOT NULL,seq INTEGER NOT NULL,time INTEGER NOT NULL,
      symbol TEXT,receipt TEXT,strategy TEXT,reason TEXT NOT NULL,PRIMARY KEY(account,seq));
    CREATE INDEX IF NOT EXISTS account_decision_receipt ON decisions(account,receipt);
    CREATE TABLE IF NOT EXISTS bybit_quote_retries(
      account TEXT NOT NULL, seq INTEGER NOT NULL, subscription TEXT NOT NULL, expires INTEGER NOT NULL,
      attempted INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(account,seq),
      FOREIGN KEY(account,seq) REFERENCES decisions(account,seq));
    CREATE INDEX IF NOT EXISTS retry_turn ON bybit_quote_retries(account,attempted,seq);
    CREATE TABLE IF NOT EXISTS entry_depth_checks(
      account TEXT NOT NULL, seq INTEGER NOT NULL, receipt TEXT NOT NULL, at INTEGER NOT NULL,
      expires INTEGER NOT NULL, checks INTEGER NOT NULL, requested TEXT NOT NULL, available TEXT NOT NULL,
      price_bound TEXT NOT NULL, PRIMARY KEY(account,seq));
    CREATE TRIGGER IF NOT EXISTS invalidate_bybit_quote_retries
      AFTER UPDATE OF uid,venue,env,mode,boundary,campaign,policy ON accounts
      WHEN OLD.uid IS NOT NEW.uid OR OLD.venue IS NOT NEW.venue OR OLD.env IS NOT NEW.env
        OR OLD.mode IS NOT NEW.mode OR OLD.boundary IS NOT NEW.boundary
        OR OLD.campaign IS NOT NEW.campaign OR OLD.policy IS NOT NEW.policy
      BEGIN UPDATE bybit_quote_retries SET subscription='' WHERE account=NEW.id; END;
    CREATE TABLE IF NOT EXISTS bingx_entry_spreads(
      id INTEGER PRIMARY KEY, account TEXT NOT NULL REFERENCES accounts(id), campaign TEXT NOT NULL,
      symbol TEXT NOT NULL, receipt TEXT NOT NULL, attempt TEXT NOT NULL, at INTEGER NOT NULL,
      spread_bps TEXT NOT NULL, warning INTEGER NOT NULL CHECK(warning IN (0,1)), UNIQUE(account,attempt));
    CREATE TABLE IF NOT EXISTS watchers(account TEXT PRIMARY KEY REFERENCES accounts(id));
    CREATE TABLE IF NOT EXISTS research_subscriptions(
      account TEXT PRIMARY KEY REFERENCES accounts(id), request_id TEXT NOT NULL,
      campaign TEXT NOT NULL, control_revision INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS policy_subscriptions(
      account TEXT PRIMARY KEY REFERENCES accounts(id), policy_ref TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS observation_details(
      account TEXT NOT NULL, seq INTEGER NOT NULL, campaign TEXT, symbol TEXT, bar INTEGER,
      quantity TEXT, limit_price TEXT, delay_ms INTEGER, PRIMARY KEY(account,seq),
      FOREIGN KEY(account,seq) REFERENCES decisions(account,seq));
    CREATE UNIQUE INDEX IF NOT EXISTS one_hypothesis_per_bar ON observation_details(account,campaign,symbol,bar)
      WHERE quantity IS NOT NULL;
    """)
    # One original entry per account, contract and bar. Only a linked Monitor
    # Chase replacement can inherit its parent's bar (enforced by the trigger).
    def old_entry_index():
        sql = db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name='one_entry'").fetchone()[0]
        return "parent is null" not in sql.lower()
    if old_entry_index():
        with transaction(db):
            if old_entry_index():
                db.execute("DROP INDEX one_entry")
                db.execute("""CREATE UNIQUE INDEX one_entry ON orders(account,symbol,bar)
                              WHERE purpose='entry' AND parent IS NULL""")
    if not has_ticket_margin(db):
        # An old terminal can have confirmed IOC intents even if they haven't reached
        # the venue yet. Add columns atomically and keep their original cash sizing.
        with transaction(db):
            if not has_ticket_margin(db):
                db.execute("""ALTER TABLE manual_tickets ADD COLUMN time_in_force TEXT NOT NULL
                              DEFAULT 'IOC' CHECK(time_in_force IN ('IOC','GTC','FOK'))""")
                for field in ('margin_usdt', 'leverage', 'fee_rate'):
                    db.execute(f"ALTER TABLE manual_tickets ADD COLUMN {field} TEXT")
    upgrade_ticket_validity(db)
    return db


def upgrade_ticket_validity(db):
    """SQLite cannot widen a CHECK in place. Preserve rowids used as manual signal keys."""
    def schema():
        return db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='manual_tickets'").fetchone()[0]

    if "'FOK'" in schema():
        return
    db.execute("PRAGMA foreign_keys=OFF")
    try:
        with transaction(db):
            sql = schema()
            if "'FOK'" in sql:
                return
            old = "CHECK(time_in_force IN ('IOC','GTC'))"
            if old not in sql:
                raise ExecutionError("Esquema de validade das ordens manuais desconhecido.")
            dependencies = db.execute("""SELECT sql FROM sqlite_master WHERE tbl_name='manual_tickets'
                AND type IN ('index','trigger') AND sql IS NOT NULL""").fetchall()
            db.execute(sql.replace("manual_tickets", "manual_tickets_next", 1)
                       .replace(old, "CHECK(time_in_force IN ('IOC','GTC','FOK'))"))
            columns = ",".join(r[1] for r in db.execute("PRAGMA table_info(manual_tickets)"))
            db.execute(f"INSERT INTO manual_tickets_next(rowid,{columns}) SELECT rowid,* FROM manual_tickets")
            db.execute("DROP TABLE manual_tickets")
            db.execute("ALTER TABLE manual_tickets_next RENAME TO manual_tickets")
            for statement, in dependencies:
                db.execute(statement)
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ExecutionError("Falha de integridade na atualização das ordens manuais.")
    finally:
        db.execute("PRAGMA foreign_keys=ON")


def funding_gaps(db, account):
    """Read-only dashboards may open a ledger written before separate settlement tracking."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='funding_pending'").fetchone():
        return {}
    return {s: (start, end) for s, start, end in db.execute(
        "SELECT symbol,since_ms,fills_until_ms FROM funding_pending WHERE account=?", (account,))}


def fills_through(db, account, symbol):
    """Only for matching orders and executions. Accounting requires history_cursor."""
    row = db.execute("SELECT until_ms FROM history_cursor WHERE account=? AND symbol=?", (account, symbol)).fetchone()
    return max(row[0] if row else -1, funding_gaps(db, account).get(symbol, (-1, -1))[1])


def has_external_close_fills(db):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='external_close_fills'"
    ).fetchone() is not None


def has_ticket_margin(db):
    return db.execute("""SELECT 1 FROM pragma_table_info('manual_tickets')
                         WHERE name='margin_usdt'""").fetchone() is not None


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def record_account_error(db, account, reason, at):
    # The journal collector can be offline during a short outage. Retain transitions
    # in a bounded handoff and update the current account state in the same commit.
    from diagnostics.messages import public_reason

    public = public_reason(reason, "The executor reported an account error.")
    with transaction(db):
        changed = db.execute("UPDATE accounts SET error=? WHERE id=? AND error IS NOT ?",
                             (reason, account, reason))
        if changed.rowcount:
            entry = db.execute("INSERT INTO account_errors(account,time,reason) VALUES(?,?,?)",
                               (account, at, public))
            db.execute("DELETE FROM account_errors WHERE id<=?", (entry.lastrowid - 500,))


@contextmanager
def dispatch_lock(db, account_id):
    """Serialize the final network send with a change of authorization for this account."""
    dbfile = next(r[2] for r in db.execute("PRAGMA database_list") if r[1] == "main")
    file = Path(dbfile).parent / ("dispatch-" + hashlib.sha256(account_id.encode()).hexdigest() + ".lock")
    with file.open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def matches_registration(row, config):
    return bool(config) and (row["venue"], row["env"]) == (config["venue"], config["environment"])


def account_binding(row):
    """Pin a connected identity without exposing the exchange's account ID."""
    if row is None or not row["uid"]:
        return None
    return hashlib.sha256(encode([row["id"], row["venue"], row["env"], row["uid"]]).encode()).hexdigest()


def registration(db, config):
    db.execute(
        """INSERT INTO accounts(id,venue,env,alias) VALUES(?,?,?,?) ON CONFLICT(id) DO NOTHING""",
        (config["id"], config["venue"], config["environment"], config["alias"]),
    )
    row = db.execute("SELECT * FROM accounts WHERE id=?", (config["id"],)).fetchone()
    if not matches_registration(row, config):
        raise ExecutionError("Account alias already belongs to another venue or environment.", 409)
    return row


def check_request(db, cmd):
    try:
        ident = cmd["requestId"]
        UUID(ident)
        rev = cmd["expectedRevision"]
        if type(rev) is not int or rev < 0:
            raise ValueError()
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ExecutionError("Supply a request UUID and expected revision.") from None
    digest = hashlib.sha256(encode(cmd).encode()).hexdigest()
    existing = db.execute("SELECT digest FROM commands WHERE id=?", (ident,)).fetchone()
    if existing:
        if existing[0] != digest:
            raise ExecutionError("Request ID was already used for different settings.", 409)
        return None
    if rev != db.execute("SELECT revision FROM meta WHERE id=1").fetchone()[0]:
        raise ExecutionError("Execution settings changed. Refresh before trying again.", 409)
    return digest


def external_db(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)


def sqlite_busy(exc):
    code = getattr(exc, "sqlite_errorcode", None)
    return isinstance(code, int) and (code & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def read_signal_rows(src, query, params=()):
    # The Monitor commits the receipt and event together. A pending commit in
    # its rollback journal can block even a read-only connection. Give that
    # commit one more busy timeout before reporting an unavailable outbox.
    for attempt in range(2):
        try:
            return src.execute(query, params).fetchall()
        except sqlite3.OperationalError as exc:
            if not sqlite_busy(exc):
                raise
            if attempt:
                raise SignalOutboxBusy() from None
            time.sleep(.05)


def producer(path, clock=now_ms):
    from contextlib import closing

    try:
        with closing(external_db(path)) as src:
            (heartbeat, version, head), = read_signal_rows(
                src,
                "SELECT heartbeat_ms,schema_version,(SELECT coalesce(max(seq),0) FROM live_signal_events) "
                "FROM live_signal_producer WHERE id=1",
            )
            # Sample the clock after the SQLite read: the Monitor may publish a
            # new heartbeat while the reader is waiting for the commit lock.
            if version != 1 or not 0 <= clock() - heartbeat <= 120000:
                raise ValueError()
            return head
    except SignalOutboxBusy:
        raise
    except (OSError, sqlite3.Error, ValueError, TypeError):
        raise ExecutionError("Bybit signal publisher is unavailable or stale.", 409) from None


@lru_cache(maxsize=2)
def _factory_header(path, stamp):
    # Factory atomically replaces a large snapshot including scientific results.
    # Cache only its small control fields under this specific filesystem revision.
    snapshot = json.loads(path.read_text())
    ident = snapshot["campaign_id"]
    if not isinstance(ident, str) or not ident:
        raise ValueError()
    return ident, snapshot.get("profile")


def factory_header(path):
    try:
        path = Path(path)
        info = path.stat()
        return _factory_header(
            path, (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size)
        )
    except (OSError, KeyError, TypeError, ValueError):
        raise ExecutionError("Factory campaign unavailable.", 409) from None


def campaign(path):
    return factory_header(path)[0]
