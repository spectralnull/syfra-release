"""Freeze a Bybit public trading day and reproduce the reconciled AlgoMaker input offline."""
from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal
import gzip
import hashlib
import json
from itertools import chain, islice
import os
from pathlib import Path
import sqlite3
import time
from tempfile import NamedTemporaryFile
from contextlib import closing, contextmanager

from quantinsight.data.providers.normalized_rest import BybitNormalizedProvider
from quantinsight.exchange_types import Exchange, ExchangeProduct
from quantinsight.market_data.derivative_observations import from_ms, unix_ms
from quantinsight.structure_flow.common import book_for, canonical_hash
from quantinsight.trade_flow import (
    Bucket, Execution, FeatureConfig, FeatureEngine, SeriesSpec, TradeSide,
    build_bucket, reduce_minute,
)
from quantinsight.trade_flow.domain import MAX_BUCKET_RECORDS

MINUTE = 60_000
DAY = 1440 * MINUTE
VERSION = "bybit.algomaker.public_day.v1"


def now_ms():
    return (time.time_ns() + 999_999) // 1_000_000


def read_daily_trades(path, book, start, received_at):
    """Validate the complete daily CSV and aggregate the actual records on a UTC grid."""
    if received_at < start + DAY:
        raise ValueError("only completed daily archives are supported")
    minutes = []
    pending = []
    minute = start
    last_ns = 0
    source_rows = 0

    def finish(identities):
        # build_bucket handles duplicates within a minute. The disk index catches an ID
        # re-used in a later minute, even when the input remains sorted by event time.
        try:
            identities.executemany("INSERT INTO native_ids VALUES (?)", ((n,) for n in {e.native_id for e in pending}))
        except sqlite3.IntegrityError as error:
            raise ValueError("Bybit execution ID appears in different UTC minutes") from error
        # Silence in a downloaded file cannot independently prove an empty market.
        return build_bucket(book, minute, pending, coverage="input_verified" if pending else "unverified",
                            finalized=True, available_at_ms=received_at)

    with gzip.open(path, "rt", newline="") as source, closing(sqlite3.connect("")) as identities:
        identities.execute("CREATE TABLE native_ids(id TEXT PRIMARY KEY) WITHOUT ROWID")
        for row in csv.DictReader(source):
            timestamp = Decimal(row["timestamp"]) * 1_000_000_000
            ns = int(timestamp)
            stamp = ns // 1_000_000
            if (ns != timestamp or ns < last_ns or not start <= stamp < start + DAY
                    or row["symbol"] != book.symbol or row["side"] not in ("Buy", "Sell")
                    or row.get("RPI", "0") not in ("0", "1")):
                raise ValueError("invalid archive instrument, side, flags, UTC day or ordering")
            last_ns = ns
            while stamp >= minute + MINUTE:
                minutes.append(finish(identities))
                pending.clear()
                minute += MINUTE
            side = TradeSide.BUY if row["side"] == "Buy" else TradeSide.SELL
            if len(pending) >= MAX_BUCKET_RECORDS:
                raise ValueError("archive minute exceeds the Trade Flow reducer capacity")
            pending.append(Execution(book, row["trdMatchID"], stamp, received_at, received_at, "backfill",
                                     row["price"], row["size"], side, underlying_count=1,
                                     flags=("rpi",) if row.get("RPI") == "1" else (),
                                     event_time_ns=ns, timestamp_precision="ns", source_channel="public_daily_csv"))
            source_rows += 1
        while minute < start + DAY:
            minutes.append(finish(identities))
            pending.clear()
            minute += MINUTE
    if source_rows == 0:
        raise ValueError("empty archive")
    return minutes, source_rows


def sha256_file(path):
    h = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def capture_metrics(symbol, start, end):
    """Read the normalized provider with a publication timestamp after each completed request."""
    import requests
    from quantinsight.derivatives.bybit_funding import FundingReceipt

    common = dict(exchange=Exchange.BYBIT, product=ExchangeProduct.PERPETUALS, symbol=symbol)
    with requests.Session() as session:
        provider = BybitNormalizedProvider(session=session)
        oi = provider.get_open_interest_history(**common, interval="15m", start_time=from_ms(start),
                                                end_time=from_ms(end))
        oi_available = now_ms()
        observed = [dict(p.to_canonical_dict(historical=True), available_at_ms=oi_available) for p in oi.records]
        funding = provider.get_funding_rate_history(**common, start_time=from_ms(start - DAY), end_time=from_ms(end))
        funding_available = now_ms()
        rates = [FundingReceipt.from_point(p, available_at_ms=funding_available).to_dict() for p in funding.records]
        ticker = provider.get_funding_rate(**common)
        ticker_available = now_ms()
        rates.extend(FundingReceipt.from_point(p, available_at_ms=ticker_available).to_dict() for p in ticker)
    return {"oi": observed, "funding": rates}


def write_frozen(path, data):
    packet = dict(data, dataset_id=canonical_hash(data))
    encoded = json.dumps(packet, separators=(",", ":"), allow_nan=False).encode()
    with path.open("xb") as target:
        target.write(gzip.compress(encoded, mtime=0))
    return packet["dataset_id"]


def freeze(args):
    start = unix_ms(datetime.combine(date.fromisoformat(args.day), datetime.min.time(), tzinfo=timezone.utc))
    book = book_for("bybit", args.symbol)
    if not getattr(args, "selection", None) and book.symbol not in LEGACY_CAPTURE_SYMBOLS:
        raise ValueError("a new contract requires a pinned universe selection")
    fingerprint = sha256_file(args.archive)
    if args.sha256 and fingerprint != args.sha256:
        raise ValueError("source archive SHA-256 mismatch")
    received = now_ms()
    minutes, count = read_daily_trades(args.archive, book, start, received)
    published = now_ms()
    metrics = capture_metrics(book.symbol, start, start + DAY)
    data = {"schema": VERSION, "symbol": book.symbol, "start_ms": start,
            "source_url": f"https://public.bybit.com/trading/{book.symbol}/{book.symbol}{args.day}.csv.gz",
            "archive_sha256": fingerprint, "source_rows": count, "received_at_ms": received,
            "analysis_at_ms": now_ms(), "metrics": metrics,
            "minutes": [replace(b, available_at_ms=published).to_dict() for b in minutes]}
    if getattr(args, "selection", None):
        data["universe_selection"] = args.selection
    return {"dataset_id": write_frozen(args.output, data), "archive_sha256": fingerprint, "source_rows": count,
            "canonical_trades": sum(b.record_count for b in minutes), "minutes": len(minutes),
            "oi_points": len(metrics["oi"]), "funding_receipts": len(metrics["funding"])}


def load_day(path, *, schema=VERSION):
    with gzip.open(path, "rt") as stream:
        data = json.load(stream)
    return _checked_capture(data, schema)


def _checked_capture(data, schema):
    material = {key: value for key, value in data.items() if key != "dataset_id"}
    if data["schema"] != schema or canonical_hash(material) != data.get("dataset_id"):
        raise ValueError("unknown or altered frozen dataset")
    return data


METRICS_VERSION = "bybit.algomaker.metrics_capture.v1"
LEGACY_CAPTURE_SYMBOLS = frozenset(("BTCUSDT", "ETHUSDT"))


def capture_now(symbol, path, *, selection=None):
    book_for("bybit", symbol)
    if selection is None and symbol not in LEGACY_CAPTURE_SYMBOLS:
        raise ValueError("a new contract requires a pinned universe selection")
    end = now_ms()
    # At an intermediate grid point the last closed 4h window starts up to 8h ago.
    metrics = capture_metrics(symbol, end - 8 * 60 * MINUTE, end)
    data = dict(schema=METRICS_VERSION, symbol=symbol, collected_at_ms=now_ms(), metrics=metrics)
    if selection:
        data["universe_selection"] = selection
    return write_frozen(path, data)


def known_receipt(args):
    from quantinsight.derivatives.bybit_funding import FundingReceipt
    from quantinsight.derivatives.bybit_strategy import project_from_journal
    from quantinsight.trade_flow import FeatureJournal, SQLiteFlowStore

    book = book_for("bybit", args.symbol)
    oi, funding = [], []
    for path in args.metrics:
        tape = load_day(path, schema=METRICS_VERSION)
        if tape["collected_at_ms"] > args.decision_ms:
            continue
        if tape["symbol"] != book.symbol:
            raise ValueError("metrics tape belongs to another book")
        oi.extend(tape["metrics"]["oi"])
        funding.extend(FundingReceipt.from_dict(r) for r in tape["metrics"]["funding"])
    spec = SeriesSpec(book.base_asset, "linear", books=(book,), unit="base", anchor_ms=0,
                      segment=args.segment)
    with SQLiteFlowStore.open_readonly(args.flow_db) as source:
        view = FeatureJournal(spec, FeatureConfig(windows=(120, 240)), {book: source},
                              known_at_ms=args.metadata_known_ms)
        return project_from_journal(view, symbol=book.symbol, evaluation_end_ms=args.end_ms,
                                    decision_at_ms=args.decision_ms, observations=oi, funding=funding)


@dataclass
class DailyReplay:
    """One common research vintage. Metrics are indexed by event; minute tapes load one day at a time."""
    days: tuple
    dataset_ids: tuple[str, ...]
    symbol: str
    cutoff: int
    metadata_known_ms: int
    oi: dict
    oi_times: list[int]
    rates: dict
    rate_times: dict

    @property
    def dataset_id(self):
        return (self.dataset_ids[0] if len(self.days) == 1 else
                canonical_hash({"schema": VERSION, "ordered_dataset_ids": self.dataset_ids}))

    @classmethod
    def open(cls, sources, *, analysis_at_ms=None):
        from quantinsight.derivatives.bybit_funding import FundingReceipt
        from quantinsight.structure_flow.common import clock

        days = tuple(sources)
        if not days or (len(days) > 1 and analysis_at_ms is None):
            raise ValueError("provide daily archives and one explicit --analysis-at-ms for multiple days")
        cutoff = None if analysis_at_ms is None else clock(analysis_at_ms)
        symbol = previous = None
        ids, known = [], 0
        oi, rates = defaultdict(list), defaultdict(lambda: defaultdict(list))
        for source in days:
            day = load_day(source) if isinstance(source, Path) else _checked_capture(source, VERSION)
            start, received, captured = (clock(day[key]) for key in ("start_ms", "received_at_ms", "analysis_at_ms"))
            if start % DAY or not start + DAY <= received <= captured:
                raise ValueError("invalid UTC day or daily capture clocks")
            if previous is not None and start != previous + DAY:
                raise ValueError("expected contiguous UTC days in order, exactly once each")
            previous = start
            if symbol is None:
                symbol = day["symbol"]
            if symbol != day["symbol"]:
                raise ValueError("cannot join different Bybit books")
            book = book_for("bybit", symbol)
            if cutoff is None:
                cutoff = captured
            if cutoff < captured:
                raise ValueError("analysis cutoff precedes a dataset capture")
            if len(day["minutes"]) != DAY // MINUTE:
                raise ValueError("expected a complete daily grid")
            for index, row in enumerate(day["minutes"]):
                stamp = start + index * MINUTE
                if (row["instrument"] != book.book or row["start_ms"] != stamp or row["end_ms"] != stamp + MINUTE
                        or not received <= clock(row["available_at_ms"]) <= captured):
                    raise ValueError("archive grid, book or minute publication mismatch")
            known = max(known, received)
            ids.append(day["dataset_id"])
            for row in day["metrics"]["oi"]:
                instrument = row["instrument"]
                if ((instrument["exchange"], instrument["product"], instrument["symbol"]) !=
                        ("bybit", "perpetuals", symbol) or row["metric"] != "open_interest"):
                    raise ValueError("archive OI belongs to another book or metric")
                oi[clock(row["event_time_ms"])].append(row)
            for row in day["metrics"]["funding"]:
                receipt = FundingReceipt.from_dict(row)
                if receipt.book != book:
                    raise ValueError("funding belongs to another book")
                if receipt.available_at_ms <= cutoff:
                    rates[receipt.feature][receipt.event_time_ms].append(receipt)
            del day
        return cls(days, tuple(ids), symbol, cutoff, known, oi, sorted(oi), rates,
                   {feature: sorted(events) for feature, events in rates.items()})

    def iter_receipts(self, evaluation_minutes=120):
        from quantinsight.derivatives.bybit_strategy import WINDOWS, project_bybit_strategy

        if evaluation_minutes not in (15, 120, 240):
            raise ValueError("select a 15m, 2h or 4h evaluation grid")
        admitted = book_for("bybit", self.symbol)
        spec = SeriesSpec(admitted.base_asset, "linear", books=(admitted,), unit="base",
                          anchor_ms=0, segment="bybit_public_daily")
        engine = FeatureEngine(spec, FeatureConfig(windows=WINDOWS), known_at_ms=self.metadata_known_ms)
        book, = spec.books
        windows = {}
        for source, dataset_id in zip(self.days, self.dataset_ids, strict=True):
            day = load_day(source) if isinstance(source, Path) else _checked_capture(source, VERSION)
            if day["dataset_id"] != dataset_id:
                raise ValueError("daily archive changed during replay")
            for row in day["minutes"]:
                bucket = Bucket.from_dict(row)
                minute = reduce_minute(spec, bucket.start_ms, {book: bucket}, as_of_ms=self.cutoff)
                end = bucket.end_ms
                for snapshot in engine.push(minute, decision_at_ms=self.cutoff, perspective="reconciled"):
                    if end % (snapshot.window_minutes * MINUTE) == 0:
                        windows[snapshot.window_minutes] = snapshot
                if end % (evaluation_minutes * MINUTE):
                    continue
                # Keep both inclusive OI boundaries for every completed HTF bar.
                first = min(end - end % (n * MINUTE) - n * MINUTE for n in WINDOWS)
                times = self.oi_times[bisect_left(self.oi_times, first):bisect_right(self.oi_times, end)]
                observations = chain.from_iterable(self.oi[t] for t in times)
                # Funding ranks event time first. Keep every admitted revision of the latest
                # event for each rate class; the shared projector resolves ties and validity.
                funding = []
                for feature, rate_times in self.rate_times.items():
                    index = bisect_right(rate_times, end) - 1
                    if index >= 0:
                        funding.extend(self.rates[feature][rate_times[index]])
                yield project_bybit_strategy(
                    symbol=self.symbol, evaluation_end_ms=end, decision_at_ms=end,
                    observations=observations, funding=funding, cvd=windows,
                    perspective="reconciled", analysis_at_ms=self.cutoff,
                )
            del day


def iter_receipts(data, evaluation_minutes=120):
    """Compatibility entry point for a single verified daily archive."""
    yield from DailyReplay.open((data,)).iter_receipts(evaluation_minutes)


def native_check(data):
    """Fixed integration oracle. These counts describe conditions in a fixture, not trading returns."""
    from mm_engine.strategy.ast import IndicatorDecl, all_of, cmp_gt, const, ref
    from quantinsight.structure_flow.algomaker_bybit import engine_input, evaluate_filter

    replay = data if isinstance(data, DailyReplay) else DailyReplay.open((data,))
    flow = IndicatorDecl(id="flow", code="QI_BYBIT_OI_UP_BUY_2H")
    rate = IndicatorDecl(id="rate", code="QI_BYBIT_FUNDING_REALIZED_FRACTION")
    flow_gate, rate_gate = cmp_gt(ref("flow"), const(0.5)), cmp_gt(ref("rate"), const(0))
    variants = {"oi_with_buy_aggression": (flow_gate, (flow,)), "positive_settled_funding": (rate_gate, (rate,)),
                "both": (all_of(flow_gate, rate_gate), (flow, rate))}
    results = {name: Counter() for name in variants}
    rows = replay.iter_receipts()
    count = 0
    # These three reference predicates have no shifted operands across batch boundaries.
    while packet := tuple(islice(rows, 1024)):
        batch = engine_input(packet, evaluation_minutes=120, allow_reconciled=True)
        count += len(batch.receipts)
        for name, (node, inputs) in variants.items():
            results[name].update(row["outcome"] for row in evaluate_filter(batch, node, inputs))
    return dict(symbol=replay.symbol, perspective="reconciled", dataset_id=replay.dataset_id,
                dataset_ids=replay.dataset_ids, analysis_at_ms=replay.cutoff, scheduled_rows=count,
                variants={name: {k: c[k] for k in ("PASS", "FAIL", "UNAVAILABLE")} for name, c in results.items()})


def replay_summary(replay, minutes, output=None):
    """Hash receipt IDs in canonical array order, optionally streaming the full JSONL to disk."""
    fingerprint = hashlib.sha256(b"[")
    valid = Counter()
    count = 0
    for receipt in replay.iter_receipts(minutes):
        if count:
            fingerprint.update(b",")
        fingerprint.update(json.dumps(receipt.receipt_id).encode("ascii"))
        valid.update({name: int(value is not None) for name, value in receipt.values.items()})
        count += 1
        if output is not None:
            print(json.dumps(receipt.to_dict(), separators=(",", ":")), file=output)
    fingerprint.update(b"]")
    return dict(dataset_id=replay.dataset_id, dataset_ids=replay.dataset_ids, analysis_at_ms=replay.cutoff,
                perspective="reconciled", rows=count, valid_counts=dict(valid), receipt_series_sha256=fingerprint.hexdigest())


@contextmanager
def _market_context(args):
    """Bind archive identity and causal membership to saved public instrument snapshots."""
    from quantinsight.market_data.bybit_universe import bybit_universe_at, load_bybit_universe
    from quantinsight.trade_flow import bybit_linear_books

    snapshots = {}
    for source in args.universe or ():
        snapshot = load_bybit_universe(source)
        snapshots[snapshot.snapshot_id] = snapshot
    contracts = {}
    if args.command in {"replay", "native-check", "verify-archive", "as-known"}:
        paths = (args.metrics if args.command == "as-known" else
                 [args.dataset] if args.command == "verify-archive" else args.dataset)
        schema = METRICS_VERSION if args.command == "as-known" else VERSION
        for path in paths:
            data = load_day(path, schema=schema)
            if args.command == "as-known" and data["collected_at_ms"] > args.decision_ms:
                continue
            ref = data.get("universe_selection")
            if ref is None:
                # Legacy captures predate the catalog. Only their original admitted books apply.
                if data["symbol"] not in LEGACY_CAPTURE_SYMBOLS:
                    raise ValueError("dynamic book archive is missing its universe selection")
                continue
            snapshot = snapshots.get(ref["snapshot_id"])
            capture_cut = data.get("analysis_at_ms", data.get("collected_at_ms"))
            if snapshot is None or ref["selected_at_ms"] > capture_cut:
                raise ValueError("supply the pinned universe snapshot for this capture")
            member = snapshot.contract_at(data["symbol"], decision_at_ms=ref["selected_at_ms"],
                                          max_age_ms=ref["max_age_ms"])
            prior = contracts.get(member.symbol)
            if prior and (prior.base_asset, prior.launch_time_ms) != (member.base_asset, member.launch_time_ms):
                raise ValueError("archive crosses instrument listing identities")
            contracts[member.symbol] = member
    args.selection = None
    if args.command == "manifest" and args.at_ms is not None and not snapshots:
        raise ValueError("--at-ms requires --universe")
    if snapshots and args.command in {"manifest", "freeze", "capture-metrics", "as-known"}:
        at = args.decision_ms if args.command == "as-known" else now_ms()
        if args.command == "manifest" and args.at_ms is not None:
            at = args.at_ms
        age = args.universe_max_age_ms
        snapshot = bybit_universe_at(snapshots.values(), decision_at_ms=at, max_age_ms=age)
        args.selection = dict(snapshot_id=snapshot.snapshot_id, selected_at_ms=at, max_age_ms=age)
        args.catalog = snapshot
        if args.command != "manifest":
            member = snapshot.contract_at(args.symbol, decision_at_ms=at, max_age_ms=age)
            if member.symbol in contracts and contracts[member.symbol].launch_time_ms != member.launch_time_ms:
                raise ValueError("decision and archive refer to different Bybit listings")
            if args.command == "freeze":
                start = unix_ms(datetime.combine(date.fromisoformat(args.day), datetime.min.time(), tzinfo=timezone.utc))
                if member.launch_time_ms >= start + DAY:
                    raise ValueError("archive precedes the instrument launch")
            contracts[member.symbol] = member
    if contracts:
        with bybit_linear_books(contracts.values()):
            yield
    else:
        yield


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    manifest = sub.add_parser("manifest", help="print the versioned machine-readable Factory feature contract")
    manifest.add_argument("--at-ms", type=int)
    grab = sub.add_parser("freeze")
    grab.add_argument("--archive", type=Path, required=True)
    grab.add_argument("--day", required=True)
    grab.add_argument("--symbol", required=True)
    grab.add_argument("--sha256")
    grab.add_argument("--output", type=Path, required=True)
    read = sub.add_parser("replay")
    read.add_argument("dataset", type=Path, nargs="+", help="UTC daily archives in chronological order")
    read.add_argument("--analysis-at-ms", type=int, help="common reconciliation cutoff; required for multiple days")
    read.add_argument("--minutes", type=int, default=120)
    read.add_argument("--output", type=Path)
    check = sub.add_parser("native-check", help="verify fixed conditions with the installed Python mm_engine")
    check.add_argument("dataset", type=Path, nargs="+")
    check.add_argument("--analysis-at-ms", type=int)
    verify = sub.add_parser("verify-archive", help="rebuild all 1440 buckets against the pinned source CSV")
    verify.add_argument("dataset", type=Path)
    verify.add_argument("--archive", type=Path, required=True)
    capture = sub.add_parser("capture-metrics", help="freeze a prospective OI, ticker and settlement capture")
    capture.add_argument("--symbol", required=True)
    capture.add_argument("--output", type=Path, required=True)
    known = sub.add_parser("as-known", help="project a real Trade Flow publication journal and frozen metric captures")
    known.add_argument("--symbol", required=True)
    known.add_argument("--metrics", type=Path, nargs="+", required=True)
    known.add_argument("--flow-db", type=Path, required=True)
    known.add_argument("--metadata-known-ms", type=int, required=True)
    known.add_argument("--segment", required=True)
    known.add_argument("--end-ms", type=int, required=True)
    known.add_argument("--decision-ms", type=int, required=True)
    for mode in (manifest, grab, read, check, verify, capture, known):
        mode.add_argument("--universe", type=Path, action="append",
                          help="public instrument catalog JSON or JSON.gz; repeat for independently frozen vintages")
    for mode in (manifest, grab, capture, known):
        mode.add_argument("--universe-max-age-ms", type=int, default=DAY)
    args = parser.parse_args()
    with _market_context(args):
        run(args)


def run(args):
    if args.command == "manifest":
        from quantinsight.derivatives.bybit_strategy import feature_manifest
        selection = (dict(universe=args.catalog, decision_at_ms=args.selection["selected_at_ms"],
                          max_age_ms=args.selection["max_age_ms"]) if args.selection else {})
        print(json.dumps(feature_manifest(**selection), indent=2))
        return
    if args.command == "freeze":
        print(json.dumps(freeze(args)))
        return
    if args.command == "capture-metrics":
        print(json.dumps({"dataset_id": capture_now(args.symbol, args.output, selection=args.selection)}))
        return
    if args.command == "as-known":
        print(json.dumps(known_receipt(args).to_dict(), separators=(",", ":")))
        return
    if args.command == "verify-archive":
        data = load_day(args.dataset)
        if sha256_file(args.archive) != data["archive_sha256"]:
            raise ValueError("source CSV digest differs from the pinned copy")
        book = book_for("bybit", data["symbol"])
        buckets, rows = read_daily_trades(args.archive, book, data["start_ms"], data["received_at_ms"])
        if rows != data["source_rows"]:
            raise ValueError("source record count changed")
        for b, expected in zip(buckets, data["minutes"], strict=True):
            if replace(b, available_at_ms=expected["available_at_ms"]).to_dict() != expected:
                raise ValueError(f"bucket differs at UTC minute {b.start_ms}")
        print(json.dumps(dict(dataset_id=data["dataset_id"], source_rows=rows, checked_minutes=len(buckets),
                              distinct_trades=sum(b.record_count for b in buckets))))
        return
    replay = DailyReplay.open(args.dataset, analysis_at_ms=args.analysis_at_ms)
    if args.command == "native-check":
        print(json.dumps(native_check(replay)))
        return
    if args.output is None:
        result = replay_summary(replay, args.minutes)
    else:
        # Exclusive publish after validation. An invalid later day leaves no partial output.
        with NamedTemporaryFile(mode="w", dir=args.output.parent) as temp:
            result = replay_summary(replay, args.minutes, temp)
            temp.flush()
            os.link(temp.name, args.output)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
