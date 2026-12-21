"""Build a reproducible, explicitly simulated tape from reconciled Bybit LAST klines."""
from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import replace
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from quantinsight.market_data.models import Exchange, ExchangeProduct, SourceMetadata, MarketDataQuality, MarketDataSourceType, OHLCV
from quantinsight.market_data.normalizers import normalize_timestamp
from quantinsight.trade_flow import bybit_linear_listing

from .bybit_factory_prices import sweep_step_ms
from .common import Candle, book_for, canonical_hash, clock, require_tick
from .feeds import candle_from_ohlcv
from .journal import StructureJournal
from .mss import MSSConfig
from .sweep import SweepConfig
from .zones import PivotClusterSource

_HISTORY_VERSION = "bybit.pivot_structure_{minutes}m.simulated.v1"


def recorded_bybit_klines(capture: Mapping, *, sweep_minutes: int = 15) -> tuple[OHLCV, ...]:
    """Decode one archived, unmodified V5 linear kline page for this sweep interval, preserving its download clock."""
    from quantinsight.data.providers.normalized_rest import normalize_bybit_kline_rows

    step = sweep_step_ms(sweep_minutes)
    url = urlsplit(capture["url"])
    query = parse_qs(url.query)
    response = capture["response"]
    if (capture.get("kind") != "recorded_bybit_rest_response" or url.scheme != "https" or
            url.hostname != "api.bybit.com" or url.path != "/v5/market/kline" or
            query.get("category") != ["linear"] or query.get("interval") != [str(sweep_minutes)] or
            str(response.get("retCode")) != "0"):
        raise ValueError(f"expected recorded Bybit linear {sweep_minutes}m LAST kline page")
    result = response["result"]
    symbol = result["symbol"]
    if (result.get("category") != "linear" or query.get("symbol") != [symbol] or
            not isinstance(result.get("list"), list) or len(result["list"]) > 1000):
        raise ValueError("invalid Bybit kline page identity or size")
    receipt = clock(capture["received_at_ms"])
    # A server generation timestamp is required to distinguish still-open values in an archive.
    generated = clock(response["time"])
    if generated > receipt:
        raise ValueError("Bybit response generation follows its local receipt")
    bounds = {}
    for key in ("start", "end", "limit"):
        if key in query:
            raw = query[key]
            if len(raw) != 1 or not raw[0].isascii() or not raw[0].isdigit():
                raise ValueError("invalid Bybit kline request bounds")
            bounds[key] = clock(int(raw[0]))
    if (bounds.get("start", 0) > bounds.get("end", 2**63 - 2) or
            len(result["list"]) > bounds.get("limit", 1000)):
        raise ValueError("Bybit kline page exceeds its request bounds")
    source = SourceMetadata(source_type=MarketDataSourceType.REST, endpoint="GET /v5/market/kline",
                            received_at=normalize_timestamp(receipt, unit="ms"), provider="bybit",
                            provider_namespace="bybit:linear",
                            metadata={"category": "linear", "response_time_ms": generated})
    rows = []
    for row in result["list"]:
        if (not isinstance(row, list) or len(row) < 7 or not isinstance(row[0], str)
                or not row[0].isascii() or not row[0].isdigit()):
            raise ValueError("invalid native Bybit kline row")
        start = clock(int(row[0]))
        if (start % step or start < bounds.get("start", 0) or start > bounds.get("end", generated)
                or start > generated):
            raise ValueError("Bybit kline start outside aligned request bounds")
        rows.append((start, row, source))
    return normalize_bybit_kline_rows(symbol, ExchangeProduct.PERPETUALS, str(sweep_minutes), rows)


def _higher_candle(bars: deque[Candle], minutes: int) -> Candle | None:
    last = bars[-1]
    count = minutes // last.timeframe_minutes
    step = minutes * 60_000
    if last.end_ms % step or len(bars) < count:
        return None
    members = tuple(bars)[-count:]
    first = members[0]
    # Source bars are unique, aligned to the source interval and strictly ordered.
    if first.start_ms != last.end_ms - step:
        return None
    return Candle(last.book, minutes, "LAST", first.start_ms, last.end_ms, first.open,
                  max(c.high for c in members), min(c.low for c in members), last.close,
                  last.received_at_ms, last.available_at_ms,
                  canonical_hash((_HISTORY_VERSION.format(minutes=last.timeframe_minutes), tuple(c.evidence_id for c in members))),
                  clock_kind="simulated")


def build_bybit_structure_history(path, symbol: str, rows: Iterable[OHLCV], *, analysis_at_ms: int,
                                  publication_delay_ms: int = 0, segment: str = "factory",
                                  swing_length: int = 20, mss_config: MSSConfig | None = None,
                                  sweep_config: SweepConfig | None = None,
                                  max_inputs: int = 32_768, sweep_minutes: int = 15) -> StructureJournal:
    """Prepare or reopen one fixed-cohort research segment; the caller owns the SQLite handle.

    Activate the chosen contract catalog first. Supply native 15m or 2h REST klines matching sweep_minutes, ordered or
    unordered, all from the same vintage. Their real receipt must fit the analysis cutoff.
    Only closed candles contribute. Missing bars are never constructed. The detector
    clock is simulated at close + delay; use perspective="reconciled". For as_known
    publish actual receipts to StructureJournal during capture instead.
    """
    clock(analysis_at_ms)
    clock(publication_delay_ms)
    sweep_step_ms(sweep_minutes)
    if type(max_inputs) is not int or max_inputs < 1 or not isinstance(segment, str) or not segment:
        raise ValueError("invalid history segment or capacity")
    listing = bybit_linear_listing(symbol)
    if listing is None:
        raise ValueError("activate a Bybit catalog containing the exact native symbol")
    book = book_for("bybit", symbol)
    sweep_config = sweep_config or SweepConfig(listing.tick_size)
    mss_config = mss_config or MSSConfig(listing.tick_size)
    require_tick(book, sweep_config.tick_size)
    require_tick(book, mss_config.tick_size)
    pivot = PivotClusterSource(book, sweep_minutes, "LAST", swing_length=swing_length)
    candles = {}
    for row in rows:
        if (not isinstance(row, OHLCV) or row.exchange is not Exchange.BYBIT or row.symbol != symbol or
                row.source_metadata.source_type is not MarketDataSourceType.REST or row.source_metadata.received_at is None):
            raise ValueError("expected native Bybit REST klines with recorded download receipt")
        original = candle_from_ohlcv(row, available_at_ms=analysis_at_ms, clock_kind="reconciled")
        if original.timeframe_minutes != sweep_minutes:
            raise ValueError(f"expected {sweep_minutes}m source klines")
        if (not original.closed or original.start_ms < listing.launch_time_ms or
                listing.delivery_time_ms is not None and original.end_ms > listing.delivery_time_ms):
            continue
        if row.quality not in (MarketDataQuality.HISTORICAL, MarketDataQuality.REAL_TIME) or row.raw_payload is None:
            raise ValueError("expected complete native klines with raw evidence")
        generated = row.source_metadata.metadata.get("response_time_ms")
        cutoff = generated if generated is not None else row.source_metadata.metadata.get("request_started_at_ms")
        if not original.end_ms <= clock(cutoff) <= original.received_at_ms:
            raise ValueError("closed Bybit kline requires a post-close request or response by the receipt")
        raw = row.raw_payload
        if (not isinstance(raw, (tuple, list)) or len(raw) < 7 or raw[0] != str(original.start_ms)
                or tuple(Decimal(v) for v in raw[1:7]) != (
                    row.open, row.high, row.low, row.close, row.volume, row.quote_volume)):
            raise ValueError("conflicting native and normalized Bybit kline")
        economic = original.start_ms
        publication = clock(original.end_ms + publication_delay_ms)
        source_id = f"{original.source_id}|receipt_ms={original.received_at_ms}|raw={canonical_hash(row.raw_payload)}"
        candle = replace(original, received_at_ms=publication, available_at_ms=publication,
                         source_event_ms=None, clock_kind="simulated", source_id=source_id)
        previous = candles.get(economic)
        if previous is not None and previous != candle:
            raise ValueError(f"conflicting Bybit {sweep_minutes}m vintages; choose a single source revision")
        candles[economic] = candle
        if 2 * len(candles) > max_inputs:
            raise ValueError("history exceeds configured segment capacity")
    ordered = [candles[t] for t in sorted(candles)]
    if not ordered:
        raise ValueError(f"no eligible closed Bybit {sweep_minutes}m candles")
    # Count emitted HTF bars before changing the destination tape.
    higher = {}
    higher_minutes = [tf for tf in (120, 240) if tf > sweep_minutes]
    window = deque(maxlen=240 // sweep_minutes)
    for candle in ordered:
        window.append(candle)
        higher[candle.end_ms] = [bar for tf in higher_minutes if (bar := _higher_candle(window, tf)) is not None]
    if 2 * len(ordered) + sum(map(len, higher.values())) > max_inputs:
        raise ValueError("history exceeds configured segment capacity")
    vintage = canonical_hash((_HISTORY_VERSION.format(minutes=sweep_minutes), segment, listing, analysis_at_ms, publication_delay_ms,
                              pivot.config_hash, tuple(c.evidence_id for c in ordered)))
    journal = StructureJournal(path, book, sweep_config=sweep_config, sweep_minutes=sweep_minutes,
                               mss_config=mss_config, known_at_ms=0,
                               history_kind="simulated", max_inputs=max_inputs, segment=vintage)
    try:
        for candle in ordered:
            at = candle.available_at_ms
            journal.publish(candle, published_at_ms=at)
            journal.publish(pivot.push(candle), published_at_ms=at)
            for aggregate in higher[candle.end_ms]:
                journal.publish(aggregate, published_at_ms=at)
    except BaseException:
        journal.close()
        raise
    return journal
