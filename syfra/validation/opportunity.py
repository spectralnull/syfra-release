"""Market-neutral event contract. Times are UTC milliseconds, intervals half open."""
from bisect import bisect_left
from dataclasses import dataclass
from math import isfinite, log, sqrt
from statistics import median, pstdev

from .sweep_archive import require

HOUR = 3600000
DAY = 24*HOUR


@dataclass(frozen=True, slots=True)
class Bar:
    start: int
    end: int
    open: float
    high: float
    low: float
    close: float
    liquidity: float | None = None

    def __post_init__(self):
        require(self.start < self.end and 0 < self.low <= min(self.open,self.close)
                <= max(self.open,self.close) <= self.high and isfinite(self.high), "barra inválida")


def combine(bars):
    require(bars and all(a.end == b.start for a,b in zip(bars,bars[1:])), "lacuna na trajetória")
    return Bar(bars[0].start, bars[-1].end, bars[0].open, max(b.high for b in bars),
               min(b.low for b in bars), bars[-1].close)


def refine(parent, children):
    if not children:
        return [parent]
    require(combine(children) == Bar(parent.start,parent.end,parent.open,parent.high,parent.low,parent.close),
            "resolução intrabar divergente")
    return children


def first_executable(opens, available, latency=0):
    """A decision between opening prints must wait for the next observed opening."""
    require(latency >= 0, "latência negativa")
    i = bisect_left(opens, available + latency)
    return opens[i] if i < len(opens) else None


def context(history, available, config, extra=None):
    """Compute features on a historical prefix alone. No forward slice is passed to extensions."""
    n, v, q = (config[k] for k in ("trendBars","volBars","liquidityBars"))
    require(n >= 2 and v >= 2 and q >= 2 and config["volRatio"] > 1 and
            config["liquidityRatio"] > 1 and config["trendZ"] > 0, "regime inválido")
    bars = tuple(b for b in history if b.end <= available)
    require(all(a.end == b.start for a,b in zip(bars,bars[1:])), "histórico descontínuo")
    changes = [log(b.close/a.close) for a,b in zip(bars,bars[1:])]
    regime = dict(trend=None, volatility=None, liquidity=None)
    sigma = None
    if len(changes) >= n:
        recent = changes[-n:]
        scale = sqrt(sum(x*x for x in recent))
        z = sum(recent)/scale if scale else 0
        regime["trend"] = "up" if z > config["trendZ"] else "down" if z < -config["trendZ"] else "flat"
    if len(changes) >= 2*v:
        before, now = pstdev(changes[-2*v:-v]), pstdev(changes[-v:])
        sigma = now or None
        ratio = config["volRatio"]
        regime["volatility"] = "expanding" if now > before*ratio else "contracting" if before > now*ratio else "steady"
    sizes = [b.liquidity for b in bars[-q-1:]]
    if len(sizes)==q+1 and all(x is not None and isfinite(x) and x >= 0 for x in sizes):
        ref, current, ratio = median(sizes[:-1]), sizes[-1], config["liquidityRatio"]
        if ref:
            regime["liquidity"] = "high" if current > ref*ratio else "low" if current*ratio < ref else "normal"
    for key, classifier in (extra or {}).items():
        require(key not in regime, "classificador duplicado")
        regime[key] = classifier(bars)
    return regime, sigma


def units(relative, price, sigma=None, risk=None):
    """Risk denotes a known price distance, never an ex-post drawdown."""
    require(price > 0 and (risk is None or risk > 0) and (sigma is None or sigma > 0), "escala inválida")
    return dict(pct=100*relative, bps=10000*relative,
                sigma=relative/sigma if sigma else None, risk=relative*price/risk if risk else None)


def excursion(path, entry, exit_open, side, native=None):
    """Only the opening print of the exit bar belongs to the path, never its subsequent range."""
    require(side in (-1,1) and entry > 0 and exit_open > 0 and path and
            all(a.end==b.start for a,b in zip(path,path[1:])), "trajetória inválida")
    start, end = path[0].start, path[-1].end
    up = [(b.high if side==1 else b.low) for b in path]
    down = [(b.low if side==1 else b.high) for b in path]
    if native is not None:
        i, j = native(path, entry, side)
    else:
        i = max(range(len(path)),key=lambda k:side*up[k])
        j = min(range(len(path)),key=lambda k:side*down[k])
    def extreme(index, value, sign):
        amount = side*(value-entry)
        final = side*(exit_open-entry)
        if sign*final > max(0, sign*amount):
            return final,(end-start,end-start)
        if sign*amount <= 0:
            return 0.,None
        bar = path[index]
        # Extremes at the first observed price have a point timestamp. Others are interval censored.
        return amount,(bar.start-start,(bar.start if value==bar.open else bar.end)-start)
    best, best_time = extreme(i, up[i], 1)
    worst, worst_time = extreme(j, down[j], -1)
    if best_time is None or worst_time is None:
        order = "one-sided"
    elif best_time[1] <= worst_time[0]:
        order = "favorable-first"
    elif worst_time[1] <= best_time[0]:
        order = "adverse-first"
    else:
        order = "ambiguous"
    move = side*(exit_open-entry)
    return dict(mfe=best/entry, mae=worst/entry, timeMfe=best_time, timeMae=worst_time, order=order,
                recovery=(move-worst)/entry, giveback=(best-move)/entry,
                efficiency=move/best if best > 0 else None)


def observe(path, theory_entry, theory_exit, exit_open, side, sigma, risk, execution, native=None):
    """Separate the signal-close counterfactual, the next tradable reference, and simulated fills."""
    entry = path[0].open
    require(theory_entry > 0 and theory_exit > 0, "preço teórico inválido")
    reference = side*(exit_open-entry)/entry
    shape = excursion(path,entry,exit_open,side,native)
    for k in ("mfe","mae","giveback","recovery"):
        shape[k] = units(shape[k],entry,sigma,risk)
    net = execution["net"]/execution["exposure"] if execution else None
    return dict(theoretical=units(side*(theory_exit-theory_entry)/theory_entry,theory_entry,sigma,risk),
                reference=units(reference,entry,sigma,risk),
                executable=units(net,execution["entryFill"],sigma,risk) if net is not None else None,
                execution=execution, **shape)


def normalize(count, gross, net, turnover, exposure, hours, capital_hours):
    """Ratios of sums, including inactive observations in the monetary total."""
    def ratio(x, base, factor=1):
        return float(x/base)*factor if base else None
    def measures(value):
        return dict(money=float(value), perTrade=ratio(value,count), turnoverBps=ratio(value,turnover,10000),
                    exposureBps=ratio(value,exposure,10000), perHour=ratio(value,hours),
                    exposureHourBps=ratio(value,capital_hours,10000))
    return dict(trades=count, turnover=float(turnover), exposure=float(exposure), hours=float(hours),
                exposureHours=float(capital_hours), gross=measures(gross), net=measures(net),
                costBps=ratio(gross-net,turnover,10000),
                breakEvenBps=ratio(gross,turnover,10000) if gross > 0 else None,
                marginBps=ratio(net,turnover,10000))
