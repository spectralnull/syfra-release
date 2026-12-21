"""OOS aggregation. All paired resampling is on whole UTC days, never individual trades."""

import csv
from collections import Counter, defaultdict
from decimal import Decimal as D
from functools import lru_cache

import numpy as np

from research.sweep_validation.common import (
    DAY,
    EXITS,
    FLOORS,
    RESULTS as OUT,
    ROUNDS,
    VERSIONS,
    digest,
    instruments,
    load,
    save,
    table,
    utc,
    window,
)

SEL = OUT / "selection"
WAL = OUT / "wallet"
DEST = OUT / "report"
BANDS = ("below_075", "at_least_075", "no_competing_extreme", "insufficient_history")
DRAWS = 10000
BOOT_SEED = 2026121305


def csv_rows(path):
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


@lru_cache(None)
def indices(rounds, block):
    # Keep block boundaries within each of the independent 30-day tests.
    rng = np.random.default_rng(BOOT_SEED + block)
    first = rng.integers(0, 30, (DRAWS, rounds, (30 + block - 1) // block))
    days = (first[:, :, :, None] + np.arange(block)) % 30
    return days.reshape(DRAWS, rounds, -1)[:, :, :30] + 30 * np.arange(rounds)[None, :, None]


def paired(name, round_, left, right, block=5):
    a, b = np.array(left, dtype=float), np.array(right, dtype=float)
    if a.shape != b.shape or len(a) not in (30, 90):
        raise ValueError("unpaired days")
    diff = a - b
    sample = diff[indices(len(diff) // 30, block)].mean(axis=(1, 2))
    return dict(
        round=round_,
        contrast=name,
        days=len(a),
        block=block,
        draws=DRAWS,
        delta=diff.sum(),
        per_day=diff.mean(),
        low=np.quantile(sample, 0.025),
        high=np.quantile(sample, 0.975),
        days_positive=int((diff > 1e-12).sum()),
        days_negative=int((diff < -1e-12).sum()),
    )


def concentration(counts):
    total = sum(counts)
    if not total:
        return {"top5_share": None, "hhi": None}
    return {
        "top5_share": sum(sorted(counts, reverse=True)[:5]) / total,
        "hhi": sum((x / total) ** 2 for x in counts),
    }


def daily_stats(path):
    cumulative = np.cumsum(path)
    peaks = np.maximum.accumulate(np.maximum(cumulative, 0))
    return dict(
        net=cumulative[-1],
        daily=cumulative[-1] / len(path),
        dd_daily=max(peaks - cumulative),
        positive_days=sum(x > 0 for x in path),
    )


def independent(n, forward, rows, boot, observations):
    manifest = load(SEL / f"r{n}" / "frozen.json")
    for version in VERSIONS:
        ranking = manifest["rankings"][version]
        if set(x["id"] for x in ranking) != set(x["id"] for x in rows if x["version"] == version):
            raise ValueError("frozen selection differs from forward population")
        for floor in FLOORS:
            ids = {x["id"] for x in ranking if x["trades"] >= floor}
            for label in ("all", *EXITS):
                chosen = [x for x in rows if x["id"] in ids and (label == "all" or x["exit"] == label)]
                good = [x for x in chosen if x["complete"]]
                trades = sum(x["trades"] for x in good)
                volume = sum(float(x["volume"]) for x in good)
                daily = sum((np.asarray(x["daily"], float) for x in good), np.zeros(30))
                closed = sum(float(x["closed"]) for x in good)
                counts = Counter(x["symbol"] for x in chosen)
                summary = dict(
                    round=n,
                    version=version,
                    exit=label,
                    floor=floor,
                    candidates=len(chosen),
                    contracts=len(counts),
                    complete=len(good),
                    missing=len(chosen) - len(good),
                    profitable=sum(D(x["net"]) > 0 for x in good),
                    no_trades=sum(x["trades"] == 0 for x in good),
                    trades=trades,
                    open=sum(x["open"] for x in good),
                    closed=closed,
                    expectation=closed / trades if trades else None,
                    volume=volume,
                    funding=sum(float(x["funding"]) for x in good),
                    fees=sum(float(x["fees"]) for x in good),
                    exposure_pct=100 * sum(x["bars"] for x in good) / (len(good) * 2880) if good else None,
                    **concentration(list(counts.values())),
                )
                if good:
                    summary.update(daily_stats(daily))
                observations.append(summary)
                if floor == 0 and label == "all":
                    forward["independent_" + version] = daily
                    boot.append(paired("independent_" + version + "_vs_zero", n, daily, np.zeros(30)))


def band_summary(scenario, signals, closed):
    results = []
    for band in BANDS:
        trades = [D(x["net"]) for x in closed if x["band"] == band]
        ids = {e["id"] for e in signals if e["band"] == band}
        results.append(
            dict(
                scenario=scenario,
                band=band,
                signals=len(ids),
                trades=len(trades),
                closed=sum(trades, D(0)),
                expectation=sum(trades) / len(trades) if trades else None,
            )
        )
    return results


def conditional(round_id, days):
    summary = []
    for label in EXITS:
        # Sum the same seed index across rounds. Quantiles of sums differ from sums of quantiles.
        values = np.stack([days[k][label] for k in ([round_id] if round_id else ROUNDS)])
        totals = values.sum(axis=(0, 2))
        random = totals[1:]
        actual = totals[0]
        summary.append(
            dict(
                round=round_id or "all",
                exit=label,
                seeds=len(random),
                v6a=actual,
                q05=np.quantile(random, 0.05),
                median=np.median(random),
                q95=np.quantile(random, 0.95),
                mean=random.mean(),
                percentile=100
                * ((random < actual - 1e-9).sum() + 0.5 * np.isclose(random, actual, atol=1e-9, rtol=0).sum())
                / len(random),
            )
        )
    return summary


def main():
    boot, selection, financial, breakdown, bands, contributions = [], [], [], [], [], []
    activity, coverage = [], []
    all_daily = defaultdict(list)
    random_days = {}
    wallet_all = defaultdict(list)
    for n in ROUNDS:
        dest = DEST / f"r{n}"
        daily = {}
        train = csv_rows(SEL / f"r{n}" / "train.csv")
        for v in VERSIONS:
            for f in FLOORS:
                counts = Counter(x[f"floor_{f}"] for x in train if x["version"] == v)
                breakdown.append(dict(round=n, version=v, floor=f, received=sum(counts.values()), **counts))
        values = [load(SEL / "forward" / (s + ".json.gz"))["rounds"][str(n)] for s in instruments()]
        rows = [row for item in values for row in item["rows"]]
        table(
            dest / "forward.csv",
            ({k: v for k, v in x.items() if k not in ("executions", "daily")} for x in rows),
        )
        table(dest / "forward_coverage.csv", [i["coverage"] for i in values])
        for phase, path in [
            ("train", SEL / f"r{n}" / "training_coverage.csv"),
            ("test", dest / "forward_coverage.csv"),
        ]:
            cb = csv_rows(path)
            coverage.append(
                dict(
                    round=n,
                    phase=phase,
                    universe=len(cb),
                    usable=sum(r["status"] == "ok" for r in cb),
                    unlisted=sum("not_listed" in r["status"] for r in cb),
                    late=sum(r["late"] == "True" and r["first_ms"] != "" for r in cb),
                    gaps=sum("gap" in r["status"] for r in cb),
                    **{
                        k: sum(int(r[k]) for r in cb if r["status"] == "ok")
                        for k in ("bars", "candidates", "v6a", "veto", "missing_tick", "off_grid")
                    },
                )
            )
        events = [e for item in values for e in item["events"]]
        eligible = [e for e in events if e["a"]]
        catalogue = {(e["symbol"], e["t"]): e for e in eligible}
        table(dest / "events.csv", events)
        independent(n, daily, rows, boot, selection)
        for label in EXITS:
            executions = []
            selected = set()
            for x in rows:
                if x["version"] != "v6a" or x["exit"] != label or not x["complete"]:
                    continue
                selected.add(x["symbol"])
                for execution in x["executions"]:
                    if not execution["open"]:
                        ev = catalogue[x["symbol"], execution["t"]]
                        executions.append(dict(band=ev["band"], net=execution["pnl"]))
            bands.extend(
                dict(round=n, **r)
                for r in band_summary(
                    "selected_" + label, [e for e in eligible if e["symbol"] in selected], executions
                )
            )
        for file in sorted((WAL / f"r{n}").glob("*.json.gz")):
            key = file.name.split(".")[0]
            case = load(file)
            summary = case["summary"]
            if summary["frozen_sha256"] != digest(SEL / f"r{n}" / "frozen.json"):
                raise ValueError("changed selection")
            financial.append(summary)
            wallet_all[key].append(case)
            series = np.asarray(case["daily"], float)
            daily[key] = series
            boot.append(paired(key + "_vs_zero", n, series, np.zeros(30)))
            contrib = case["contribution"]
            for i, (s, net) in enumerate(sorted(contrib.items(), key=lambda x: -abs(D(x[1]))), 1):
                contributions.append(dict(round=n, case=key, symbol=s, net=net, absolute_rank=i))
            for group in ("closed", "opened", "attempts", "ignored", "failures", "policy_differences"):
                for r in case[group]:
                    activity.append(dict(round=n, case=key, type=group, **r))
            if summary["version"] == "v6a" and summary["sizing"] == "fixed" and summary["clock"] == "ideal":
                symbols = {row["symbol"] for row in rows if row["version"] == "v6a"}
                bands.extend(
                    dict(round=n, **r)
                    for r in band_summary(
                        key, [e for e in eligible if e["symbol"] in symbols], case["closed"]
                    )
                )
        random_days[n] = {}
        for label in EXITS:
            draws = np.load(OUT / "control" / f"r{n}" / (label + "-daily.npy"), allow_pickle=False)
            random_days[n][label] = draws
            key = "veto_random_" + label
            daily[key] = draws[0] - draws[1:].mean(axis=0)
            boot.append(paired(key, n, daily[key], np.zeros(30)))
        if n == 3:
            for policy in ("v6a-PF", "v6a-3R"):
                key = policy + "_receipt_delay"
                daily[key] = daily[policy + "-observed-fixed"] - daily[policy + "-matched-fixed"]
                boot.append(paired(key, n, daily[key], np.zeros(30)))
        for mode in ["ideal-fixed", "ideal-slots"] + (["observed-fixed", "matched-fixed"] if n == 3 else []):
            key = "v6a-3R_vs_v6a-PF_" + mode
            daily[key] = daily["v6a-3R-" + mode] - daily["v6a-PF-" + mode]
            boot.append(paired(key, n, daily[key], np.zeros(30)))
        for key, x in daily.items():
            all_daily[key].extend(x)
        table(
            dest / "daily.csv",
            (
                dict(day=utc(window(n)[1] + i * DAY)[:10], **{k: v[i] for k, v in daily.items()})
                for i in range(30)
            ),
        )
    for key, series in all_daily.items():
        if len(series) != 90:
            continue
        for block in (3, 5, 10):
            boot.append(paired(key, "all", series, np.zeros(90), block))
    combined = []
    for key, cases in wallet_all.items():
        if len(cases) != 3:
            continue
        summaries = [c["summary"] for c in cases]
        totals = {
            k: sum(float(s.get(k, 0)) for s in summaries)
            for k in (
                "trades",
                "open",
                "closed",
                "open_net",
                "fees",
                "funding",
                "volume",
                "admitted",
                "conflicts",
                "changed",
                "changed_exit",
                "position_limit_reached",
                "insufficient_funds",
                "quantity_below_minimum",
                "issues",
            )
        }
        paths = [np.diff(np.array([c["summary"]["initial"], *c["equity"]], float)) for c in cases]
        curve = np.cumsum(np.concatenate(paths))
        dd = max(np.maximum.accumulate(np.maximum(0, curve)) - curve)
        net = curve[-1]
        if not np.isclose(net, sum(all_daily[key]), atol=1e-9):
            raise ValueError("inconsistent days")
        combined.append(
            dict(
                case=key,
                net=net,
                daily=net / 90,
                drawdown=dd,
                expectation=totals["closed"] / totals["trades"] if totals["trades"] else None,
                average_notional=np.mean([float(s["average_notional"]) for s in summaries]),
                slot_occupancy_pct=np.mean([float(s["slot_occupancy_pct"]) for s in summaries]),
                **totals,
            )
        )
    conditional_totals = [r for n in (*ROUNDS, 0) for r in conditional(n, random_days)]
    for name, records in [
        ("control", conditional_totals),
        ("selection", selection),
        ("coverage", coverage),
        ("screens", breakdown),
        ("memory", bands),
        ("wallets", financial),
        ("consolidated", combined),
        ("bootstrap", boot),
        ("audit_trail", activity),
        ("contributions", contributions),
    ]:
        table(DEST / (name + ".csv"), records)
    save(
        DEST / "sampling.json",
        dict(
            method="paired circular moving blocks within 30-day evaluations",
            draws=DRAWS,
            seed=BOOT_SEED,
            block=5,
            sensitivity=[3, 10],
            quantiles=[0.025, 0.975],
        ),
    )


if __name__ == "__main__":
    main()
