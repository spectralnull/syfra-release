"""Paper ledger integration for the QuantInsight SMA close-processed bracket."""
from decimal import Decimal
from functools import lru_cache
import re

import paper_orders
import sma_crossover as sma
from research_profile import SMA_PRESET, SYMBOL_PATTERN


@lru_cache(maxsize=4096)
def approved_definition(symbol, nominal):
    strategy = sma.native_strategy(symbol,nominal)
    return strategy.name, strategy.model_dump(mode="json")


def matches_approval(row, profile):
    if not re.fullmatch(SYMBOL_PATTERN, row["symbol"]) or "paper_execution" in row:
        return False
    name, definition = approved_definition(row["symbol"], profile.get("fixedQuoteUsdt"))
    return (row["rule_version"] == row["preset"] == SMA_PRESET and
            row["source"] == "quantinsight.registry/" + SMA_PRESET and
            row["timeframe"] == "2h" and row["sweep_minutes"] == 120 and row["rule_hash"] == sma.rule_hash() and
            row["exit_mode"] == sma.EXIT_POLICY and
            row["hold_bars"] is None and row["warmup_bars"] == sma.warmup_bars() and
            row["strategy_parameters"] == profile["strategyParameters"] == sma.parameters() and
            type(row["history_start_ms"]) is int and row["history_start_ms"] % sma.STEP_MS == 0 and
            type(row["history_end_ms"]) is int and row["history_end_ms"] % sma.STEP_MS == 0 and
            row["history_end_ms"] > row["history_start_ms"] and
            re.fullmatch(r"[0-9a-f]{64}", row["signal_klines_sha256"]) is not None and
            all(Decimal(str(row[k])).is_finite() and Decimal(str(row[k])) >= 0
                for k in ("minimum_quantity", "minimum_notional_usdt")) and
            row["strategy_id"] == name and row["strategy_def"] == definition and
            row["fee_bps"] == profile["feeBps"] and row["slippage_bps"] == profile["slippageBps"] and
            ("symbols" not in profile or row["symbol"] in profile["symbols"]))


def open_fill(db, position, receipt, at):
    spec = position["spec"]
    state = sma.new_bracket(receipt)
    position.update(sma_bracket=state, entry_event_id=state["event_id"], exit_policy=sma.EXIT_POLICY,
                    stop_price=state["active_stop"], target_price=state["take_profit"],
                    breakeven_trigger=state["breakeven_trigger"], bracket_active=False, breakeven_active=False)
    entry = paper_orders.ticket(spec, state["event_id"], "entry", "market", "long", position["quantity"], at)
    paper_orders.filled(db, entry, Decimal(position["quantity"]), at, Decimal(position["entry_price"]))
    position["entry_order_id"] = entry["order_id"]


def advance(db, position, history, now):
    state = position["sma_bracket"]
    end = now // sma.STEP_MS * sma.STEP_MS
    first = state["last_bar_open_ms"] + sma.STEP_MS
    if first >= end:
        return None
    if not history.ensure(position["symbol"],first,end):
        if position["symbol"] in history.failures:
            raise ValueError(history.failures[position["symbol"]][2])
        return None
    spec, qty = position["spec"], Decimal(position["quantity"])
    for bar, received in history.rows(position["symbol"],first,end,now):
        old = state
        state, hit = sma.advance_bracket(state,int(bar[0]),*bar[1:5])
        if state["armed"] and not old["armed"]:
            for leg, value in (("stop",state["active_stop"]),("target",state["take_profit"])):
                ticket = paper_orders.ticket(spec,state["event_id"],leg,"market","long",qty,
                                            int(bar[0])+sma.STEP_MS-1,trigger=value)
                paper_orders.write(db,ticket)
                position[leg + "_order_id"] = ticket["order_id"]
        if old["armed"] and state["active_stop"] != old["active_stop"]:
            ticket = paper_orders.load(db,position["stop_order_id"])
            ticket.update(trigger_price=state["active_stop"],updated_ms=int(bar[0])+sma.STEP_MS-1)
            paper_orders.write(db,ticket)
        position.update(sma_bracket=state,bracket_active=state["armed"],stop_price=state["active_stop"],
                        breakeven_active=state["breakeven_active"])
        if hit:
            leg = "target" if hit["reason"].startswith("take_profit") else "stop"
            sibling = "stop" if leg == "target" else "target"
            price = Decimal(hit["price"]) * (1 - Decimal(str(spec["slippage_bps"]))/10000)
            ticket = paper_orders.load(db,position[leg+"_order_id"])
            ticket.update(observed_at_ms=now, time_basis=hit["time_basis"])
            paper_orders.filled(db,ticket,qty,hit["at_ms"],price)
            paper_orders.finish(db,paper_orders.load(db,position[sibling+"_order_id"]),
                                "cancelled",hit["at_ms"],reason="other_exit_filled")
            return {**hit, "price":price,"observed_at_ms":now}


def funding_until_close(st, p, quote, hit):
    """Charge settlements only for processed exposure, including across offline catch-up.

    An already active stop may have exited early in a closed bar. Charging to the
    latest ticker before replaying that bar would include funding after the exit.
    """
    state = p["sma_bracket"]
    until = hit["at_ms"] if hit else state["last_bar_open_ms"] + sma.STEP_MS - 1
    # An intrabar hit has unknown tick time; the reference uses the opening stamp.
    # Funding due at that opening belongs to the position carried into the bar.
    if until < p["next_funding"]:
        return
    st["funding"].append({"symbol":p["symbol"],"from":p["next_funding"],"until":until,
                          "signed_qty":p["quantity"],"opened_ms":p["opened_ms"],
                          "strategy_id":p["strategy_id"],"campaign_id":p["campaign_id"],
                          "require_first":p.get("next_funding_known",True)})
    # The live next funding prediction is safe only once we've processed up to
    # this ticker. Otherwise the next settlement is discovered in the interval.
    p["next_funding_known"] = until >= quote["at"]
    p["next_funding"] = quote["next_funding"] if p["next_funding_known"] else until+1
