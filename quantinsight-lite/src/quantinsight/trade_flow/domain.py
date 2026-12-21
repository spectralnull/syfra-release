"""Deterministic UTC minute trade flow on independent venue books.

All clocks are UTC Unix milliseconds. Numeric input is exact (decimal string,
integer or Decimal), limited to 38 significant digits, 28 integer places and
36 fractional places. Arithmetic traps inexact results; the caller's mutable
decimal context does not affect published values.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from decimal import Context, Decimal, Inexact, InvalidOperation, Overflow, ROUND_HALF_EVEN, localcontext
import json
import re
from typing import TYPE_CHECKING, Iterable, Iterator, Literal

from quantinsight.market_data.models import Exchange, ExchangeProduct, InstrumentIdentity, TradeSide

if TYPE_CHECKING:
    from quantinsight.market_data.bybit_universe import BybitContract

MINUTE_MS = 60_000
METHODOLOGY = "binance.agg_trade_flow.v1"
METADATA_VERSION = "binance.btcusdt.spot-usdm.v1"
_BINANCE_HEATMAP_IDENTITY = "binance.usdm.heatmap_identity.v1"
MAX_BUCKET_RECORDS = 100_000
Origin = Literal["live", "backfill", "replay"]
Coverage = Literal["unverified", "rest_verified", "input_verified", "gap"]
_VERIFIED = ("rest_verified", "input_verified")
_COVERAGES = ("unverified", "gap", *_VERIFIED)
_ANCILLARY = ("first_trade_id", "last_trade_id", "normal_quantity_base", "underlying_count")
Unit = Literal["base", "quote", "usd"]
_ZERO = Decimal(0)
_CONTEXT = Context(prec=224, rounding=ROUND_HALF_EVEN, traps=[InvalidOperation, Inexact, Overflow])


def _decimal(value: object, field: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, str, int)):
        raise TypeError(f"{field} requires an exact decimal string, Decimal or integer")
    try:
        number = Decimal(value)
    except (ValueError, InvalidOperation) as exc:
        raise ValueError(f"invalid {field}") from exc
    if (not number.is_finite() or len(number.as_tuple().digits) > 38
            or number.adjusted() >= 28 or number.as_tuple().exponent < -36):
        raise ValueError(f"{field} exceeds the finite trade-flow decimal bounds")
    return number


def _uint(value: int, field: str) -> None:
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise ValueError(f"{field} must be a nonnegative signed-64-bit integer")


# The configured contracts are pinned. Each public adapter checks the live listing
# (including its size multiplier) before opening a capture.
_FEEDS = {
    "binance": ("aggTrade", "aggregate"), "bybit": ("publicTrade", "individual"),
    "okx": ("trades-all", "individual"), "coinbase": ("matches", "individual"),
    "kraken": ("trade", "individual"), "hyperliquid": ("trades", "individual"),
    "bingx": ("trade", "individual"),
}
_ASSETS = ("BTC", "ETH", "SOL")
_MULTI_SPEC = "trade_flow.instruments.v2"
_MULTI_METHOD = "trade_flow.signed_volume.v2"
_SPECS = {}
_BYBIT_SPEC = "trade_flow.bybit_linear_usdt.v1"


@dataclass(slots=True)
class _BybitBookScope:
    listings: dict[str, BybitContract]
    books: dict[str, Instrument]


_BYBIT_BOOKS: ContextVar[_BybitBookScope | None] = ContextVar("quantinsight_bybit_linear_books", default=None)


def bybit_linear_listing(symbol: str) -> BybitContract | None:
    """Return the native listing in this task's admitted universe."""
    scope = _BYBIT_BOOKS.get()
    return scope.listings.get(symbol) if scope is not None else None


@contextmanager
def bybit_linear_books(contracts: Iterable[BybitContract]) -> Iterator[None]:
    """Install validated members for this task. Nested scopes replace their parent."""
    from quantinsight.market_data.bybit_universe import BybitContract

    listings = {}
    for contract in contracts:
        if not isinstance(contract, BybitContract) or contract.symbol in listings:
            raise ValueError("expected unique validated Bybit linear contracts")
        listings[contract.symbol] = contract
    token = _BYBIT_BOOKS.set(_BybitBookScope(listings, {}))
    native = _TRADFI_BOOKS.set(None)
    try:
        yield
    finally:
        _TRADFI_BOOKS.reset(native)
        _BYBIT_BOOKS.reset(token)


_TRADFI = "trade_flow.tradfi_usdt.v1:"


@dataclass(slots=True)
class _PerpetualBookScope:
    listings: dict
    by_base: dict
    books: dict


_TRADFI_BOOKS: ContextVar[_PerpetualBookScope | None] = ContextVar("quantinsight_tradfi_books", default=None)


def perpetual_listing(venue, symbol):
    """Only explicitly activated, revision-pinned, native perpetual instruments."""
    scope = _TRADFI_BOOKS.get()
    return None if scope is None else scope.listings.get((venue, symbol))


@contextmanager
def perpetual_books(contracts):
    from quantinsight.market_data.tradfi_perpetuals import PerpetualContract

    scope = _PerpetualBookScope({}, {}, {})
    for listing in contracts:
        if not isinstance(listing, PerpetualContract) or (listing.exchange, listing.symbol) in scope.listings:
            raise ValueError("expected unique native perpetual contracts")
        scope.listings[listing.exchange, listing.symbol] = listing
        scope.by_base[listing.exchange, listing.base_asset] = listing.symbol
    token = _TRADFI_BOOKS.set(scope)
    legacy = _BYBIT_BOOKS.set(None)
    try:
        yield
    finally:
        _BYBIT_BOOKS.reset(legacy)
        _TRADFI_BOOKS.reset(token)


def perpetual_book_key(venue, symbol, revision):
    return f"{venue}:linear.tradfi.{revision}:{symbol}"


def _perpetual_specification(listing):
    return listing.base_asset, listing.quote_asset, listing.units_per_contract, _TRADFI + listing.stock_revision


def perpetual_book(venue, symbol):
    listing = perpetual_listing(venue, symbol)
    if listing is None:
        raise ValueError("native perpetual outside the active catalog")
    books = _TRADFI_BOOKS.get().books
    if (venue, symbol) not in books:
        identity = InstrumentIdentity(exchange=Exchange(venue), product=ExchangeProduct.PERPETUALS, symbol=symbol)
        books[venue, symbol] = Instrument(identity, *_perpetual_specification(listing))
    return books[venue, symbol]


def stock_book_key(symbol, revision):
    """Private economic book key. Only Instrument.symbol goes to venue APIs.

    Keep the existing alphanumeric wire grammar for native replay validators.
    Qualifying the key prevents a relisted ticker from opening an old tape.
    """
    return f"bybit:linear:STOCK{revision.upper()}{symbol}"


def _bybit_specification(listing):
    if listing.symbol_type == "stock":
        return (listing.base_asset, listing.quote_asset, listing.units_per_contract,
                "trade_flow.bybit_stock_usdt.v1:" + listing.stock_revision)
    return listing.base_asset, listing.quote_asset, Decimal(1), _BYBIT_SPEC


def _specifications():
    for venue in _FEEDS:
        for market in ("spot", "linear"):
            if (venue in ("coinbase", "kraken") and market == "linear"
                    or venue in ("hyperliquid", "bingx") and market == "spot"):
                continue
            for asset in _ASSETS:
                product = ExchangeProduct.SPOT if market == "spot" else {
                    "binance": ExchangeProduct.USDS_M_FUTURES, "okx": ExchangeProduct.SWAP
                }.get(venue, ExchangeProduct.PERPETUALS)
                quote = "USD" if venue in ("coinbase", "kraken") else "USDT"
                symbol = asset + quote
                multiplier = Decimal(1)
                if venue == "okx":
                    symbol = f"{asset}-{quote}"
                    if market == "linear":
                        symbol += "-SWAP"
                        multiplier = Decimal({"BTC": "0.01", "ETH": "0.1", "SOL": "1"}[asset])
                elif venue in ("coinbase", "bingx"):
                    symbol = f"{asset}-{quote}"
                elif venue == "kraken":
                    symbol = f"{asset}/{quote}"
                elif venue == "hyperliquid":
                    symbol = asset
                identity = InstrumentIdentity(exchange=Exchange(venue), product=product, symbol=symbol)
                revision = METADATA_VERSION if venue == "binance" and asset == "BTC" else _MULTI_SPEC
                yield (venue, market, asset), identity, (asset, quote, multiplier, revision)


@dataclass(frozen=True, slots=True)
class Instrument:
    identity: InstrumentIdentity
    base_asset: str = "BTC"
    quote_asset: str = "USDT"
    multiplier: Decimal = Decimal(1)
    metadata_version: str = METADATA_VERSION

    def __post_init__(self):
        expected = _SPECS.get(self.identity)
        if (
            expected is None
            and self.metadata_version == _BINANCE_HEATMAP_IDENTITY
            and self.identity.exchange is Exchange.BINANCE
            and self.product is ExchangeProduct.USDS_M_FUTURES
            and re.fullmatch(r"[A-Z0-9]{1,20}USDT", self.symbol)
        ):
            expected = (self.symbol[:-4], "USDT", Decimal(1), _BINANCE_HEATMAP_IDENTITY)
        if self.identity.exchange is Exchange.BYBIT and self.product is ExchangeProduct.PERPETUALS:
            listing = bybit_linear_listing(self.symbol)
            if listing is not None and (expected is None or listing.symbol_type == "stock"):
                expected = _bybit_specification(listing)
        native = perpetual_listing(self.venue, self.symbol)
        if native is not None and self.product is ExchangeProduct.PERPETUALS:
            expected = _perpetual_specification(native)
        if expected != (self.base_asset, self.quote_asset, self.multiplier, self.metadata_version):
            raise ValueError("unsupported trade-flow instrument specification")

    @property
    def product(self):
        return self.identity.product

    @property
    def symbol(self):
        return self.identity.symbol

    @property
    def venue(self):
        return self.identity.exchange.value

    @property
    def market(self):
        return "spot" if self.product is ExchangeProduct.SPOT else "linear"

    @property
    def book(self):
        market = self.market
        if self.metadata_version.startswith(_TRADFI):
            return perpetual_book_key(self.venue, self.symbol, self.metadata_version.removeprefix(_TRADFI))
        if self.metadata_version.startswith("trade_flow.bybit_stock_usdt."):
            return stock_book_key(self.symbol, self.metadata_version.rsplit(":", 1)[1])
        elif self.venue == "binance" and market == "linear":
            market = "usd_m"
        elif self.venue == "hyperliquid":
            market = "linear:default"
        return f"{self.venue}:{market}:{self.symbol}"

    @property
    def feed(self):
        return _FEEDS[self.venue][0]

    @property
    def record_kind(self):
        return _FEEDS[self.venue][1]

    @property
    def native_unit(self):
        return "contracts" if self.venue == "okx" and self.market == "linear" else self.base_asset

    @property
    def settlement_asset(self):
        if self.market == "spot":
            return None
        return "USDC" if self.venue == "hyperliquid" else self.quote_asset

    @property
    def methodology(self):
        return METHODOLOGY if self.metadata_version == METADATA_VERSION else _MULTI_METHOD

    @property
    def namespace(self):
        return self.book + ":" + self.feed


_MARKETS = {}
for _key, _identity, _values in _specifications():
    _SPECS[_identity] = _values
    _MARKETS[_key] = Instrument(_identity, *_values)
_BOOKS = {instrument.book: instrument for instrument in _MARKETS.values()}


def binance_heatmap_instrument(symbol: str) -> Instrument:
    """Identify a native USD-M heatmap without adding a trade-flow feed."""
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9]{1,20}USDT", symbol):
        raise ValueError("expected a native Binance USD-M USDT symbol")
    configured = _MARKETS.get(("binance", "linear", symbol[:-4]))
    if configured is not None:
        return configured
    identity = InstrumentIdentity(exchange=Exchange.BINANCE, product=ExchangeProduct.USDS_M_FUTURES, symbol=symbol)
    return Instrument(identity, symbol[:-4], metadata_version=_BINANCE_HEATMAP_IDENTITY)


def market_instrument(venue: str, market: str, asset: str = "BTC") -> Instrument:
    """Resolve one configured economic book. Provider aliases cannot create a second series."""
    try:
        key = venue.lower(), market.lower(), asset.upper()
        native = _TRADFI_BOOKS.get()
        if native is not None and key[1] == "linear" and (key[0], key[2]) in native.by_base:
            return perpetual_book(key[0], native.by_base[key[0], key[2]])
        scope = _BYBIT_BOOKS.get()
        if scope is not None and key[:2] == ("bybit", "linear"):
            symbol = key[2] + "USDT"
            listing = scope.listings[symbol]
            if key not in _MARKETS or listing.symbol_type == "stock":
                books = scope.books
                if symbol not in books:
                    identity = InstrumentIdentity(exchange=Exchange.BYBIT, product=ExchangeProduct.PERPETUALS,
                                                  symbol=symbol)
                    books[symbol] = Instrument(identity, *_bybit_specification(listing))
                return books[symbol]
        return _MARKETS[key]
    except (KeyError, AttributeError) as exc:
        raise ValueError(f"unsupported trade-flow market {venue}/{market}/{asset}") from exc


def _book_from_key(key: str) -> Instrument:
    if ":linear.tradfi." in key:
        venue, _, symbol = key.split(":")
        book = perpetual_book(venue, symbol)
        if book.book != key:
            raise ValueError("invalid native perpetual book revision")
        return book
    if key.startswith("bybit:linear:"):
        symbol = key.removeprefix("bybit:linear:")
        scoped = re.fullmatch(r"STOCK[A-F0-9]{64}([A-Z0-9]+USDT)", symbol)
        if scoped:
            symbol = scoped.group(1)
        book = market_instrument("bybit", "linear", symbol.removesuffix("USDT"))
        if book.book != key:
            raise ValueError("invalid persisted Bybit book identity")
        return book
    return _BOOKS[key]


SPOT = market_instrument("binance", "spot")
USD_M = market_instrument("binance", "linear")


@dataclass(frozen=True, slots=True)
class USDConversion:
    """Rate in USD per USDT; the economic rate and its availability are separate clocks."""

    method: Literal["observed", "parity"]
    rate: Decimal
    as_of_ms: int
    available_at_ms: int | None = None
    max_age_ms: int = 60_000

    def __post_init__(self):
        rate = _decimal(self.rate, "FX rate")
        if self.method not in ("parity", "observed") or rate <= 0 or (self.method == "parity" and rate != 1):
            raise ValueError("invalid USD conversion method or rate")
        object.__setattr__(self, "rate", rate)
        _uint(self.as_of_ms, "FX as_of_ms")
        _uint(self.max_age_ms, "FX max_age_ms")
        if self.available_at_ms is None:
            object.__setattr__(self, "available_at_ms", self.as_of_ms)
        _uint(self.available_at_ms, "FX available_at_ms")
        if self.available_at_ms < self.as_of_ms:
            raise ValueError("FX rate precedes its reference time")


@dataclass(frozen=True, slots=True)
class Execution:
    instrument: Instrument
    native_id: int | str
    event_time_ms: int
    received_at_ms: int
    available_at_ms: int
    origin: Origin
    price: Decimal
    quantity_base: Decimal
    side: TradeSide
    first_trade_id: int | None = None
    last_trade_id: int | None = None
    underlying_count: int | None = None
    flags: tuple[str, ...] = ()
    conversion: USDConversion | None = None
    normal_quantity_base: Decimal | None = None
    stream_event_ms: int | None = None
    event_time_ns: int | None = None
    timestamp_precision: str = "ms"
    observation_kind: str = "update"
    source_sequence: int | str | None = None
    source_channel: str | None = None
    native_size: Decimal | None = None
    evidence_clocks: tuple[tuple[str, int], ...] = ()

    def __post_init__(self):
        if not isinstance(self.instrument, Instrument) or self.origin not in ("live", "backfill", "replay"):
            raise ValueError("unsupported trade-flow instrument or event origin")
        text_key = self.instrument.venue in ("bybit", "hyperliquid", "bingx")
        if text_key != isinstance(self.native_id, str):
            raise ValueError("native ID representation differs from the selected feed")
        if text_key:
            if not self.native_id or self.native_id != self.native_id.strip() or len(self.native_id) > 256:
                raise ValueError("invalid native execution identity")
        else:
            _uint(self.native_id, "native_id")
        if self.instrument.venue == "binance" and (self.timestamp_precision != "ms" or self.event_time_ns is not None):
            raise ValueError("the admitted Binance feed uses millisecond precision")
        if self.timestamp_precision not in ("ms", "us", "ns", "s"):
            raise ValueError("unsupported source clock precision")
        if self.event_time_ns is not None:
            _uint(self.event_time_ns, "event_time_ns")
            if self.event_time_ns // 1_000_000 != self.event_time_ms:
                raise ValueError("native time falls outside its UTC millisecond")
        if self.observation_kind not in ("update", "snapshot") or (
                self.source_channel is not None and (not isinstance(self.source_channel, str) or len(self.source_channel) > 128)):
            raise ValueError("invalid trade provenance")
        if self.source_sequence is not None and (type(self.source_sequence) not in (int, str)
                                                 or len(str(self.source_sequence)) > 128):
            raise ValueError("invalid message sequence")
        for name in ("event_time_ms", "received_at_ms", "available_at_ms"):
            _uint(getattr(self, name), name)
        if self.available_at_ms < self.received_at_ms:
            raise ValueError("available_at_ms precedes received_at_ms")
        for name in ("price", "quantity_base"):
            value = _decimal(getattr(self, name), name)
            if value <= 0:
                raise ValueError(f"{name} must be positive")
            object.__setattr__(self, name, value)
        if self.native_size is not None:
            native = _decimal(self.native_size, "native_size")
            with localcontext(_CONTEXT):
                if native <= 0 or native * self.instrument.multiplier != self.quantity_base:
                    raise ValueError("native trade size disagrees with the contract multiplier")
            object.__setattr__(self, "native_size", native if self.instrument.native_unit == "contracts" else None)
        elif self.instrument.native_unit == "contracts":
            raise ValueError("contract trade requires native size")
        if self.instrument.quote_asset == "USD" and self.conversion is not None:
            raise ValueError("a USD quoted execution already has native USD notional")
        if self.evidence_clocks:
            items = dict(self.evidence_clocks)
            if (len(items) != len(self.evidence_clocks) or set(items) - {"live", "backfill", "replay"}
                    or any(type(n) is not int or n < 0 for n in items.values())
                    or not self._compatible_clock_values(items)
                    or items.get(self.origin) != self.native_clock_ns):
                raise ValueError("contradictory clock witnesses")
            object.__setattr__(self, "evidence_clocks", tuple(sorted(items.items())))
        object.__setattr__(self, "side", TradeSide(self.side))
        if not isinstance(self.flags, (list, tuple)) or any(not isinstance(v, str) or not v for v in self.flags):
            raise ValueError("invalid execution flags")
        object.__setattr__(self, "flags", tuple(sorted(set(self.flags))))
        for name in ("first_trade_id", "last_trade_id", "underlying_count", "stream_event_ms"):
            if getattr(self, name) is not None:
                _uint(getattr(self, name), name)
        if self.first_trade_id is not None and self.last_trade_id is not None and self.first_trade_id > self.last_trade_id:
            raise ValueError("reversed native trade ID range")
        if self.instrument.record_kind == "individual":
            if self.underlying_count not in (None, 1):
                raise ValueError("individual trade represents exactly one execution")
            object.__setattr__(self, "underlying_count", 1)
        if self.underlying_count == 0:
            raise ValueError("one reported aggregate must contain at least one execution")
        if self.normal_quantity_base is not None:
            normal = _decimal(self.normal_quantity_base, "normal_quantity_base")
            if (self.instrument.venue, self.instrument.market) != ("binance", "linear") or not 0 <= normal <= self.quantity_base:
                raise ValueError("invalid Binance USD-M normal quantity")
            object.__setattr__(self, "normal_quantity_base", normal)
        if self.conversion is not None and not isinstance(self.conversion, USDConversion):
            raise TypeError("conversion requires USDConversion")

    @property
    def quantity_native(self) -> Decimal:
        return self.quantity_base if self.native_size is None else self.native_size

    @property
    def native_clock_ns(self):
        return self.event_time_ms * 1_000_000 if self.event_time_ns is None else self.event_time_ns

    @property
    def clock_tolerance_ns(self):
        return 1000 if self.instrument.venue in ("coinbase", "kraken") else 0

    def _compatible_clock_values(self, clocks):
        earliest, latest = min(clocks.values()), max(clocks.values())
        if latest - earliest > self.clock_tolerance_ns:
            return False
        first_ms, last_ms = earliest // 1_000_000, latest // 1_000_000
        if first_ms == last_ms:
            return True
        # Coinbase Exchange HTTP can round a WS timestamp into the adjacent
        # millisecond. Only an observed REST/WS pair may resolve that boundary.
        return (self.instrument.venue == "coinbase" and clocks.keys() == {"live", "backfill"}
                and first_ms // MINUTE_MS == last_ms // MINUTE_MS)

    @property
    def order_key(self):
        if self.instrument.venue == "coinbase":
            # Its numeric product trade ID preserves matching order when copies
            # of a batch round to adjacent milliseconds on different transports.
            return self.event_time_ms // MINUTE_MS, False, self.native_id
        clock = self.event_time_ms * 1_000_000 if self.clock_tolerance_ns else self.native_clock_ns
        return clock, isinstance(self.native_id, str), self.native_id

    @property
    def usd_method(self):
        if self.instrument.quote_asset == "USD":
            return "native_usd"
        return self.conversion.method if self.conversion is not None else None

    @property
    def notional_quote(self) -> Decimal:
        with localcontext(_CONTEXT):
            return self.price * self.quantity_base

    @property
    def notional_usd(self) -> Decimal | None:
        if self.instrument.quote_asset == "USD":
            return self.notional_quote
        fx = self.conversion
        if fx is None or fx.as_of_ms > self.event_time_ms or fx.available_at_ms > self.available_at_ms:
            return None
        if fx.method == "observed" and self.event_time_ms - fx.as_of_ms > fx.max_age_ms:
            return None
        with localcontext(_CONTEXT):
            return self.notional_quote * fx.rate

    def economic_key(self) -> tuple:
        """Native economics for replay reconciliation; transport and FX clocks may differ."""
        return (self.instrument.namespace, self.native_id, self.event_time_ms, self.price, self.quantity_base, self.side)

    def native_details(self) -> dict:
        """Known ancillary data may corroborate or contradict a later observation."""
        return {key: getattr(self, key) for key in _ANCILLARY if getattr(self, key) is not None}

    def compatible_with(self, other: Execution) -> bool:
        """Reconcile repeated observations under the same valuation and normalization policy."""
        if (self.instrument != other.instrument or self.native_id != other.native_id
                or self.price != other.price or self.quantity_base != other.quantity_base or self.side != other.side
                or self.conversion != other.conversion or self.flags != other.flags):
            return False
        left = dict(self.evidence_clocks or ((self.origin, self.native_clock_ns),))
        right = dict(other.evidence_clocks or ((other.origin, other.native_clock_ns),))
        if any(left[k] != right[k] for k in left.keys() & right.keys()):
            return False
        if not self._compatible_clock_values(left | right):
            return False
        # A feed may omit ancillary breakdowns. Two explicit, different values are a conflict.
        for field in _ANCILLARY:
            left, right = getattr(self, field), getattr(other, field)
            if left is not None and right is not None and left != right:
                return False
        return True

    def preferred_to(self, other: Execution) -> bool:
        """Choose the first compatible witness for identity and transport provenance.

        Earliest availability, then earliest receipt wins. At equal clocks, prefer
        more native breakdowns, then live over backfill over replay. Canonical
        JSON breaks any remaining tie, including numerically equal decimal spellings.
        """
        def rank(event: Execution):
            return (event.available_at_ms, event.received_at_ms,
                    -sum(getattr(event, field) is not None for field in _ANCILLARY),
                    ("live", "backfill", "replay").index(event.origin))

        left, right = rank(self), rank(other)
        if left != right:
            return left < right
        return json.dumps(self.to_dict(), sort_keys=True) < json.dumps(other.to_dict(), sort_keys=True)

    def to_dict(self) -> dict:
        fx = None if self.conversion is None else {**asdict(self.conversion), "rate": str(self.conversion.rate)}
        result = {"methodology": self.instrument.methodology, "metadata_version": self.instrument.metadata_version,
                "instrument": self.instrument.book, "namespace": self.instrument.namespace, "feed": self.instrument.feed,
                "record_kind": self.instrument.record_kind, "native_id": self.native_id, "precision": self.timestamp_precision, "timezone": "UTC",
                "base_asset": self.instrument.base_asset, "quote_asset": self.instrument.quote_asset,
                "multiplier": str(self.instrument.multiplier), "event_time_ms": self.event_time_ms,
                "received_at_ms": self.received_at_ms, "available_at_ms": self.available_at_ms, "origin": self.origin,
                "price": str(self.price), "quantity_base": str(self.quantity_base), "quantity_native": str(self.quantity_native),
                "native_unit": self.instrument.native_unit, "side": self.side.value,
                "first_trade_id": self.first_trade_id, "last_trade_id": self.last_trade_id,
                "underlying_count": self.underlying_count, "flags": list(self.flags), "conversion": fx,
                "notional_quote": str(self.notional_quote), "notional_usd": _wire(self.notional_usd),
                "normal_quantity_base": _wire(self.normal_quantity_base), "stream_event_ms": self.stream_event_ms}

        if self.instrument.metadata_version != METADATA_VERSION:
            result.update(event_time_ns=self.event_time_ns, observation_kind=self.observation_kind,
                          source_sequence=self.source_sequence, source_channel=self.source_channel,
                          settlement_asset=self.instrument.settlement_asset, usd_method=self.usd_method,
                          evidence_clocks=dict(self.evidence_clocks))
        return result

    @classmethod
    def from_dict(cls, row: dict) -> Execution:
        instrument = _book_from_key(row["instrument"])
        if row["methodology"] != instrument.methodology or row["metadata_version"] != instrument.metadata_version:
            raise ValueError("unsupported execution methodology or metadata revision")
        fx = row.get("conversion")
        result = cls(instrument=instrument, native_id=row["native_id"], event_time_ms=row["event_time_ms"],
                   received_at_ms=row["received_at_ms"], available_at_ms=row["available_at_ms"], origin=row["origin"],
                   price=row["price"], quantity_base=row["quantity_base"], side=TradeSide(row["side"]),
                   first_trade_id=row.get("first_trade_id"), last_trade_id=row.get("last_trade_id"),
                   underlying_count=row.get("underlying_count"), flags=tuple(row.get("flags", ())),
                   conversion=USDConversion(**fx) if fx is not None else None,
                   normal_quantity_base=row.get("normal_quantity_base"), stream_event_ms=row.get("stream_event_ms"),
                   event_time_ns=row.get("event_time_ns"), timestamp_precision=row["precision"],
                   observation_kind=row.get("observation_kind", "update"), source_sequence=row.get("source_sequence"),
                   source_channel=row.get("source_channel"), evidence_clocks=tuple(row.get("evidence_clocks", {}).items()),
                   native_size=row["quantity_native"] if instrument.native_unit == "contracts" else None)
        if row != result.to_dict():
            raise ValueError("execution metadata or derived values do not match its canonical record")
        return result


def _wire(value: Decimal | None) -> str | None:
    return str(value) if value is not None else None


@dataclass(frozen=True, slots=True)
class Witness:
    """First observation plus the earliest availability of each corroborating detail."""

    first: Execution
    _details: tuple[tuple[str, Decimal | int, int], ...]
    _clocks: tuple[tuple[str, int, int], ...] = ()

    @classmethod
    def first_observation(cls, event: Execution) -> Witness:
        return cls(event, tuple(sorted((key, value, event.available_at_ms)
                                      for key, value in event.native_details().items())))

    def observe(self, event: Execution) -> Witness:
        if not self.first.compatible_with(event):
            raise ValueError("conflicting execution or FX policy for native ID")
        first = event if event.preferred_to(self.first) else self.first
        clocks = {key: (ns, stamp) for key, ns, stamp in self._clocks}
        if first.clock_tolerance_ns:
            for sample in (self.first, event):
                for origin, ns in sample.evidence_clocks or ((sample.origin, sample.native_clock_ns),):
                    prior, stamp = clocks.get(origin, (ns, sample.available_at_ms))
                    if ns != prior:
                        raise ValueError("contradictory native time on the same transport")
                    clocks[origin] = ns, min(stamp, sample.available_at_ms)
            if not first._compatible_clock_values({origin: ns for origin, (ns, _) in clocks.items()}):
                raise ValueError("contradictory trade clocks")
        details = {name: (value, clock) for name, value, clock in self._details}
        for name, value in event.native_details().items():
            if name in details:
                previous, clock = details[name]
                if previous != value:
                    raise ValueError("conflicting native breakdowns for repeated execution")
                # Equivalent spellings (0.80 vs 0.8) retain a deterministic encoding.
                if (clock, str(previous)) <= (event.available_at_ms, str(value)):
                    continue
            details[name] = (value, event.available_at_ms)
        clock_rows = tuple(sorted((k, v, t) for k, (v, t) in clocks.items())) if len(clocks) > 1 else ()
        return Witness(first, tuple(sorted((k, v, t) for k, (v, t) in details.items())), clock_rows)

    @property
    def canonical(self) -> Execution:
        fields = {name: value for name, value, _ in self._details}
        available = max((ms for _, _, ms in self._details), default=self.first.available_at_ms)
        if self._clocks:
            fields["evidence_clocks"] = tuple((key, ns) for key, ns, _ in self._clocks)
            available = max(available, max(ms for _, _, ms in self._clocks))
        return replace(self.first, **fields, available_at_ms=max(self.first.available_at_ms, available))

    def to_dict(self):
        row = {"first": self.first.to_dict(),
                "details": {name: [str(value) if isinstance(value, Decimal) else value, ms]
                            for name, value, ms in self._details}}
        if self._clocks:
            row["clocks"] = {key: [ns, ms] for key, ns, ms in self._clocks}
        return row

    @classmethod
    def from_dict(cls, row):
        first = Execution.from_dict(row["first"])
        details = []
        for name, (value, clock) in sorted(row["details"].items()):
            if name not in _ANCILLARY:
                raise ValueError("unsupported witness detail")
            _uint(clock, "detail availability")
            if clock < first.available_at_ms:
                raise ValueError("detail precedes first observation")
            if name == "normal_quantity_base":
                value = _decimal(value, name)
            else:
                _uint(value, name)
            details.append((name, value, clock))
        stored = {name: (value, clock) for name, value, clock in details}
        if any(stored.get(name) != (value, first.available_at_ms)
               for name, value in first.native_details().items()):
            raise ValueError("witness disagrees with first observation")
        clocks = []
        for origin, (ns, available) in sorted(row.get("clocks", {}).items()):
            _uint(available, "clock witness availability")
            if available < first.available_at_ms or not first.clock_tolerance_ns:
                raise ValueError("invalid clock witness availability")
            clocks.append((origin, ns, available))
        witness = cls(first, tuple(details), tuple(clocks))
        # Validate the combined ID range and any facts contributed by other copies.
        witness.canonical
        if row != witness.to_dict():
            raise ValueError("noncanonical witness")
        return witness


def _bucket_decimal(value: str) -> Decimal:
    # Totals may have three exact decimal factors and up to MAX_BUCKET_RECORDS terms.
    if not isinstance(value, str):
        raise ValueError("bucket amounts must be decimal strings")
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("invalid bucket decimal") from exc
    if (not amount.is_finite() or len(amount.as_tuple().digits) > _CONTEXT.prec
            or amount.adjusted() > 89 or amount.as_tuple().exponent < -108):
        raise ValueError("bucket decimal exceeds finite aggregate bounds")
    return amount


@dataclass(frozen=True, slots=True)
class Volumes:
    buy: Decimal | None
    sell: Decimal | None
    unknown: Decimal | None

    @property
    def delta(self) -> Decimal | None:
        with localcontext(_CONTEXT):
            return None if self.buy is None or self.sell is None else self.buy - self.sell

    def to_dict(self):
        return {name: _wire(getattr(self, name)) for name in ("buy", "sell", "unknown")}

    @classmethod
    def from_dict(cls, row):
        return cls(**{name: None if v is None else _bucket_decimal(v) for name, v in row.items()})


@dataclass(frozen=True, slots=True)
class PathRange:
    """Extremes of known cumulative delta relative to the bucket's zero opening."""
    low: Decimal
    high: Decimal


@dataclass(frozen=True, slots=True)
class BucketQuality:
    coverage: Coverage
    finalized: bool
    last_event_time_ms: int | None
    last_received_at_ms: int | None
    unknown_side_records: int
    usd_missing_records: int
    usd_methods: tuple[str, ...]

    @property
    def complete(self) -> bool:
        return self.coverage in _VERIFIED


@dataclass(frozen=True, slots=True)
class Bucket:
    instrument: Instrument
    start_ms: int
    base: Volumes
    quote: Volumes
    usd: Volumes
    base_path: PathRange | None
    quote_path: PathRange | None
    usd_path: PathRange | None
    record_count: int
    underlying_count: int | None
    quality: BucketQuality
    revision: int
    available_at_ms: int

    @property
    def end_ms(self):
        return self.start_ms + MINUTE_MS

    @property
    def delta_base(self):
        return self.base.delta

    @property
    def delta_quote(self):
        return self.quote.delta

    @property
    def delta_usd(self):
        return self.usd.delta

    def to_dict(self):
        values = {"methodology": self.instrument.methodology, "instrument": self.instrument.book, "start_ms": self.start_ms,
                  "end_ms": self.end_ms, "record_count": self.record_count, "underlying_count": self.underlying_count,
                  "revision": self.revision, "available_at_ms": self.available_at_ms,
                  "quality": {**asdict(self.quality), "usd_methods": list(self.quality.usd_methods)}}
        if self.instrument.metadata_version != METADATA_VERSION:
            instrument = self.instrument
            values.update(metadata_version=instrument.metadata_version, feed=instrument.feed,
                          record_kind=instrument.record_kind, namespace=instrument.namespace,
                          base_asset=instrument.base_asset, quote_asset=instrument.quote_asset,
                          settlement_asset=instrument.settlement_asset, native_unit=instrument.native_unit,
                          multiplier=str(instrument.multiplier))
        for unit in ("base", "quote", "usd"):
            volumes = getattr(self, unit)
            values[unit] = volumes.to_dict()
            values["delta_" + unit] = _wire(volumes.delta)
            path = getattr(self, unit + "_path")
            values[unit + "_path"] = None if path is None else {"low": str(path.low), "high": str(path.high)}
        return values

    @classmethod
    def from_dict(cls, row):
        instrument = _book_from_key(row["instrument"])
        if row["methodology"] != instrument.methodology:
            raise ValueError("unsupported bucket methodology")
        quality = {**row["quality"], "usd_methods": tuple(row["quality"]["usd_methods"])}
        units = {}
        for unit in ("base", "quote", "usd"):
            units[unit] = Volumes.from_dict(row[unit])
            path = row[unit + "_path"]
            units[unit + "_path"] = None if path is None else PathRange(_bucket_decimal(path["low"]),
                                                                        _bucket_decimal(path["high"]))
        result = cls(instrument, row["start_ms"], **units, record_count=row["record_count"],
                   underlying_count=row["underlying_count"], quality=BucketQuality(**quality), revision=row["revision"],
                   available_at_ms=row["available_at_ms"])
        result._validate_replay()
        expected = result.to_dict()
        derived = ("end_ms", "delta_base", "delta_quote", "delta_usd")
        if not any(key in row for key in derived):
            # Older v1 exports carried only start and side totals. Reconstruct all four.
            for key in derived:
                expected.pop(key)
        elif type(row.get("end_ms")) is not int:
            raise ValueError("end_ms must be an exclusive integer UTC millisecond boundary")
        if row != expected:
            raise ValueError("bucket payload does not match its canonical record")
        return result

    def _validate_replay(self):
        quality = self.quality
        for name in ("start_ms", "available_at_ms", "record_count", "revision"):
            _uint(getattr(self, name), name)
        if self.start_ms % MINUTE_MS or not self.revision or self.record_count > MAX_BUCKET_RECORDS:
            raise ValueError("invalid bucket minute, revision or record count")
        if quality.coverage not in _COVERAGES or type(quality.finalized) is not bool:
            raise ValueError("invalid bucket coverage or finalization")
        if (quality.complete or quality.finalized) and self.available_at_ms < self.end_ms:
            raise ValueError("bucket available before minute completion")
        for count in (quality.usd_missing_records, quality.unknown_side_records):
            _uint(count, "quality count")
            if count > self.record_count:
                raise ValueError("quality count exceeds record count")
        if self.record_count:
            _uint(quality.last_event_time_ms, "last_event_time_ms")
            _uint(quality.last_received_at_ms, "last_received_at_ms")
            if (not self.start_ms <= quality.last_event_time_ms < self.end_ms
                    or quality.last_received_at_ms > self.available_at_ms):
                raise ValueError("inconsistent bucket clocks")
        elif quality.last_event_time_ms is not None or quality.last_received_at_ms is not None:
            raise ValueError("empty bucket has observation clocks")
        if self.underlying_count is not None and (type(self.underlying_count) is not int
                                                  or self.underlying_count < self.record_count):
            raise ValueError("invalid underlying count")
        if not self.record_count and self.underlying_count != (0 if quality.complete else None):
            raise ValueError("invalid underlying count for empty bucket")
        methods = quality.usd_methods
        converted = self.record_count - quality.usd_missing_records
        if self.record_count and (("native_usd" in methods) != (self.instrument.quote_asset == "USD")
                                  or self.instrument.quote_asset == "USD" and (methods != ("native_usd",) or converted != self.record_count)):
            raise ValueError("native USD coverage disagrees with book currency")
        if (methods != tuple(sorted(set(methods))) or any(m not in ("observed", "parity", "native_usd") for m in methods)
                or bool(methods) != bool(converted) or len(methods) > converted):
            raise ValueError("inconsistent USD method coverage")
        with localcontext(_CONTEXT):
            for unit in ("base", "quote", "usd"):
                volume = getattr(self, unit)
                path = getattr(self, unit + "_path")
                known = (bool(self.record_count) or quality.complete) if unit != "usd" else (
                    bool(self.record_count) and not quality.usd_missing_records and len(methods) == 1)
                if not known:
                    if volume != Volumes(None, None, None) or path is not None:
                        raise ValueError(f"unsupported {unit} amount in bucket")
                    continue
                if any(x is None or x < 0 for x in (volume.buy, volume.sell, volume.unknown)):
                    raise ValueError(f"invalid {unit} volumes")
                if (bool(volume.unknown) != bool(quality.unknown_side_records)
                        or bool(volume.buy or volume.sell) != (self.record_count > quality.unknown_side_records)):
                    raise ValueError(f"{unit} quantities disagree with reported sides")
                if (path is None or not -volume.sell <= path.low <= min(_ZERO, volume.delta)
                        or not max(_ZERO, volume.delta) <= path.high <= volume.buy):
                    raise ValueError(f"{unit} path disagrees with reported volumes")
                if unit != "base" and any(bool(getattr(volume, s)) != bool(getattr(self.base, s))
                                          for s in ("buy", "sell", "unknown")):
                    raise ValueError("positive conversion must preserve the reported sides")
        if self.usd_path is not None and methods in (("parity",), ("native_usd",)):
            if self.usd != self.quote or self.usd_path != self.quote_path:
                raise ValueError("parity valuation must preserve quote amounts and path")


def build_bucket(instrument: Instrument, start_ms: int, events: Iterable[Execution], *, coverage: Coverage = "unverified",
                 finalized: bool = False, revision: int = 1, available_at_ms: int | None = None) -> Bucket:
    """Reduce one minute. Callers attest to complete REST or supplied-input coverage separately."""
    _uint(start_ms, "start_ms")
    if not isinstance(instrument, Instrument) or start_ms % MINUTE_MS or coverage not in _COVERAGES:
        raise ValueError("invalid minute, instrument or coverage")
    if type(revision) is not int or revision < 1 or type(finalized) is not bool:
        raise ValueError("invalid bucket revision or finalization")
    unique: dict[int, Execution] = {}
    witnesses: dict[int, Witness] = {}
    for index, event in enumerate(events):
        if index >= MAX_BUCKET_RECORDS:
            raise ValueError("minute input exceeded bounded offline reducer capacity")
        if event.instrument != instrument or not start_ms <= event.event_time_ms < start_ms + MINUTE_MS:
            raise ValueError("execution outside requested book or minute")
        other = unique.get(event.native_id)
        if other is not None:
            prior = witnesses.get(event.native_id)
            if prior is None:
                prior = Witness.first_observation(other)
            witness = prior.observe(event)
            witnesses[event.native_id] = witness
            unique[event.native_id] = witness.canonical
        else:
            unique[event.native_id] = event
    rows = sorted(unique.values(), key=lambda x: x.order_key)
    available_min = max((e.available_at_ms for e in rows), default=0)
    if finalized or coverage in _VERIFIED:
        available_min = max(available_min, start_ms + MINUTE_MS)
    if available_at_ms is None:
        available_at_ms = max(start_ms, available_min)
    _uint(available_at_ms, "bucket available_at_ms")
    if available_at_ms < available_min:
        raise ValueError("bucket available_at_ms precedes observations or minute completion")
    methods = tuple(sorted({e.usd_method for e in rows if e.notional_usd is not None}))
    usd_missing = sum(e.notional_usd is None for e in rows)
    quality = BucketQuality(coverage, finalized, max((e.event_time_ms for e in rows), default=None),
                            max((e.received_at_ms for e in rows), default=None),
                            sum(e.side is TradeSide.UNKNOWN for e in rows), usd_missing, methods)
    # A complete empty bucket is known zero in base/quote. No observed valuation method exists in an empty minute.
    known = bool(rows) or quality.complete
    counts_known = known and all(e.underlying_count is not None for e in rows)
    values = {}
    with localcontext(_CONTEXT):
        for unit in ("base", "quote", "usd"):
            if not known or (unit == "usd" and (usd_missing or len(methods) != 1)):
                values[unit] = Volumes(None, None, None)
                values[unit + "_path"] = None
                continue
            volumes = dict.fromkeys(TradeSide, _ZERO)
            running = lo = hi = _ZERO
            for event in rows:
                amount = (event.quantity_base if unit == "base" else
                          event.notional_quote if unit == "quote" else event.notional_usd)
                volumes[event.side] += amount
                if event.side is TradeSide.BUY:
                    running += amount
                elif event.side is TradeSide.SELL:
                    running -= amount
                lo = min(lo, running)
                hi = max(hi, running)
            values[unit] = Volumes(volumes[TradeSide.BUY], volumes[TradeSide.SELL], volumes[TradeSide.UNKNOWN])
            values[unit + "_path"] = PathRange(lo, hi)
    return Bucket(instrument, start_ms, **values, record_count=len(rows),
                  underlying_count=sum(e.underlying_count for e in rows) if counts_known else None,
                  quality=quality, revision=revision, available_at_ms=available_at_ms)


@dataclass(frozen=True, slots=True)
class CVDPoint:
    instrument: Instrument
    start_ms: int
    anchor_ms: int
    segment: str
    unit: Unit
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    value: Decimal | None
    available_at_ms: int
    bucket_revision: int
    usd_method: str | None

    @property
    def close(self):
        return self.value


def cumulative(buckets: Iterable[Bucket], *, anchor_ms: int, unit: Unit = "base",
               segment: str = "default") -> Iterator[CVDPoint]:
    """Fold ordered, version-selected buckets since an explicit zero anchor with O(1) state.

    An open gap, missing minute, unverified bucket or incompatible USD valuation
    invalidates subsequent levels. Re-query corrected buckets to recover the
    segment, or explicitly start a new anchor. Availability includes prior revisions.
    """
    _uint(anchor_ms, "anchor_ms")
    if anchor_ms % MINUTE_MS or unit not in ("base", "quote", "usd") or not isinstance(segment, str) or not segment:
        raise ValueError("invalid CVD anchor, unit or segment")
    book = previous = method = None
    available = anchor_ms
    level = _ZERO
    for bucket in buckets:
        if book is None:
            book = bucket.instrument
        if book != bucket.instrument or (previous is not None and bucket.start_ms <= previous):
            raise ValueError("CVD requires a single ordered series and one revision per minute")
        previous_start = previous
        previous = bucket.start_ms
        if previous < anchor_ms:
            continue
        available = max(available, bucket.available_at_ms)
        if bucket.start_ms != anchor_ms and previous_start != bucket.start_ms - MINUTE_MS:
            level = None
        if not bucket.quality.complete:
            level = None
        flow = getattr(bucket, unit).delta
        path = getattr(bucket, unit + "_path")
        if unit == "usd":
            if bucket.record_count == 0 and bucket.quality.complete:
                flow, path = _ZERO, PathRange(_ZERO, _ZERO)
            elif len(bucket.quality.usd_methods) == 1:
                current_method, = bucket.quality.usd_methods
                if method is not None and current_method != method:
                    level = None
                method = current_method
        if flow is None or path is None:
            level = None
        opening = level
        low = high = None
        if opening is not None:
            with localcontext(_CONTEXT):
                low = opening + path.low
                high = opening + path.high
                level = opening + flow
        yield CVDPoint(bucket.instrument, bucket.start_ms, anchor_ms, segment, unit, opening, high, low, level,
                       available, bucket.revision, method)
