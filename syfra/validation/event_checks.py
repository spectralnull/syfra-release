"""Phase 4 producer and economic reader. Only the archived exploratory cuts are permitted."""
from collections import Counter, defaultdict
from contextlib import ExitStack, redirect_stdout
from importlib.metadata import version
import sys

from .core import Check, register
from .event_behavior import economic_rows, fixed_profiles, legacy, pairs
from .event_market import END, MINUTE, STEP, Tape, catalog, minute_paths, native_extremes, signals
from .event_stats import Effects, calendar, peers
from .experiment import Unsupported
from .family_checks import asset, records_for
from .family_sources import external
from .history_checks import writer
from .opportunity import DAY, context, first_executable, observe
from .sources import digest, read_json
from .sweep_archive import MANIFEST, index, market, millis, read, require

ASSETS = ("ADAUSDT","DOGEUSDT","XRPUSDT","LINKUSDT","WETUSDT")
RECEIPT = "1012b84702019f48f89a9b9bf206dc081751879f80de25f5cbee720c5b631da9"
PROTOCOL = "61c88ce8fdfebeccdb3f1df3d1cf75286bc67d0980305f19853e0d3fc7c2aa8b"
FILES = ("behavior","normalization","hypotheses","attempts","exposures",
         *("paths-"+s.lower() for s in ASSETS))


def protocol(change):
    p = change["protocol"]
    common = dict(destination="archived-paper",data=RECEIPT)
    if (change["kind"]!="snapshot" or digest(p)!=PROTOCOL or p["endExclusive"]!=END or
            p["assets"]!=list(ASSETS) or p["phase"]!="exploration" or p["confirmation"]!="reserved" or
            change["base"]!={"opportunity-lab":dict(**common,version="days.v1",compiled={"selector":"block-control"})} or
            change["candidate"]!={"opportunity-lab":dict(**common,version="paths.v1",compiled={"selector":"all-signals"})}):
        raise Unsupported("protocolo incompatível ou confirmação já reservada")
    return p


def inspect_fold(tape, pool, p, sym, window, minutes, events, triggers, stats, groups, write):
    fired = signals(pool,tape.bars,tape.start,tape.end,minutes,events)
    indicators = p["regime"]
    prior = max(indicators["trendBars"],indicators["volBars"]*2,indicators["liquidityBars"])+1
    contexts = {}
    for i,t in enumerate(tape.opens,p["warmup"]):
        contexts[t] = context(tape.bars[i-prior:i],t,indicators)
    for (available,side), families in sorted(fired.items()):
        t = first_executable(tape.opens,available)
        require(t==available,"abertura indisponível no piloto")
        regime,sigma = contexts[t]
        interior = t < tape.start + p["days"]*DAY
        stats["uniqueEvents"] += 1
        stats["rawSignals"] += sum(map(len,families.values()))
        stats["outside"] += int(not interior)
        paths = {}
        for h in p["horizons"]:
            end = t+h*tape.step
            if end>=tape.end:
                require(not interior,"horizonte insuficiente dentro da amostra comum")
                stats["censored"] += 1
                paths[h] = None
                continue
            bars = tape.parts[tape.offset[t]:tape.offset[end]]
            record = observe(bars,tape.before[t],tape.before[end],float(tape.prices[end]),side,
                             sigma,None,tape.execute(t,end,side),native_extremes)
            paths[h] = record
            stats["complete"] += 1
            stats["ambiguous"] += int(record["order"]=="ambiguous")
            stats["minuteRefined"] += int(len(bars)>h*tape.step//STEP)
            if interior:
                control = peers(tape,t,side,h,contexts,p)
                for family in families:
                    for mode in (("long" if side==1 else "short"),"both"):
                        groups[family,minutes,mode,h].add(window,sym,h*tape.step,record,control,p)
        fixed = paths[p["behaviorHorizon"]]
        for keys in families.values():
            for k in keys:
                triggers[k][t,side] = fixed["execution"] if fixed else None
        write(dict(asset=sym,minutes=minutes,window=window,side=side,available=available,entry=t,
                   families=families,regimes=regime,sigma=sigma,theoreticalPrice=tape.before[t],
                   referencePrice=float(tape.prices[t]),common=interior,paths=paths))


def experiment(p, writers):
    require(version("mm-engine")==p["engine"],"versão do motor divergente")
    receipt = read_json(asset(RECEIPT,True))
    require(digest(receipt)==RECEIPT and all(part["locks"] for part in receipt["parts"]),
            "universo de origem divergente")
    prior = {r["asset"]:r for r in receipt["parts"]}
    proposals = list(records_for(receipt["parts"][0]["artifacts"]["proposals"]))
    old = {row["identity"]:row for row in proposals if row["status"]=="ready"}
    pool = catalog(proposals,p)
    for r in proposals:
        writers["attempts"](dict(**r,availableFrames=[15] if r.get("family")=="structure" else p["frames"]))
    hashes = index(read(MANIFEST,p["source"]),"file")
    def fetch(path):
        return read(path,hashes[path]["sha256"])
    markets = index(fetch("audit/market.csv"),"symbol")
    specs = index(fetch("audit/contract_specs.csv"),"symbol")
    windows = []
    for n in p["windows"]:
        frozen = fetch(f"selection/r{n}/frozen.json")
        start,end = millis(frozen["cut"]),millis(frozen["end_exclusive"])
        require(start+p["days"]*DAY+max(p["horizons"])*max(p["frames"])*MINUTE<=end<=END
                and frozen["round"]==n and (not windows or start==windows[-1][2]),"cortes incompatíveis")
        windows.append((n,start,end,frozen["terms"],fetch(f"report/r{n}/events.csv")))
    stats, behavior = Counter(),dict(cash=defaultdict(list),inactive=Counter(),persistence=Counter(),
                                     legacyPairs=0,legacySimilar=0,persistentPairs=[])
    groups = {(family,f,m,h):Effects(p) for f in p["frames"] for m in p["modes"] for h in p["horizons"]
              for family in sorted({r["family"] for r in pool.values() if f==15 or r["family"]!="structure"})}
    require(len(groups)==p["comparisons"],"comparações omitidas")
    first,last = windows[0][1],windows[-1][2]
    for sym in p["assets"]:
        require(not int(specs[sym]["changes"]) and not specs[sym]["unresolved"],"grade incompatível")
        raw = read("market/"+sym+".json.gz",markets[sym]["sha256"])
        data = market(raw,specs[sym])
        finer = minute_paths(sym,hashes,raw["last"])
        stats["minuteBlocks"] += len(finer)
        for minutes in p["frames"]:
            active = sorted(k for k,r in pool.items() if minutes==15 or r["family"]!="structure")
            triggers = defaultdict(dict)
            for w,cut,end,profile,events in windows:
                tape = Tape(data,minutes,cut,end,finer,profile,p)
                external_events = external((dict(open=int(r["t"]),known=int(r["t"])+STEP,
                                                 side=1 if r["side"]=="long" else -1)
                                            for r in events if r["symbol"]==sym and r["a"]=="True"
                                            and r["valid"]=="True"),cut,end,STEP)
                inspect_fold(tape,pool,p,sym,w,minutes,external_events,triggers,stats,groups,
                             writers["paths-"+sym.lower()])
            if minutes==15 and sym in prior:
                require(prior[sym]["market"]==markets[sym]["sha256"],"mercado alterado")
                legacy(prior[sym],old,triggers,first,last,p,writers,behavior)
            for mode in p["modes"]:
                profiles = fixed_profiles(triggers,active,p["behaviorHorizon"],minutes*MINUTE,mode)
                for k,(_,orders) in profiles.items():
                    writers["exposures"](dict(asset=sym,minutes=minutes,mode=mode,identity=k,orders=orders))
                for pair in pairs(profiles,first,last,minutes*MINUTE,p):
                    stats["pairs"] += 1
                    stats["similar"] += int(pair["redundant"])
                    stats["exact"] += int(pair["exact"])
                    writers["behavior"](dict(asset=sym,minutes=minutes,mode=mode,hold=p["behaviorHorizon"],
                                             source="phase-4",**pair))
    stats["attempts"],stats["rules"] = len(proposals),len(pool)
    stats["duplicate"] = len(proposals)-len(pool)
    stats["unavailable60"] = sum(row["family"]=="structure" for row in pool.values())
    original = {k:dict(**economic_rows(v),inactive=behavior["inactive"][k]) for k,v in behavior.pop("cash").items()}
    behavior.pop("inactive")
    behavior["persistence"] = [behavior["persistence"][n] for n in range(len(windows)+1)]
    perms = calendar(p)
    effects = [g.finish(k,perms,p,writers["hypotheses"]) for k,g in groups.items()]
    return dict(coverage=dict(stats),effects=effects,baseline=original,behavior=behavior,
                confirmation="reserved",recommended=[])


@register(Check("opportunity-paths",1,("event-study",),(),
                ("pair","protocol","motorPython","workerLedger","sweepArchive"),600,
                ("study","producer","studyProtocol"),axis="quantitative",direct=True,ttl=0,
                sources=("runtime","experiments"),artifacts=FILES))
def study(change,context):
    p = protocol(change)
    with ExitStack() as stack, redirect_stdout(sys.stderr):
        writers = {name:writer(stack,name) for name in FILES}
        results = experiment(p,writers)
    return dict(study=results,producer="AlgoMaker 0.0.219 · LAST · Paper",studyProtocol=p,
                limitation="Exploração retrospectiva. Abertura e custos simulados. Liquidez sem cobertura. "
                           "Eventos podem se sobrepor. Sem recomendação ou autorização financeira.")


@register(Check("opportunity-effect",1,("event-study",),(),("pair","protocol"),4,("outcome",),
                axis="economic",after=("opportunity-paths",),direct=True,ttl=0))
def effect(change,context):
    protocol(change)
    results = context["prior"]["opportunity-paths"]["study"]
    return dict(outcome="insufficient",recommended=[],confirmation="reserved",
                possible=sum(v["diagnosis"]=="possible" for v in results["effects"]),
                reason="Períodos já explorados. Nenhum efeito confirmado em dados inéditos.")
