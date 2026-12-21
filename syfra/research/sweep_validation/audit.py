"""Read-only reconciliation of the archived Sweep V6-A observations and accounting."""

import csv
import re
import subprocess
import tarfile
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal as D
from pathlib import Path

from research.sweep_validation.collect import (
    OUT,
    RESULTS,
    ROOT,
    SOURCE,
    WORKER,
    archive,
    digest,
    load,
    save,
)
from research.verify_sweep_memory import verify

EXITS = {"T8": 8, "T16": 16, "sweep_wick_3r": None}
VERSIONS = ("v6a",)
ZERO = D(0)
DEST = RESULTS / "audit"


def table(path, rows):
    rows = list(rows)
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=dict.fromkeys(k for r in rows for k in r))
        writer.writeheader()
        writer.writerows(rows)


def utc(ts):
    return datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat()


def unpack():
    # Whitelist data files instead of unpacking arbitrary tar members.
    path = SOURCE / "auditoria.tar.gz"
    with tarfile.open(path, "r|gz") as tf:
        for m in tf:
            if not m.isfile() or m.size > 64 * 1024**2:
                continue
            parts = Path(m.name).parts
            if len(parts) not in (2, 3) or not re.fullmatch(
                r"bybit-[a-f0-9]+-zustmme.bybit.pivot_sweep.v6-p[a-f0-9]+", parts[0]
            ):
                continue
            if parts[1:] not in [("verification.json",), ("replay.json",)] and not re.fullmatch(
                r"(results|evidence)/[\w-]+\.json(\.gz)?", "/".join(parts[1:])
            ):
                continue
            target = OUT / "original" / m.name
            target.parent.mkdir(exist_ok=True, parents=True)
            buf = tf.extractfile(m).read()
            if target.exists() and target.read_bytes() != buf:
                raise ValueError("archive changed")
            if not target.exists():
                target.write_bytes(buf)
    (a,) = (OUT / "original").glob("*/verification.json")
    (b,) = (OUT / "original").glob("*/replay.json")
    if digest(b) != digest(SOURCE / "replay.json"):
        raise ValueError("report mismatch")
    return b.parent, verify(a, b)


def identity(sym, version, label):
    if version not in VERSIONS:
        raise ValueError("Unknown sweep version")
    return f"{sym}:wick_sweep_v6a_{'3r' if label == 'sweep_wick_3r' else label.lower()}"


def account(book, fee):
    trades = book["trade_ledger"]
    op = book.get("position_at_last_mark")
    closed = sum((D(t["net_usdt"]) for t in trades), ZERO)
    notional = sum((abs(D(t["signed_quantity"])) * (D(t["entry"]) + D(t["exit"])) for t in trades), ZERO)
    gross = sum((D(t["signed_quantity"]) * (D(t["exit"]) - D(t["entry"])) for t in trades), ZERO)
    open_net = open_gross = ZERO
    if op:
        open_gross = D(op["gross_unrealized_usdt"])
        open_net = open_gross - D(op["entry_fee"]) + D(op["posted_funding_usdt"])
        notional += abs(D(op["signed_quantity"])) * D(op["entry"])
    fees = notional * fee
    funding = sum((D(x["usdt"]) for x in book["funding_ledger"]), ZERO)
    delta = D(book["equity"][-1]) - D(book["equity"][0])
    adjustment = delta - gross - open_gross + fees - funding
    if abs(closed + open_net - delta) > D("1e-16") or abs(adjustment) > D("1e-16"):
        raise ValueError("unreconciled ledger")
    return dict(
        trades=len(trades),
        open_at_mark=int(bool(op)),
        closed=closed,
        open_net=open_net,
        gross_closed=gross,
        gross_open=open_gross,
        volume=notional,
        fees=fees,
        funding=funding,
        adjustment=adjustment,
        equity_delta=delta,
    )


def totals(rows):
    keys = "trades open_at_mark closed open_net gross_closed gross_open volume fees funding adjustment equity_delta approved".split()
    result = {k: sum(r[k] for r in rows) for k in keys}
    active = [r["closed"] / r["trades"] for r in rows if r["trades"]]
    return dict(
        portfolios=len(rows),
        incomplete=sum(not r["complete"] for r in rows),
        contracts_with_trades=len(active),
        **result,
        weighted_expectation=result["closed"] / result["trades"] if result["trades"] else None,
        mean_contract_expectation=sum(active) / len(active) if active else None,
    )


def runtime():
    rows = []
    for name, root in [
        ("paper", WORKER / ".state/account-runtimes/paper"),
        ("campaign", archive().parents[1]),
        ("legacy", WORKER / ".state"),
    ]:
        for component, f in [("supervisor", "control-runtime.json"), ("monitor", "monitor/status.json")]:
            x = load(root / f) if (root / f).is_file() else {}
            rows.append(
                dict(
                    scope=name,
                    component=component,
                    heartbeat=x.get("heartbeat_at", x.get("heartbeat")),
                    protocol=x.get("sweep_v6_protocol"),
                    rule=x.get("rule_version"),
                    initial_balance=x.get("initial_balance_usdt"),
                )
            )
    return rows


def main():
    import quantinsight

    folder, check = unpack()
    ref = archive()
    replay = load(folder / "replay.json")
    summary = replay["sweep_comparison"]
    fee = D(str(replay["profile"]["fee_bps"])) / 10000
    ledgers, sources = [], []
    observed = Counter()
    approved = set()
    for sym, c in sorted(summary["contracts"].items()):
        path = folder / "evidence" / (sym + ".json.gz")
        raw = ref / "public_data" / path.name
        e = load(path)
        if e["raw_sha256"] != digest(raw):
            raise ValueError(sym + " market hash")
        sources.append(
            dict(
                symbol=sym,
                bars=e["bars"],
                start=utc(e["oos_first_bar_ms"]),
                end=utc(e["end_exclusive_ms"]),
                received_through=utc(e["analysis_at_ms"]),
                raw_sha256=e["raw_sha256"],
                evidence_sha256=digest(path),
            )
        )
        eligible = [a for a in e["decisions"] if a["v6a"]]
        if len({a["event_id"] for a in eligible}) != len(eligible):
            raise ValueError("Duplicate V6-A signal")
        observed.update(a["classification"] for a in eligible)
        for label, archived in c["pairs"].items():
            key = identity(sym, "v6a", label)
            metrics = account(e["accounting"][key], fee)
            v = archived["v6a"]
            if metrics["trades"] != v["trades"] or (
                v["ledger_complete"] and metrics["equity_delta"] != D(v["net_usdt"])
            ):
                raise ValueError(key)
            ledgers.append(dict(symbol=sym, exit=label, version="v6a", id=key,
                                complete=v["ledger_complete"], approved=int(v["outcome"] == "PASS"),
                                issues="|".join(v["data_issues"]), **metrics))
            if v["outcome"] == "PASS":
                approved.add(key)
    if not (
        len(ledgers) == check["portfolios"]
        and sum(x["trades"] for x in ledgers) == check["closed_trades"]
        and sum(observed.values()) == check["signals"]
    ):
        raise ValueError("incomplete archive")
    totals_rows = []
    for label in EXITS:
        group = [x for x in ledgers if x["exit"] == label]
        for name, rows in (("all_recorded", group), ("complete", [r for r in group if r["complete"]])):
            totals_rows.append(dict(exit=label, version="v6a", universe=name, **totals(rows)))
    for name, data in [
        ("coverage", sources),
        ("accounts", ledgers),
        ("universes", totals_rows),
        ("processes", runtime()),
    ]:
        table(DEST / (name + ".csv"), data)

    def git(p):
        return subprocess.check_output(["git", "-C", str(p), "rev-parse", "HEAD"], text=True).strip()

    files = [
        *SOURCE.glob("*.json"),
        SOURCE / "auditoria.tar.gz",
        ROOT / "docs/referencia/sweep-v6.md",
        ROOT / "research/runtime/sweep-v6.patch",
        ref / "factory.json",
        ref / "catalog.json.gz",
    ]
    files += [
        WORKER / p
        for p in (
            "sweep_v6.py",
            "sweep_memory.py",
            "strategy_rules.py",
            "factory/v6_signals.py",
            "factory/ledger.py",
            "factory/bracket_ledger.py",
            "monitor/paper.py",
            "monitor/paper_orders.py",
        )
    ]
    save(
        DEST / "manifest.json",
        dict(
            original=ref.name,
            replay=replay["profile"],
            verification=check,
            unavailable=summary["unavailable"],
            signals=observed,
            approved=len(approved),
            hashes={p.name: digest(p) for p in files},
            git_head=dict(
                syfra=git(ROOT),
                worker=git(WORKER),
                quantinsight=git(Path(quantinsight.__file__).resolve().parents[2]),
            ),
        ),
    )
    print(check, observed, len(approved))


if __name__ == "__main__":
    main()
