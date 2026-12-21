"""Canonical types for normalized multi-exchange market data.

The classes in this module deliberately contain no exchange-specific endpoint or
payload knowledge. Exchange adapters are responsible for translating their raw
responses into these frozen record envelopes. Normalized records let tools compare and
combine venues without erasing the original response needed for audits, incident
debugging, or later improvements to an adapter.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Mapping, Sequence, TypeAlias

from quantinsight.exchange_types import Exchange, ExchangeProduct

JSONScalar: TypeAlias = str | int | float | bool | None
JSONValue: TypeAlias = (
    JSONScalar | Mapping[str, "JSONValue"] | Sequence["JSONValue"]
)
RawPayload: TypeAlias = JSONValue

# USD-like notionals follow the existing stablecoin-at-par convention.
# A composite USD spot reference applies its own, stricter FX requirements.
USD_NOTIONAL_CURRENCIES = frozenset({"USD", "USDC", "USDT", "FDUSD"})


class MarketDataCapability(str, Enum):
    """Normalized data capabilities that an exchange may provide."""

    INSTRUMENTS = "instruments"
    OHLCV = "ohlcv"
    LIVE_KLINE = "live_kline"
    OPEN_INTEREST = "open_interest"
    FUNDING_RATE = "funding_rate"
    ORDER_BOOK = "order_book"
    TRADES = "trades"
    MARK_PRICE = "mark_price"
    INDEX_PRICE = "index_price"
    ORACLE_PRICE = "oracle_price"
    LONG_SHORT_RATIO = "long_short_ratio"
    LIQUIDATIONS = "liquidations"
    TICKER = "ticker"
    MARKET_SUMMARY = "market_summary"
    BBO = "bbo"
    PERP_ASSET_CONTEXT = "perp_asset_context"
    FAIR_PRICE = "fair_price"


class MarketDataSourceType(str, Enum):
    """Transport or processing layer from which a record originated."""

    REST = "rest"
    WEBSOCKET = "websocket"
    FIX = "fix"
    JSON_RPC = "json_rpc"
    CACHE = "cache"
    DERIVED = "derived"
    UNKNOWN = "unknown"


class MarketDataQuality(str, Enum):
    """A coarse quality/timeliness label attached to normalized records."""

    REAL_TIME = "real_time"
    DELAYED = "delayed"
    HISTORICAL = "historical"
    ESTIMATED = "estimated"
    PARTIAL = "partial"
    UNKNOWN = "unknown"


class MarketDataProviderType(str, Enum):
    """Whether a source is a raw venue, a reference feed, or an aggregator."""

    EXCHANGE = "exchange"
    REFERENCE = "reference"
    AGGREGATOR = "aggregator"


class TradeSide(str, Enum):
    """Canonical aggressor or liquidation side."""

    BUY = "buy"
    SELL = "sell"
    UNKNOWN = "unknown"


class ContractType(str, Enum):
    """Canonical derivative contract families used for OI conversion."""

    SPOT = "spot"
    LINEAR_PERPETUAL = "linear_perpetual"
    INVERSE_PERPETUAL = "inverse_perpetual"
    LINEAR_FUTURE = "linear_future"
    INVERSE_FUTURE = "inverse_future"
    OPTION = "option"
    UNKNOWN = "unknown"


class MarginType(str, Enum):
    """Canonical collateral/settlement families for derivatives aggregates."""

    STABLECOIN = "stablecoin"
    COIN = "coin"
    FIAT = "fiat"
    UNKNOWN = "unknown"


class AssetClass(str, Enum):
    """Economic class of the underlying asset, independent of contract type."""

    CRYPTO = "crypto"
    TOKENIZED = "tokenized"


class TimeframeUnit(str, Enum):
    """Calendar unit used by an exchange-native candle timeframe."""

    SECOND = "second"
    MINUTE = "minute"
    HOUR = "hour"
    DAY = "day"
    WEEK = "week"
    MONTH = "month"


@dataclass(frozen=True, slots=True, kw_only=True)
class MarketTimeframe:
    """Canonical interval while preserving its venue-native value.

    Calendar intervals such as a month deliberately have no fixed duration.
    ``duration_seconds`` is therefore optional rather than an approximation.
    """

    id: str
    exchange_value: str
    value: int
    unit: TimeframeUnit
    duration_seconds: int | None

    def __post_init__(self) -> None:
        identifier = self.id.strip()
        exchange_value = self.exchange_value.strip()
        if not identifier or not exchange_value:
            raise ValueError("timeframe id and exchange_value cannot be empty")
        if self.value <= 0:
            raise ValueError("timeframe value must be positive")
        if self.duration_seconds is not None and self.duration_seconds <= 0:
            raise ValueError("duration_seconds must be positive when present")
        object.__setattr__(self, "id", identifier)
        object.__setattr__(self, "exchange_value", exchange_value)


@dataclass(frozen=True, slots=True, kw_only=True)
class InstrumentCapabilities:
    """Product capabilities published with normalized instruments."""

    historical_ohlcv: bool = False
    live_kline: bool = False
    trades: bool = False
    order_book: bool = False
    open_interest: bool = False
    funding: bool = False
    supported_timeframes: tuple[MarketTimeframe, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "supported_timeframes", tuple(self.supported_timeframes))


@dataclass(frozen=True, slots=True, kw_only=True)
class InstrumentIdentity:
    """Unambiguous venue/product/symbol identity for a market instrument."""

    exchange: Exchange
    product: ExchangeProduct
    symbol: str

    def __post_init__(self) -> None:
        symbol = self.symbol.strip().upper()
        if not symbol:
            raise ValueError("symbol cannot be empty")
        object.__setattr__(self, "symbol", symbol)


@dataclass(frozen=True, slots=True, kw_only=True)
class SourceMetadata:
    """Provenance for a normalized record.

    ``endpoint`` and ``stream`` contain catalog values or human-readable source
    identifiers, never imported endpoint enum instances.  ``metadata`` is for
    transport details such as response sequence numbers or request parameters.
    """

    source_type: MarketDataSourceType = MarketDataSourceType.UNKNOWN
    endpoint: str | None = None
    stream: str | None = None
    received_at: datetime | None = None
    request_id: str | None = None
    provider: str | None = None
    provider_type: MarketDataProviderType = MarketDataProviderType.EXCHANGE
    provider_namespace: str | None = None
    aggregation_provider: str | None = None
    requested_exchange: str | None = None
    metadata: Mapping[str, JSONValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.received_at is not None:
            object.__setattr__(self, "received_at", _as_utc(self.received_at))


@dataclass(frozen=True, slots=True, kw_only=True)
class MarketDataRecord:
    """Fields shared by every normalized market-data model."""

    exchange: Exchange
    symbol: str
    product: ExchangeProduct
    timestamp: datetime
    raw_payload: RawPayload = None
    source_metadata: SourceMetadata = field(default_factory=SourceMetadata)
    quality: MarketDataQuality = MarketDataQuality.UNKNOWN

    def __post_init__(self) -> None:
        symbol = self.symbol.strip()
        if not symbol:
            raise ValueError("symbol cannot be empty")
        object.__setattr__(self, "symbol", symbol)
        object.__setattr__(self, "timestamp", _as_utc(self.timestamp))

    @property
    def source_endpoint(self) -> str | None:
        """REST/RPC endpoint that produced the record, when known."""

        return self.source_metadata.endpoint

    @property
    def source_stream(self) -> str | None:
        """WebSocket/FIX stream that produced the record, when known."""

        return self.source_metadata.stream

    @property
    def source_type(self) -> MarketDataSourceType:
        """Transport or derivation type that produced the record."""

        return self.source_metadata.source_type


def has_usd_like_notional(record: MarketDataRecord) -> bool:
    """Interpret explicit units first, including unresolved native spot IDs."""

    metadata = record.source_metadata.metadata
    if record.exchange is Exchange.OKX and record.product is ExchangeProduct.OPTIONS:
        # Legacy option records may only identify the USD underlying index.
        # The premium itself can be quoted in crypto.
        currency = metadata.get("notional_currency")
        if currency is None:
            return False
    for field_name in ("notional_currency", "quote_asset"):
        if field_name in metadata:
            currency = metadata[field_name]
            return isinstance(currency, str) and currency.upper() in USD_NOTIONAL_CURRENCIES
    if record.product is not ExchangeProduct.SPOT:
        # Existing derivatives adapters supply USD-like normalized notionals.
        return True
    symbol = record.symbol.upper().replace("/", "-").replace("_", "-")
    if "-" in symbol:
        return symbol.rsplit("-", 1)[-1] in USD_NOTIONAL_CURRENCIES
    return any(symbol.endswith(quote) and len(symbol) > len(quote) for quote in USD_NOTIONAL_CURRENCIES)


@dataclass(frozen=True, slots=True, kw_only=True)
class Instrument(MarketDataRecord):
    """Normalized exchange instrument metadata."""

    base_asset: str
    quote_asset: str
    normalized_asset: str | None = None
    settlement_asset: str | None = None
    contract_size: Decimal | None = None
    contract_type: ContractType = ContractType.UNKNOWN
    margin_type: MarginType = MarginType.UNKNOWN
    inverse: bool = False
    price_increment: Decimal | None = None
    quantity_increment: Decimal | None = None
    minimum_quantity: Decimal | None = None
    minimum_notional: Decimal | None = None
    maximum_quantity: Decimal | None = None
    price_precision: int | None = None
    quantity_precision: int | None = None
    listing_time: datetime | None = None
    expiry: datetime | None = None
    active: bool = True
    capabilities: InstrumentCapabilities = field(default_factory=InstrumentCapabilities)

    def __post_init__(self) -> None:
        MarketDataRecord.__post_init__(self)
        for name in ("base_asset", "quote_asset"):
            value = getattr(self, name).strip().upper()
            if not value:
                raise ValueError(f"{name} cannot be empty")
            object.__setattr__(self, name, value)
        for name in ("normalized_asset", "settlement_asset"):
            value = getattr(self, name)
            if value is not None:
                normalized = value.strip().upper()
                object.__setattr__(self, name, normalized or None)
        for name in (
            "contract_size",
            "price_increment",
            "quantity_increment",
            "minimum_quantity",
            "minimum_notional",
            "maximum_quantity",
        ):
            value = getattr(self, name)
            if value is not None and value <= 0:
                raise ValueError(f"{name} must be positive")
        if (
            self.minimum_quantity is not None
            and self.maximum_quantity is not None
            and self.minimum_quantity > self.maximum_quantity
        ):
            raise ValueError("minimum_quantity cannot exceed maximum_quantity")
        if self.listing_time is not None:
            object.__setattr__(self, "listing_time", _as_utc(self.listing_time))
        if self.expiry is not None:
            object.__setattr__(self, "expiry", _as_utc(self.expiry))
        for name in ("price_precision", "quantity_precision"):
            value = getattr(self, name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                raise TypeError(f"{name} must be an integer")
            if value is not None and value < 0:
                raise ValueError(f"{name} must be non-negative")

    @property
    def identity(self) -> InstrumentIdentity:
        return InstrumentIdentity(
            exchange=self.exchange,
            product=self.product,
            symbol=self.symbol,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class OHLCV(MarketDataRecord):
    """Normalized open-high-low-close-volume candle."""

    interval: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    quote_volume: Decimal | None = None
    taker_buy_volume: Decimal | None = None
    taker_buy_quote_volume: Decimal | None = None
    trade_count: int | None = None
    closed: bool | None = None
    close_time: datetime | None = None
    event_time: datetime | None = None

    def __post_init__(self) -> None:
        MarketDataRecord.__post_init__(self)
        for name in ("open", "high", "low", "close"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if self.high < self.low:
            raise ValueError("high cannot be below low")
        if not self.low <= self.open <= self.high:
            raise ValueError("open must be inside the low/high range")
        if not self.low <= self.close <= self.high:
            raise ValueError("close must be inside the low/high range")
        if self.volume < 0:
            raise ValueError("volume cannot be negative")
        if self.quote_volume is not None and self.quote_volume < 0:
            raise ValueError("quote_volume cannot be negative")
        if self.taker_buy_volume is not None and self.taker_buy_volume < 0:
            raise ValueError("taker_buy_volume cannot be negative")
        if self.taker_buy_quote_volume is not None and self.taker_buy_quote_volume < 0:
            raise ValueError("taker_buy_quote_volume cannot be negative")
        if self.trade_count is not None and self.trade_count < 0:
            raise ValueError("trade_count cannot be negative")
        if self.close_time is not None:
            object.__setattr__(self, "close_time", _as_utc(self.close_time))
            if self.close_time < self.timestamp:
                raise ValueError("close_time cannot be before open time")
        if self.event_time is not None:
            object.__setattr__(self, "event_time", _as_utc(self.event_time))

    @property
    def open_time(self) -> datetime:
        """Explicit candle-open alias for the shared record timestamp."""

        return self.timestamp

    @property
    def is_closed(self) -> bool | None:
        """Readable final-state alias used by stream consumers."""

        return self.closed


@dataclass(frozen=True, slots=True, kw_only=True)
class Trade(MarketDataRecord):
    """Normalized public market trade."""

    price: Decimal
    quantity: Decimal
    side: TradeSide = TradeSide.UNKNOWN
    trade_id: str | None = None
    is_maker: bool | None = None
    asset: str | None = None
    quantity_base: Decimal | None = None
    notional_value: Decimal | None = None

    def __post_init__(self) -> None:
        MarketDataRecord.__post_init__(self)
        if self.price <= 0:
            raise ValueError("trade price must be positive")
        if self.quantity < 0:
            raise ValueError("trade quantity cannot be negative")
        if self.quantity_base is not None and self.quantity_base < 0:
            raise ValueError("quantity_base cannot be negative")
        if self.notional_value is not None and self.notional_value < 0:
            raise ValueError("notional_value cannot be negative")

    @property
    def notional_usd(self) -> Decimal | None:
        """USD-like notional for aggregation, or None for an unconverted quote.

        Providers record the currency of the supplied amount in
        ``source_metadata.metadata["notional_currency"]``. Legacy spot records
        with a recognizable pair use the quote inferred from their symbol.
        """

        if not has_usd_like_notional(self):
            return None
        quantity = self.quantity_base if self.quantity_base is not None else self.quantity
        return self.notional_value if self.notional_value is not None else self.price * quantity


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderBookLevel(MarketDataRecord):
    """One normalized bid or ask level."""

    price: Decimal
    quantity: Decimal
    order_count: int | None = None

    def __post_init__(self) -> None:
        MarketDataRecord.__post_init__(self)
        if self.price <= 0:
            raise ValueError("order-book price must be positive")
        if self.quantity < 0:
            raise ValueError("order-book quantity cannot be negative")
        if self.order_count is not None and self.order_count < 0:
            raise ValueError("order_count cannot be negative")


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderBookSnapshot(MarketDataRecord):
    """A point-in-time normalized order book."""

    bids: tuple[OrderBookLevel, ...]
    asks: tuple[OrderBookLevel, ...]
    sequence_id: str | int | None = None
    checksum: str | int | None = None
    depth: int | None = None

    def __post_init__(self) -> None:
        MarketDataRecord.__post_init__(self)
        object.__setattr__(self, "bids", tuple(self.bids))
        object.__setattr__(self, "asks", tuple(self.asks))


@dataclass(frozen=True, slots=True, kw_only=True)
class OpenInterestPoint(MarketDataRecord):
    """Normalized open interest at a point in time."""

    open_interest: Decimal
    notional_value: Decimal | None = None
    unit: str | None = None
    asset: str | None = None
    open_interest_native: Decimal | None = None
    open_interest_base: Decimal | None = None
    open_interest_usd: Decimal | None = None
    mark_price: Decimal | None = None
    contract_size: Decimal | None = None
    contract_type: ContractType = ContractType.UNKNOWN
    margin_type: MarginType = MarginType.UNKNOWN
    settlement_asset: str | None = None
    inverse: bool = False

    def to_canonical_dict(self, *, historical: bool = False) -> dict:
        from .derivative_observations import derivative_observation

        return derivative_observation(self, historical=historical)

    def __post_init__(self) -> None:
        MarketDataRecord.__post_init__(self)
        native = self.open_interest if self.open_interest_native is None else self.open_interest_native
        usd = self.notional_value if self.open_interest_usd is None else self.open_interest_usd
        if self.open_interest < 0 or native < 0:
            raise ValueError("open interest cannot be negative")
        if self.open_interest_base is not None and self.open_interest_base < 0:
            raise ValueError("open_interest_base cannot be negative")
        if usd is not None and usd < 0:
            raise ValueError("open_interest_usd cannot be negative")
        object.__setattr__(self, "open_interest_native", native)
        object.__setattr__(self, "open_interest_usd", usd)
        object.__setattr__(self, "notional_value", usd)


@dataclass(frozen=True, slots=True, kw_only=True)
class FundingRatePoint(MarketDataRecord):
    """Normalized periodic funding rate."""

    funding_rate: Decimal
    next_funding_time: datetime | None = None
    funding_interval: str | None = None
    funding_interval_hours: Decimal | None = None
    settlement_time: datetime | None = None
    settled: bool | None = None

    def to_canonical_dict(self, *, historical: bool = False) -> dict:
        from .derivative_observations import derivative_observation

        return derivative_observation(self, historical=historical)

    def __post_init__(self) -> None:
        MarketDataRecord.__post_init__(self)
        if self.next_funding_time is not None:
            object.__setattr__(
                self,
                "next_funding_time",
                _as_utc(self.next_funding_time),
            )
        if self.settlement_time is not None:
            object.__setattr__(self, "settlement_time", _as_utc(self.settlement_time))
        if self.funding_interval_hours is not None and self.funding_interval_hours <= 0:
            raise ValueError("funding_interval_hours must be positive")

    @property
    def verified_interval_hours(self) -> Decimal | None:
        source = self.source_metadata.metadata.get("funding_interval_source")
        if source in {"previous_settlement_delta", "next_settlement_delta", "observed_spacing",
                      "unknown", "unavailable", "unresolved_gap"}:
            return None
        return self.funding_interval_hours

    @property
    def funding_rate_hourly(self) -> Decimal | None:
        if self.verified_interval_hours is None:
            return None
        return self.funding_rate / self.funding_interval_hours

    @property
    def funding_rate_8h(self) -> Decimal | None:
        hourly = self.funding_rate_hourly
        return None if hourly is None else hourly * Decimal("8")

    @property
    def funding_rate_annualized(self) -> Decimal | None:
        hourly = self.funding_rate_hourly
        return None if hourly is None else hourly * Decimal("24") * Decimal("365")


@dataclass(frozen=True, slots=True, kw_only=True)
class DerivativesSnapshot(MarketDataRecord):
    """Aligned derivatives context suitable for cross-venue calculations."""

    asset: str
    mark_price: Decimal | None = None
    index_price: Decimal | None = None
    oracle_price: Decimal | None = None
    open_interest_native: Decimal | None = None
    open_interest_base: Decimal | None = None
    open_interest_usd: Decimal | None = None
    funding_rate: Decimal | None = None
    funding_interval_hours: Decimal | None = None
    volume_usd: Decimal | None = None
    contract_type: ContractType = ContractType.UNKNOWN
    margin_type: MarginType = MarginType.UNKNOWN

    def __post_init__(self) -> None:
        MarketDataRecord.__post_init__(self)
        for name in ("open_interest_native", "open_interest_base", "open_interest_usd", "volume_usd"):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise ValueError(f"{name} cannot be negative")
        for name in ("mark_price", "index_price", "oracle_price"):
            value = getattr(self, name)
            if value is not None and value <= 0:
                raise ValueError(f"{name} must be positive")
        if self.funding_interval_hours is not None and self.funding_interval_hours <= 0:
            raise ValueError("funding_interval_hours must be positive")


@dataclass(frozen=True, slots=True, kw_only=True)
class MarkPricePoint(MarketDataRecord):
    """Normalized derivatives mark price."""

    mark_price: Decimal

    def __post_init__(self) -> None:
        MarketDataRecord.__post_init__(self)
        if self.mark_price <= 0:
            raise ValueError("mark_price must be positive")


@dataclass(frozen=True, slots=True, kw_only=True)
class IndexPricePoint(MarketDataRecord):
    """Normalized reference index price."""

    index_price: Decimal

    def __post_init__(self) -> None:
        MarketDataRecord.__post_init__(self)
        if self.index_price <= 0:
            raise ValueError("index_price must be positive")


@dataclass(frozen=True, slots=True, kw_only=True)
class OraclePricePoint(MarketDataRecord):
    """Normalized venue oracle price, kept distinct from an index price."""

    oracle_price: Decimal

    def __post_init__(self) -> None:
        MarketDataRecord.__post_init__(self)
        if self.oracle_price <= 0:
            raise ValueError("oracle_price must be positive")


@dataclass(frozen=True, slots=True, kw_only=True)
class LongShortRatioPoint(MarketDataRecord):
    """Normalized long/short positioning ratio."""

    long_ratio: Decimal
    short_ratio: Decimal
    long_short_ratio: Decimal | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class LiquidationEvent(MarketDataRecord):
    """Normalized forced-order/liquidation event."""

    price: Decimal
    quantity: Decimal
    side: TradeSide = TradeSide.UNKNOWN
    notional_value: Decimal | None = None
    event_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class TickerPoint(MarketDataRecord):
    """Normalized top-of-book and rolling ticker values."""

    last_price: Decimal
    bid_price: Decimal | None = None
    ask_price: Decimal | None = None
    high_24h: Decimal | None = None
    low_24h: Decimal | None = None
    volume_24h: Decimal | None = None
    quote_volume_24h: Decimal | None = None
    price_change_percent_24h: Decimal | None = None

    def __post_init__(self) -> None:
        MarketDataRecord.__post_init__(self)
        for name in ("last_price", "bid_price", "ask_price", "high_24h", "low_24h"):
            value = getattr(self, name)
            if value is not None and value <= 0:
                raise ValueError(f"{name} must be positive")
        if self.bid_price is not None and self.ask_price is not None and self.bid_price > self.ask_price:
            raise ValueError("bid_price cannot be above ask_price")
        if self.high_24h is not None and self.low_24h is not None:
            if self.high_24h < self.low_24h:
                raise ValueError("high_24h cannot be below low_24h")
            if not self.low_24h <= self.last_price <= self.high_24h:
                raise ValueError("last_price must be inside the low_24h/high_24h range")
        for name in ("volume_24h", "quote_volume_24h"):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise ValueError(f"{name} cannot be negative")


@dataclass(frozen=True, slots=True, kw_only=True)
class TakerFlowSample:
    """Aggressor volume from a bounded sample of trades in one instrument."""

    buy_volume: Decimal
    sell_volume: Decimal
    trade_count: int
    first_trade_at: datetime
    observed_at: datetime
    source: str
    window_start_at: datetime | None = None
    window_end_at: datetime | None = None

    def __post_init__(self) -> None:
        for value in (self.buy_volume, self.sell_volume):
            if not value.is_finite() or value < 0:
                raise ValueError("taker volumes must be finite and nonnegative")
            if value and not -64 <= value.adjusted() < 30:
                raise ValueError("taker volume is outside the supported numeric range")
        if self.buy_volume == self.sell_volume == 0 or self.trade_count <= 0:
            raise ValueError("taker flow requires executed volume")
        object.__setattr__(self, "first_trade_at", _as_utc(self.first_trade_at))
        object.__setattr__(self, "observed_at", _as_utc(self.observed_at))
        if self.first_trade_at > self.observed_at or not self.source:
            raise ValueError("taker flow requires an ordered time range and source")
        if (self.window_start_at is None) != (self.window_end_at is None):
            raise ValueError("taker flow window requires both boundaries")
        if self.window_start_at is not None and self.window_end_at is not None:
            start, end = _as_utc(self.window_start_at), _as_utc(self.window_end_at)
            if not start <= self.first_trade_at <= self.observed_at < end:
                raise ValueError("taker flow trades must be inside the window")
            object.__setattr__(self, "window_start_at", start)
            object.__setattr__(self, "window_end_at", end)

    @property
    def buy_share(self) -> Decimal:
        return self.buy_volume / (self.buy_volume + self.sell_volume)

    @property
    def buy_sell_ratio(self) -> Decimal | None:
        return self.buy_volume / self.sell_volume if self.sell_volume else None


@dataclass(frozen=True, slots=True, kw_only=True)
class MarketSummary(MarketDataRecord):
    """Normalized discovery row for a complete venue market universe.

    Unlike :class:`TickerPoint`, this record carries the instrument identity and
    derivative context needed by discovery interfaces.  ``asset_class`` is
    deliberately separate from ``product``: a tokenized equity can be traded as
    a perpetual contract.
    """

    base_asset: str
    quote_asset: str
    last_price: Decimal
    bid_price: Decimal | None = None
    ask_price: Decimal | None = None
    asset_class: AssetClass = AssetClass.CRYPTO
    category: str | None = None
    price_change_percent_24h: Decimal | None = None
    volume_24h: Decimal | None = None
    quote_volume_24h: Decimal | None = None
    open_interest: Decimal | None = None
    open_interest_usd: Decimal | None = None
    funding_rate: Decimal | None = None
    funding_interval_hours: Decimal | None = None
    long_short_ratio: Decimal | None = None
    long_short_methodology: str | None = None
    long_short_population: str | None = None
    long_short_long_share: Decimal | None = None
    long_short_short_share: Decimal | None = None
    long_short_population_count: int | None = None
    long_short_observed_at: datetime | None = None
    long_short_source: str | None = None
    active: bool = True
    open_interest_observed_at: datetime | None = None
    funding_observed_at: datetime | None = None
    taker_flow_sample: TakerFlowSample | None = None

    def __post_init__(self) -> None:
        MarketDataRecord.__post_init__(self)
        for name in ("base_asset", "quote_asset"):
            normalized = getattr(self, name).strip().upper()
            if not normalized:
                raise ValueError(f"{name} cannot be empty")
            object.__setattr__(self, name, normalized)
        if self.last_price <= 0:
            raise ValueError("last_price must be positive")
        for name in ("bid_price", "ask_price"):
            value = getattr(self, name)
            if value is not None and value <= 0:
                raise ValueError(f"{name} must be positive")
        if (
            self.bid_price is not None
            and self.ask_price is not None
            and self.bid_price > self.ask_price
        ):
            raise ValueError("bid_price cannot be above ask_price")
        for name in (
            "volume_24h",
            "quote_volume_24h",
            "open_interest",
            "open_interest_usd",
        ):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise ValueError(f"{name} cannot be negative")
        if self.funding_interval_hours is not None and self.funding_interval_hours <= 0:
            raise ValueError("funding_interval_hours must be positive")
        if self.long_short_ratio is not None and self.long_short_ratio <= 0:
            raise ValueError("long_short_ratio must be positive")
        if (self.long_short_ratio is None) != (self.long_short_methodology is None):
            raise ValueError(
                "long_short_ratio and long_short_methodology must be provided together"
            )
        for name in ("long_short_long_share", "long_short_short_share"):
            value = getattr(self, name)
            if value is not None and not Decimal("0") <= value <= Decimal("1"):
                raise ValueError(f"{name} must be between zero and one")
        if self.long_short_population_count is not None and self.long_short_population_count <= 0:
            raise ValueError("long_short_population_count must be positive")
        for name in ("long_short_observed_at", "open_interest_observed_at", "funding_observed_at"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, _as_utc(value))
        if self.category is not None:
            normalized_category = self.category.strip().lower()
            object.__setattr__(self, "category", normalized_category or None)


def _as_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError("timestamp values must be datetime instances")
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


__all__ = [
    "AssetClass",
    "ContractType",
    "DerivativesSnapshot",
    "Exchange",
    "ExchangeProduct",
    "FundingRatePoint",
    "IndexPricePoint",
    "Instrument",
    "InstrumentCapabilities",
    "InstrumentIdentity",
    "JSONScalar",
    "JSONValue",
    "LiquidationEvent",
    "LongShortRatioPoint",
    "MarketDataCapability",
    "MarketDataQuality",
    "MarketDataRecord",
    "MarketDataProviderType",
    "MarketDataSourceType",
    "MarginType",
    "MarketSummary",
    "MarketTimeframe",
    "MarkPricePoint",
    "OHLCV",
    "OpenInterestPoint",
    "OraclePricePoint",
    "OrderBookLevel",
    "OrderBookSnapshot",
    "RawPayload",
    "SourceMetadata",
    "TakerFlowSample",
    "TickerPoint",
    "Trade",
    "TradeSide",
    "TimeframeUnit",
]
