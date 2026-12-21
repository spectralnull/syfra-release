"""Pin retained public history, views of instrument metadata and a disabled prospective Paper plan."""

import sys
from collections import Counter
from datetime import datetime, timezone
from importlib.metadata import version

from ops.control_state import ControlGate
from prepare_research import prepare
from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot

from research.sweep_validation.audit import runtime
from research.sweep_validation.collect import START, sources, validate
from research.sweep_validation.common import (
    DAY,
    END,
    HERE,
    OUT,
    RESULTS,
    PAPER,
    ROUNDS,
    STEP,
    WORKER,
    archive,
    digest,
    instruments,
    load,
    save,
    spec_for,
    table,
    timeline,
    utc,
    window,
)


def catalogue():
    summary = []
    changes = []
    reference = instruments()
    seen = set()
    for p in sorted((WORKER / ".state").glob("**/catalogs/*.json.gz")):
        wire = load(p)
        if wire["snapshot_id"] in seen:
            continue
        seen.add(wire["snapshot_id"])
        snapshot = BybitUniverseSnapshot.from_dict(wire)
        listed = set(snapshot.symbols)
        fields = ("priceFilter", "lotSizeFilter", "fundingInterval", "symbolId", "launchTime")
        for page in wire["pages"]:
            for old in page["response"]["result"]["list"]:
                s = old["symbol"]
                if s not in reference or s not in listed:
                    continue
                for k in fields:
                    a, b = old.get(k), reference[s].get(k)
                    if k == "priceFilter":
                        a, b = a["tickSize"], b["tickSize"]
                    if k == "lotSizeFilter":
                        keys = ("qtyStep", "minOrderQty", "minNotionalValue")
                        a, b = tuple(a[z] for z in keys), tuple(b[z] for z in keys)
                    if a != b:
                        changes.append(
                            dict(catalog=snapshot.snapshot_id, symbol=s, field=k, prior=a, reference=b)
                        )
        summary.append(
            dict(
                id=snapshot.snapshot_id,
                available_ms=snapshot.available_at_ms,
                available=utc(snapshot.available_at_ms),
                symbols=len(listed),
                sha256=digest(p),
                only_in_old="|".join(sorted(listed - reference.keys())),
                only_in_reference="|".join(sorted(reference.keys() - listed)),
            )
        )
    summary.sort(key=lambda x: x["available_ms"])
    table(RESULTS / "audit/catalogues.csv", summary)
    table(RESULTS / "audit/specifications.csv", changes)
    boundaries = []
    for n in ROUNDS:
        train, cut, end = window(n)
        for stamp in range(train, end, DAY):
            prior = [r for r in summary if r["available_ms"] <= stamp]
            boundaries.append(
                dict(
                    round=n,
                    day=utc(stamp)[:10],
                    phase="formation" if stamp < cut else "evaluation",
                    as_of_catalog=prior[-1]["id"] if prior else None,
                    age_hours=(stamp - prior[-1]["available_ms"]) / 3600000 if prior else None,
                )
            )
    table(RESULTS / "audit/catalogue-days.csv", boundaries)
    specs = []
    for sym in instruments():
        spec = spec_for(sym)
        tick = spec.tick_size
        inconsistent = []
        for effective, old, new in reversed(timeline(sym)):
            if tick != new:
                inconsistent.append(utc(effective))
            tick = old
        specs.append(dict(**vars(spec), changes=len(timeline(sym)), unresolved="|".join(inconsistent)))
    table(RESULTS / "audit/contract_specs.csv", specs)
    return dict(
        first_catalogue=summary[0]["available"],
        last_catalogue=summary[-1]["available"],
        snapshots=len(summary),
        differing_fields=Counter(x["field"] for x in changes),
        unresolved=[x["symbol"] for x in specs if x["unresolved"]],
    )


def prove():
    report = []
    rows = []
    paths = {p.name: p for p in sources(archive())}
    for symbol in instruments():
        file = OUT / "market" / (symbol + ".json.gz")
        r = load(file)
        if r["symbol"] != symbol or r["missing_prefix_end"] != r["first"]:
            raise ValueError("incomplete market prefix")
        for name, sha, lo, hi in r["sources"]:
            path = OUT / name if name.startswith("pages/") else paths[name] / "public_data" / file.name
            if digest(path) != sha:
                raise ValueError("corrupt response " + name)
            if name.startswith("pages/"):
                page = load(path)
                lane = path.name.split("-")[0]
                validate(page, symbol, lane, lo, hi)
                stamp = page["received_at_ms"]
                url = page["url"]
            else:
                stamp = None
                lane = "archive"
                url = name
            rows.append(
                dict(
                    symbol=symbol,
                    series=lane,
                    source=url,
                    first_requested=lo,
                    end_exclusive=hi,
                    received_ms=stamp,
                    sha256=sha,
                )
            )
        expected = (END - r["first"]) // STEP
        rates = sorted(map(int, r["funding"]))
        report.append(
            dict(
                symbol=symbol,
                start=utc(r["first"]),
                end=utc(END),
                bars=expected,
                last=len(r["last"]),
                mark=len(r["mark"]),
                miss_last=expected - len(r["last"]),
                miss_mark=expected - len(r["mark"]),
                funding=len(rates),
                funding_cadences_hours="|".join(
                    map(str, sorted({(y - x) / 3600000 for x, y in zip(rates, rates[1:])}))
                ),
                terminal_interval_hours=spec_for(symbol).interval / 3600000,
                sha256=digest(file),
            )
        )
    table(RESULTS / "audit/origins.csv", rows)
    table(RESULTS / "audit/market.csv", report)
    return dict(
        contracts=len(report),
        bars=sum(r["last"] for r in report),
        mark=sum(r["mark"] for r in report),
        funding=sum(r["funding"] for r in report),
        public_pages=sum(r["series"] != "archive" for r in rows),
        archived=sum(r["series"] == "archive" for r in rows),
        gaps=[r["symbol"] for r in report if r["miss_last"] or r["miss_mark"]],
        variable_funding=sum("|" in r["funding_cadences_hours"] for r in report),
    )


def prospective():
    observed = runtime()
    table(RESULTS / "audit/protocol.csv", observed)
    root = WORKER / ".state/account-runtimes/paper"
    policy = ControlGate(root).policy()
    status = load(root / "monitor/status.json")
    model = prepare(PAPER)
    if model["profile"] != PAPER:
        raise ValueError("unexpected normalization")
    config = {"profile": PAPER}
    save(RESULTS / "prospective/profile.json", config)
    snapshot = dict(
        captured_at=datetime.now(timezone.utc).isoformat(),
        active_preset=status["rule_version"],
        published_paper_entries=policy.get("paperEntries"),
        overrides=policy.get("monitorExecution"),
        initial_balance=status["initial_balance_usdt"],
        admission_state=status["admission_state"],
        protocol=[x for x in observed if x["scope"] == "paper"],
    )
    save(RESULTS / "prospective/readiness.json", snapshot)
    plan = dict(
        active=False,
        mode="paper",
        controller_request_sent=False,
        compiled=model,
        sha256=digest(RESULTS / "prospective/profile.json"),
        selection="descending exact PF then strategy_id",
        frozen_at=datetime.now(timezone.utc).isoformat(),
        training_days=90,
        forward_days=30,
        first_signal="first full close after enrollment and completion of training",
        carry=False,
        floor=None,
        execution="simulated_market_only",
        independent=False,
        records=[
            "open_ms",
            "bar_end",
            "raw_ohlc",
            "received_ms",
            "decision_ms",
            "event_id",
            "receipt_id",
            "fill.at_ms",
        ],
        exporter_sha256=digest(WORKER / "monitor/export_sweep_validation.py"),
    )
    path = RESULTS / "prospective/frozen.json"
    if not path.exists():
        save(path, plan)
    elif load(path)["sha256"] != plan["sha256"]:
        raise ValueError("prospective profile changed")
    return snapshot


if __name__ == "__main__":
    monitored = prospective()
    metadata = catalogue()
    source = prove()
    save(
        RESULTS / "audit/history.json",
        dict(
            worker="zustmme",
            mm_engine=version("mm-engine"),
            python=sys.version,
            metadata=metadata,
            source=source,
            from_ms=START,
            end_exclusive=END,
            grade_file=digest(HERE / "ticks.json"),
        ),
    )
    print(metadata, source)
