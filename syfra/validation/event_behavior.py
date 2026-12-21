"""Compare economic footprints independently of parameter names and strategy IDs."""
from collections import Counter, defaultdict
from decimal import Decimal as D
from itertools import combinations

from .family_checks import records_for
from .opportunity import DAY, HOUR, normalize
from .sweep_archive import require


def economic_rows(rows):
    cash = defaultdict(D)
    for r in rows:
        hours = D(r["end"]-r["entry"])/HOUR
        amount = abs(D(str(r["quantity"]))*D(str(r["buy"])))
        cash["hours"] += hours
        cash["exposure"] += amount
        cash["exposureHours"] += hours*amount
        for k in ("turnover","reference","net"):
            cash[k] += D(str(r[k]))
    return normalize(len(rows),cash["reference"],cash["net"],cash["turnover"],
                     cash["exposure"],cash["hours"],cash["exposureHours"])


def jaccard(intersection, a, b):
    return intersection/(a+b-intersection) if a+b-intersection else None


def correlations(values):
    import numpy as np
    centered = values-values.mean(axis=1,keepdims=True)
    norm = np.linalg.norm(centered,axis=1)
    denom = np.outer(norm,norm)
    return np.divide(centered@centered.T,denom,out=np.full_like(denom,np.nan),where=denom>0)


def pairs(profiles, first, end, step, p):
    """Trade tuples are (entry, end, side, absolute entry notional, net)."""
    import numpy as np
    ids = sorted(profiles)
    n = len(ids)
    days = np.zeros((n,(end-first)//DAY))
    positions = np.zeros((n,(end-first)//step))
    timestamps, orders, fingerprints = [], [], []
    for i,key in enumerate(ids):
        signals, fills = profiles[key]
        timestamps.append(set(signals))
        orders.append({(t,side) for t,_,side,_,_ in fills})
        fingerprints.append(tuple(fills))
        prior = first
        for t,finish,side,nominal,net in fills:
            require(first<=prior<=t<finish<end and side in (-1,1) and t%step==finish%step==0
                    and nominal>0, "posição inválida no perfil")
            positions[i,(t-first)//step:(finish-first)//step] = side*nominal
            days[i,(finish-first)//DAY] += net
            prior = finish
    pnl, loss = correlations(days),correlations(np.minimum(days,0))
    active = (positions!=0).astype(float)
    direction = np.sign(positions)
    overlap, signed = active@active.T, direction@direction.T
    mass = np.abs(positions).sum(axis=1)
    for i,j in combinations(range(n),2):
        shared = len(orders[i]&orders[j])
        common = int(overlap[i,j])
        a,b = int(overlap[i,i]),int(overlap[j,j])
        entry = jaccard(shared,len(orders[i]),len(orders[j]))
        aligned = jaccard((common+int(signed[i,j]))//2,a,b)
        exact = bool(fingerprints[i] and fingerprints[i]==fingerprints[j])
        enough = min(len(orders[i]),len(orders[j])) >= p["minTrades"]
        similar = enough and min(entry or 0,aligned or 0)>=p["minOverlap"]
        denom = min(mass[i],mass[j])
        simultaneous = (float(np.minimum(abs(positions[i]),abs(positions[j])).sum()/denom) if denom else None)
        yield dict(left=ids[i],right=ids[j],trades=[len(orders[i]),len(orders[j])], shared=shared,
                   signals=jaccard(len(timestamps[i]&timestamps[j]),len(timestamps[i]),len(timestamps[j])),
                   entries=entry, positions=jaccard(common,a,b), sameSide=aligned,
                   simultaneousHours=common*step/HOUR, simultaneousExposure=simultaneous,
                   pnlCorrelation=float(pnl[i,j]) if np.isfinite(pnl[i,j]) else None,
                   lossCorrelation=float(loss[i,j]) if np.isfinite(loss[i,j]) else None,
                   exact=exact, redundant=bool(enough and (exact or similar)))


def fixed_profiles(triggers, ids, hold, step, mode):
    profiles = {}
    for k in ids:
        candidates = sorted((t,s) for t,s in triggers[k] if mode=="both" or s==(1 if mode=="long" else -1))
        counts = Counter(t for t,_ in candidates)
        orders, last = [], -1
        for t,side in candidates:
            outcome = triggers[k][t,side]
            if not outcome or t<=last or counts[t]>1:
                continue
            last = t+hold*step
            orders.append((t,last,side,outcome["exposure"],outcome["net"]))
        profiles[k]=(candidates,orders)
    return profiles


def legacy(part, ids, triggers, first, end, p, writers, stats):
    """Replay-free independent normalization of actual phase 3.5 fills."""
    asset = part["asset"]
    cards = list(records_for(part["artifacts"]["families"]))
    by_id = defaultdict(list)
    for r in records_for(part["artifacts"]["fills"]):
        if r["stage"]=="test":
            by_id[r["identity"],r["exit"],r["window"]].append(r)
    positive = Counter()
    for card in cards:
        key = card["identity"],card["exit"],card["window"]
        fills = by_id[key]
        require(len(fills)==card["result"]["trades"] and
                sum(D(r["net"]) for r in fills)==D(card["result"]["net"]), "livro anterior divergente")
        stats["cash"][card["family"]].extend(fills)
        stats["inactive"][card["family"]] += not fills
        positive[key[:2]] += int(D(card["result"]["net"])>0)
        writers["normalization"](dict(asset=asset,identity=key[0],exit=key[1],window=key[2],
                                       family=card["family"],**economic_rows(fills)))
    stats["persistence"].update(positive.values())
    for hold in sorted({row["exit"] for row in cards}):
        profiles = {}
        for k in ids:
            signals = [(t,s) for t,s in triggers[k] if s==1]
            fills = [r for w in p["windows"] for r in by_id[k,hold,w]]
            orders = [(r["entry"],r["end"],1,float(D(r["buy"])*D(r["quantity"])),float(r["net"]))
                      for r in fills]
            require(all((r["entry"],1) in triggers[k] for r in fills),"sinal anterior não reproduzido")
            profiles[k] = (signals,orders)
        for pair in pairs(profiles,first,end,900000,p):
            row = dict(asset=asset,minutes=15,mode="long",hold=hold,source="phase-3.5",**pair)
            writers["behavior"](row)
            stats["legacyPairs"] += 1
            stats["legacySimilar"] += int(pair["redundant"])
            if all(positive[k,hold]==len(p["windows"]) for k in (pair["left"],pair["right"])):
                stats["persistentPairs"].append(row)
