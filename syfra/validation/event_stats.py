"""Joint block randomization of an event panel. Calendar blocks, not each signal, are permuted."""
from collections import Counter, defaultdict
from math import fsum

from .opportunity import DAY,HOUR,normalize
from .sweep_archive import require


def mean(seq):
    return fsum(seq)/len(seq) if seq else None


def quantiles(seq):
    import numpy as np
    return [float(x) for x in np.quantile(seq,[.1,.5,.9])] if len(seq) else []


def calendar(p):
    import numpy as np
    blocks = p["days"]//p["blockDays"]
    require(p["days"]%p["blockDays"]==0 and blocks>1, "blocos inválidos")
    rng = np.random.default_rng(p["seed"])
    return np.array([[rng.permutation(blocks) for _ in range(p["draws"])] for _ in p["windows"]])


def peers(tape, t, side, horizon, contexts, p):
    block = p["blockDays"]*DAY
    source, offset = divmod(t-tape.start,block)
    times = [tape.start+i*block+offset for i in range(p["days"]//p["blockDays"])]
    values = [10000*side*(float(tape.prices[q+horizon*tape.step]/tape.prices[q])-1) for q in times]
    labels = contexts[t][0]
    strata = {}
    for axis,label in labels.items():
        if label is not None:
            matched = [v for q,v in zip(times,values) if q!=t and contexts[q][0][axis]==label]
            strata[axis,label] = mean(matched)
    return source, values, strata


class Effects:
    def __init__(self, p):
        import numpy as np
        n = p["days"]//p["blockDays"]
        self.blocks = np.zeros((len(p["windows"]),n,n))
        self.regimes = defaultdict(lambda:defaultdict(list))
        self.sums = Counter()
        self.windows = Counter()
        self.assets = Counter()
        self.by_asset = Counter()
        self.shape = defaultdict(list)
        self.order = Counter()

    def add(self, w, asset, duration, record, control, p):
        source, values, strata = control
        outcome = record["execution"]
        observed = record["reference"]["bps"]
        require(abs(observed-values[source])<1e-7, "controle fora do calendário")
        self.blocks[p["windows"].index(w),source] += values
        self.windows[w] += 1
        self.assets[asset] += 1
        self.by_asset[asset] += observed
        for key,value in strata.items():
            if value is not None:
                self.regimes[key][w].append((observed,observed-value))
        for k in ("reference","net","exposure","turnover","spread","slippage","rounding","fees","funding"):
            self.sums[k] += outcome[k]
        self.sums["hours"] += duration/HOUR
        self.sums["exposureHours"] += duration/HOUR*outcome["exposure"]
        for k in ("theoretical","reference","executable","mfe","mae","giveback","recovery"):
            self.shape[k].append(record[k]["bps"])
        for k in ("timeMfe","timeMae"):
            if record[k] is not None:
                self.shape[k].append(record[k][1]/HOUR)
        if record["efficiency"] is not None:
            self.shape["efficiency"].append(record["efficiency"])
            self.sums["gaveBack"] += record["efficiency"] <= 1-p["givebackShare"]
        self.order[record["order"]] += 1

    def finish(self,key,perms,p,write):
        import numpy as np
        family, minutes, mode, h = key
        base = dict(family=family,minutes=minutes,mode=mode,horizon=h)
        n = sum(self.windows.values())
        if not n:
            write(dict(**base,n=0,diagnosis="insufficient"))
            return dict(**base,n=0,diagnosis="insufficient")
        fold = []
        for i,w in enumerate(p["windows"]):
            count = self.windows[w]
            b = self.blocks[i]
            fold.append(dict(window=w,count=count,observed=float(b.trace()/count) if count else None,
                             lift=float((b.trace()-b.sum()/len(b))/count) if count else None))
        a = self.blocks
        draws = sum(b[np.arange(len(b)),perm].sum(axis=1) for b,perm in zip(a,perms))/n
        actual = mean(self.shape["reference"])
        expected = float(a.sum()/a.shape[1]/n)
        tail = (1+int((draws>=actual-1e-8).sum()))/(len(draws)+1)
        adjusted = min(1.,p["comparisons"]*tail)
        max_share = max(self.assets.values())/n
        mass = sum(map(abs,self.by_asset.values()))
        dominant = max(map(abs,self.by_asset.values()))/mass if mass else None
        valid = (len(self.assets)>=p["minimumAssets"] and max_share<=p["maxAssetShare"]
                 and sum(f["count"]>=p["minimumSignals"] for f in fold)>=p["minimumFolds"])
        signal = (valid and adjusted<p["familyAlpha"] and all(f["lift"] is not None
                  and f["lift"]>p["minimumLift"] and f["observed"]>0 for f in fold))
        regimes, candidates = [], []
        for (axis,label), series in sorted(self.regimes.items()):
            observations = [v for seq in series.values() for v in seq]
            by_fold = [dict(window=w,n=len(series[w]),lift=mean([v for _,v in series[w]]),
                            gross=mean([v for v,_ in series[w]])) for w in p["windows"]]
            recurring = all(f["n"]>=p["minimumRegimePairs"] and f["lift"]>0 and f["gross"]>0 for f in by_fold)
            if recurring:
                candidates.append(label)
            regimes.append(dict(axis=axis,label=label,n=len(observations),windows=by_fold,
                                lift=mean([v for _,v in observations]),gross=mean([v for v,_ in observations]),
                                descriptiveOnly=True))
        cash = self.sums
        ratios = normalize(n,cash["reference"],cash["net"],cash["turnover"],cash["exposure"],
                           cash["hours"],cash["exposureHours"])
        consumed = cash["reference"]>0>=cash["net"]
        lost_fraction = cash["gaveBack"]/len(self.shape["efficiency"]) if self.shape["efficiency"] else None
        diagnosis = "insufficient" if not valid else "possible" if signal else "undemonstrated"
        summary = dict(**base,n=n,reference=actual,control=expected,lift=actual-expected,
                       net=mean(self.shape["executable"]),adjusted=adjusted,diagnosis=diagnosis,
                       costs=consumed,regime=candidates if valid else [],giveback=lost_fraction,
                       mfe=mean(self.shape["mfe"]),mae=mean(self.shape["mae"]),
                       ambiguous=self.order["ambiguous"],assetShare=max_share)
        distribution = {k:quantiles(v) for k,v in self.shape.items()}
        write(dict(**summary,windows=fold,metrics=ratios,assets=dict(self.assets),assetConcentration=dominant,
                   regimes=regimes,quantiles=distribution,
                   execution={k:cash[k] for k in ("spread","slippage","rounding","fees","funding")},
                   order=dict(self.order),upper=tail,controlQuantiles=quantiles(draws)))
        # The UI reads just the compact report. Keep the full distributions in the sealed artifact.
        return dict(**summary,metrics=ratios,theoretical=mean(self.shape["theoretical"]),
                    medians={k:v[1] for k,v in distribution.items() if v and k in
                             ("timeMfe","timeMae","efficiency","recovery","giveback")},
                    windowLifts=[f["lift"] for f in fold])
