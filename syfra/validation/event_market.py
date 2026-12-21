"""Isolated adapter for the already explored archived Paper periods. No remote data access."""
from decimal import Decimal as D
import gzip
import hashlib
import json
from random import Random
import re

from .family_ledger import attribute
from .family_sources import compile_rule, native_entries
from .opportunity import Bar, combine, refine
from .sources import digest, unique
from .sweep_archive import ARCHIVE, require

MINUTE = 60000
STEP = 15*MINUTE
END = 1797120000000


def minute_allowed(file):
    return file.parent == ARCHIVE/"minutes" and re.fullmatch(r"index\.csv|[A-Za-z0-9_-]+-[0-9]{13}\.json\.gz",file.name)


def minute_paths(symbol, hashes, prices):
    import csv
    def fetch(name, checksum):
        file = ARCHIVE/"minutes"/name
        require(minute_allowed(file) and file.resolve()==file and file.stat().st_size < 1<<20,
                "arquivo intrabar inválido")
        raw = file.read_bytes()
        require(hashlib.sha256(raw).hexdigest()==checksum,"hash intrabar divergente")
        return raw
    paths = {}
    for r in csv.DictReader(fetch("index.csv",hashes["minutes/index.csv"]["sha256"]).decode().splitlines()):
        fields = r["event"].split(":")
        t = int(fields[4])+STEP
        if fields[2] != symbol or t >= END:
            continue
        raw = fetch(f"{symbol}-{t}.json.gz",r["sha256"])
        result = json.loads(gzip.decompress(raw), object_pairs_hook=unique)["response"]["result"]
        require(result["symbol"]==symbol and t not in paths, "intrabar duplicado ou divergente")
        finer = [Bar(int(b[0]),int(b[0])+MINUTE,*map(float,b[1:5])) for b in sorted(result["list"],key=lambda b:int(b[0]))]
        paths[t] = refine(Bar(t,t+STEP,*map(float,prices[str(t)])),finer)
    return paths


def catalog(proposals, p):
    """Preserve the full old attempt ledger and sample only the prespecified additional family."""
    from mm_engine.generator.vocabulary import DEFAULT_VOCAB, random_strategy
    extra = p["extra"]
    vocabulary = [v for v in DEFAULT_VOCAB if v.code==extra["code"]]
    require(len(proposals)==p["originalAttempts"] and len(vocabulary)==1, "orçamento ou vocabulário divergente")
    seen = {r.get("identity") for r in proposals}
    for i in range(extra["attempts"]):
        seed = digest([p["seed"],extra["family"],i])
        strategy = random_strategy(Random(seed),vocabulary,name="recovery",use_sl_tp=False,
                                   sizing_mode="fixed_quote",fixed_quote=p["quote"])
        spec = dict(code=extra["code"],period=strategy.indicators[0].params["period"],
                    level=extra["levels"][i%len(extra["levels"])])
        identity = digest(spec)
        proposals.append(dict(identity=identity, family=extra["family"],spec=spec,seed=seed,method="sample",
                              attempt=i+1,source="generator",status="duplicate" if identity in seen else "ready",
                              raw=strategy.model_dump(mode="json",exclude_none=True)))
        seen.add(identity)
    pool = {}
    for r in proposals:
        if r["status"] == "ready":
            require(digest(r["spec"]) == r["identity"], "identidade da regra divergente")
            pool.setdefault(r["identity"], r)
    return pool


def condition(spec, side):
    """Mirror the economic hypothesis, not the realized profit or the long timestamps."""
    from mm_engine.generator.vocabulary import CmpNode, ConstNode, RefNode
    rule = compile_rule(dict(spec,hold=8,quote=20))
    entry, code = rule.entry, spec["code"]
    if code=="CCI":
        # Re-entry after excess. The previous bar was outside and this one has returned.
        from mm_engine.generator.vocabulary import AndNode
        threshold = ConstNode(value=-side*spec["level"])
        def compare(shift, op):
            return CmpNode(op=op, left=RefNode(id="signal",output="value",shift=shift),right=threshold)
        nodes = [compare(1,"<" if side==1 else ">"),compare(0,">=" if side==1 else "<=")]
        rule.entry = AndNode(children=nodes)
    elif side == -1:
        if code in ("RSI","ROC"):
            entry.op = ">" if code=="RSI" else "<"
            entry.right.value = (100 if code=="RSI" else 0)-spec["level"]
        else:
            entry.op = "<"
            entry.right.right.value = 1-spec["level"]/10000
            if code in ("DONCHIAN","KELTNER"):
                entry.right.left.output = "lower"
    return rule


def signals(pool, bars, start, end, minutes, external_events):
    import pandas as pd
    frame = pd.DataFrame([(b.open,b.high,b.low,b.close) for b in bars],
                         columns=["open","high","low","close"],index=[b.start for b in bars])
    frame["timestamp"] = frame.index
    frame["datetime"] = pd.to_datetime(frame.index,unit="ms",utc=True)
    frame["volume"] = 0.  # Schema filler only. The frozen vocabulary uses prices alone.
    fired = {}
    for key, rule in pool.items():
        spec = rule["spec"]
        if spec["code"]=="V6A" and minutes!=15:
            continue
        for side in (1,-1):
            if spec["code"]=="V6A":
                times = []
                for t, sign in external_events.items():
                    if side!=sign:
                        continue
                    bar = frame.loc[t]
                    width = bar.high-bar.low
                    if width and 100*abs(bar.close-bar.open)>=spec["level"]*width:
                        times.append(t+STEP)
            else:
                ast = condition(spec,side)
                mask = native_entries(ast,frame)
                middle = len(frame)//2
                require((native_entries(ast,frame.iloc[:middle])==mask[:middle]).all(),
                        "sinal dependente do futuro")
                times = frame.index[mask] + minutes*MINUTE
            for t in times:
                if start <= t < end:
                    fired.setdefault((int(t),side),{}).setdefault(rule["family"],[]).append(key)
    return fired


class Tape:
    def __init__(self, data, minutes, start, end, finer, profile, p):
        from ledger import FEE, SLIPPAGE
        from paper_replay import quantity
        from ledger import fill
        self.step = minutes*MINUTE
        self.spec = data.spec
        self.start, self.end = start,end
        self.prices, self.accrued, self.fills = {}, {}, {}
        self.parts, self.offset = [], {}
        self.raw, self.bars = [], []
        tick = data.spec.tick_size
        total = D(0)
        require(self.step%STEP==0 and start < end <= END and not start%self.step and not end%self.step
                and p["feeBps"] == FEE*10000 and p["slippageBps"]==SLIPPAGE*10000 and p["spreadTicks"]==2
                and profile["initialCapitalUsdt"]==p["capital"] and profile["fixedQuoteUsdt"]==p["quote"]
                and profile["paperExecution"]=={"entryMode":"market","exitMode":"market"},
                "relógio, período ou condições divergentes")
        for t in range(start-p["warmup"]*self.step, end, STEP):
            row = data.raw["last"][str(t)]
            b = Bar(t,t+STEP,*map(float,row))
            self.raw.append(b)
            if t>=start:
                self.offset[t] = len(self.parts)
                self.parts.extend(finer.get(t,[b]))
                if str(t) in data.raw["funding"] or t%data.spec.interval==0:
                    total += D(data.raw["funding"][str(t)])*D(data.raw["mark"][str(t)][0])
                self.accrued[t]=total
                if t%self.step==0:
                    price = D(row[0])
                    self.prices[t]=price
                    for side in (1,-1):
                        executed = fill(price+side*tick,side,tick)
                        qty = quantity(D(p["capital"]),executed,profile["paperExecution"],profile,data.spec)
                        require(executed > 0 and qty > 0, "sem preço ou lote no universo pareado")
                        self.fills[t,side] = (executed,qty)
        size = self.step//STEP
        self.bars = [combine(self.raw[i:i+size]) for i in range(0,len(self.raw),size)]
        self.opens = sorted(self.prices)
        self.before = {b.end:b.close for b in self.bars}

    def execute(self,t,end,side):
        from ledger import FEE, SLIPPAGE
        entry,qty = self.fills[t,side]
        exit_price,_ = self.fills[end,-side]
        signed = side*qty
        funding = -signed*(self.accrued[end]-self.accrued[t])
        costs = attribute(signed,self.prices[t],self.prices[end],entry,exit_price,
                          self.spec.tick_size,SLIPPAGE,qty*(entry+exit_price)*FEE,funding)
        return {k:float(v) for k,v in dict(**costs,entryFill=entry,exitFill=exit_price,
                                           exposure=entry*qty,quantity=signed).items()}


def native_extremes(path, entry, side):
    import numpy as np
    from mm_engine.backtest.excursao import perfil_do_trade
    highs = np.fromiter((b.high for b in path),dtype=float)
    lows = np.fromiter((b.low for b in path),dtype=float)
    profile = perfil_do_trade(highs,lows,entry,side,0.)
    i,j = int(profile["barras_ate_melhor"]),int(profile["barras_ate_pior"])
    require(i == (highs.argmax() if side==1 else lows.argmin()) and
            j == (lows.argmin() if side==1 else highs.argmax()),"ordem de extremos nativa divergente")
    return i,j
