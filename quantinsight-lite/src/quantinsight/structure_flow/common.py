"""Wire identities and clocks shared by the independent detectors. Times are UTC Unix ms."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass
from decimal import Decimal
from enum import Enum
from hashlib import sha256
import json
from types import MappingProxyType

from quantinsight.trade_flow import Instrument as Book, bybit_linear_listing, market_instrument
from quantinsight.trade_flow.domain import (
    _book_from_key, binance_heatmap_instrument, perpetual_book, perpetual_listing,
)

SCHEMA_VERSION = "structure_flow.v1"
VALID_STATUSES = {"VALID", "WARMUP", "PARTIAL", "STALE", "AMBIGUOUS", "UNAVAILABLE"}


def book_for(venue: str, symbol: str) -> Book:
    if perpetual_listing(venue, symbol) is not None:
        return perpetual_book(venue, symbol)
    if venue == "binance":
        return binance_heatmap_instrument(symbol)
    if venue != "bybit" or not (
            symbol in ("BTCUSDT", "ETHUSDT") or bybit_linear_listing(symbol) is not None):
        raise ValueError("expected a supported Binance USD-M or admitted Bybit linear USDT contract")
    return market_instrument(venue, "linear", symbol[:-4])


def require_book(book: Book) -> Book:
    if not isinstance(book, Book) or book != book_for(book.venue, book.symbol):
        raise ValueError("unexpected economic book")
    return book


def require_tick(book: Book, tick: Decimal) -> None:
    native = perpetual_listing(book.venue, book.symbol)
    if native is not None:
        if tick != native.tick_size:
            raise ValueError("detector tick_size differs from the admitted native listing")
        return
    listing = bybit_linear_listing(book.symbol) if book.venue == "bybit" else None
    if listing is not None and tick != listing.tick_size:
        raise ValueError("detector tick_size differs from the admitted Bybit listing")


def read_book(key: str) -> Book:
    if key.startswith("bybit:linear:STOCK"):
        return _book_from_key(key)
    venue, _, symbol = key.split(":")
    book = book_for(venue, symbol)
    if book.book != key:
        raise ValueError("incompatible product")
    return book


def wire(obj):
    if isinstance(obj, Book):
        return obj.book
    if isinstance(obj, Decimal):
        if not obj.is_finite():
            raise ValueError("nonfinite decimal")
        s = format(obj, "f")
        return (s.rstrip("0").rstrip(".") if "." in s else s) if obj else "0"
    if isinstance(obj, Enum):
        return wire(obj.value)
    if is_dataclass(obj):
        return {f.name: wire(getattr(obj, f.name)) for f in fields(obj)
                if not f.metadata.get("omit_none") or getattr(obj, f.name) is not None}
    if isinstance(obj, Mapping):
        return {k: wire(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [wire(v) for v in obj]
    return obj


def frozen(value):
    if isinstance(value, Mapping):
        return MappingProxyType({k: frozen(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(frozen(v) for v in value)
    return value


# Scalar fields computed as Decimal by the native detectors. Nested snapshots
# such as last_mss and broken_swing are embedded wire receipts in both modes.
_DECIMAL_FEATURES = frozenset("""
    lower upper cluster_strength_raw cluster_strength_score cluster_strength_percentile
    cluster_bin_width cluster_center cluster_width cluster_observed_age_seconds
    cluster_staleness_seconds cluster_distance_atr approach_rate_atr_per_bar overshoot_atr
    origin_open candle_open candle_high candle_low candle_close eps_pen eps_reclaim atr_ref
    break_buffer_price break_distance_price break_distance_atr level failure_buffer_price
""".split())


def _read_measures(record):
    return {key: Decimal(value) if key in _DECIMAL_FEATURES and isinstance(value, str) else value
            for key, value in record.items()}


def canonical_hash(obj) -> str:
    return sha256(json.dumps(wire(obj), ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def stable_id(*parts) -> str:
    return canonical_hash(parts)


def clock(t):
    if type(t) is not int or not 0 <= t < 2**63-1:
        raise ValueError("expected Unix milliseconds")
    return t


@dataclass(frozen=True, slots=True)
class Candle:
    book: Book
    timeframe_minutes: int
    price_basis: str
    start_ms: int
    end_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    received_at_ms: int
    available_at_ms: int
    source_id: str
    revision: int = 1
    closed: bool = True
    clock_kind: str = "observed"
    last_trade_ms: int | None = None
    source_event_ms: int | None = None
    schema_version: str = "structure_flow.candle.v1"

    def __post_init__(self):
        require_book(self.book)
        if self.schema_version != "structure_flow.candle.v1":
            raise ValueError("unsupported candle schema")
        if type(self.timeframe_minutes) is not int or not 1 <= self.timeframe_minutes <= 1440:
            raise ValueError("invalid timeframe in minutes")
        step = self.timeframe_minutes * 60_000
        for t in (self.start_ms, self.end_ms, self.received_at_ms, self.available_at_ms):
            clock(t)
        if self.start_ms % step or self.end_ms != self.start_ms + step:
            raise ValueError("expected UTC aligned half-open candle interval")
        if self.price_basis not in ("LAST", "MARK", "INDEX") or self.clock_kind not in ("observed", "reconciled", "simulated"):
            raise ValueError("invalid price basis or clock provenance")
        if type(self.closed) is not bool or type(self.revision) is not int or self.revision < 1 or not self.source_id:
            raise ValueError("invalid candle publication")
        if self.available_at_ms < max(self.received_at_ms, self.end_ms if self.closed else self.start_ms):
            raise ValueError("publication precedes required inputs")
        if self.source_event_ms is not None and clock(self.source_event_ms) > self.available_at_ms:
            raise ValueError("publication precedes source message")
        if self.last_trade_ms is not None and not self.start_ms <= clock(self.last_trade_ms) < self.end_ms:
            raise ValueError("last trade outside candle")
        for name in ("open", "high", "low", "close"):
            value = Decimal(str(getattr(self, name)))
            if not value.is_finite() or value <= 0 or len(value.as_tuple().digits) > 38 or abs(value.adjusted()) > 36:
                raise ValueError("invalid candle price")
            object.__setattr__(self, name, value)
        if not self.low <= min(self.open,self.close) <= max(self.open,self.close) <= self.high:
            raise ValueError("inconsistent candle range")

    def to_dict(self):
        return wire(self)

    @property
    def evidence_id(self):
        return stable_id("candle", self)

    @classmethod
    def from_dict(cls, row):
        return cls(**{**row, "book": read_book(row["book"])})


@dataclass(frozen=True, slots=True)
class Event:
    event_id: str
    kind: str
    entity_id: str
    book: Book
    timeframe_minutes: int
    price_basis: str
    start_ms: int
    end_ms: int
    bar_start_ms: int
    bar_end_ms: int
    confirmed_at_ms: int
    received_at_ms: int
    available_at_ms: int
    evidence_ids: tuple[str, ...]
    values: dict
    nature: str
    valid_until_ms: int | None
    detector_version: str
    config_hash: str
    revision: str
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self):
        object.__setattr__(self, "values", frozen(self.values))

    @classmethod
    def make(cls, candle: Candle, *, kind, entity_id, detector_version, config_hash, available_at_ms,
             evidence_ids, values, start_ms=None, end_ms=None, confirmed_at_ms=None,
             nature="observed", valid_until_ms=None):
        start = candle.start_ms if start_ms is None else start_ms
        end = candle.end_ms if end_ms is None else end_ms
        confirmed = candle.end_ms if confirmed_at_ms is None else confirmed_at_ms
        if not clock(start) <= clock(end) <= clock(confirmed) <= clock(available_at_ms) or available_at_ms < candle.available_at_ms:
            raise ValueError("event clocks contradict dependencies")
        eid = stable_id(detector_version, config_hash, candle.book, candle.price_basis, candle.timeframe_minutes,
                        entity_id, kind, candle.start_ms)
        evidence = tuple(dict.fromkeys(evidence_ids))
        revision = stable_id(eid, start, end, confirmed, candle.received_at_ms, available_at_ms, values,
                             evidence, valid_until_ms, nature)
        return cls(eid, kind, entity_id, candle.book, candle.timeframe_minutes, candle.price_basis, start, end,
                   candle.start_ms, candle.end_ms, confirmed, candle.received_at_ms, available_at_ms,
                   evidence, dict(values), nature, valid_until_ms, detector_version, config_hash, revision)

    def to_dict(self):
        return wire(self)

    @classmethod
    def from_dict(cls, row):
        return cls(**{**row, "book": read_book(row["book"]), "evidence_ids": tuple(row["evidence_ids"]),
                      "values": _read_measures(row["values"])})


@dataclass(frozen=True, slots=True)
class DetectorFrame:
    book: Book
    timeframe_minutes: int
    price_basis: str
    detector_version: str
    config_hash: str
    bar_start_ms: int
    bar_end_ms: int
    available_at_ms: int
    status: str
    reasons: tuple[str, ...]
    features: dict
    events: tuple[Event, ...]
    evidence_ids: tuple[str, ...]
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self):
        object.__setattr__(self, "features", frozen(self.features))
        if self.status not in VALID_STATUSES or any(e.available_at_ms > self.available_at_ms for e in self.events):
            raise ValueError("invalid detector status or publication")

    @property
    def revision(self):
        return canonical_hash(self)

    def to_dict(self):
        return {**wire(self),"revision":self.revision}

    @classmethod
    def from_dict(cls, row):
        data = dict(row)
        revision = data.pop("revision",None)
        features = _read_measures(row["features"])
        if "episodes" in features:
            features["episodes"] = tuple(_read_measures(ep) for ep in features["episodes"])
        for name in ("selected_above", "selected_below"):
            if features.get(name) is not None:
                features[name] = _read_measures(features[name])
        frame = cls(**{**data, "features": features, "book": read_book(row["book"]), "reasons": tuple(row["reasons"]),
                      "events": tuple(Event.from_dict(e) for e in row["events"]), "evidence_ids": tuple(row["evidence_ids"])})
        if revision is not None and frame.revision != revision:
            raise ValueError("frame revision differs from its content")
        return frame
