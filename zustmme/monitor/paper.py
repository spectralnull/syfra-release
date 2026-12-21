"""Forward-only public-market paper monitor. Runs with the same local Python as the Factory."""
import argparse
from contextlib import closing, nullcontext
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_UP
import fcntl
from fractions import Fraction
from functools import lru_cache
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import stop_and_reverse as reversal
import position_producers as producers
import whatif
import exit_policy
import destination_replay
from position_policy import REVERSAL, PROTOCOL
from native_contract import SIGNAL_EXIT
import signal_outbox
import paper_orders
import sma_paper
import sma_crossover as sma
import time

from wallets import db_path, selection, selection_lock, wallet_data
from market import CapturePending, Feed, STEP, milliseconds, quote, funding_record
from strategy_rules import RULE_ID, RULE_CONFIG, SOURCE, required_source, rule_hash

from ops.control_state import ControlGate, DEFAULT, allows_entries, monitor_admits, mss_paper_execution
from research_profile import available_equity, v6_bingx, V6_PRESET, V6_EXITS, DEFAULT_PROFILE, MSS_PRESET, SMA_PRESET, LIVE_POLICY_VERSION, campaign_id as profile_campaign_id, normalize_profile, same_profile, sweep_minutes

D = Decimal
CAPITAL = D("1000")
MSS_PAPER_EXECUTION = {"entryMode": "market", "exitMode": "market", "leverage": 1,
                       "positionSizing": "margin_per_slot"}


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="seconds")


def rounded(value, step, up):
    return (value / step).to_integral_value(rounding=ROUND_UP if up else ROUND_DOWN) * step


def fill_price(last, buying, spec):
    slip = D(str(spec["slippage_bps"])) / 10000
    return rounded(D(last) * (1 + slip if buying else 1 - slip), D(str(spec["tick_size"])), buying)


def matches_campaign(snapshot):
    profile = snapshot.get("profile") or {}
    try:
        research = normalize_profile(profile.get("research_profile", DEFAULT_PROFILE))
        expected = profile_campaign_id(profile["catalog_id"], research)
        rule = research["preset"]
        return (profile.get("rule_version") == rule and snapshot.get("campaign_id") == expected and
                profile.get("sweep_minutes", 15) == sweep_minutes(research))
    except (KeyError, ValueError, TypeError):
        return False


@lru_cache(maxsize=4096)
def expected_strategy_model(symbol, hold, nominal, rule_json, plan_json, multiple=3, minutes=15):
    from factory.candidates import build_candidate, sweep_strategy
    if hold is None or minutes == 120 or rule_json == "null":
        strategy = sweep_strategy(symbol, hold, nominal, multiple, sweep_minutes=minutes)
    else:
        strategy = build_candidate(symbol, hold, nominal, json.loads(rule_json), json.loads(plan_json))
    return strategy.name, strategy.model_dump(mode="json")


@lru_cache(maxsize=4096)
def expected_v6_model(symbol, hold, nominal):
    import sweep_v6
    model = sweep_v6.strategy(symbol, hold, nominal)
    return model.name, model.model_dump(mode="json")


def strategy_approval(row, research):
    search, rule = research.get("technicalSearch"), row.get("technical_rule")
    minutes = sweep_minutes(research)
    if row.get("sweep_minutes", 15) != minutes:
        return False
    policy = research.get("paperExecution")
    if row.get("paper_execution") != policy:
        return False
    if research["preset"] == V6_PRESET:
        import sweep_v6
        hold = row["hold_bars"]
        mode = paper_orders.BRACKET if policy else signal_outbox.SWEEP_BRACKET
        if ((not policy and not v6_bingx(research)) or row.get("preset") != V6_PRESET or row.get("rule_hash") != sweep_v6.rule_hash()
                or row.get("observe_v6b") != research.get("observeV6B", False) or rule is not None
                or hold not in V6_EXITS[research["sweepExits"]]
                or (hold is None and (row.get("exit_mode") != mode or row.get("risk_multiple") != 3))
                or (hold is not None and row.get("exit_mode") is not None)
                or type(row["trades"]) is not int or row["trades"] < research.get("minClosedTrades", 0)):
            return False
        name, definition = expected_v6_model(row["symbol"], hold, research.get("fixedQuoteUsdt"))
        return row["strategy_id"] == name and row["strategy_def"] == definition
    multiple = research.get("riskRewardMultiple", 3)
    if research.get("exitMode") == signal_outbox.SWEEP_BRACKET:
        mode = paper_orders.BRACKET if policy is not None else signal_outbox.SWEEP_BRACKET
        if policy is not None and row.get("risk_multiple") != multiple:
            return False
        if search or rule is not None or row.get("exit_mode") != mode or row["hold_bars"] is not None:
            return False
    else:
        if row.get("exit_mode") is not None or row["hold_bars"] not in (8, 16):
            return False
        if not search:
            if rule is not None:
                return False
            if minutes == 15 and not available_equity(research):
                # Older timed approvals predate replay of the sweep-only AST here.
                return True
        elif not isinstance(rule, dict):
            return False
    name, model = expected_strategy_model(row["symbol"], row["hold_bars"], research.get("fixedQuoteUsdt"),
                                           json.dumps(rule, sort_keys=True), json.dumps(search, sort_keys=True), multiple, minutes)
    return row["strategy_id"] == name and row["strategy_def"] == model


def approval(row, campaign_id, research=DEFAULT_PROFILE):
    try:
        gains, losses = (Fraction(D(str(row[k]))) for k in ("net_gains_usdt", "net_losses_usdt"))
        pf = Fraction(str(research["minProfitFactorExclusive"]))
        dd_fraction = Fraction(str(research["maxDrawdownPctInclusive"])) / 100
        numerator, denominator = row["max_drawdown_fraction"]
        mss = research.get("preset") == MSS_PRESET
        if producers.selected(research):
            matches = producers.approved(row, research)
        elif mss:
            from mss_market import matches_approval
            matches = matches_approval(row, research)
        elif research.get("preset") == SMA_PRESET:
            matches = sma_paper.matches_approval(row,research)
        else:
            matches = (row["rule_version"] == research["preset"] and row["source"] == SOURCE and
                       row["zone_source"] == required_source(row["symbol"]) and strategy_approval(row,research))
        if not mss:
            if available_equity(research):
                if row.get("backtest_sizing") != "available_equity" or "fixed_quote_usdt" in row:
                    return False
            elif "backtest_sizing" in row or D(str(row["fixed_quote_usdt"])) != D(str(research["fixedQuoteUsdt"])):
                return False
        expected_exit = exit_policy.select(research.get("exitPolicy"), row.get("hold_bars"), row["strategy_id"])
        if expected_exit != row.get("roi_exit"):
            return False
        return (row["ledger_complete"] is True and matches and whatif.admitted(row, research) and
                row["outcome"] == "PASS" and losses > 0 and gains > pf * losses and
                type(numerator) is int and type(denominator) is int and denominator > 0 and
                0 <= numerator <= dd_fraction * denominator and int(row["trades"]) > 0 and
                (research.get("drawdownComparison") != "lt" or numerator < dd_fraction * denominator) and
                row["campaign_id"] == campaign_id and bool(row["strategy_id"]) and row["symbol"].endswith("USDT") and bool(row["strategy_def"]) and
                D(str(row["fee_bps"])) >= 0 and
                D(str(row["slippage_bps"])) >= 0 and D(str(row["tick_size"])) > 0 and D(str(row["quantity_step"])) > 0)
    except (KeyError, ArithmeticError, TypeError, ValueError):
        return False


def ledger(db):
    paper_orders.ledger(db)
    db.execute("CREATE TABLE IF NOT EXISTS wallet (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS fills (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS trades (symbol TEXT, opened INTEGER, value TEXT NOT NULL, PRIMARY KEY(symbol, opened))")
    db.execute("CREATE TABLE IF NOT EXISTS observations (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS entry_decisions (
        campaign_id TEXT NOT NULL, symbol TEXT NOT NULL, bar_end INTEGER NOT NULL,
        entry_key TEXT NOT NULL, value TEXT NOT NULL,
        PRIMARY KEY(campaign_id, symbol, bar_end, entry_key)) WITHOUT ROWID""")
    db.execute("CREATE TABLE IF NOT EXISTS equity (slot INTEGER PRIMARY KEY, value TEXT NOT NULL)")
    row = db.execute("SELECT value FROM wallet WHERE id=1").fetchone()
    return json.loads(row[0]) if row else {"cash": str(CAPITAL), "positions": {}, "funding": [],
                                           "seen": {}, "last_exit": {}, "enrolled": {}}


def save(db, state):
    db.execute("INSERT OR REPLACE INTO wallet VALUES (1,?)", (json.dumps(state),))


def adjust(st, delta):
    st["cash"] = str(D(st["cash"]) + delta)


def log_fill(db, sym, spec, side, action, qty, price, fee, pnl, at, **extra):
    # Keep the original multiplier after the position leaves the wallet, even
    # when entry and final exit occur between two notification polls.
    if action in ("open", "close"):
        extra["leverage"] = str(spec.get("paper_execution", {}).get("leverage", 1))
    db.execute("INSERT INTO fills(value) VALUES (?)", (json.dumps({
        "time": iso(at), "at_ms": at, "symbol": sym, "strategy_id": spec["strategy_id"],
        "campaign_id": spec.get("campaign_id"),
        "side": side, "action": action, "quantity": str(qty), "price": str(price),
        "fee_usdt": str(fee), "pnl_usdt": str(pnl), **extra}),))


def enter(db, st, spec, sig, q, observation=None, *, reversed_close=None):
    def decline(reason):
        if observation is not None:
            observation["paper_entry_reason"] = reason
        return False

    if spec.get("exit_mode") == signal_outbox.SWEEP_BRACKET:
        return decline("sweep_bracket_requires_bybit_live")
    side = sig["side"]
    receipt = sig["receipts"][side]
    if q["event"] < receipt["available_at"]:
        return decline("quote_before_signal")
    if max(q["at"], q["event"]) >= receipt["valid_until"]:
        return decline("entry_window_expired")
    exit_ms = paper_orders.scheduled_exit_ms(spec, sig["bar_end"])
    if exit_ms is not None and max(q["at"], q["event"]) >= exit_ms:
        return decline("scheduled_exit_reached")
    if q["next_funding"] <= q["at"]:
        return decline("funding_due")
    if "entry_window_seconds" in spec and max(q["at"], q["event"]) > sig["bar_end"] + 1000 * spec["entry_window_seconds"]:
        return decline("entry_window_expired")
    sym = spec["symbol"]
    if sym in st["positions"]:
        return decline("position_already_open")
    reversed_here = (reversed_close and spec.get("exit_mode") == REVERSAL
                     and reversed_close["executed_ms"] == st["last_exit"].get(sym))
    if not reversed_here and sig["bar_end"] <= st["last_exit"].get(sym, -1):
        return decline("same_bar_reentry")
    if "paper_execution" in spec:
        reason = paper_orders.admit(db, st, spec, sig, q, marked_equity(st), open_position, fill_price, observation)
        return decline(reason) if reason else True
    reserved = paper_orders.committed(st)
    free = min(D(st["cash"]), marked_equity(st)) - reserved
    canonical = spec.get("preset") == SMA_PRESET
    price = (D(q["last"]) * (1 + D(str(spec["slippage_bps"])) / 10000)
             if canonical else fill_price(q["last"], side == "long", spec))
    fee_rate = D(str(spec["fee_bps"])) / 10000
    if spec.get("backtest_sizing") == "available_equity":
        # Legacy market-only wallet, without paperExecution. Bound the live
        # simulation to the wallet's free funds and its own slot allocation.
        capital = min(D(st["cash"]), marked_equity(st))
        ceiling = capital / (spec.get("max_positions") or 1) / (1 + fee_rate)
    else:
        ceiling = D(str(spec["fixed_quote_usdt"]))
    target = min(ceiling, free / (1 + fee_rate))
    qty = rounded(target / price, D(str(spec["quantity_step"])), False)
    gross = qty * price
    if min(price,qty) <= 0 or qty < D(str(spec["minimum_quantity"])) or gross < D(str(spec["minimum_notional_usdt"])):
        return decline("insufficient_funds" if target < ceiling else "quantity_below_minimum")
    position = open_position(db, st, spec, sig, q, qty, price)
    if canonical:
        sma_paper.open_fill(db,position,receipt,q["at"])
    return True


def open_position(db, st, spec, sig, q, qty, price):
    side, sym = sig["side"], spec["symbol"]
    receipt = sig["receipts"][side]
    exit_ms = paper_orders.scheduled_exit_ms(spec, sig["bar_end"])
    fee = qty * price * D(str(spec["fee_bps"])) / 10000
    zone_source = receipt.get("features", {}).get("zone_source")
    adjust(st, -fee)
    st["positions"][sym] = {"symbol": sym, "strategy_id": spec["strategy_id"], "campaign_id": spec.get("campaign_id"), "side": side,
        "quantity": str(qty), "price": str(price), "entry_price": str(price), "mark_price": q["mark"],
        "opened_at": iso(q["at"]), "opened_ms": q["at"], "mark_at_ms": q["at"],
        "exit_ms": exit_ms, "entry_fee": str(fee),
        "funding_posted": "0", "spec": spec, "zone_source": zone_source, "next_funding": q["next_funding"]}
    if spec.get("roi_exit") and "paper_execution" not in spec:
        goal = exit_policy.target(spec["roi_exit"], side, price, qty, 1, spec["tick_size"])
        st["positions"][sym].update(roi=dict(goal, state="armed", protection="paper_local"),
                                    target_price=goal["targetPrice"])
    log_fill(db,sym,spec,side,"open",qty,price,fee,-fee,q["at"],receipt_id=receipt["id"],zone_source=zone_source)
    return st["positions"][sym]


def position_zone_source(position):
    source = position.get("zone_source")
    if source:
        return source
    spec = position.get("spec") or {}
    if (spec.get("rule_version"), spec.get("source")) in {
            ("zustmme.bybit.wick_mss_guard.v2", "quantinsight.structure_flow/pivot_wick_mss_guard"),
            ("zustmme.bybit.wick_flow.v3", "quantinsight.structure_flow/pivot_wick_derivatives")}:
        return "pivot_proxy"
    return None


def update_position(db, st, p, q, feed=None, *, reversal_id=None):
    sym, side, spec = p["symbol"], p["side"], p["spec"]
    qty, entry = D(p["quantity"]), D(p["price"])
    sign = 1 if side == "long" else -1
    canonical = "sma_bracket" in p
    hit = None
    if canonical:
        hit = sma_paper.advance(db,p,feed.sma_history,q["at"])
        sma_paper.funding_until_close(st,p,q,hit)
    elif p["next_funding"] <= q["at"]:
        st["funding"].append({"symbol": sym, "from": p["next_funding"], "until": q["at"],
                              "signed_qty": str(sign * qty), "opened_ms": p["opened_ms"], "strategy_id": spec["strategy_id"],
                              "campaign_id": spec.get("campaign_id")})
        if q["next_funding"] <= q["at"]:
            raise ValueError("stale next funding time")
    if not canonical:
        p["next_funding"] = q["next_funding"]
    p.update(mark_price=q["mark"], mark_at_ms=q["at"])
    if canonical:
        if hit is None:
            return
        price,reason = hit["price"],hit["reason"]
        q = dict(q,at=hit["at_ms"])
    elif "paper_execution" in spec:
        if spec.get("exit_mode") in (REVERSAL,SIGNAL_EXIT):
            if reversal_id is None and not p.get('roi'):
                return
            exit_result = paper_orders.exit_fill(db, p, q, fill_price, reversal_id=reversal_id)
        else:
            exit_result = paper_orders.exit_fill(db, p, q, fill_price)
        if exit_result is None:
            return
        price, reason, qty = exit_result
    else:
        if p["exit_ms"] is not None and q["at"] >= p["exit_ms"]:
            reason = "time_exit"
        elif "roi" in p and q["event"] >= p["opened_ms"] and exit_policy.touched(p["roi"],q[p["roi"]["triggerPrice"]]):
            reason = "take_profit"
        else:
            return
        price = fill_price(q["last"], side == "short", spec)
    fee = price * qty * D(str(spec["fee_bps"])) / 10000
    realized = (price - entry) * sign * qty - fee
    adjust(st, realized)
    remaining = D(p["quantity"]) - qty
    log_fill(db,sym,spec,side,"reduce" if remaining else "close",qty,price,fee,realized,q["at"],
             reason=reason,zone_source=position_zone_source(p),
             **({"receipt_id":reversal_id} if reversal_id else {}),
             **({"event_id":p["entry_event_id"],"time_basis":hit["time_basis"],
                 "observed_at_ms":hit["observed_at_ms"],"exit_policy":sma.EXIT_POLICY} if hit else {}))
    closed_qty = D(p.get("closed_quantity", 0)) + qty
    closed_value = D(p.get("closed_value", 0)) + qty * price
    exit_fees = D(p.get("exit_fees", 0)) + fee
    exit_realized = D(p.get("exit_realized", 0)) + realized
    if remaining:
        remaining_share = remaining / D(p["quantity"])
        allocated_funding = D(p.get("closed_funding", 0))
        p.update(closed_funding=str(allocated_funding + (D(p["funding_posted"]) - allocated_funding) * (1 - remaining_share)),
                 margin_usdt=str(D(p["margin_usdt"]) * remaining_share),
                 quantity=str(remaining), closed_quantity=str(closed_qty), closed_value=str(closed_value),
                 exit_fees=str(exit_fees), exit_realized=str(exit_realized))
        return
    trade = {"symbol": sym, "side": side, "strategy_id": spec["strategy_id"], "campaign_id": spec.get("campaign_id"), "opened_at":p["opened_at"],
             "opened_ms":p["opened_ms"], "closed_at":iso(q["at"]), "entry_price":str(entry), "zone_source":position_zone_source(p),
             "exit_price":str(closed_value/closed_qty), "quantity":str(closed_qty), "funding_usdt":p["funding_posted"],
             "fees_usdt":str(D(p["entry_fee"])+exit_fees), "exit_reason":reason,
             "net_before_funding":str(exit_realized-D(p["entry_fee"]))}
    if "roi" in p:
        trade["roi"] = dict(p["roi"], state="closed", reason=reason)
    if hit:
        trade.update(entry_event_id=p["entry_event_id"],exit_policy=sma.EXIT_POLICY,
                     exit_time_basis=hit["time_basis"],exit_observed_at_ms=hit["observed_at_ms"])
    db.execute("INSERT INTO trades VALUES (?,?,?)",(sym,p["opened_ms"],json.dumps(trade)))
    st["last_exit"][sym] = q["at"] + (1 if hit and hit["time_basis"] == "bar_close" else 0)
    del st["positions"][sym]


def reconcile(st, db):
    from market import public
    for item in list(st["funding"]):
        sym, first, end = item["symbol"], item["from"], item["until"]
        # Page backward through every settlement crossed during an interruption.
        upper, times = end, set()
        while upper >= first:
            data, _, _, _ = public("funding/history", symbol=sym, startTime=first, endTime=upper, limit=200)
            rows = data["list"]
            stamps = [int(r["fundingRateTimestamp"]) for r in rows if r["symbol"] == sym]
            if len(rows) != len(stamps) or any(not first <= t <= upper for t in stamps):
                raise ValueError("unexpected funding history")
            times.update(stamps)
            if len(rows) < 200:
                break
            upper = min(stamps) - 1
        if item.get("require_first", True) and first not in times:
            raise ValueError(f"{sym}: liquidação de funding ainda indisponível")
        entries = []
        for due in sorted(times):
            rate, mark = funding_record(sym, due)
            amount = -D(item["signed_qty"]) * mark * rate
            entries.append((due, amount, mark))
        with db:
            for due, amount, mark in entries:
                adjust(st, amount)
                log_fill(db,sym,item,"long" if D(item["signed_qty"]) > 0 else "short","funding",
                         abs(D(item["signed_qty"])),mark,0,amount,due)
            settled = sum(x[1] for x in entries)
            pos = st["positions"].get(sym)
            if pos and pos["opened_ms"] == item["opened_ms"]:
                pos["funding_posted"] = str(D(pos["funding_posted"]) + settled)
                accrued_qty = abs(D(item["signed_qty"]))
                remaining = D(pos["quantity"])
                if remaining < accrued_qty:
                    closed_share = settled * (accrued_qty - remaining) / accrued_qty
                    pos["closed_funding"] = str(D(pos.get("closed_funding", 0)) + closed_share)
            else:
                raw, = db.execute("SELECT value FROM trades WHERE symbol=? AND opened=?",
                                  (sym,item["opened_ms"])).fetchone()
                trade = json.loads(raw)
                trade["funding_usdt"] = str(D(trade["funding_usdt"]) + settled)
                db.execute("UPDATE trades SET value=? WHERE symbol=? AND opened=?",
                           (json.dumps(trade),sym,item["opened_ms"]))
            st["funding"].remove(item)
            save(db, st)


def marked_equity(st):
    ret = D(st["cash"])
    for p in st["positions"].values():
        ret += (D(p["mark_price"]) - D(p["price"])) * D(p["quantity"]) * (1 if p["side"] == "long" else -1)
    return ret


def recent(db, table, limit):
    return [json.loads(r[0]) for r in db.execute(f"SELECT value FROM {table} ORDER BY id DESC LIMIT ?", (limit,))]


def entry_definition(spec):
    """Project the native strategy onto its entry predicates and their indicator inputs."""
    from mm_engine.strategy.ast import StrategyDef
    from mm_engine.strategy.poda import decls_usadas

    definition = dict(spec["strategy_def"])
    for field in ("name", "exit", "exit_long", "exit_short", "risk"):
        definition.pop(field, None)
    entry = StrategyDef.model_validate(definition)
    definition["indicators"] = [d.model_dump(mode="json") for d in decls_usadas(entry)]
    listing = {key: spec[key] for key in
               ("tick_size", "quantity_step", "minimum_quantity", "minimum_notional_usdt")}
    if spec.get("preset") == MSS_PRESET:
        import mss_signal
        signature = (mss_signal.rule_hash(), spec["history_start_ms"], spec["history_sha256"])
    elif spec.get("preset") == SMA_PRESET:
        signature = (sma.rule_hash(), spec["history_start_ms"])
    else:
        signature = rule_hash(spec.get("sweep_minutes", 15))
        if spec.get("preset") == V6_PRESET:
            # The original entry projection is cached across all exits. The
            # bracket receipt additionally binds the stop from that projection.
            signature = (spec["rule_hash"], spec.get("exit_mode"))
    encoded = json.dumps([signature, spec["source"], listing, definition],
                         sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest(), definition


def shared_signal(db, feed, spec, end, entry_key, variants=(), gate=None, selected=None, paper_entries=None):
    """Use one original decision for every consumer and publish its eligible variants atomically."""
    key = (spec["campaign_id"], spec["symbol"], end, entry_key)
    row = db.execute("""SELECT value FROM entry_decisions
        WHERE campaign_id=? AND symbol=? AND bar_end=? AND entry_key=?""", key).fetchone()
    signal = json.loads(row[0]) if row else signal_outbox.original(db, key)
    if signal is None:
        signal = feed.signals({**spec, "entry_key": entry_key})
        if signal["bar_end"] != end:
            raise ValueError("o fechamento mudou durante a avaliação da entrada")
        sides = [signal["receipts"][side]["id"] for side in ("long", "short")]
        receipt_id = hashlib.sha256(json.dumps([*key, *sides], separators=(",", ":")).encode()).hexdigest()
        signal = {**signal, "entry_key": entry_key, "entry_receipt_id": receipt_id}
        # Record the admission policy used for this evaluation, only on a new decision.
        if type(paper_entries) is bool:
            signal["paperEntries"] = paper_entries
    with (gate.lock() if gate and variants else nullcontext()), db:
        if not row:
            db.execute("INSERT INTO entry_decisions VALUES (?,?,?,?,?)",
                       (*key, json.dumps(signal, allow_nan=False)))
        if variants and (not gate or selected(gate.policy())):
            signal_outbox.record(db, spec, signal, variants)
    return signal


def publication_groups(db, approved, campaign_id, end, errors, *, admit=True):
    members, definitions = {}, {}
    enrolled_specs = signal_outbox.pending(db, campaign_id, approved, milliseconds(), end)
    if not admit:
        return members, definitions
    for spec, enrolled in enrolled_specs:
        try:
            key, definition = entry_definition(spec)
            members.setdefault((spec["symbol"], key), []).append(signal_outbox.variant(spec, enrolled))
            definitions[spec["strategy_id"]] = key, definition
        except (ValueError, ArithmeticError, KeyError, TypeError) as exc:
            errors.append(f"{spec['symbol']}: {str(exc)[:180]}")
    return members, definitions


def manage_positions(db, st, errors, price_for=None, feed=None):
    price_for = price_for or quote
    for sym in list(st["positions"]):
        try:
            if st["positions"][sym].get("working_exit"):
                with db:
                    if paper_orders.expire_exit(db, st["positions"][sym], milliseconds()):
                        save(db, st)
            with db:
                update_position(db, st, st["positions"][sym], price_for(sym),feed)
                save(db, st)
        except Exception as e:
            st = ledger(db)
            errors.append(f"{sym}: {str(e)[:200]}")
    if st["funding"]:
        try:
            reconcile(st, db)
        except Exception as e:
            st = ledger(db)
            errors.append(str(e)[:240])
    return st


def manage_entries(db, st, allowed, gate, errors):
    for sym in list(st.get("pending_entries", {})):
        try:
            entry = st["pending_entries"][sym]
            tick = quote(sym) if allowed(entry) and milliseconds() < entry["expires_ms"] else None
            with (gate.lock() if gate else nullcontext()), db:
                now = milliseconds()
                if not allowed(entry) or now >= entry["expires_ms"]:
                    reason = entry.get("expiry_reason", "entry_window_expired") if now >= entry["expires_ms"] else "admission_blocked"
                    paper_orders.cancel_entry(db, st, sym, now, reason)
                elif tick:
                    paper_orders.advance_entry(db, st, sym, tick, open_position, marked_equity(st))
                save(db, st)
        except Exception as exc:
            st = ledger(db)
            errors.append(f"{sym}: {str(exc)[:200]}")
    return st


@lru_cache(maxsize=1)
def health_module():
    # Same source in the sibling checkout and the distribution. No additional service.
    path = Path(__file__).resolve().parents[2] / "syfra" / "execution" / "strategy_health.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("syfra_health", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def monitor_protocols():
    return {"imported_protocol":1, "position_sizing_protocol":1, "sweep_v6_bingx_protocol":1, "sweep_v6_protocol":1, "sma_crossover_protocol":1, "destination_replay":destination_replay.CAPABILITY, "exit_source":exit_policy.SOURCE, "whatif_source":whatif.SOURCE, "composition_protocol":1, "parametric_protocol":1, "stop_and_reverse_protocol":PROTOCOL, "stop_and_reverse_version":producers.VERSION, "market_structure_shift_protocol":1, "market_structure_shift_paper_protocol":1, "monitor_control_protocol":1, "paper_execution_protocol":1, "sweep_bracket_protocol":1, "sweep_timeframe_protocol":1, "position_slots_protocol":1, "technical_search_protocol":1, "research_protocol":1, "campaign_run_protocol":1, "research_window_protocol":2, "execution_policy_protocol":1, "live_policy_version":LIVE_POLICY_VERSION}


def imported_cycle(db, root, gate, wallet_id, state):
    # Same sibling package as Strategy Health. Imported Paper has one ledger per selected wallet.
    package = str(Path(__file__).resolve().parents[2] / "syfra")
    if package not in sys.path:
        sys.path.append(package)
    from research.imported_monitor import cycle as imported
    result = imported(sys.modules[__name__], db, root, gate, wallet_id, state)
    if result is not None:
        result.update(monitor_protocols())
    return result


def cycle(db, feed, root, gate=None, wallet_id=None):
    errors, approved, campaign_id = [], [], None
    st = ledger(db)
    policy = gate.policy() if gate else {}
    if gate and (st.get("imported") or (policy.get("paperWalletId") and not policy.get("researchProfile")
                                        and policy.get("paperEntries", True))):
        report = imported_cycle(db, root, gate, wallet_id, st)
        if report is not None:
            return report
    signal_outbox.attach(db, root)
    st = manage_positions(db, st, errors,feed=feed)
    last_managed = time.monotonic()
    research, campaign_end = DEFAULT_PROFILE, None
    approval_file = root / "factory.json"
    if approval_file.exists():
        try:
            snapshot = json.loads(approval_file.read_text())
            if not matches_campaign(snapshot):
                raise ValueError("Aguardando a campanha atual do Factory para admitir novas entradas.")
            campaign_id = snapshot["campaign_id"]
            stored_profile = snapshot["profile"].get("research_profile")
            research = normalize_profile(DEFAULT_PROFILE if stored_profile is None else stored_profile)
            campaign_end = (snapshot["profile"].get("oos_end_exclusive") or "")[:10]
            candidates = snapshot["approved"]
            if destination_replay.pointer(research.get("exitPolicy")):
                destination_replay.frozen(root, research, campaign_end)
                if (not destination_replay.certified(snapshot.get("destinationReplay"), research, candidates)
                        or not destination_replay.verify_evidence(root, snapshot)):
                    candidates = []
            if not isinstance(candidates, list):
                raise ValueError("invalid approved list")
            approved = sorted(({**r, "entry_window_seconds": research["entryWindowSeconds"],
                                 "max_positions": research.get("maxPositions")}
                               for r in candidates if approval(r, campaign_id, research) and
                                  ((not producers.selected(research) and research["preset"] not in (MSS_PRESET, SMA_PRESET)) or
                                   r["history_start_ms"] == snapshot["profile"].get("history_start_ms")) and
                                  ((not producers.selected(research) and research["preset"] != MSS_PRESET) or
                                   r["history_end_ms"] == snapshot["profile"].get("history_end_ms"))),
                              key=lambda r: (-(Fraction(r["net_gains_usdt"]) / Fraction(r["net_losses_usdt"])), r["strategy_id"]))
            if producers.selected(research) and not producers.verified(snapshot["profile"]):
                # The existing portfolio is still managed below. New risk requires matching evidence.
                approved = []
                errors.append("O modelo de reversão exige o worker e os módulos da versão aprovada.")
            if research.get("mining") and approved:
                from parametric import verified_selections
                pending, approved = approved, []
                approved = verified_selections(root, snapshot["profile"], pending)
            if len(approved) != len(candidates):
                errors.append("Registro do Factory sem comprovação dos critérios OOS.")
        except (OSError, KeyError, ValueError, TypeError) as e:
            errors.append(str(e)[:250])
    reversing = producers.selected(research)
    canonical = research["preset"] == SMA_PRESET
    mss = research["preset"] == MSS_PRESET

    def paper_enabled(policy):
        return mss_paper_execution(policy, wallet_id) if mss else policy.get("paperEntries", True)

    def selected(policy):
        live = v6_bingx(research) and policy.get("paperEntries") is False and not policy.get("paperWalletId")
        paper_selected = (policy.get("paperEntries", True) and policy.get("paperWalletId") == wallet_id
                          and bool(wallet_id) and not v6_bingx(research))
        if reversing and policy.get("modelHash") != snapshot["profile"].get("model", {}).get("modelsHash"):
            return False
        return (((not canonical and not reversing and research["preset"] != V6_PRESET) or live or paper_selected) and (policy["lastCommand"] or {}).get("action") != "reset"
                and campaign_id is not None and (not policy["periodEnd"] or policy["periodEnd"] == campaign_end)
                and (not policy.get("paperWalletId") or policy["paperWalletId"] == wallet_id)
                and (research.get("exitMode") != signal_outbox.SWEEP_BRACKET or
                     research.get("paperExecution") is not None or policy.get("paperEntries") is False)
                and same_profile(policy.get("researchProfile"), research))

    policy = gate.policy() if gate else DEFAULT
    if not selected(policy):
        approved = []

    health_specs = approved
    health = None
    health_failed = False
    held_bars = set()

    def checkpoint(state):
        nonlocal health, health_failed
        if not paper_enabled(policy) or not campaign_id:
            return
        try:
            health = health_module()
            if health:
                health.paper_checkpoint(db, wallet_id, milliseconds(), health_specs, snapshot["profile"],
                                        campaign_id, state, marked_equity(state))
            elif db.execute("SELECT 1 FROM sqlite_master WHERE name='health_policy'").fetchone():
                raise RuntimeError("Health module missing")
        except Exception:
            errors.append("Strategy Health checkpoint unavailable")
            health_failed = bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='health_policy'").fetchone()
                                 and db.execute("SELECT 1 FROM health_policy WHERE campaign=? AND json_extract(body,'$.mode')='paper'",
                                                (campaign_id,)).fetchone())

    checkpoint(st)

    def health_reason(spec, sig, stage):
        if health_failed:
            return "health_unavailable"
        if health:
            return health.paper_veto(db, wallet_id, spec, sig, milliseconds(), stage)
        return None

    def entry_allowed(entry, *, already_admitted=False):
        current = gate.policy() if gate else policy
        return (paper_enabled(current) and selected(current) and entry["spec"]["campaign_id"] == campaign_id and
                not health_reason(entry["spec"], entry["signal"], "pending" if already_admitted else "reserve") and
                allows_entries(current, entry["signal"]["bar_end"], campaign_end, research,
                               already_admitted=already_admitted))

    def pending_allowed(entry):
        return entry_allowed(entry, already_admitted=True)

    st = manage_entries(db, st, pending_allowed, gate, errors)
    minutes = sweep_minutes(research)
    step = minutes * 60_000
    end = milliseconds() // step * step

    approved_count = len(approved)
    if reversing or st.get("reversal_pending") or any(p["spec"].get("exit_mode") in (REVERSAL,SIGNAL_EXIT) for p in st["positions"].values()):
        specs = [dict(r, paper_execution=research["paperExecution"]) for r in approved] if reversing else []
        identities = {(r["campaign_id"], r["strategy_id"], r["symbol"]): r for r in specs}

        def can_open(spec, bar_end):
            # A confirmed reversal close may itself have hit a loss limit.
            if health and db.in_transaction:
                checkpoint(ledger(db))
            current = identities.get((spec["campaign_id"], spec["strategy_id"], spec["symbol"]))
            return (current is not None and all(current.get(k) == spec.get(k) for k in (
                        "preset", "position_policy", "rule_hash", "history_sha256", "strategy_parameters",
                        "paper_execution", "max_positions", "entry_window_seconds", "fee_bps", "slippage_bps",
                        "quantity_step", "tick_size", "minimum_quantity", "minimum_notional_usdt"))
                    and entry_allowed({"spec": spec, "signal": {"bar_end": bar_end}}))

        st = reversal.process(db, st, sys.modules[__name__], root, wallet_id, gate, specs,
                              lambda spec: producers.history(feed, spec), feed.update_catalog, can_open, errors)
        if reversing:
            approved = []  # Paper only. No publication to the live outbox.

    def publish_allowed(current):
        return selected(current) and monitor_admits(current, end)

    try:
        if (canonical or mss) and approved:
            history = feed.mss_history if mss else feed.sma_history
            history.archive_root = root / "campaigns"
            for row in approved:
                history.ensure(row["symbol"], row["history_end_ms"], end)
        elif not (canonical or mss or reversing):
            feed.prepare((row["symbol"] for row in approved), sweep_minutes=minutes)
    except Exception as e:
        errors.append(f"Coleta de entradas: {str(e)[:200]}")
        ready = False
    else:
        ready = True
    members, definitions = publication_groups(db, approved if ready else (), campaign_id, end, errors,
                                              admit=publish_allowed(policy))
    signals, failed_entries, mss_attempted = {}, set(), set()
    for spec in approved if ready else ():
        if (st["positions"] or st.get("pending_entries")) and time.monotonic() - last_managed >= 10:
            st = manage_positions(db, st, errors,feed=feed)
            st = manage_entries(db, st, pending_allowed, gate, errors)
            last_managed = time.monotonic()
        key = str(spec["campaign_id"]) + "/" + str(spec["strategy_id"])
        if key not in st["enrolled"]:
            # Approvals never act on a candle that closed before this monitor enrolled them.
            st["enrolled"][key] = end
            with db:
                save(db, st)
        seen_key = f"{campaign_id}/mss/{spec['symbol']}" if mss else key
        paper_due = (paper_enabled(policy) and end > st["enrolled"][key] and
                     st["seen"].get(seen_key, 0) < end and seen_key not in mss_attempted and
                     allows_entries(policy, end, campaign_end, research))
        publication = definitions.get(spec["strategy_id"])
        if not paper_due and publication is None:
            continue
        try:
            entry_key, definition = publication or entry_definition(spec)
            group = (spec["symbol"], entry_key)
            if group in failed_entries:
                continue
            if group not in signals:
                try:
                    signals[group] = shared_signal(db, feed, {**spec, "strategy_def": definition},
                                                   end, entry_key, members.get(group, ()), gate, publish_allowed,
                                                   paper_entries=paper_enabled(policy))
                except Exception:
                    failed_entries.add(group)
                    raise
            if not paper_due:
                continue
            if mss:
                mss_attempted.add(seen_key)
            sig = signals[group]
            if health and health.exists(db) and sig.get("bybit_reference_price"):
                health.mark_shadow(db, (health.paper_scope(wallet_id), campaign_id), spec["symbol"],
                                   sig["bar_end"], sig["bybit_reference_price"])
            decision_at = max(r["available_at"] for r in sig["receipts"].values())
            reason = None
            if sig["side"]:
                # UI wallet selection does not change a campaign bound to this ledger.
                selected_after = 0 if policy.get("paperWalletId") else st.get("selected_after_ms", 0)
                if sig["bar_end"] <= max(st["enrolled"][key], selected_after):
                    reason = "enrollment_bar"
                elif spec["symbol"] in st["positions"]:
                    reason = "position_already_open"
                elif spec["symbol"] in st.get("pending_entries", {}):
                    reason = "order_pending"
                elif "maxPositions" in research and len(st["positions"]) + len(st.get("pending_entries", {})) >= research["maxPositions"]:
                    reason = "position_limit_reached"
                elif st["funding"]:
                    reason = "funding_pending"
                elif any(milliseconds() - p["mark_at_ms"] >= 90_000 for p in st["positions"].values()):
                    reason = "stale_position_mark"
                elif milliseconds() - sig["bar_end"] > spec["entry_window_seconds"] * 1000:
                    reason = "entry_window_expired"
            if sig["side"] and not reason:
                reason = ("health_consumed" if group in held_bars else health_reason(spec, sig, "select"))
                if reason:
                    held_bars.add(group)
            eligible = bool(sig["side"]) and reason is None
            # Fetch the quote outside the admission lock. Revalidate intent and receipt after the I/O.
            tick = quote(spec["symbol"]) if eligible else None
            with (gate.lock() if gate and eligible else nullcontext()), db:
                if eligible and health and not db.in_transaction:
                    db.execute("BEGIN IMMEDIATE")
                observation = {"strategy_id": spec["strategy_id"], "campaign_id": campaign_id,
                               "symbol": spec["symbol"], "time": iso(decision_at), **sig}
                if eligible:
                    if not tick:
                        reason = "quote_unavailable"
                    elif not entry_allowed({"spec": spec, "signal": sig}):
                        reason = "admission_blocked"
                        held_bars.add(group)
                    elif milliseconds() >= min(sig["receipts"][sig["side"]]["valid_until"],
                                               sig["bar_end"] + spec["entry_window_seconds"] * 1000 + 1):
                        reason = "entry_window_expired"
                    else:
                        current = gate.policy() if gate else policy
                        effective = {**spec, "paper_execution": MSS_PAPER_EXECUTION} if mss else spec
                        if not canonical:
                            effective = paper_orders.with_execution_methods(effective, current.get("monitorExecution"))
                        enter(db,st,effective,sig,tick,observation)
                if reason:
                    observation["paper_entry_reason"] = reason
                db.execute("INSERT INTO observations(value) VALUES (?)", (json.dumps(observation),))
                st["seen"][seen_key] = sig["bar_end"]
                save(db, st)
        except CapturePending:
            # Share only final receipts. A subsequent poll can still observe this close.
            continue
        except Exception as e:
            st = ledger(db)
            errors.append(f"{spec['symbol']}: {str(e)[:220]}")
    if ready and not (canonical or mss or reversing) and hasattr(feed, "warmup"):
        try:
            feed.warmup({spec["symbol"]:spec for spec in approved})
        except Exception as error:
            errors.append(f"Aquecimento dos pivôs: {str(error)[:180]}")
    policy = gate.policy() if gate else policy
    admission = ("blocked" if (policy["lastCommand"] or {}).get("action") == "reset" or policy.get("monitorPaused") else
                 "signals_only" if not paper_enabled(policy) else
                 "blocked" if policy["intent"] == "pause" else
                 "accepting" if selected(policy) and allows_entries(policy, end, campaign_end, research) and ready else "warming")
    checkpoint(st)
    portfolio = portfolio_view(db, st, errors)
    status = ("degraded" if errors or portfolio["equity_usdt"] is None else
              "running" if approved_count or st["positions"] or st.get("pending_entries") else "waiting_approval")
    return {**portfolio, "rule_version":research["preset"], **monitor_protocols(), "paperEntries":policy.get("paperEntries", True), "applied_revision":policy["revision"], "admission_state":admission,
            "mssPaperExecution":mss and mss_paper_execution(policy, wallet_id),
            "admission_after_ms":max(policy["resumeAfterMs"], policy.get("monitorResumeAfterMs", 0)), "status":status,
            "sweep_minutes": minutes, "decision_delay_ms": research["entryWindowSeconds"] * 1000, "campaign_id":campaign_id,
            "approved_count":approved_count}


def portfolio_view(db, st, errors):
    at, complete, value = record_equity(db, st)
    history = [json.loads(r[0]) for r in db.execute("SELECT value FROM equity ORDER BY slot DESC LIMIT 300")][::-1]
    positions = []
    for saved in st["positions"].values():
        position = {k:v for k,v in saved.items() if k != "spec"}
        position["zone_source"] = position_zone_source(saved)
        positions.append(position)
    pending = {(r["symbol"],r["opened_ms"]) for r in st["funding"]}
    open_pnl = D(0)
    for pos in positions:
        net = (D(pos["mark_price"]) - D(pos["price"])) * D(pos["quantity"]) * (1 if pos["side"] == "long" else -1)
        remaining_share = D(pos["quantity"]) / (D(pos["quantity"]) + D(pos.get("closed_quantity", 0)))
        net += D(pos["funding_posted"]) - D(pos.get("closed_funding", 0)) - remaining_share * D(pos["entry_fee"])
        open_pnl += net
        ok = (pos["symbol"],pos["opened_ms"]) not in pending and fresh_mark(pos, at)
        pos["unrealized_pnl_usdt"] = float(net) if ok else None
    trades = [json.loads(row[0]) for row in db.execute("SELECT value FROM trades ORDER BY opened DESC LIMIT 100")]
    for trade in trades:
        trade["funding_pending"] = (trade["symbol"],trade["opened_ms"]) in pending
        trade["pnl"] = None if trade["funding_pending"] else float(D(trade["net_before_funding"]) + D(trade["funding_usdt"]))
    open_keys = {(p["symbol"],p["opened_ms"]) for p in positions}
    observations = recent(db, "observations", 15)
    for observation in observations:
        key = str(observation.get("campaign_id")) + "/" + str(observation.get("strategy_id"))
        enrolled = st["enrolled"].get(key)
        observation["enrollment_bar"] = enrolled is not None and observation["bar_end"] <= enrolled
    initial_capital = D(st.get("initial_balance_usdt", str(CAPITAL)))
    committed = paper_orders.committed(st)
    free = max(D(0), min(D(st["cash"]), marked_equity(st)) - committed) if complete else None
    return {"monitor_methods_protocol":1,"schema_version":2,"mode":"paper","venue":"Bybit Linear","rule_version":RULE_ID,
            "reserved_margin_usdt":str(committed), "available_margin_usdt":str(free) if free is not None else None,
            "orders":paper_orders.recent(db),"heartbeat_at":iso(at),"initial_balance_usdt":float(initial_capital),"cash_usdt":float(st["cash"]),
            "equity_usdt":value,"pnl_usdt":value-float(initial_capital) if value is not None else None,"equity_history":history,
            "trades":trades, "realized_pnl_usdt":None if pending - open_keys else float(marked_equity(st)-initial_capital-open_pnl),
            "unrealized_pnl_usdt":float(open_pnl) if all(p["unrealized_pnl_usdt"] is not None for p in positions) else None,
            "positions":positions,"fills":recent(db,"fills",80),
            "observations":observations,"pending_funding_count":len(st["funding"]),
            "errors":errors[:15]}


def fresh_mark(position, at):
    # Imported MARK is sampled on 15-minute closes, with its real observation timestamp.
    return at - position["mark_at_ms"] < (STEP + 90_000 if position.get("imported_event") else 90_000)


def record_equity(db, state):
    at = milliseconds()
    complete = not state["funding"] and all(fresh_mark(p, at) for p in state["positions"].values())
    value = float(marked_equity(state)) if complete else None
    point = {"time": iso(at), "equity": value}
    with db:
        save(db, state)
        db.execute("INSERT OR REPLACE INTO equity VALUES (?,?)", (at // 300_000, json.dumps(point)))
    return at, complete, value


def manage_inactive_wallets(folder, inactive, feed=None):
    errors, ticks = [], {}

    def price_for(symbol):
        tick = ticks.get(symbol)
        if tick is None or milliseconds() - tick["at"] >= 1000:
            tick = ticks[symbol] = quote(symbol)
        return tick

    for name in inactive:
        issues = []
        try:
            path = db_path(folder, name)
            wallet, funding = wallet_data(path, name)
            if not wallet["positions"] and not funding and not wallet.get("pendingEntries"):
                continue
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as db:
                state = ledger(db)
                if state.get("imported") and state["positions"]:
                    report = imported_cycle(db, folder.parent, ControlGate(folder.parent), name, state)
                    errors.extend(f"Paper wallet {name}: {e}" for e in report["errors"])
                    continue
                state = manage_entries(db, state, lambda entry: False, None, issues)
                state = manage_positions(db, state, issues, price_for,feed)
                if feed and (state.get("reversal_pending") or any(p["spec"].get("exit_mode") in (REVERSAL,SIGNAL_EXIT) for p in state["positions"].values())):
                    signal_outbox.attach(db, folder.parent)
                    state = reversal.process(db, state, sys.modules[__name__], folder.parent, name, None, [],
                                             lambda spec: producers.history(feed, spec), feed.update_catalog, lambda *_: False, issues)
                record_equity(db, state)
        except Exception as error:
            issues.append(str(error)[:180])
        errors.extend(f"Paper wallet {name}: {issue}" for issue in issues)
    return errors


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--state-dir", type=Path, required=True)
    args.add_argument("--once", action="store_true")
    args.add_argument("--poll", type=int, default=10)
    config = args.parse_args()
    dest = config.state_dir / "monitor"
    dest.mkdir(parents=True, exist_ok=True)
    with (dest / "monitor.lock").open("a") as guard, (dest / "wallet-protocol-v2.lock").open("a") as version:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(version, fcntl.LOCK_EX | fcntl.LOCK_NB)
        gate = ControlGate(config.state_dir)
        wallet_id, db, feed_db, feed = None, None, None, None
        try:
            while True:
                with selection_lock(dest):
                    _, selected, names = selection(dest)
                    # Pending entries and exposure stay on the wallet captured by the controller.
                    pinned = gate.policy().get("paperWalletId") or selected
                    if pinned != "default" and pinned not in names:
                        raise RuntimeError("The campaign paper wallet is unavailable.")
                    if pinned != wallet_id:
                        if db is not None:
                            db.close()
                        path = db_path(dest, pinned)
                        if pinned != "default" and not path.is_file():
                            raise RuntimeError("Selected paper ledger is missing.")
                        db = sqlite3.connect(path)
                        wallet_id = pinned
                    if feed is None:
                        # Keep one public bar cache and its in-flight captures across selections.
                        # Reuse the legacy ledger's observed_bars, or the first registered wallet's.
                        cache = db_path(dest, names[0]) if names else path
                        feed_db = sqlite3.connect(cache if cache.is_file() else path)
                        feed = Feed(feed_db)
                    status = cycle(db,feed,config.state_dir,gate=gate,wallet_id=wallet_id)
                    issues = manage_inactive_wallets(dest, (name for name in names if name != wallet_id),feed)
                    if issues:
                        status["status"] = "degraded"
                        status["errors"].extend(issues[:15])
                    status["wallet_id"] = wallet_id
                    tmp = dest / "status.json.tmp"
                    tmp.write_text(json.dumps(status, ensure_ascii=False, allow_nan=False))
                    os.replace(tmp,dest / "status.json")
                    if selected == wallet_id:
                        portfolio = status
                    else:
                        with closing(sqlite3.connect(db_path(dest, selected))) as view_db:
                            portfolio = portfolio_view(view_db, ledger(view_db), issues)
                        portfolio.update(wallet_id=selected, status="degraded" if issues else "running",
                                         campaign_id=None, approved_count=0)
                    tmp = dest / "portfolio.json.tmp"
                    tmp.write_text(json.dumps(portfolio, ensure_ascii=False, allow_nan=False))
                    os.replace(tmp, dest / "portfolio.json")
                if config.once:
                    return
                # Wake just after the UTC boundary to observe the close inside the QI decision deadline.
                step = status["sweep_minutes"] * 60_000
                remaining = step - milliseconds() % step
                poll = 1 if feed.collecting and step - remaining < status["decision_delay_ms"] else max(1, config.poll)
                time.sleep(min(poll, (remaining + 30) / 1000))
        finally:
            if feed is not None:
                feed.close()
            if feed_db is not None:
                feed_db.close()
            if db is not None:
                db.close()


if __name__ == "__main__":
    main()
