"""Clock and revision evidence for public heatmaps."""
from __future__ import annotations
import hashlib
import json
from datetime import UTC, datetime
from .liquidation_heatmap_v25 import STEP_MS


SOURCES = ("klines", "mark_price_klines", "oi_hist", "taker_flow_hist")


def digest(value) -> str:
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def instant(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("timezone_required")
    return parsed.astimezone(UTC)


def _iso_ms(value: int) -> str:
    return datetime.fromtimestamp(value / 1000, UTC).isoformat()


def source_clock(source, row):
    """Return source, period-start and exclusive period-end in milliseconds."""
    if source in ("klines", "mark_price_klines"):
        opened = int(row[0])
        if opened < 0 or opened % STEP_MS or int(row[6]) != opened + STEP_MS - 1:
            raise ValueError("invalid_kline_period")
        return opened, opened, opened + STEP_MS
    timestamp = int(row.get("timestamp", row.get("time")))
    start = (timestamp - (source == "oi_hist")) // STEP_MS * STEP_MS
    if start < 0:
        raise ValueError("invalid_statistics_period")
    return timestamp, start, start + STEP_MS


def observation_rows(capture):
    """Expose each archived observation with separate economic and receipt clocks."""
    raw = capture.get("source_data", {})
    for source in SOURCES:
        arrivals = capture.get("arrived_at", {}).get(source, {})
        for row in raw.get(source, ()):
            try:
                clock, start, end = source_clock(source, row)
                receipt = arrivals.get(str(clock))
                if receipt is not None:
                    instant(receipt)
            except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError):
                continue
            yield {
                "source": source,
                "source_at": _iso_ms(clock),
                "period_start_ms": start,
                "period_end_ms": end,
                "arrived_at": receipt,
                "persisted_at": capture.get("persisted_at"),
                "raw": row,
            }
