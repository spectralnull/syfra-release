"""Maintain native QuantInsight public-trade journals for paper contracts."""
import argparse
import fcntl
import gzip
import json
import logging
import signal
import time
from pathlib import Path
from threading import Event, Thread

from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot, capture_bybit_universe
from quantinsight.structure_flow.common import book_for
from quantinsight.trade_flow.capture import capture_book

FLOW_RULE_ID = "zustmme.bybit.wick_flow.v3"

DAY = 86_400_000
log = logging.getLogger("zustmme.flow")


def read_json(path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text())


def publish(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False))
    tmp.replace(path)


def targets(state):
    factory = read_json(state / "factory.json", {})
    monitor = read_json(state / "monitor/status.json", {})
    symbols = {p["symbol"] for p in monitor.get("positions", [])}
    if factory.get("profile", {}).get("rule_version") == FLOW_RULE_ID:
        symbols.update(row["symbol"] for row in factory.get("approved", []) if row.get("rule_version") == FLOW_RULE_ID)
    return sorted(symbols)


def metadata(folder, contract, now):
    symbol = contract.symbol
    if Path(symbol).name != symbol or not symbol.endswith("USDT"):
        raise ValueError("invalid Bybit symbol")
    path = folder / (symbol + ".json")
    previous = read_json(path)
    listing = [symbol, contract.base_asset, contract.launch_time_ms, contract.symbol_id]
    db = folder / (symbol + ".sqlite")
    if previous and previous.get("listing") == listing and db.exists():
        return
    if db.exists():
        # The reader requires both metadata and the journal. Retire the metadata first.
        archived = folder / "archive" / (symbol + "-" + str(now))
        archived.mkdir(parents=True)
        for old in [path, db, Path(str(db) + "-wal"), Path(str(db) + "-shm"), Path(str(db) + "-journal")]:
            if old.exists():
                old.rename(archived / old.name)
    publish(path, {"symbol": symbol, "segment": f"bybit-{symbol}-{contract.launch_time_ms}-{now}",
                   "listing": listing, "metadata_known_ms": now})


def run_book(catalog, symbol, cut, folder, stopped):
    try:
        with catalog.activate(cut, max_age_ms=DAY):
            capture_book(book_for("bybit", symbol), folder / (symbol + ".sqlite"), stop=stopped)
    except Exception:
        log.exception("capture failed for %s", symbol)


def serve(state, stopped):
    folder = state / "derivatives/live"
    folder.mkdir(parents=True, exist_ok=True)
    lock = (folder / "capture.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    cached = folder / "catalog.json"
    catalog = None
    if cached.is_file():
        catalog = BybitUniverseSnapshot.from_dict(read_json(cached))
    elif (state / "catalog.json.gz").exists():
        with gzip.open(state / "catalog.json.gz") as stream:
            catalog = BybitUniverseSnapshot.from_dict(json.load(stream))
    workers, retry = {}, {}
    next_refresh = 0
    try:
        while not stopped.is_set():
            now = time.time_ns() // 1_000_000
            if now >= next_refresh and (catalog is None or now - catalog.observed_from_ms >= DAY // 2):
                try:
                    catalog = capture_bybit_universe()
                    publish(cached, catalog.to_dict())
                except Exception:
                    log.exception("could not refresh Bybit universe")
                next_refresh = now + 60_000
            cut = time.time_ns() // 1_000_000
            valid = catalog is not None and 0 <= cut - catalog.observed_from_ms <= DAY
            contracts = {row.symbol: row for row in catalog.members_at(cut, max_age_ms=DAY)} if valid else {}
            wanted = {s: contracts[s] for s in targets(state) if s in contracts}
            for symbol, (thread, stop, listing) in list(workers.items()):
                row = wanted.get(symbol)
                if row is None or (row.launch_time_ms, row.symbol_id) != listing:
                    stop.set()
                if not thread.is_alive():
                    del workers[symbol]
                    retry[symbol] = now + 15_000
            for symbol, row in wanted.items():
                if symbol in workers or retry.get(symbol, 0) > now:
                    continue
                metadata(folder, row, cut)
                stop = Event()
                thread = Thread(target=run_book, args=(catalog, symbol, cut, folder, stop), name=symbol, daemon=True)
                workers[symbol] = thread, stop, (row.launch_time_ms, row.symbol_id)
                thread.start()
                if stopped.wait(0.5):
                    break
            publish(folder / "status.json", {"updated_ms": cut, "catalog_valid": valid,
                                               "targets": len(wanted), "workers": sorted(workers)})
            stopped.wait(4)
    finally:
        for thread, stop, listing in workers.values():
            stop.set()
        for thread, stop, listing in workers.values():
            thread.join(timeout=3)
        lock.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-dir", required=True, type=Path)
    args = parser.parse_args()
    shutdown = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: shutdown.set())
    serve(args.state_dir, shutdown)
