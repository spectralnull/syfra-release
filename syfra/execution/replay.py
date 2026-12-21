"""Replay immutable Bybit decisions against recorded, timestamped BingX depth. Offline only."""

import argparse
import json
import re
import sqlite3
import sys
from bisect import bisect_left
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal as D
from pathlib import Path

from .catalog import plain_pair
from .campaign_policy import funded_policy
from .engine import (
    BAR,
    eligible,
    entry_expiry,
    entry_terms,
    quote,
    require_signal_listing,
)
from .store import ExecutionError, encode, money, validate_policy
from .spread_audit import BINGX_SPREAD_WARNING_BPS

ZERO = D(0)


def jsonlines(path):
    with path.open(encoding="utf8") as f:
        for n, line in enumerate(f, 1):
            if line.strip():
                try:
                    yield json.loads(line, parse_float=D)
                except ValueError as exc:
                    raise ValueError(f"{path.name} line {n}: invalid JSON") from exc


def receipts(path):
    if path.suffix != ".sqlite3":
        yield from jsonlines(path)
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for (payload,) in db.execute("SELECT payload FROM live_signal_events ORDER BY seq"):
            yield json.loads(payload, parse_float=D)


def ms(n):
    if type(n) is not int or n < 0:
        raise ValueError("UTC milliseconds must be a nonnegative integer.")
    return n


def signed(n):
    n = D(str(n))
    if not n.is_finite():
        raise ValueError("Non-finite observation.")
    return n


def sweep(levels, qty):
    """Quantity-weighted executable price on the recorded side, no synthetic depth."""
    cost, left = ZERO, qty
    for price, size in levels:
        used = min(left, size)
        cost += used * price
        left -= used
        if not left:
            return cost / qty
    raise ExecutionError("Incomplete exit depth.")


class RecordedMarket:
    def __init__(self, observations):
        self.books = defaultdict(list)
        self.timeline = []
        settlements = {}
        for seq, obs in enumerate(observations):
            symbol, at = obs["symbol"], ms(obs["time"])
            if obs["kind"] == "funding":
                if obs["venue"] != "bingx":
                    raise ValueError("Funding must be a BingX settlement.")
                key = (symbol, at)
                values = signed(obs["rate"]), money(obs["mark"], positive=True)
                if key in settlements and settlements[key] != values:
                    raise ValueError("Conflicting funding settlements for the same timestamp.")
                if key not in settlements:
                    settlements[key] = values
                    self.timeline.append((at, 0, seq, "funding", (symbol, *values)))
                continue
            if obs["kind"] != "book" or obs["venue"] not in ("bybit", "bingx"):
                raise ValueError("Expected recorded Bybit/BingX depth or a BingX funding event.")
            received = ms(obs["receivedAt"])
            if received < at:
                raise ValueError("Recorded book receipt predates its exchange timestamp.")
            quote(obs, received, received - at)
            if obs["venue"] == "bingx":
                self.books[symbol].append(obs)
                self.timeline.append((received, 1, seq, "book", obs))
        self.times = {}
        for key, books in self.books.items():
            books.sort(key=lambda book: book["receivedAt"])
            self.times[key] = [book["receivedAt"] for book in books]

    def first_execution_book(self, event, native, latency):
        earliest = event["available_at_ms"] + latency
        times = self.times.get(native, [])
        books = self.books.get(native, [])
        idx = bisect_left(times, earliest)
        while idx < len(books) and books[idx]["time"] < earliest:
            idx += 1
        if idx == len(books) or times[idx] >= entry_expiry(event):
            raise ExecutionError("No BingX depth during the entry window.")
        return times[idx], books[idx]


def replay(events, observations, config):
    initial = money(config["initialCapitalUsdt"], positive=True)
    fee = money(config["takerFeeRate"])
    if fee >= D(".1"):
        raise ValueError("Invalid taker fee.")
    latency, wait = ms(config["latencyMs"]), ms(config["maxExitWaitMs"])
    account = {"campaign": config["campaignId"], "venue": "bingx", "boundary": ms(config["subscribedAfterMs"])}
    policy = validate_policy(config["policy"], venue="bingx")
    if policy.get("bingxEntryMode") in ("limit_gtc", "fok"):
        raise ValueError("O replay IOC não simula entrada Limit GTC ou FOK.")
    if policy.get("bingxEntryMode") == "passive_gtc_chase":
        raise ValueError("O replay de profundidade IOC não simula a fila de ordens GTC passivas com Chase.")
    if policy.get("bingxEntryMode") == "market" or policy.get("exitMode") == "sweep_wick_3r":
        raise ValueError("Este replay de profundidade IOC não simula entradas a mercado nem proteções 3R.")
    if policy.get("positionSizing") == "margin_per_slot":
        raise ValueError("O replay de profundidade IOC precisa da alavancagem histórica por contrato para simular a margem por vaga.")
    if policy.get("splitPositionBudget"):
        policy = funded_policy(policy, initial)
    mapping = config["instruments"]
    if len({inst["symbol"] for inst in mapping.values()}) != len(mapping):
        raise ValueError("Ambiguous BingX contract mapping.")
    market = RecordedMarket(observations)
    timeline = market.timeline.copy()
    decisions, positions, fills, used_bars = [], {}, [], set()
    cash, peak, drawdown = initial, initial, ZERO
    complete_funding = True
    for i, event in enumerate(events):
        sym, bar, at = event["signal_symbol"], ms(event["bar_end_ms"]), ms(event["available_at_ms"])
        result = {"symbol": sym, "barEndMs": bar, "receipt": event["entry_receipt_id"], "status": "skipped"}
        decisions.append(result)
        try:
            if event.get("exit_mode") == "sweep_wick_3r" or any(
                v.get("exit_mode") == "sweep_wick_3r" for v in event.get("eligible_strategies", []) if isinstance(v, dict)
            ):
                raise ExecutionError("Este replay de profundidade IOC não simula o stop e o alvo 3R.")
            eligible(event, account, at)
            if policy.get("universe") != "intersection" and sym not in policy["symbols"]:
                raise ExecutionError("Outside authorized universe.")
            inst = mapping.get(sym)
            if (
                not inst
                or not plain_pair(sym, inst["symbol"])
                or inst.get("base", sym[:-4]) != sym[:-4]
                or inst.get("canOpen") is not True
                or inst.get("canClose") is not True
            ):
                raise ExecutionError("Missing eligible equivalent contract.")
            require_signal_listing(event, inst)
            # A saved live catalog supplies both listing identities; a frozen replay
            # can keep the operator's older period-specific rule version instead.
            version = inst.get("version")
            if not isinstance(version, str) or not version:
                raise ValueError("Expected versioned contract rules.")
            if version.startswith("pair-v1:"):
                parts = version.split(":")
                if (
                    len(parts) != 5
                    or parts[1] != sym
                    or parts[2] != str(inst["sourceListing"][1])
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", parts[3])
                    or str(inst.get("contractId", parts[3])) != parts[3]
                    or not parts[4].isascii()
                    or not parts[4].isdigit()
                    or not 0 < int(parts[4]) < bar
                    or inst.get("launchTimeMs", int(parts[4])) != int(parts[4])
                    or inst.get("targetLaunchTimeMs", int(parts[4])) != int(parts[4])
                ):
                    raise ExecutionError("Recorded contract listing differs from the signal period.")
            at, dest = market.first_execution_book(event, inst["symbol"], latency)
            variant = eligible(event, account, at)
            if not ms(inst["validFromMs"]) <= at < ms(inst["validUntilMs"]):
                raise ExecutionError("Instrument mapping out of period.")
            timeline.append((at, 2, i, "signal", (event, inst, dest, variant, result)))
        except ExecutionError as exc:
            result["reason"] = str(exc)

    def equity():
        return cash + sum((p["sign"] * p["qty"] * (p["mark"] - p["entry"]) for p in positions.values()), ZERO)

    for at, _, _, kind, value in sorted(timeline, key=lambda action: action[:3]):
        if kind == "signal":
            ev, inst, dest, v, decision = value
            native = inst["symbol"]
            key = native, ev["bar_end_ms"]
            try:
                if key in used_bars or native in positions or len(positions) >= policy["maxPositions"]:
                    raise ExecutionError("Position, count or bar already reserved.")
                reserved = sum((max(p["entry"], p["mark"]) * p["qty"] for p in positions.values()), ZERO)
                snap = {"takerFee": fee, "available": max(ZERO, min(cash, equity()) - reserved)}
                buying = ev["side"] == "long"

                def note_spread(spread):
                    decision.update(spreadBps=spread, spreadWarning=spread > BINGX_SPREAD_WARNING_BPS)

                qty, limit, _ = entry_terms(
                    policy, inst, dest, None, snap, buying, at, D(policy["budgetUsdt"]) - reserved,
                    execution_venue="bingx", note_spread=note_spread,
                )
                bids, asks = quote(dest, at, policy["maxQuoteAgeMs"])
                levels = [
                    (p, q) for p, q in (asks if buying else bids) if (p <= limit if buying else p >= limit)
                ]
                entry = sweep(levels, qty)
                sign = D(1) if buying else D(-1)
                entry_fee = qty * entry * fee
                due = ev["bar_end_ms"] + BAR * v["hold_bars"]
                cash -= entry_fee
                decision.update(
                    status="open",
                    native=native,
                    strategy=v["strategy_id"],
                    mapping=inst["version"],
                    entryAtMs=at,
                    delayMs=at - ev["available_at_ms"],
                    exitDueMs=due,
                    entryPrice=entry,
                    qty=qty,
                    basisBps=(entry / money(ev["bybit_reference_price"], positive=True) - 1) * 10000,
                    impactBps=abs(entry / (asks[0][0] if buying else bids[0][0]) - 1) * 10000,
                )
                mark = money(dest["mark"], positive=True) if "mark" in dest else (asks[0][0] + bids[0][0]) / 2
                positions[native] = {
                    "sign": sign,
                    "qty": qty,
                    "entry": entry,
                    "entryFee": entry_fee,
                    "mark": mark,
                    "funding": ZERO,
                    "due": due,
                    "decision": decision,
                    "inst": inst,
                }
                used_bars.add(key)
            except ExecutionError as exc:
                decision["reason"] = str(exc)
        elif kind == "funding":
            native, rate, mark = value
            if native in positions:
                p = positions[native]
                delta = -p["sign"] * p["qty"] * mark * rate
                cash += delta
                p["funding"] += delta
                p["mark"] = mark
        else:
            native = value["symbol"]
            if native not in positions:
                continue
            p = positions[native]
            try:
                bids, asks = quote(value, at, policy["maxQuoteAgeMs"])
            except ExecutionError:
                continue
            if value["time"] < p["decision"]["entryAtMs"]:
                continue
            p["mark"] = (
                money(value["mark"], positive=True) if "mark" in value else (asks[0][0] + bids[0][0]) / 2
            )
            due = p["due"]
            if value["time"] >= due + latency and at <= due + wait and at < p["inst"]["validUntilMs"]:
                try:
                    exit_price = sweep(bids if p["sign"] > 0 else asks, p["qty"])
                except ExecutionError:
                    p["decision"]["reason"] = "Incomplete exit depth."
                else:
                    gross = p["sign"] * p["qty"] * (exit_price - p["entry"])
                    exit_fee = p["qty"] * exit_price * fee
                    net = gross - exit_fee - p["entryFee"] + p["funding"]
                    cash += gross - exit_fee
                    detail = p["decision"]
                    coverage = config.get("fundingCoverage", {}).get(native)
                    funding_known = bool(
                        coverage and ms(coverage[0]) <= detail["entryAtMs"] <= at <= ms(coverage[1])
                    )
                    complete_funding &= funding_known
                    detail.pop("reason", None)
                    detail.update(
                        status="closed",
                        exitAtMs=at,
                        exitPrice=exit_price,
                        feesUsdt=exit_fee + p["entryFee"],
                        observedFundingUsdt=p["funding"],
                        fundingComplete=funding_known,
                        netPnlUsdt=net if funding_known else None,
                        pnlBeforeFundingUsdt=gross - exit_fee - p["entryFee"],
                    )
                    fills.append(detail)
                    del positions[native]
        current = equity()
        peak = max(peak, current)
        drawdown = max(drawdown, (peak - current) / peak * 100)
    for p in positions.values():
        p["decision"].setdefault("reason", "Missing covered exit within the configured window.")
    covered = [f for f in fills if f["fundingComplete"]]
    gains = sum((max(ZERO, f["netPnlUsdt"]) for f in covered), ZERO)
    losses = sum((max(ZERO, -f["netPnlUsdt"]) for f in covered), ZERO)
    return {
        "executionVenue": "bingx",
        "signalVenue": "bybit",
        "estimate": "recorded-depth VWAP",
        "signals": len(decisions),
        "entries": len(fills) + len(positions),
        "coveredRoundTrips": len(covered),
        "unresolvedPositions": len(positions),
        "skipped": sum(d["status"] == "skipped" for d in decisions),
        "coveredNetPnlUsdt": gains - losses if covered else None,
        "coveredProfitFactor": gains / losses if losses else None,
        "sumWinningTradePnlUsdt": gains,
        "sumLosingTradeLossUsdt": losses,
        "skipReasons": dict(Counter(d["reason"] for d in decisions if d["status"] == "skipped")),
        "coveragePct": (D(len(covered)) * 100 / len(decisions) if decisions else None),
        "sampledMaxDrawdownPct": drawdown if complete_funding and not positions and fills else None,
        "decisions": decisions,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("signals", "observations", "config"):
        parser.add_argument("--" + key, required=True, type=Path)
    args = parser.parse_args()
    try:
        result = replay(
            receipts(args.signals),
            jsonlines(args.observations),
            json.loads(args.config.read_text(), parse_float=D),
        )
        print(encode(result))
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, sqlite3.Error) as exc:
        print("Replay: " + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
