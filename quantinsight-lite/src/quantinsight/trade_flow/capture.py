"""Public trade collection for the Bybit book selected by the worker."""
from dataclasses import asdict
from itertools import islice
from time import time_ns

from .bybit import BybitAdapter
from .collector import FlowCollector
from .domain import MINUTE_MS
from .store import SQLiteFlowStore

ADAPTERS = {"bybit": BybitAdapter}


def capture_book(book, path, *, seconds=None, stop=None):
    with ADAPTERS[book.venue]() as source, SQLiteFlowStore(path) as store:
        collector = FlowCollector(book, source, store)
        stats = collector.run(duration_seconds=seconds, stop=stop)
        end = time_ns() // 1_000_000
        earliest = max(0, (end // MINUTE_MS - 2) * MINUTE_MS)
        gaps = list(islice(store.gaps(book), 21))
        return {"book": book.book, "anchor_ms": store.recovery_anchor(book), "collector": stats,
                "state": store.metrics(book), "gaps": [asdict(g) for g in gaps[:20]], "more_gaps": len(gaps) > 20,
                "recent_buckets": [b.to_dict() for b in store.buckets(book, earliest, end + 1)]}
