"""Read native Bybit chart history through the configured OMEX HTTP forward."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode

from .omex_data import EPOCH, OmexDataError, _numeric, _range, _symbol, _unique_keys, tunnel_opener, tunnel_origin
from .omex_reactions import BAR_MS, ENTRY_WINDOW_MS, FUNDING_MAX_AGE_MS, STRUCTURE_MS, Candle, Observation, Quote, Structure


CANDLES_PATH = "/v1/terminal/market/ohlcv"
FUNDING_PATH = "/v1/terminal/market/funding-history"
INTERVALS = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "2h": 120, "4h": 240, "1d": 1440}
FUNDING_ENDPOINTS = {"GET /v5/market/funding/history", "/v5/market/funding/history"}
CANDLE_PAGE_LIMIT = 960
FUNDING_PAGE_LIMIT = 1000
FUNDING_PAGE_MS = 14 * 86_400_000
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class ReconciledFunding:
    effective_ms: int
    received_at_ms: int | None
    value: Decimal
    evidence_id: str
    available_at_ms: None = None


@dataclass(frozen=True)
class MarketInputs:
    symbol: str
    candles: tuple[Candle, ...]
    structures: tuple[Structure, ...]
    funding: tuple[Observation, ...]
    source_hash: str
    coverage: dict
    quotes: tuple[Quote, ...] = ()
    position_flow: tuple[Observation, ...] = ()
    candle_perspective: str = "as_known"
    candle_receipts: dict[int, int | None] | None = None
    reconciled_funding: tuple[ReconciledFunding, ...] = ()


def _utc_ms(value, *, receipt=False):
    """Round receipts upward; economic boundaries must already be in milliseconds."""
    instant = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(instant, datetime) or instant.utcoffset() is None:
        raise ValueError("Missing observation clock")
    difference = instant.astimezone(UTC).replace(tzinfo=None) - EPOCH
    result = difference.days * 86_400_000 + difference.seconds * 1000 + (difference.microseconds + 999 * receipt) // 1000
    if result < 0 or (not receipt and difference.microseconds % 1000):
        raise ValueError("Clock falls outside supported UTC milliseconds")
    return result


def _utc(ms):
    return (EPOCH.replace(tzinfo=UTC) + timedelta(milliseconds=ms)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _digest(*fields):
    encoded = json.dumps(fields, separators=(",", ":"), sort_keys=True, default=str, allow_nan=False).encode()
    return sha256(encoded).hexdigest()


def _get(opener, origin, path, symbol, *, label, **query):
    params = urlencode({"venue": "bybit", "product": "perpetuals", "symbol": symbol, **query})
    try:
        with opener.open(f"{origin}{path}?{params}", timeout=25) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            received_here = (time.time_ns() + 999_999) // 1_000_000
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("Excessive response size")
        document = json.loads(raw, parse_float=Decimal, object_pairs_hook=_unique_keys)
        if not isinstance(document, dict) or document.get("instrument") != {
            "venue": "bybit", "product": "perpetuals", "symbol": symbol,
        }:
            raise ValueError("Foreign chart instrument")
        return document, received_here
    except HTTPError as exc:
        exc.close()
        raise OmexDataError(f"A rota OMEX de {label} da Bybit retornou HTTP {exc.code}.") from None
    except (OSError, URLError):
        raise OmexDataError(f"A rota OMEX de {label} da Bybit não respondeu pelo túnel.") from None
    except (TypeError, ValueError, RecursionError):
        raise OmexDataError(f"A resposta OMEX de {label} da Bybit não corresponde ao contrato histórico.") from None


def _candle(row, symbol, timeframe, start, end, received_here):
    minutes = INTERVALS[timeframe]
    width = minutes * 60_000
    opened, close = (_utc_ms(row[field]) for field in ("openTime", "closeTime"))
    receipt = _utc_ms(row["receivedAt"], receipt=True) if row.get("receivedAt") is not None else None
    if (row["isClosed"] is not True or opened % width or not start <= opened < end
            or close != opened + width - 1 or close >= end or (receipt is not None and receipt <= close)):
        raise ValueError("Invalid closed Bybit candle")
    o, h, low, c = (_numeric(row[field], positive=True) for field in ("open", "high", "low", "close"))
    if low > min(o, c) or h < max(o, c):
        raise ValueError("Invalid candle price range")
    evidence = f"omex:bybit-last:{_digest(symbol, timeframe, row)}"
    # The source receipt may be absent. Keep the real transport receipt on the row and expose that absence separately.
    received = received_here if receipt is None else receipt
    if received <= close:
        raise ValueError("Candle received before closing")
    return Candle(opened, received, o, h, low, c, evidence, minutes=minutes), receipt


def _funding(row, symbol, start, end):
    effective = _utc_ms(row["eventTime"])
    receipt = _utc_ms(row["receivedAt"], receipt=True) if row.get("receivedAt") is not None else None
    endpoint = row.get("sourceEndpoint")
    if (row["settled"] is not True or row["availableAt"] is not None or type(row["eventTimeMs"]) is not int
            or row["eventTimeMs"] != effective or not start <= effective < end
            or (receipt is not None and receipt < effective) or (endpoint is not None and endpoint not in FUNDING_ENDPOINTS)):
        raise ValueError("Invalid reconciled Bybit funding settlement")
    evidence = f"omex:bybit-funding:{_digest(symbol, row)}"
    return ReconciledFunding(effective, receipt, _numeric(row["fundingRate"]), evidence)


def _rows(document, field, limit):
    rows = document[field]
    if not isinstance(rows, list) or type(document["count"]) is not int or len(rows) != document["count"] or len(rows) > limit:
        raise ValueError("Invalid chart series size")
    return rows


def _read_candles(opener, origin, symbol, timeframe, start, end):
    width = INTERVALS[timeframe] * 60_000
    first, last = (start + width - 1) // width * width, end // width * width
    candles, source_receipts = [], {}
    pages = 0
    for begin in range(first, last, CANDLE_PAGE_LIMIT * width):
        stop = min(begin + CANDLE_PAGE_LIMIT * width, last)
        limit = (stop - begin) // width
        document, receipt = _get(opener, origin, CANDLES_PATH, symbol, label=f"candles {timeframe}",
                                 timeframe=timeframe, closedOnly="true", startTime=_utc(begin), endTime=_utc(stop), limit=limit)
        try:
            if document["timeframe"] != timeframe:
                raise ValueError("Unexpected chart timeframe")
            previous = None
            for row in _rows(document, "candles", limit):
                candle, original = _candle(row, symbol, timeframe, begin, stop, receipt)
                if previous is not None and candle.open_ms <= previous:
                    raise ValueError("Duplicate or out-of-order candle")
                previous = candle.open_ms
                candles.append(candle)
                source_receipts[candle.open_ms] = original
        except (ArithmeticError, KeyError, TypeError, ValueError):
            raise OmexDataError(f"A resposta OMEX de candles {timeframe} da Bybit não corresponde ao contrato histórico.") from None
        pages += 1
    return candles, source_receipts, pages


def _read_funding(opener, origin, symbol, start, end):
    points, pages = {}, []
    for begin in range(start, end, FUNDING_PAGE_MS):
        stop = min(begin + FUNDING_PAGE_MS, end)
        while begin < stop:
            document, _ = _get(opener, origin, FUNDING_PATH, symbol, label="funding",
                               startTime=_utc(begin), endTime=_utc(stop - 1), limit=FUNDING_PAGE_LIMIT)
            try:
                coverage = document["coverage"]
                reason, incomplete = coverage["stopReason"], coverage["incompleteRange"]
                if (document["perspective"] != "reconciled" or document["asKnownSupported"] is not False
                        or not isinstance(reason, str) or not reason or type(incomplete) is not bool):
                    raise ValueError("No valid reconciled funding perspective")
                items = [_funding(row, symbol, begin, stop) for row in _rows(document, "fundingRates", FUNDING_PAGE_LIMIT)]
                times = [row.effective_ms for row in items]
                if times != sorted(set(times)):
                    raise ValueError("Duplicate or out-of-order funding event")
            except (ArithmeticError, KeyError, TypeError, ValueError):
                raise OmexDataError("A resposta OMEX de funding da Bybit não corresponde ao contrato histórico.") from None
            points.update((item.effective_ms, item) for item in items)
            pages.append({"startMs": begin, "endMs": stop, "stopReason": reason, "incompleteRange": incomplete})
            if reason != "limit" or not incomplete or len(items) < FUNDING_PAGE_LIMIT:
                break
            stop = times[0]
    return tuple(points[event] for event in sorted(points)), pages


def structure_candles(candles):
    """Choose the earliest complete Bybit 2h observation for each UTC interval."""
    aggregated = defaultdict(list)
    candidates = {}
    for candle in candles:
        if candle.minutes == 120:
            candidates[candle.open_ms] = candle
        elif candle.minutes == 15:
            aggregated[candle.open_ms // STRUCTURE_MS * STRUCTURE_MS].append(candle)

    for opened, bars in aggregated.items():
        bars.sort(key=lambda bar: bar.open_ms)
        if [bar.open_ms for bar in bars] != list(range(opened, opened + STRUCTURE_MS, BAR_MS)):
            continue
        ready = max(bar.available_at_ms for bar in bars)
        native = candidates.get(opened)
        if native and native.available_at_ms <= ready:
            continue
        evidence = f"omex:bybit-2h-from-15m:{_digest(*(bar.evidence_id for bar in bars))}"
        candidates[opened] = Candle(opened, ready, bars[0].open, max(bar.high for bar in bars),
                                    min(bar.low for bar in bars), bars[-1].close, evidence, minutes=120)
    return tuple(candidates[opened] for opened in sorted(candidates))


@dataclass(frozen=True)
class Pivot:
    price: Decimal
    evidence: str


def _pivot(bars, side):
    prices = [getattr(bar, side) for bar in bars]
    pivot = prices[2]
    extreme = max if side == "high" else min
    if pivot != extreme(prices) or pivot in prices[3:]:
        return None
    evidence = f"omex:mss-pivot:{_digest(side, *(bar.evidence_id for bar in bars))}"
    return Pivot(pivot, evidence)


def derive_structures(candles):
    """Track confirmed two-bar swings and the directional break of prior pivots."""
    result = []
    previous = None
    for candle in structure_candles(candles):
        if previous is None or previous.end_ms != candle.open_ms:
            bars = deque(maxlen=5)
            latest, consumed = {}, set()
            protected = direction = None
            available = candle.available_at_ms
            previous = None
        available = max(available, candle.available_at_ms)
        levels = dict(latest)
        if protected is not None:
            levels["low" if direction == "BULLISH" else "high"] = protected
        crossed = []
        if previous is not None and (direction is not None or {"high", "low"} <= levels.keys()):
            for side, sign in (("high", 1), ("low", -1)):
                pivot = levels.get(side)
                if pivot and pivot not in consumed and sign * (previous.close - pivot.price) <= 0 < sign * (candle.close - pivot.price):
                    crossed.append((side, pivot))
        bars.append(candle)
        if len(bars) == bars.maxlen:
            for side in ("high", "low"):
                pivot = _pivot(bars, side)
                if pivot is not None:
                    latest[side] = pivot
        if len(crossed) == 1:
            side, pivot = crossed[0]
            consumed.add(pivot)
            direction = "BULLISH" if side == "high" else "BEARISH"
            protected = None
        if direction is not None and protected is None:
            opposite = latest.get("low" if direction == "BULLISH" else "high")
            if opposite not in consumed:
                protected = opposite
        high, low = latest.get("high"), latest.get("low")
        high_id, low_id = (pivot.evidence if pivot else "" for pivot in (high, low))
        evidence = f"omex:mss-2h:{_digest(candle.evidence_id, high_id, low_id, direction, available)}"
        result.append(Structure(candle.end_ms, available, candle.close, high.price if high else None,
                                low.price if low else None, direction or "UNKNOWN", evidence,
                                bool(high and low and len(crossed) < 2), high_id, low_id))
        previous = candle
    return tuple(result)


def read_market(origin, symbol, start_ms, end_ms):
    """Read historical Bybit market evidence via the HTTP tunnel, preserving its perspective."""
    origin = tunnel_origin({"SYFRA_OMEX_URL": origin})
    if origin is None:
        raise OmexDataError("Configure SYFRA_OMEX_URL para ler candles e funding da Bybit pelo túnel.")
    symbol = _symbol(symbol)
    start, end = _range(start_ms, end_ms)
    if start % BAR_MS or end % BAR_MS:
        raise OmexDataError("A janela Bybit deve começar e terminar na grade UTC de 15 minutos.")
    opener = tunnel_opener()
    candles, source_receipts, candle_pages = _read_candles(opener, origin, symbol, "15m", start, end)
    errors = {}
    try:
        native, _, structure_pages = _read_candles(opener, origin, symbol, "2h", start, end)
    except OmexDataError as exc:
        native, structure_pages = [], 0
        errors["candles2h"] = str(exc)
    try:
        funding, funding_pages = _read_funding(opener, origin, symbol, max(0, start - FUNDING_MAX_AGE_MS), end)
    except OmexDataError as exc:
        funding, funding_pages = (), []
        errors["funding"] = str(exc)
    candles = tuple(sorted((*candles, *native), key=lambda candle: (candle.open_ms, candle.minutes)))
    observed = Counter(candle.minutes for candle in candles)
    coverage = {
        "candles15m": observed[15], "nativeCandles2h": observed[120],
        "candlesLateForAdmission": sum(candle.available_at_ms >= candle.end_ms + ENTRY_WINDOW_MS for candle in candles),
        "missingSourceCandleReceipts": sum(receipt is None for receipt in source_receipts.values()),
        "candlePages": {"15m": candle_pages, "2h": structure_pages},
        "funding": 0, "reconciledFunding": len(funding),
        "fundingHistoryCoverage": funding_pages,
        **({"routeErrors": errors} if errors else {}),
    }
    evidence = _digest(symbol, [row.evidence_id for row in candles], [row.evidence_id for row in funding])
    return MarketInputs(symbol, candles, (), (), evidence, coverage, candle_perspective="reconciled",
                        candle_receipts=source_receipts, reconciled_funding=funding)
