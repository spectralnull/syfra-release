"""Paper-compatible fixed horizon adapter. Reprice matched calendars without modifying any worker."""
from decimal import Decimal as D
from functools import lru_cache

from .formation import DAY
from .sweep_archive import require

COLUMNS = ("reference", "spread", "slippage", "rounding", "fees", "funding", "net", "turnover")


def attribute(quantity, entry, exit_price, entry_fill, exit_fill, tick, slippage, fees, funding):
    """Attribute prices on the actual rounded quantity. Funding is a signed cash flow."""
    reference = quantity * (exit_price-entry)
    spread = abs(quantity)*2*tick
    slip = abs(quantity)*(entry + exit_price)*slippage
    traded = quantity*(exit_fill-entry_fill)
    rounding = reference-spread-slip-traded
    net = traded-fees+funding
    require(rounding >= 0 and fees >= 0 and reference-spread-slip-rounding-fees+funding == net,
            "decomposição divergente")
    return dict(reference=reference, spread=spread, slippage=slip, rounding=rounding,
                fees=fees, funding=funding, net=net, turnover=abs(quantity)*(entry_fill+exit_fill))


def totals(items):
    amount = {k: sum((r[k] for r in items), D(0)) for k in COLUMNS}
    gross, turnover = amount["reference"], amount["turnover"]
    cost = gross-amount["net"]
    return dict(**amount, trades=len(items), allInCost=cost,
                breakEvenBps=10000*gross/turnover if turnover and gross > 0 else None,
                maxFeeBps=10000*(amount["net"]+amount["fees"])/turnover if turnover and
                amount["net"]+amount["fees"] > 0 else None,
                netPerTrade=amount["net"]/len(items) if items else None)


def schedule(signals, start, end, step, hold, delay=0):
    """Admit after a closed bar, at most one position, always exit within its UTC day."""
    stamps = []
    previous = start-1
    for signal in signals:
        entry = signal + (1+delay)*step
        exit_time = entry + hold*step
        if (start <= signal and previous < entry and exit_time < end
                and signal//DAY == exit_time//DAY):
            stamps.append(entry)
            previous = exit_time
    return stamps


class Market:
    def __init__(self, data, start, end, profile, p):
        from ledger import FEE, SLIPPAGE
        from market import STEP

        self.step, self.start, self.end = STEP, start, end
        self.profile, self.spec = profile, data.spec
        self.capital, self.quote = D(str(p["capital"])), D(str(p["quote"]))
        require(profile["paperExecution"] == dict(entryMode="market", exitMode="market") and
                profile["initialCapitalUsdt"] == p["capital"] and profile["fixedQuoteUsdt"] == p["quote"]
                and p["feeBps"] == FEE*10000 and p["slippageBps"] == SLIPPAGE*10000
                and STEP == p["intervalMinutes"]*60000 and p["spreadTicks"] == 2
                and start % DAY == end % DAY == 0, "perfil de custo ou relógio divergente")
        self.prices, self.extrema, self.marks, self.rates = {}, {}, {}, {}
        self.accrual = {}
        accrued = D(0)
        for t in range(start, end, STEP):
            bar = tuple(map(D, data.raw["last"][str(t)]))
            mark = data.raw["mark"][str(t)]
            self.prices[t] = (bar[0], bar[3])
            self.extrema[t] = bar[1:3]
            self.marks[t] = (D(mark[0]), D(mark[3]))
            if str(t) in data.raw["funding"] or t % self.spec.interval == 0:
                self.rates[t] = D(data.raw["funding"][str(t)])
                accrued += D(mark[0])*self.rates[t]
            self.accrual[t] = accrued
        self.trade = lru_cache(maxsize=100000)(self._price)
        self.days = (end-start)//DAY

    def _price(self, entry, hold, quote):
        from ledger import FEE, SLIPPAGE, fill
        from paper_replay import quantity

        end = entry + hold*self.step
        a, b = self.prices[entry][0], self.prices[end][0]
        tick = self.spec.tick_size
        buy, sell = fill(a+tick, 1, tick), fill(b-tick, -1, tick)
        qty = quantity(self.capital, buy, self.profile["paperExecution"],
                       dict(self.profile, fixedQuoteUsdt=quote), self.spec)
        require(qty > 0 and sell > 0, "lote inviável no controle")
        # Entry follows settlement. The exit bar's settlement precedes liquidation.
        funding = -qty*(self.accrual[end]-self.accrual[entry])
        result = attribute(qty, a, b, buy, sell, tick, SLIPPAGE, qty*(buy+sell)*FEE, funding)
        return dict(**result, entry=entry, end=end, quantity=qty, buy=buy, sell=sell)

    def run(self, stamps, hold):
        from paper_replay import simulate_paper

        inputs = self.prices, self.marks, self.rates, self.spec.interval
        ledger = simulate_paper(inputs, self.extrema, {t-self.step: 1 for t in stamps}, self.spec,
                                self.start, self.end, profile=self.profile, hold=hold)
        require(ledger["ledger_complete"] and not ledger["position_at_last_mark"]
                and len(ledger["trade_ledger"]) == len(stamps), "calendário inviável no Paper")
        items = []
        for t, recorded in zip(stamps, ledger["trade_ledger"]):
            r = self.trade(t, hold, self.quote)
            require(recorded["entry_ms"] == t and recorded["exit_ms"] == r["end"]
                    and D(recorded["signed_quantity"]) == r["quantity"]
                    and D(recorded["entry"]) == r["buy"] and D(recorded["exit"]) == r["sell"]
                    and D(recorded["funding"]) == r["funding"] and D(recorded["net_usdt"]) == r["net"]
                    and D(recorded["entry_fee"])+D(recorded["exit_fee"]) == r["fees"],
                    "atribuição por execução diverge do worker")
            items.append(r)
        summary = totals(items)
        require(summary["net"] == D(ledger["final_equity"])-self.capital, "equity divergente")
        return ledger, summary, items

    def null(self, stamps, hold, permutations):
        """Calendar-conditional reference. A shared date permutation preserves cross-strategy dependence."""
        import numpy as np

        paths = np.zeros((self.days, self.days, 2))
        loss = D(0)
        for t in stamps:
            worst = D(0)
            source, offset = divmod(t-self.start, DAY)
            for target in range(self.days):
                item = self.trade(self.start + target*DAY + offset, hold, self.quote)
                worst = min(worst, item["net"])
                paths[source, target] += float(item["reference"]), float(item["net"])
            loss += worst
        # If individual worst losses are too conservative, check each calendar in target-day order.
        if self.capital + loss <= 2*self.quote:
            lows = np.zeros((self.days, self.days))
            running = np.zeros_like(lows)
            for t in stamps:
                source, offset = divmod(t-self.start, DAY)
                running[source] += [float(self.trade(self.start+d*DAY+offset, hold, self.quote)["net"])
                                    for d in range(self.days)]
                lows[source] = np.minimum(lows[source], running[source])
            source = np.argsort(permutations, axis=1)
            target = np.arange(self.days)
            cumulative = np.cumsum(running[source, target], axis=1)
            floor = cumulative - running[source, target] + lows[source, target]
            require(float(self.capital) + floor.min() > 2*float(self.quote), "capital insuficiente no controle")
        return paths[np.arange(self.days), permutations].sum(axis=1)
