"""Optional Paper/Shadow overlay on the verified native trade tape. No new entry events."""
from decimal import Decimal as D, ROUND_FLOOR, ROUND_CEILING
from .roi_terms import runtime


class Quotes(dict):
    """Keep the existing MARK dictionary contract and a separately timestamped LAST path."""
    def __init__(self, prices, last):
        super().__init__(prices)
        self.last = last


def shadow_terms(policy):
    other = dict(policy)
    if policy.get("shadowCapital"):
        other.update(capital=policy["shadowCapital"], sizing="proportional")
    if "shadowExitPolicy" in policy:
        other["exitPolicy"] = policy["shadowExitPolicy"]
    return other


def overlay(wallet):
    """Bind a scoped wallet only on explicit policy selection. Keep native exits as a safety cap."""
    policy = wallet.policy
    if not policy.get("exitPolicy"):
        return wallet
    api = runtime()
    if policy.get("exitSource") != api.SOURCE:
        raise ValueError("Revisão de saída da carteira incompatível.")
    config = policy["exitPolicy"]
    tick = wallet.tick

    def advance(at, batch, feed, now):
        if at <= wallet.cursor:
            return
        batch = list(batch)
        closing = {e["event"] for e in batch if e["kind"] == "close"}
        for key, pos in wallet.positions.items():
            if pos["event"] in closing or not pos.get("roi"):
                continue
            goal = pos["roi"]
            prices, _ = feed[pos["symbol"]]
            candle = getattr(prices, "last", {}).get(at)
            if candle is None or len(candle) < 4:
                raise ValueError("Falta LAST para a simulação do TP.")
            op, high, low, last = map(api.positive, candle[:4])
            if not low <= min(op, last) <= max(op, last) <= high:
                raise ValueError("LAST inválido para o TP.")
            mark = goal["triggerPrice"] == "mark"
            observed = prices[at] if mark else high if pos["side"] == "long" else low
            hit = api.touched(goal, observed)
            due = pos["roiDue"] is not None and at >= pos["roiDue"]
            if not (hit or due):
                continue
            # MARK has close samples only. Never use the earlier LAST range to fill a MARK trigger.
            px = last if mark or not hit else op if api.touched(goal, op) else D(goal["targetPrice"])
            step = D(goal["tickSize"])
            slip = D(str(policy["exitSlippageBps"]))/10000
            sell = pos["side"] == "long"
            units = px*(1-slip if sell else 1+slip)/step
            execution = units.to_integral_value(rounding=ROUND_FLOOR if sell else ROUND_CEILING)*step
            batch.append(dict(at=at, event=pos["event"], kind="close", key=key,
                              price=execution, reason="take_profit" if hit and not (due and mark) else "time",
                              execution="taker", roi=goal, confidence="modeled_15m_no_depth"))
        tick(at, batch, feed, now)
        for key, pos in wallet.positions.items():
            if "roi" in pos:
                continue
            member = wallet.members[key]
            terms = api.select(config, None, key)
            if not terms:
                continue
            instrument = wallet.terms[pos["symbol"]]
            pos["roi"] = api.target(terms, pos["side"], pos["entry"], pos["qty"], policy["leverage"],
                                    instrument["tick"], margin=pos["margin"], multiplier=instrument["multiplier"])
            bars = terms["timeExit"].get("bars")
            pos["roiDue"] = at + member["step"]*bars if bars else None
    wallet.tick = advance
    return wallet
