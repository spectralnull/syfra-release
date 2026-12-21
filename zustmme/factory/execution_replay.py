"""Second, chronological execution leg. No private API or order transport."""
from collections import Counter, defaultdict
from decimal import Decimal as D, ROUND_DOWN, ROUND_UP
from fractions import Fraction
from itertools import groupby
import gzip
import heapq
import json

import destination_replay as contract
import exit_policy
import whatif

BAR = 900_000
ZERO = D(0)


def decimal(x):
    value = D(str(x))
    if not value.is_finite() or abs(value.adjusted()) > 40:
        raise ValueError("Invalid market number")
    return value


def stats(pnls, dd, tests=None, complete=True):
    gains = sum((v for v in pnls if v > 0), ZERO)
    losses = -sum((v for v in pnls if v < 0), ZERO)
    return dict(trades=len(pnls), net=str(gains-losses), maxDrawdownPct=str(dd),
                gains=str(gains), losses=str(losses), profitFactor=format(gains/losses, "f") if losses else None,
                **({"whatIf": whatif.evaluate(pnls, tests, complete=complete)} if tests else {}))


def stream(path, symbol, start, end, item):
    # One row at each observation, including settlement instants. A zero rate
    # is distinct from a missing scheduled settlement.
    prev = start - 1
    settlements = set(item["fundingTimes"])
    if len(settlements) != len(item["fundingTimes"]) or not settlements and end-start >= 86400000:
        raise ValueError("Duplicate settlement")
    with gzip.open(path, "rt", encoding="utf8") as data:
        for line in data:
            row = json.loads(line)
            stamp = row["ms"]
            if type(stamp) is not int or not prev < stamp < end or (stamp in settlements) != ("funding" in row):
                raise ValueError("Non-causal or incomplete tape")
            if stamp - prev > item["maxGapMs"] or not 0 < item["maxGapMs"] <= 60_000:
                raise ValueError("Tape gap")
            settlements.discard(stamp)
            prev = stamp
            yield stamp, symbol, row
    if settlements or prev < start or end-prev > item["maxGapMs"]:
        raise ValueError("Missing funding or end of tape")


def market(row):
    values = {k: decimal(row[k]) for k in (
        "last", "mark", "bid", "ask", "bidQty", "askQty", "tick", "step", "minQty", "maxQty",
        "minNotional", "fee", "maintenance", "liquidationFee", "slippageBps")}
    if (min(values.values()) < 0 or values["bid"] >= values["ask"]
            or min(values[k] for k in ("last", "mark", "bid", "tick", "step", "minQty", "maxQty")) <= 0
            or max(values[k] for k in ("fee", "maintenance", "liquidationFee")) >= 1
            or not 0 < values["maintenance"] or values["slippageBps"] >= 10000
            or not 0 <= row["ms"] - row["bookMs"] <= 1000):
        raise ValueError("Missing, stale or invalid destination data")
    return values


def fill(m, sign):
    tick = m["tick"]
    best = m["ask" if sign > 0 else "bid"]
    raw = best * (1 + sign*m["slippageBps"]/10000)
    return (raw/tick).to_integral_value(rounding=ROUND_UP if sign > 0 else ROUND_DOWN)*tick


def simulate(snapshot, research, limits, strategies, events, ticks):
    """Merge tapes by exchange clock. Settle and reduce before allocating new margin."""
    initial = cash = peak = decimal(snapshot["budget"])
    slot = decimal(snapshot["perSlot"])
    if initial != slot * snapshot["slots"] or slot <= 0:
        raise ValueError("Inconsistent slot budget")
    profile = research["exitPolicy"]
    if len({s["strategy_id"] for s in strategies}) != len(strategies):
        raise ValueError("Duplicate variant")
    ordered = sorted(strategies, key=lambda s: (-Fraction(s["net_gains_usdt"])/Fraction(s["net_losses_usdt"]),
                                                 s["strategy_id"]))
    ranks = {s["strategy_id"]:i for i,s in enumerate(ordered)}
    members = {s["strategy_id"]:dict(symbol=s["symbol"], decisions=[], fills=[], referenceTrades=s.get("trades"))
               for s in ordered}
    signals = defaultdict(list)
    gaps = set()
    for symbol, observations in events.items():
        variants = [s for s in ordered if s["symbol"] == symbol]
        seen = {}
        for event in observations:
            stamp = event["closeMs"]
            if event["side"] not in contract.SIDES or type(stamp) is not int:
                raise ValueError("Invalid side or close")
            if stamp in seen and seen[stamp] != event["side"]:
                raise ValueError("Conflicting signal")
            for i, strategy in enumerate(variants):
                key = strategy["strategy_id"]
                reason = "duplicate" if stamp in seen else "lower_rank" if i else None
                if reason:
                    members[key]["decisions"].append(dict(bar=stamp, reason=reason))
                else:
                    signals[symbol].append((stamp, strategy, event))
            seen[stamp] = event["side"]
    for seq in signals.values():
        seq.sort(key=lambda r:r[0], reverse=True)

    dd = ZERO
    positions, marks, pending = {}, {}, {}
    curves = {k:[initial, initial, ZERO] for k in members}
    closed = []
    peak_slots = 0
    prior = -1
    for now, batch in groupby(ticks, key=lambda t:t[0]):
        if now <= prior:
            raise ValueError("Invalid market ordering")
        prior = now
        touched = set()
        prices = {}
        candidates = []
        for _, symbol, row in batch:
            if symbol in prices or row["ms"] != now:
                raise ValueError("Duplicate market observation")
            m = market(row)
            prices[symbol] = (m, row)
            marks[symbol] = m["mark"]
            pos = positions.get(symbol)
            if pos:
                q = pos["qty"]
                if "funding" in row:
                    paid = -q*m["mark"]*decimal(row["funding"])
                    cash += paid
                    pos["funding"] += paid
                # Isolated linear maintenance at the effective recorded tier.
                liquidated = (pos["margin"] + pos["funding"] + q*(m["mark"]-pos["entry"])
                              <= abs(q)*m["mark"]*m["maintenance"])
                tp = pos["roi"]
                hit = tp and exit_policy.touched(tp, m[tp["triggerPrice"]])
                due = now >= pos["due"]
                if liquidated or hit or due or pos.get("closing"):
                    if not pos.get("closing") or liquidated:
                        pos["closing"] = "liquidation" if liquidated else "time" if due else "take_profit"
                    px = fill(m, -q)
                    capacity = m["bidQty" if q > 0 else "askQty"]
                    out = min(abs(q), capacity)
                    if out < abs(q):
                        gaps.add("insufficient_exit_depth")
                    if out:
                        signed = out if q > 0 else -out
                        fee = out*px*(m["fee"] + (m["liquidationFee"] if liquidated else 0))
                        net = signed*(px-pos["entry"])-fee
                        cash += net
                        pos["proceeds"] += net
                        pos["legs"].append(dict(ms=now, qty=str(out), price=str(px), fee=str(fee)))
                        pos["qty"] -= signed
                        pos["margin"] *= abs(pos["qty"]/q)
                        if not pos["qty"]:
                            final = pos["proceeds"] + pos["funding"] - pos["fee"]
                            key = pos["key"]
                            closed.append(final)
                            touched.add(key)
                            curves[key][0] += final
                            members[key]["fills"].append(dict(signal=pos["signal"], entryMs=pos["at"],
                                entry=str(pos["entry"]), signedQuantity=str(pos["original"]), exitMs=now,
                                exitReason=pos["closing"], entryFee=str(pos["fee"]), funding=str(pos["funding"]),
                                legs=pos["legs"], net=str(final), target=pos["roi"]))
                            del positions[symbol]
            queue = signals[symbol]
            while queue and queue[-1][0] <= now:
                bar, strategy, event = queue.pop()
                key = strategy["strategy_id"]
                record = dict(bar=bar, reason="pending")
                members[key]["decisions"].append(record)
                if symbol in positions or symbol in pending:
                    record["reason"] = "occupied"
                else:
                    pending[symbol] = (bar, strategy, event, record)
            if symbol in pending:
                candidates.append((ranks[pending[symbol][1]["strategy_id"]], symbol))
        for _, symbol in sorted(candidates):
            bar, strategy, event, record = pending[symbol]
            m, row = prices[symbol]
            if now > bar + snapshot["window"]*1000 or now >= event.get("expiresMs", 2**63):
                record.update(reason="expired", at=now)
                del pending[symbol]
                continue
            if now < event.get("availableMs", bar):
                continue
            side = event["side"]
            lev = decimal(snapshot["contracts"][symbol]["leverage"][side])
            sign = 1 if side == "long" else -1
            best = m["ask" if sign == 1 else "bid"]
            px = fill(m, sign)
            spread = (m["ask"]-m["bid"])*20000/(m["ask"]+m["bid"])
            slip = decimal(limits["maxSlippageBps"])/10000
            cap = max(best*(1+slip) if sign > 0 else best, m["bid"]*(1+slip))
            step = m["step"]
            qty = (min(slot/(1/lev+2*m["fee"])/cap, m["maxQty"])//step)*step
            free = cash - sum(p["margin"] + abs(p["qty"])*p["entry"]*p["rate"] for p in positions.values())
            refusal = None
            if lev > decimal(limits["maxLeverage"]):
                refusal = "leverage_ceiling"
            elif len(positions) >= snapshot["slots"]:
                refusal = "slots"
            elif free < slot:
                refusal = "margin"
            elif qty < m["minQty"] or qty*px < m["minNotional"]:
                refusal = "lot"
            elif spread > decimal(snapshot["spread"]):
                refusal = "spread"
            elif abs(px-best) > best*slip or m["askQty" if sign > 0 else "bidQty"] < qty:
                refusal = "depth"
            record.update(at=now, spreadBps=str(spread), side=side, leverage=str(lev))
            if refusal:
                record.setdefault("refusals", []).append(dict(ms=now, reason=refusal))
            if "leverage" in row:
                observed = row["leverage"][side]
                if not 0 < row["leverageMs"] <= now or decimal(observed) != lev:
                    refusal = "historical_leverage_divergence"
                    gaps.add(refusal)
                record["historicalLeverage"] = str(observed)
            if refusal:
                record["reason"] = refusal
                if refusal not in ("spread", "depth"):
                    del pending[symbol]
                continue
            if "filledQty" in row:
                partial = decimal(row["filledQty"])
                if not 0 < partial <= qty or partial % step:
                    raise ValueError("Invalid fill")
                record["partial"] = partial < qty
                qty = partial
            key = strategy["strategy_id"]
            hold = strategy["hold_bars"]
            terms = exit_policy.select(profile, hold, key)
            if terms and not terms["timeExit"]["enabled"]:
                raise ValueError("Timed replay requires a deadline")
            fee = qty*px*m["fee"]
            roi = exit_policy.target(terms, side, px, qty, lev, m["tick"]) if terms else None
            if roi:
                comparator = exit_policy.historical(terms, profile["history"], symbol, side, px, qty, 1, m["tick"])
                if comparator["targetPrice"] != roi["targetPrice"]:
                    raise ValueError("Different target distance")
            positions[symbol] = dict(key=key, signal=bar, at=now, qty=sign*qty, original=sign*qty, entry=px,
                margin=qty*px/lev, roi=roi, due=bar+hold*BAR, fee=fee, rate=m["fee"], funding=ZERO,
                proceeds=ZERO, legs=[])
            peak_slots = max(peak_slots, len(positions))
            cash -= fee
            record["reason"] = "filled"
            del pending[symbol]
        marked = cash
        unrealized = {}
        for symbol, pos in positions.items():
            move = pos["qty"]*(marks[symbol]-pos["entry"])
            marked += move
            unrealized[pos["key"]] = move + pos["proceeds"] + pos["funding"] - pos["fee"]
        peak = max(peak, marked)
        dd = max(dd, (peak-marked)*100/peak)
        for key in unrealized.keys() | touched:
            curve = curves[key]
            equity = curve[0] + unrealized.get(key, ZERO)
            curve[1] = max(curve[1], equity)
            curve[2] = max(curve[2], (curve[1]-equity)*100/curve[1])
    if positions or pending or any(signals.values()):
        gaps.add("incomplete_window")
    if not closed:
        gaps.add("no_completed_executions")
    for key, member in members.items():
        pnls = [decimal(t["net"]) for t in member["fills"]]
        member["refusals"] = dict(Counter(d["reason"] for d in member["decisions"] if d["reason"] != "filled"))
        member.update(stats(pnls, curves[key][2], research.get("whatIf"), not gaps))
        member["tradeCountDelta"] = len(pnls)-member["referenceTrades"] if type(member["referenceTrades"]) is int else None
    return dict(status="inconclusive" if gaps else "verified", gaps=sorted(gaps), members=members,
                leverageBasis="current_snapshot_counterfactual", portfolio=dict(
                    **stats(closed, dd), initial=str(initial), cash=str(cash), peakSlots=peak_slots,
                    openPositions=len(positions)))


def publish(root, folder, report, snapshot):
    from market import load, save
    profile = report["profile"]["research_profile"]
    approved = report["approved"]
    summary = dict(engine=contract.CAPABILITY, reference=contract.pointer(profile["exitPolicy"]),
                   profileHash=exit_policy.revision(profile), status="pending", gaps=[],
                   individualPass=len(approved))
    report["approved"] = []
    report["approved_count"] = 0
    if report["status"] == "completed" and not report["unavailable"] and not report["failed"]:
        try:
            doc = contract.check_market(root, snapshot)
            directory = contract.market_dir(root, snapshot)
            start, end = contract.interval(snapshot)
            events, tapes = {}, []
            eligible = [s for s in approved if s["symbol"] in snapshot["contracts"]]
            for symbol in sorted({s["symbol"] for s in eligible}):
                evidence = load(folder / "evidence" / (symbol + ".json.gz"))
                if (evidence["campaign_id"] != report["campaign_id"]
                        or (evidence["oos_first_bar_ms"], evidence["end_exclusive_ms"]) != (start, end)):
                    raise ValueError("Mismatched signal provenance")
                events[symbol] = [dict(closeMs=e["open_ms"]+BAR, side=e["side"],
                    expiresMs=e["valid_until_ms"], availableMs=e["available_at_ms"])
                    for e in evidence["decisions"] if e[snapshot["predicate"]] and start <= e["open_ms"] < end-BAR]
                tapes.append(stream(directory / (symbol + ".jsonl.gz"), symbol, start, end, doc["symbols"][symbol]))
            if any(s["hold_bars"] not in snapshot["timers"] for s in eligible):
                raise ValueError("Unconfirmed timer")
            result = simulate(snapshot, profile, report["profile"]["execution_policy"]["limits"],
                              eligible, events, heapq.merge(*tapes))
            summary["members"] = [
                dict(strategy=key, symbol=m["symbol"], trades=m["trades"], net=m["net"], profitFactor=m["profitFactor"],
                     maxDrawdownPct=m["maxDrawdownPct"], refusals=m["refusals"], tradeCountDelta=m["tradeCountDelta"],
                     whatIf=[dict(status=t["status"], profitFactor=t["profitFactor"])
                             for t in m.get("whatIf", {}).get("tests", [])])
                for key, m in result["members"].items()]
            summary.update(status=result["status"], gaps=result["gaps"], portfolio=result["portfolio"],
                           approvedHash=exit_policy.revision(sorted(s["strategy_id"] for s in eligible)),
                           evidenceHash=exit_policy.revision(result))
            save(folder / "execution-replay.json.gz", dict(campaign=report["campaign_id"], **result))
            if contract.certified(summary, profile, eligible):
                report.update(approved=eligible, approved_count=len(eligible))
        except (ValueError, TypeError, IndexError, KeyError, ArithmeticError, OSError, EOFError):
            summary.update(status="inconclusive", gaps=["missing_or_invalid_execution_data"])
    elif report["status"].startswith("completed"):
        summary.update(status="inconclusive", gaps=["incomplete_factory"])
    report["destinationReplay"] = summary
