"""Canonical identity and composition of Trade Flow series over homologated books."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum
from hashlib import sha256
import json
from typing import ClassVar, Literal

from .domain import MINUTE_MS, Instrument, Unit, bybit_linear_listing, market_instrument


class QualityPolicy(str, Enum):
    STRICT = "strict"
    PARTIAL = "partial"


Market = Literal["spot", "linear"]
Conversion = Literal["base", "quote", "native_usd", "observed", "parity"]
BookSelector = Instrument | str

# Pin this composition independently of future additions to the adapter catalog.
_VENUES = {
    "spot": ("binance", "bybit", "coinbase", "kraken", "okx"),
    "linear": ("binance", "bingx", "bybit", "hyperliquid", "okx"),
}
_COINBASE_APIS = {"coinbase-exchange", "coinbase-advanced"}
_DAY_MINUTES = 1440
_MAX_MS = 2**63 - 1


def _asset(value: str) -> str:
    if isinstance(value, str):
        result = value.strip().upper()
        if result in ("BTC", "ETH", "SOL") or bybit_linear_listing(result + "USDT") is not None:
            return result
        if result == "XBT":
            return "BTC"
    raise ValueError(f"unsupported Trade Flow asset {value!r}")


def _market(value: str) -> Market:
    if isinstance(value, str):
        result = value.strip().lower()
        if result == "spot":
            return "spot"
        if result in ("linear", "perp", "perpetual", "perpetuals"):
            return "linear"
    raise ValueError(f"unsupported Trade Flow market {value!r}")


def resolve_book(asset: str, market: str, selector: BookSelector) -> Instrument:
    """Resolve a venue, canonical book key, or audited venue-qualified alias.

    E.g. coinbase-advanced:spot:BTC-USDC selects the canonical Coinbase USD
    matches book. Its USDC subscription alias applies to Advanced public data.
    A selector names the expected economic book. It never starts a different feed.
    """
    base, family = _asset(asset), _market(market)
    if isinstance(selector, Instrument):
        book = market_instrument(selector.venue, family, base)
        if selector != book:
            raise ValueError(f"{selector.book} is outside {base}/{family}")
        return book
    if not isinstance(selector, str):
        raise ValueError("a book selector must be a venue name, canonical book key, or Instrument")
    parts = selector.strip().split(":")
    route = parts[0].lower().replace("_", "-")
    venue = "coinbase" if route in _COINBASE_APIS else route
    book = market_instrument(venue, family, base)
    if len(parts) == 1 or selector.strip().lower() == book.book.lower():
        return book
    if len(parts) != 3:
        raise ValueError(f"unsupported book selector {selector!r}")
    market_token, symbol = parts[1].lower(), parts[2].upper()
    if venue == "binance" and market_token in ("usd-m", "usd_m") or venue == "okx" and market_token == "swap":
        market_token = "linear"
    if _market(market_token) != family:
        raise ValueError(f"{selector!r} is outside {base}/{family}")
    aliases = {book.symbol}
    if route == "coinbase-advanced":
        aliases.add(f"{base}-USDC")
    elif venue == "kraken":
        aliases.update((base + "USD", base + "-USD"))
        if base == "BTC":
            aliases.update(("XBT/USD", "XBT-USD", "XBTUSD", "XXBTZUSD"))
        elif base == "ETH":
            aliases.add("XETHZUSD")
    if symbol not in aliases:
        raise ValueError(f"{selector!r} does not identify the admitted book {book.book}")
    return book


def _identity_hash(data: dict) -> str:
    document = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(document.encode("utf-8")).hexdigest()


def _integer(value: int, name: str, low: int = 0, high: int = _MAX_MS) -> None:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer in [{low}, {high}]")


@dataclass(frozen=True, slots=True, init=False)
class SeriesSpec:
    """Fixed universe, valuation policy and UTC time grid of one derived series.

    Choose exactly one explicit minute anchor or UTC session start in minutes
    after midnight. Relative periods start at that anchor. Session periods must
    divide the day. Each change to the economic membership changes composition_id.
    Unit 'quote' requires one quote asset. USD defaults to observed conversion,
    accepting native USD from USD books and causal observed rates from others.
    """

    calculation_version: ClassVar[str] = "trade_flow.aggregate.v1"
    asset: str
    market: Market
    books: tuple[Instrument, ...]
    unit: Unit
    conversion: Conversion
    policy: QualityPolicy
    composition_version: str
    segment: str
    anchor_ms: int | None
    session_offset_minutes: int | None
    period_minutes: int
    rolling_minutes: int | None
    max_delay_ms: int | None
    composition_id: str = field(init=False)
    series_id: str = field(init=False)

    def __init__(
        self, asset: str, market: str, *,
        books: Iterable[BookSelector] | BookSelector | None = None,
        unit: Unit = "usd", conversion: Conversion | None = None,
        policy: QualityPolicy | str = QualityPolicy.STRICT,
        composition_version: str = "1", segment: str = "default",
        anchor_ms: int | None = None, session_offset_minutes: int | None = None,
        period_minutes: int = 1, rolling_minutes: int | None = None, max_delay_ms: int | None = None,
    ):
        asset, family = _asset(asset), _market(market)
        inputs = _VENUES[family] if books is None else books
        if isinstance(inputs, (str, Instrument)):
            inputs = (inputs,)
        selected = set()
        for selector in inputs:
            book = resolve_book(asset, family, selector)
            if book in selected:
                raise ValueError(f"duplicate economic book {book.book}")
            selected.add(book)
        if not selected:
            raise ValueError("the expected universe must contain at least one book")
        universe = tuple(sorted(selected, key=lambda book: book.book))
        quotes = {book.quote_asset for book in universe}
        if conversion is None:
            conversion = "observed" if unit == "usd" else unit
        if unit not in ("base", "quote", "usd"):
            raise ValueError("unit must be base, quote or usd")
        if unit == "usd":
            if conversion not in ("native_usd", "observed", "parity"):
                raise ValueError("USD requires a native_usd, observed, or parity valuation policy")
            if conversion == "native_usd" and quotes != {"USD"}:
                raise ValueError("native_usd requires USD-quoted books")
        elif conversion != unit or unit == "quote" and len(quotes) != 1:
            raise ValueError("base and quote units require one common asset and its native valuation")
        if not isinstance(policy, str):
            raise ValueError("quality policy must be strict or partial")
        quality = QualityPolicy(policy.lower())
        if (anchor_ms is None) == (session_offset_minutes is None):
            raise ValueError("choose one explicit UTC anchor or session start")
        if anchor_ms is not None:
            _integer(anchor_ms, "anchor_ms")
            if anchor_ms % MINUTE_MS:
                raise ValueError("anchor_ms must coincide with a UTC minute boundary")
        _integer(period_minutes, "period_minutes", 1, _MAX_MS // MINUTE_MS)
        if session_offset_minutes is not None:
            _integer(session_offset_minutes, "session_offset_minutes", 0, _DAY_MINUTES - 1)
            if _DAY_MINUTES % period_minutes:
                raise ValueError("session periods must divide a UTC day")
        if rolling_minutes is not None:
            _integer(rolling_minutes, "rolling_minutes", 1, _MAX_MS // MINUTE_MS)
            if session_offset_minutes is not None and rolling_minutes > _DAY_MINUTES:
                raise ValueError("daily UTC sessions support rolling windows up to one day")
        if max_delay_ms is not None:
            _integer(max_delay_ms, "max_delay_ms")
        for label in (composition_version, segment):
            if not isinstance(label, str) or not label or label.strip() != label:
                raise ValueError("composition version and continuity segment require nonempty labels")

        object.__setattr__(self, "asset", asset)
        object.__setattr__(self, "market", family)
        object.__setattr__(self, "books", universe)
        object.__setattr__(self, "unit", unit)
        object.__setattr__(self, "conversion", conversion)
        object.__setattr__(self, "policy", quality)
        object.__setattr__(self, "composition_version", composition_version)
        object.__setattr__(self, "segment", segment)
        object.__setattr__(self, "anchor_ms", anchor_ms)
        object.__setattr__(self, "session_offset_minutes", session_offset_minutes)
        object.__setattr__(self, "period_minutes", period_minutes)
        object.__setattr__(self, "rolling_minutes", rolling_minutes)
        object.__setattr__(self, "max_delay_ms", max_delay_ms)
        object.__setattr__(self, "composition_id", _identity_hash(self._composition()))
        object.__setattr__(self, "series_id", _identity_hash(self._definition()))

    @property
    def unit_asset(self) -> str:
        if self.unit == "base":
            return self.asset
        return self.books[0].quote_asset if self.unit == "quote" else "USD"

    def anchor_for(self, timestamp_ms: int) -> int:
        """Return the declared anchor or the most recent chosen UTC session open."""
        _integer(timestamp_ms, "timestamp_ms")
        if self.anchor_ms is not None:
            return self.anchor_ms
        offset_ms = self.session_offset_minutes * MINUTE_MS
        day_ms = _DAY_MINUTES * MINUTE_MS
        anchor = (timestamp_ms - offset_ms) // day_ms * day_ms + offset_ms
        if anchor < 0:
            raise ValueError("the selected UTC session starts before the supported Unix epoch")
        return anchor

    def _composition(self) -> dict:
        return {
            "asset": self.asset, "market": self.market, "composition_version": self.composition_version,
            "books": [
                {"book": book.book, "namespace": book.namespace, "methodology": book.methodology,
                 "metadata_version": book.metadata_version, "record_kind": book.record_kind,
                 "base_asset": book.base_asset, "quote_asset": book.quote_asset, "settlement_asset": book.settlement_asset,
                 "native_unit": book.native_unit, "multiplier": str(book.multiplier)}
                for book in self.books
            ],
        }

    def _definition(self) -> dict:
        return {
            "calculation_version": self.calculation_version, "composition_id": self.composition_id,
            "unit": self.unit, "unit_asset": self.unit_asset, "conversion": self.conversion,
            "policy": self.policy.value, "anchor_ms": self.anchor_ms, "session_offset_minutes": self.session_offset_minutes,
            "segment": self.segment, "period_minutes": self.period_minutes, "rolling_minutes": self.rolling_minutes,
            "max_delay_ms": self.max_delay_ms,
        }

    def to_dict(self) -> dict:
        """JSON-safe identity, expected sources and pinned source methodologies."""
        return {**self._composition(), **self._definition(), "series_id": self.series_id}
