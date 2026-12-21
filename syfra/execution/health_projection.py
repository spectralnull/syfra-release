"""Bound read model and offline, sanitized paired evidence export."""

import argparse
import json
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from . import health_capture as capture, health_flows as flows, observe, strategy_health as h
from .health_service import ERRORS, marker, path, progress
from .shadow_portfolio import display
from .shadow_study import paired, EXIT_WAIT


def items(db, start, at, kinds):
    for row in db.execute(
        """SELECT * FROM facts WHERE at>=? AND at<=? AND
               kind IN (SELECT value FROM json_each(?)) ORDER BY at,ordinal""",
        (start, at, h.encode(kinds)),
    ):
        yield capture.verified(row)


def populations(root, live, account, status, at):
    from . import catalog

    active = {m["strategy"]: m for m in status["items"] if not m.get("inactive")}
    factory = root / "factory.json"
    campaign, _, rows = h.factory_rows(factory, factory.stat().st_mtime_ns)
    if campaign != account["campaign"]:
        return None
    listings = None
    if account["venue"] == "bingx":
        data = catalog._read(catalog._file(live, account["env"]), account["env"])
        if catalog._freshness(data, at) == "ready":
            listings = data["listings"]
    result = []
    for spec in rows:
        sid = spec["strategy_id"]
        member = active.get(sid)
        source = spec["symbol"]
        eligible = None
        if listings is not None:
            listed = listings.get(source)
            eligible = bool(listed and (listed["validUntilMs"] is None or listed["validUntilMs"] > at))
        result.append(
            dict(
                strategy=sid,
                source=source,
                venue=eligible,
                tracked=bool(member),
                attributed=bool(member and (member["full"]["count"] or member.get("positions"))),
                mature=bool(member and member["recent"]["known"] >= h.DEFAULT["minTrades"]),
            )
        )
    return result


def assemble(start, signals, groups, at):
    rows = []
    counts = Counter()
    refused = Counter()
    audit = []

    def gap(t, r, why):
        rows.append(dict(kind="gap", at=t, receipt=r, reason=why))

    for s in signals:
        rid = s["receipt"]
        g = groups[rid]
        signal = s["data"]
        available = signal["available"]
        decision = g["decision"][-1]["data"] if g["decision"] else None
        if decision and decision["category"] != "dispatched":
            refused[decision["category"]] += 1
        received = bool(g["receipt"])
        counts["received"] += received
        counts["decisions"] += bool(decision)
        counts["depth"] += bool(g["book"])
        counts["exitsExpected"] += int(bool(signal.get("due") and signal["due"] <= at))
        exit_books = [
            x
            for x in g["passive-exit"]
            if signal.get("due") and signal["due"] <= x["at"] <= signal["due"] + EXIT_WAIT
        ]
        counts["exitsCovered"] += bool(exit_books)
        audit.append(
            dict(
                receipt=rid,
                seq=signal["seq"],
                strategy=signal.get("strategy"),
                variants=signal.get("variants"),
                available=available,
                outcome=decision,
                received=received,
                depth=len(g["book"]),
                passive=len(g["passive-entry"]),
                exit=bool(exit_books),
            )
        )
        if signal.get("missing") or not received or not decision:
            gap(available, rid, signal.get("missing") or "Missing executor receipt or decision")
            continue
        if decision["category"] == "unverified":
            gap(available, rid, "Unsupported original admission or dispatch outcome")
            continue
        origin = g["receipt"][0]["data"]
        if (
            origin["seq"] != signal["seq"]
            or origin["revision"] != start["revision"]
            or origin["scope"] != start["scope"]
            or origin["campaign"] != start["campaign"]
            or origin["boundary"] != start["boundary"]
            or origin["source"] != signal["source"]
            or origin["side"] != signal["side"]
            or origin["bar"] != signal["bar"]
            or origin["available"] != available
            or signal["identity"] != start["members"].get(signal["strategy"], signal.get("enrolledIdentity"))
        ):
            gap(available, rid, "Binding, variant or policy revision changed")
            continue
        symbol = signal["symbol"]
        pair = dict(symbol=symbol, receipt=rid)
        deadline = decision["at"]
        expired = (
            decision["category"] == "expired"
            and origin.get("available") <= signal["expires"] <= g["receipt"][0]["at"]
        )
        entry = dict(
            pair,
            kind="entry",
            at=deadline,
            strategy=signal["strategy"],
            side=signal["side"],
            due=signal["due"],
            expires=signal["expires"],
            revision=origin["revision"],
            available=available,
            expired=expired,
            enrolledIdentity=signal.get("enrolledIdentity"),
        )
        checks = {e["data"].get("attempt"): e["data"]["atDecision"] for e in g["check"]}
        for obs in reversed(g["book"]):
            raw = obs["data"]
            stamp = checks.get(raw.get("attempt"))
            if stamp and available <= stamp <= deadline:
                entry.update(book=raw["destination"], at=stamp, sourceType="executor")
                if start.get("venue") == "bybit":
                    entry["referenceBook"] = raw.get("referenceBook")
                break
        if not entry.get("book"):
            options = [x for x in g["passive-entry"] if x["at"] <= deadline and x["data"]["symbol"] == symbol]
            if options:
                entry.update(book=options[-1]["data"]["book"], sourceType="passive")
                counts["recovered"] += 1
        if (start.get("venue") == "bybit" and entry.get("sourceType") == "passive"
                and start["env"] == "mainnet" and signal["source"] == symbol):
            entry["referenceBook"] = entry["book"]
        conditions = [r["data"] for r in g["conditions"] if r["at"] <= entry["at"]]
        if conditions:
            entry["conditions"] = conditions[-1]
        if conditions:
            entry["expires"] = min(entry["expires"], conditions[-1].get("deadline", entry["expires"]))
        if not entry.get("book") or not conditions:
            entry["missing"] = "Missing contemporaneous depth or instrument terms"
        if g["winner"] and g["winner"][-1]["data"]["strategy"] != signal["strategy"]:
            gap(available, rid, "Selection mismatch")
            continue
        rows.append(entry)
        horizon = g["passive-horizon"]
        if horizon:
            first = horizon[0]["data"]
            if first["symbol"] == symbol and first["start"] <= entry["at"] <= first["end"]:
                entry["horizon"] = first["end"]
                for d in first["settlements"]:
                    if entry["at"] < d["time"] <= first["end"]:
                        rows.append(
                            dict(
                                pair,
                                at=d["time"],
                                kind="funding",
                                rate=d["rate"],
                                mark=d["mark"],
                                fundingComplete=True,
                                known=horizon[0]["at"],
                            )
                        )
        for e in g["passive-mark"]:
            d = e["data"]
            if d["symbol"] != symbol:
                continue
            if e["at"] <= entry["at"]:
                entry.update(nextFunding=d["nextFunding"], mark=d["mark"])
            else:
                rows.append(dict(pair, at=e["at"], kind="mark", mark=d["mark"], nextFunding=d["nextFunding"]))
        for e in g["passive-funding"]:
            d = e["data"]
            if d["symbol"] == symbol and d["time"] > entry["at"]:
                rows.append(
                    dict(
                        pair,
                        at=d["time"],
                        kind="funding",
                        rate=d["rate"],
                        mark=d["mark"],
                        fundingComplete=True,
                        known=e["at"],
                    )
                )
        for e in exit_books[:1]:
            if e["data"]["symbol"] == symbol:
                rows.append(
                    dict(
                        pair,
                        kind="close",
                        at=e["at"],
                        book=e["data"]["book"],
                        fee=entry.get("conditions", {}).get("fee"),
                        sourceType="passive",
                    )
                )
    return rows, dict(
        expected=len(signals),
        received=counts["received"],
        missing=len(signals) - counts["received"],
        recovered=counts["recovered"],
        depth=counts["depth"],
        decisions=counts["decisions"],
        exitsExpected=counts["exitsExpected"],
        exitsCovered=counts["exitsCovered"],
        refused=dict(refused),
        receipts=audit[-100:],
    )


def project(key, at, *, export=False):
    state = marker(key, "service", at)
    writer = marker(key, "writer", at)
    service = dict(
        state=state.get("state", "not installed or unavailable"),
        age=state.get("age"),
        errors=state.get("errors"),
        heartbeat=state.get("at"),
        writerAge=writer.get("age"),
        dropped=writer.get("dropped"),
        writerErrors=writer.get("errors"),
        queued=writer.get("queued"),
    )
    if state.get("state") in ("observing", "native-sidecar") and state["age"] > 15000:
        service["state"] = "late"
    result = dict(
        mode="prospective",
        service=service,
        simulated=True,
        signals=0,
        matched=0,
        applied=0,
        authorization="none",
        issue="Waiting for a reconciled baseline",
    )
    study = path(key, "study.sqlite3")
    if not study.exists():
        return result
    changes, ranges = [], []
    file = path(key, "flows.sqlite3")
    if file.exists():
        with closing(observe.query(file)) as db:
            changes, ranges = flows.postings(db, at)
    groups = defaultdict(lambda: defaultdict(list))
    with closing(observe.query(study)) as db:
        meta = progress(db)
        if meta.get("started", at + 1) > at:
            return result
        until = min(at, meta["at"])
        if meta["at"] <= at:
            service.update(
                started=meta["started"],
                unlinked=meta.get("unlinked"),
                passiveErrors=meta.get("passiveErrors", 0),
                sampled=until,
                lag=at - until,
                pending=len(meta["pending"]),
                mode=meta["mode"],
            )
        if state.get("state") in ("observing", "native-sidecar") and state.get("passive") is False:
            service["state"] = "depth disabled"
        segments = []
        start = None
        for item in items(db, 0, at, ["base", "segment"]):
            data = item["data"]
            if item["kind"] == "base":
                if data["binding"] != key:
                    raise ValueError("Crossed binding")
                start = data
                segments[-1]["t0"] = start["at"]
            else:
                start = None
                segments.append(dict(at=item["at"], revision=data["revision"], reason=data["reason"]))
        result["segments"] = segments
        if not ranges and not changes and meta["at"] <= at and meta.get("nominal"):
            nominal = meta["nominal"]
            result["account"] = {
                k: h.number(v) if k not in ("since", "through") else v for k, v in nominal.items()
            }
            result["account"].update(issue="Missing reconciled statement", flow=None, returnPct=None)
            result["dedicated"] = h.number(meta.get("dedicated"))
        else:
            points = []
            for x in items(db, 0, at, ["equity"]):
                sample = x["data"]
                points.append((sample["at"], sample["equity"]))
                result["dedicated"] = h.number(sample.get("dedicated"))
            result["account"] = flows.statement(points, changes, ranges)
        if not start:
            if meta["at"] <= at:
                result["issue"] = meta.get("issue") or result["issue"]
            return display(result)
        t0 = start["at"]
        signals = []
        members = {}
        for item in items(
            db,
            t0 + 1,
            until,
            [
                "signal",
                "membership",
                "passive-horizon",
                "decision",
                "passive-entry",
                "passive-exit",
                "passive-mark",
                "passive-funding",
            ],
        ):
            groups[item["receipt"]][item["kind"]].append(item)
            if item["kind"] == "membership":
                members = {
                    s: members.get(s, (item["at"], ident))
                    if members.get(s, (None, None))[1] == ident
                    else (item["at"], ident)
                    for s, ident in item["data"]["warming"].items()
                }
            if item["kind"] == "signal" and item["data"]["available"] > t0:
                enrolled, identity = members.get(item["data"].get("strategy"), (None, None))
                if enrolled and enrolled < item["data"]["available"]:
                    item = dict(item, data=dict(item["data"], enrolledIdentity=identity))
                signals.append(item)
        if export:
            for item in items(db, t0 + 1, until, ["order", "fill", "settlement", "passive-error"]):
                groups[item["receipt"]][item["kind"]].append(item)
        result.update(since=t0, excludedFrom=start["boundary"], signals=len(signals))
    file = path(key, "market.sqlite3")
    if not file.is_file():
        return display(dict(result, issue="Destination stream unavailable"))
    with closing(observe.query(file)) as db:
        for item in capture.archived(db, file):
            if t0 < item["at"] <= until:
                groups[item["receipt"]][item["kind"]].append(item)
        for item in items(
            db,
            t0 + 1,
            until,
            [
                "receipt",
                "winner",
                "book",
                "check",
                "conditions",
                "loss",
                "health",
                "dispatch",
                "terms",
                "refusal",
                "error",
            ],
        ):
            groups[item["receipt"]][item["kind"]].append(item)
    events, coverage = assemble(start, signals, groups, until)
    ids = {s["receipt"] for s in signals}
    for rid, g in list(groups.items()):
        if g["receipt"] and rid not in ids and g["receipt"][0]["data"]["available"] > t0:
            events.append(
                dict(kind="gap", at=g["receipt"][0]["at"], receipt=rid, reason="Missing Monitor event")
            )
    for loss in groups[""]["loss"]:
        events.append(dict(kind="gap", at=loss["at"], receipt=h.digest(loss), reason="Evidence queue loss"))
    for flow in changes:
        if flow["kind"] in flows.MANDATE and t0 < flow["at"] <= until:
            events.append(dict(kind="mandate", at=flow["at"], receipt=flow["id"], usdt=flow["usdt"]))
    order = {"gap": 0, "funding": 1, "mark": 2, "close": 3, "mandate": 4, "entry": 5}
    events.sort(key=lambda e: (e["at"], order[e["kind"]]))
    result.pop("issue")
    result.update(paired(start, events, until))
    result.update(coverage=coverage, signals=len(signals))
    if export:
        return dict(
            schema=MODEL_EXPORT,
            base=start,
            events=events,
            through=until,
            trace=dict(groups),
            result=result,
            authorization="none",
            digest=h.digest([start, events, until]),
        )
    return display(result)


MODEL_EXPORT = "shadow.replay.v2"


def attach(root, live, account, status, at):
    try:
        status["population"] = populations(root, live, account, status, at)
    except ERRORS:
        status["population"] = None
    try:
        key = observe.binding(live, account)
        if not status.get("historicalTerms") and observe.path_for(live, account).is_file():
            isolated = observe.read_status(live, account, at)
            if isolated:
                status["historicalTerms"] = isolated.get("historicalTerms")
                status["observation"] = isolated["observation"]
        status["prospective"] = project(key, at)
    except ERRORS:
        status["prospective"] = dict(
            mode="prospective",
            signals=0,
            matched=0,
            issue="Shadow evidence unavailable",
            authorization="none",
            applied=0,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binding")
    parser.add_argument("--at", type=int)
    parser.add_argument("--replay", type=Path)
    args = parser.parse_args()
    if args.replay:
        doc = json.loads(args.replay.read_bytes())
        args = (doc["base"], doc["events"], doc["through"])
        if doc["schema"] != MODEL_EXPORT or doc["digest"] != h.digest(args):
            raise ValueError("Invalid paired tape")
        print(h.encode(paired(*args)))
    else:
        print(h.encode(project(args.binding, args.at or capture.now(), export=True)))


if __name__ == "__main__":
    main()
