"""Reusable normalization primitives for exchange adapters.

These helpers normalize scalar and structural values only.  Knowledge of where
an exchange stores a field remains in that exchange's adapter.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from typing import Literal, Mapping, Sequence, cast

from .models import (
    ContractType,
    Exchange,
    ExchangeProduct,
    FundingRatePoint,
    JSONValue,
    MarketDataQuality,
    MarketDataProviderType,
    MarketDataSourceType,
    MarginType,
    OHLCV,
    OpenInterestPoint,
    OrderBookLevel,
    RawPayload,
    SourceMetadata,
    TickerPoint,
    Trade,
    TradeSide,
)


TimestampUnit = Literal["s", "ms", "us", "ns"]
BookLevelPayload = Mapping[str, object] | Sequence[object]


def normalize_timestamp(
    value: datetime | int | float | Decimal | str,
    *,
    unit: TimestampUnit | None = None,
) -> datetime:
    """Normalize a datetime, Unix timestamp, or ISO-8601 string to UTC.

    Numeric timestamps are auto-detected as seconds, milliseconds,
    microseconds, or nanoseconds when ``unit`` is omitted.
    """

    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    if isinstance(value, bool):
        raise TypeError("boolean values are not valid timestamps")

    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise ValueError("timestamp cannot be empty")
        try:
            numeric_value = Decimal(stripped)
        except InvalidOperation:
            iso_value = stripped[:-1] + "+00:00" if stripped.endswith("Z") else stripped
            try:
                parsed = datetime.fromisoformat(iso_value)
            except ValueError as exc:
                raise ValueError(f"invalid timestamp {value!r}") from exc
            return normalize_timestamp(parsed)
    else:
        try:
            numeric_value = Decimal(str(value))
        except InvalidOperation as exc:
            raise ValueError(f"invalid timestamp {value!r}") from exc

    resolved_unit = unit or _detect_timestamp_unit(numeric_value)
    divisors: Mapping[TimestampUnit, Decimal] = {
        "s": Decimal(1),
        "ms": Decimal(1_000),
        "us": Decimal(1_000_000),
        "ns": Decimal(1_000_000_000),
    }
    seconds = numeric_value / divisors[resolved_unit]
    try:
        microseconds = (seconds * 1_000_000).to_integral_value(rounding=ROUND_FLOOR)
        return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=int(microseconds))
    except (OverflowError, OSError, ValueError) as exc:
        raise ValueError(f"timestamp {value!r} is outside the supported range") from exc


def normalize_decimal(value: Decimal | int | float | str, *, field_name: str = "value") -> Decimal:
    """Convert a numeric exchange value to a finite :class:`Decimal`."""

    if isinstance(value, bool):
        raise TypeError(f"{field_name} must be numeric, not boolean")
    try:
        normalized = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"invalid numeric {field_name}: {value!r}") from exc
    if not normalized.is_finite():
        raise ValueError(f"{field_name} must be finite")
    return normalized


def normalize_optional_decimal(
    value: Decimal | int | float | str | None,
    *,
    field_name: str = "value",
) -> Decimal | None:
    """Normalize an optional numeric value."""

    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return normalize_decimal(value, field_name=field_name)


def normalize_symbol(symbol: str) -> str:
    """Normalize casing and surrounding whitespace without guessing pair splits."""

    if not isinstance(symbol, str):
        raise TypeError("symbol must be a string")
    normalized = symbol.strip().upper()
    if not normalized:
        raise ValueError("symbol cannot be empty")
    return normalized


def normalize_interval(interval: str) -> str:
    """Return a trimmed interval while preserving exchange-significant casing."""

    if not isinstance(interval, str):
        raise TypeError("interval must be a string")
    normalized = interval.strip()
    if not normalized:
        raise ValueError("interval cannot be empty")
    return normalized


def normalize_trade_side(value: TradeSide | str | None) -> TradeSide:
    """Map common exchange side labels to :class:`TradeSide`."""

    if isinstance(value, TradeSide):
        return value
    if value is None:
        return TradeSide.UNKNOWN

    normalized = str(value).strip().lower().replace("-", "_")
    if normalized in {"buy", "bid", "b", "long", "buyer"}:
        return TradeSide.BUY
    if normalized in {"sell", "ask", "s", "short", "seller"}:
        return TradeSide.SELL
    return TradeSide.UNKNOWN


def normalize_source_metadata(
    *,
    source_type: MarketDataSourceType | str,
    endpoint: str | None = None,
    stream: str | None = None,
    received_at: datetime | int | float | Decimal | str | None = None,
    request_id: str | None = None,
    provider: str | None = None,
    provider_type: MarketDataProviderType | str = MarketDataProviderType.EXCHANGE,
    provider_namespace: str | None = None,
    aggregation_provider: str | None = None,
    requested_exchange: str | None = None,
    metadata: Mapping[str, JSONValue] | None = None,
) -> SourceMetadata:
    """Build consistent source metadata for normalized records."""

    normalized_type = (
        source_type
        if isinstance(source_type, MarketDataSourceType)
        else MarketDataSourceType(source_type.strip().lower())
    )
    return SourceMetadata(
        source_type=normalized_type,
        endpoint=_normalize_optional_text(endpoint),
        stream=_normalize_optional_text(stream),
        received_at=(
            normalize_timestamp(received_at) if received_at is not None else None
        ),
        request_id=_normalize_optional_text(request_id),
        provider=_normalize_optional_text(provider),
        provider_type=(
            provider_type
            if isinstance(provider_type, MarketDataProviderType)
            else MarketDataProviderType(provider_type.strip().lower())
        ),
        provider_namespace=_normalize_optional_text(provider_namespace),
        aggregation_provider=_normalize_optional_text(aggregation_provider),
        requested_exchange=_normalize_optional_text(requested_exchange),
        metadata=dict(metadata or {}),
    )


def normalize_quality(
    value: MarketDataQuality | str | None,
) -> MarketDataQuality:
    """Normalize a quality label, defaulting omitted values to ``UNKNOWN``."""

    if value is None:
        return MarketDataQuality.UNKNOWN
    if isinstance(value, MarketDataQuality):
        return value
    return MarketDataQuality(value.strip().lower().replace("-", "_"))


def normalize_ohlcv(
    *,
    exchange: Exchange,
    symbol: str,
    product: ExchangeProduct,
    interval: str,
    timestamp: datetime | int | float | Decimal | str,
    open_value: Decimal | int | float | str,
    high_value: Decimal | int | float | str,
    low_value: Decimal | int | float | str,
    close_value: Decimal | int | float | str,
    volume: Decimal | int | float | str,
    raw_payload: RawPayload,
    source_metadata: SourceMetadata,
    quote_volume: Decimal | int | float | str | None = None,
    taker_buy_volume: Decimal | int | float | str | None = None,
    taker_buy_quote_volume: Decimal | int | float | str | None = None,
    trade_count: int | None = None,
    closed: bool | None = None,
    close_time: datetime | int | float | Decimal | str | None = None,
    event_time: datetime | int | float | Decimal | str | None = None,
    quality: MarketDataQuality = MarketDataQuality.UNKNOWN,
    timestamp_unit: TimestampUnit | None = None,
    close_time_unit: TimestampUnit | None = None,
    event_time_unit: TimestampUnit | None = None,
) -> OHLCV:
    """Build one normalized candle after an adapter locates raw fields.

    Array indexes and mapping keys remain exchange-adapter concerns. This helper
    performs the shared scalar conversion while preserving the exact payload and
    source metadata selected by that adapter.
    """

    normalized_open = normalize_decimal(open_value, field_name="open")
    normalized_high = normalize_decimal(high_value, field_name="high")
    normalized_low = normalize_decimal(low_value, field_name="low")
    normalized_close = normalize_decimal(close_value, field_name="close")
    normalized_volume = normalize_decimal(volume, field_name="volume")
    normalized_quote_volume = normalize_optional_decimal(
        quote_volume,
        field_name="quote_volume",
    )
    normalized_taker_buy_volume = normalize_optional_decimal(
        taker_buy_volume,
        field_name="taker_buy_volume",
    )
    normalized_taker_buy_quote_volume = normalize_optional_decimal(
        taker_buy_quote_volume,
        field_name="taker_buy_quote_volume",
    )
    for field_name, price in (
        ("open", normalized_open),
        ("high", normalized_high),
        ("low", normalized_low),
        ("close", normalized_close),
    ):
        if price <= 0:
            raise ValueError(f"{field_name} must be positive")
    if normalized_high < normalized_low:
        raise ValueError("high cannot be below low")
    if not normalized_low <= normalized_open <= normalized_high:
        raise ValueError("open must be inside the low/high range")
    if not normalized_low <= normalized_close <= normalized_high:
        raise ValueError("close must be inside the low/high range")
    if normalized_volume < 0:
        raise ValueError("volume cannot be negative")
    if normalized_quote_volume is not None and normalized_quote_volume < 0:
        raise ValueError("quote_volume cannot be negative")
    if normalized_taker_buy_volume is not None and normalized_taker_buy_volume < 0:
        raise ValueError("taker_buy_volume cannot be negative")
    if (
        normalized_taker_buy_quote_volume is not None
        and normalized_taker_buy_quote_volume < 0
    ):
        raise ValueError("taker_buy_quote_volume cannot be negative")
    if trade_count is not None:
        if isinstance(trade_count, bool) or not isinstance(trade_count, int):
            raise TypeError("trade_count must be an integer")
        if trade_count < 0:
            raise ValueError("trade_count cannot be negative")

    return OHLCV(
        exchange=exchange,
        symbol=normalize_symbol(symbol),
        product=product,
        timestamp=normalize_timestamp(timestamp, unit=timestamp_unit),
        interval=normalize_interval(interval),
        open=normalized_open,
        high=normalized_high,
        low=normalized_low,
        close=normalized_close,
        volume=normalized_volume,
        quote_volume=normalized_quote_volume,
        taker_buy_volume=normalized_taker_buy_volume,
        taker_buy_quote_volume=normalized_taker_buy_quote_volume,
        trade_count=trade_count,
        closed=closed,
        close_time=(
            normalize_timestamp(close_time, unit=close_time_unit)
            if close_time is not None
            else None
        ),
        event_time=(
            normalize_timestamp(event_time, unit=event_time_unit)
            if event_time is not None
            else None
        ),
        raw_payload=raw_payload,
        source_metadata=source_metadata,
        quality=quality,
    )


def normalize_open_interest_notional(
    open_interest_native: Decimal | int | float | str,
    *,
    mark_price: Decimal | int | float | str | None,
    contract_size: Decimal | int | float | str = Decimal("1"),
    inverse: bool = False,
    native_is_contracts: bool = True,
) -> tuple[Decimal | None, Decimal | None]:
    """Convert native OI into base and USD without hiding contract semantics.

    For linear contracts, ``contract_size`` is base units per contract. For
    inverse contracts it is the USD face value per contract. When a venue
    already reports base units, set ``native_is_contracts=False``.
    """

    native = normalize_decimal(open_interest_native, field_name="open_interest_native")
    size = normalize_decimal(contract_size, field_name="contract_size")
    price = normalize_optional_decimal(mark_price, field_name="mark_price")
    if native < 0:
        raise ValueError("open_interest_native cannot be negative")
    if size <= 0:
        raise ValueError("contract_size must be positive")
    if price is not None and price <= 0:
        raise ValueError("mark_price must be positive")

    if inverse:
        usd = native * size
        base = usd / price if price is not None else None
        return base, usd

    base = native * size if native_is_contracts else native
    return base, (base * price if price is not None else None)


def normalize_funding_period(
    funding_rate: Decimal | int | float | str,
    funding_interval_hours: Decimal | int | float | str,
) -> tuple[Decimal, Decimal, Decimal]:
    """Return hourly, eight-hour, and annualized funding rates."""

    rate = normalize_decimal(funding_rate, field_name="funding_rate")
    hours = normalize_decimal(funding_interval_hours, field_name="funding_interval_hours")
    if hours <= 0:
        raise ValueError("funding_interval_hours must be positive")
    hourly = rate / hours
    return hourly, hourly * Decimal("8"), hourly * Decimal("24") * Decimal("365")


def parse_funding_interval_hours(value: str | Decimal | int | float) -> Decimal:
    """Parse common funding interval forms such as ``8h`` or ``1 hour``."""

    if not isinstance(value, str):
        hours = normalize_decimal(value, field_name="funding_interval_hours")
    else:
        normalized = value.strip().lower().replace("hours", "h").replace("hour", "h")
        normalized = normalized.replace(" ", "")
        if normalized.endswith("h"):
            normalized = normalized[:-1]
        hours = normalize_decimal(normalized, field_name="funding_interval_hours")
    if hours <= 0:
        raise ValueError("funding_interval_hours must be positive")
    return hours


def normalize_open_interest(
    *,
    exchange: Exchange,
    symbol: str,
    product: ExchangeProduct,
    timestamp: datetime | int | float | Decimal | str,
    open_interest_native: Decimal | int | float | str,
    raw_payload: RawPayload,
    source_metadata: SourceMetadata,
    mark_price: Decimal | int | float | str | None = None,
    contract_size: Decimal | int | float | str = Decimal("1"),
    inverse: bool = False,
    native_is_contracts: bool = True,
    unit: str | None = "contracts",
    asset: str | None = None,
    contract_type: ContractType = ContractType.UNKNOWN,
    margin_type: MarginType = MarginType.UNKNOWN,
    settlement_asset: str | None = None,
    quality: MarketDataQuality = MarketDataQuality.UNKNOWN,
    timestamp_unit: TimestampUnit | None = None,
) -> OpenInterestPoint:
    """Build one fully normalized OI record from an adapter payload."""

    native = normalize_decimal(open_interest_native, field_name="open_interest_native")
    price = normalize_optional_decimal(mark_price, field_name="mark_price")
    size = normalize_decimal(contract_size, field_name="contract_size")
    base, usd = normalize_open_interest_notional(
        native,
        mark_price=price,
        contract_size=size,
        inverse=inverse,
        native_is_contracts=native_is_contracts,
    )
    return OpenInterestPoint(
        exchange=exchange,
        symbol=normalize_symbol(symbol),
        product=product,
        timestamp=normalize_timestamp(timestamp, unit=timestamp_unit),
        open_interest=native,
        open_interest_native=native,
        open_interest_base=base,
        open_interest_usd=usd,
        mark_price=price,
        contract_size=size,
        contract_type=contract_type,
        margin_type=margin_type,
        settlement_asset=settlement_asset,
        inverse=inverse,
        asset=asset,
        unit=unit,
        raw_payload=raw_payload,
        source_metadata=source_metadata,
        quality=quality,
    )


def normalize_funding_rate(
    *,
    exchange: Exchange,
    symbol: str,
    product: ExchangeProduct,
    timestamp: datetime | int | float | Decimal | str,
    funding_rate: Decimal | int | float | str,
    funding_interval_hours: Decimal | int | float | str | None,
    raw_payload: RawPayload,
    source_metadata: SourceMetadata,
    next_funding_time: datetime | int | float | Decimal | str | None = None,
    settlement_time: datetime | int | float | Decimal | str | None = None,
    settled: bool | None = None,
    quality: MarketDataQuality = MarketDataQuality.UNKNOWN,
    timestamp_unit: TimestampUnit | None = None,
) -> FundingRatePoint:
    """Build a funding point with a numeric, comparable interval contract."""

    hours = (
        parse_funding_interval_hours(funding_interval_hours)
        if funding_interval_hours is not None
        else None
    )
    return FundingRatePoint(
        exchange=exchange,
        symbol=normalize_symbol(symbol),
        product=product,
        timestamp=normalize_timestamp(timestamp, unit=timestamp_unit),
        funding_rate=normalize_decimal(funding_rate, field_name="funding_rate"),
        funding_interval=(f"{hours.normalize()}h" if hours is not None else None),
        funding_interval_hours=hours,
        next_funding_time=(normalize_timestamp(next_funding_time) if next_funding_time is not None else None),
        settlement_time=(normalize_timestamp(settlement_time) if settlement_time is not None else None),
        settled=settled,
        raw_payload=raw_payload,
        source_metadata=source_metadata,
        quality=quality,
    )


def normalize_trade(
    *,
    exchange: Exchange,
    symbol: str,
    product: ExchangeProduct,
    timestamp: datetime | int | float | Decimal | str,
    price: Decimal | int | float | str,
    quantity: Decimal | int | float | str,
    side: TradeSide | str | None,
    raw_payload: RawPayload,
    source_metadata: SourceMetadata,
    trade_id: str | None = None,
    notional_value: Decimal | int | float | str | None = None,
    is_maker: bool | None = None,
    quality: MarketDataQuality = MarketDataQuality.UNKNOWN,
    timestamp_unit: TimestampUnit | None = None,
) -> Trade:
    """Build a normalized public trade with explicit aggressor-side notional."""

    normalized_price = normalize_decimal(price, field_name="price")
    normalized_quantity = normalize_decimal(quantity, field_name="quantity")
    if normalized_price <= 0 or normalized_quantity < 0:
        raise ValueError("trade price must be positive and quantity non-negative")
    normalized_notional = normalize_optional_decimal(notional_value, field_name="notional_value")
    if normalized_notional is not None and normalized_notional < 0:
        raise ValueError("notional_value cannot be negative")
    return Trade(
        exchange=exchange,
        symbol=normalize_symbol(symbol),
        product=product,
        timestamp=normalize_timestamp(timestamp, unit=timestamp_unit),
        price=normalized_price,
        quantity=normalized_quantity,
        quantity_base=normalized_quantity,
        notional_value=normalized_notional or normalized_price * normalized_quantity,
        side=normalize_trade_side(side),
        trade_id=trade_id,
        is_maker=is_maker,
        raw_payload=raw_payload,
        source_metadata=source_metadata,
        quality=quality,
    )


def normalize_ticker(
    *,
    exchange: Exchange,
    symbol: str,
    product: ExchangeProduct,
    timestamp: datetime | int | float | Decimal | str,
    last_price: Decimal | int | float | str,
    raw_payload: RawPayload,
    source_metadata: SourceMetadata,
    bid_price: Decimal | int | float | str | None = None,
    ask_price: Decimal | int | float | str | None = None,
    high_24h: Decimal | int | float | str | None = None,
    low_24h: Decimal | int | float | str | None = None,
    volume_24h: Decimal | int | float | str | None = None,
    quote_volume_24h: Decimal | int | float | str | None = None,
    price_change_percent_24h: Decimal | int | float | str | None = None,
    quality: MarketDataQuality = MarketDataQuality.UNKNOWN,
    timestamp_unit: TimestampUnit | None = None,
) -> TickerPoint:
    """Build one normalized rolling ticker after an adapter locates raw fields."""

    normalized_last = normalize_decimal(last_price, field_name="last_price")
    normalized_bid = normalize_optional_decimal(bid_price, field_name="bid_price")
    normalized_ask = normalize_optional_decimal(ask_price, field_name="ask_price")
    normalized_high = normalize_optional_decimal(high_24h, field_name="high_24h")
    normalized_low = normalize_optional_decimal(low_24h, field_name="low_24h")
    normalized_volume = normalize_optional_decimal(volume_24h, field_name="volume_24h")
    normalized_quote_volume = normalize_optional_decimal(
        quote_volume_24h,
        field_name="quote_volume_24h",
    )
    for field_name, price in (
        ("last_price", normalized_last),
        ("bid_price", normalized_bid),
        ("ask_price", normalized_ask),
        ("high_24h", normalized_high),
        ("low_24h", normalized_low),
    ):
        if price is not None and price <= 0:
            raise ValueError(f"{field_name} must be positive")
    if normalized_bid is not None and normalized_ask is not None and normalized_bid > normalized_ask:
        raise ValueError("bid_price cannot be above ask_price")
    if normalized_high is not None and normalized_low is not None:
        if normalized_high < normalized_low:
            raise ValueError("high_24h cannot be below low_24h")
        if not normalized_low <= normalized_last <= normalized_high:
            raise ValueError("last_price must be inside the low_24h/high_24h range")
    for field_name, volume_value in (
        ("volume_24h", normalized_volume),
        ("quote_volume_24h", normalized_quote_volume),
    ):
        if volume_value is not None and volume_value < 0:
            raise ValueError(f"{field_name} cannot be negative")

    return TickerPoint(
        exchange=exchange,
        symbol=normalize_symbol(symbol),
        product=product,
        timestamp=normalize_timestamp(timestamp, unit=timestamp_unit),
        last_price=normalized_last,
        bid_price=normalized_bid,
        ask_price=normalized_ask,
        high_24h=normalized_high,
        low_24h=normalized_low,
        volume_24h=normalized_volume,
        quote_volume_24h=normalized_quote_volume,
        price_change_percent_24h=normalize_optional_decimal(
            price_change_percent_24h,
            field_name="price_change_percent_24h",
        ),
        raw_payload=raw_payload,
        source_metadata=source_metadata,
        quality=quality,
    )


def normalize_order_book_levels(
    levels: Sequence[BookLevelPayload],
    *,
    exchange: Exchange,
    symbol: str,
    product: ExchangeProduct,
    timestamp: datetime | int | float | Decimal | str,
    source_metadata: SourceMetadata,
    quality: MarketDataQuality = MarketDataQuality.UNKNOWN,
) -> tuple[OrderBookLevel, ...]:
    """Normalize common sequence- or mapping-shaped order-book levels.

    Mapping levels may use ``price``/``px`` and
    ``quantity``/``qty``/``size``. Sequence levels are interpreted as
    ``[price, quantity, optional_order_count, ...]``.  Adapters with different
    shapes should extract values themselves and construct ``OrderBookLevel``.
    """

    normalized_timestamp = normalize_timestamp(timestamp)
    normalized_symbol = normalize_symbol(symbol)
    normalized_levels: list[OrderBookLevel] = []

    for raw_level in levels:
        price, quantity, order_count = _extract_book_level(raw_level)
        normalized_price = normalize_decimal(price, field_name="price")
        normalized_quantity = normalize_decimal(quantity, field_name="quantity")
        if normalized_price <= 0:
            raise ValueError("order-book price must be positive")
        if normalized_quantity < 0:
            raise ValueError("order-book quantity cannot be negative")
        if order_count is not None and order_count < 0:
            raise ValueError("order-book order_count cannot be negative")
        normalized_levels.append(
            OrderBookLevel(
                exchange=exchange,
                symbol=normalized_symbol,
                product=product,
                timestamp=normalized_timestamp,
                price=normalized_price,
                quantity=normalized_quantity,
                order_count=order_count,
                raw_payload=cast(JSONValue, raw_level),
                source_metadata=source_metadata,
                quality=quality,
            )
        )
    return tuple(normalized_levels)


def _extract_book_level(level: BookLevelPayload) -> tuple[object, object, int | None]:
    if isinstance(level, Mapping):
        price = _first_mapping_value(level, "price", "px")
        quantity = _first_mapping_value(level, "quantity", "qty", "size", "sz", "amount")
        raw_count = _first_mapping_value(
            level,
            "order_count",
            "count",
            "orders",
            "n",
            required=False,
        )
    elif isinstance(level, Sequence) and not isinstance(level, (str, bytes, bytearray)):
        if len(level) < 2:
            raise ValueError("order-book level sequences require price and quantity")
        price, quantity = level[0], level[1]
        raw_count = level[2] if len(level) > 2 else None
    else:
        raise TypeError("order-book levels must be mappings or sequences")

    if raw_count is None or raw_count == "":
        order_count = None
    else:
        try:
            order_count = int(cast(object, raw_count))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid order count: {raw_count!r}") from exc
    return price, quantity, order_count


def _first_mapping_value(
    mapping: Mapping[str, object],
    *keys: str,
    required: bool = True,
) -> object | None:
    for key in keys:
        if key in mapping:
            return mapping[key]
    if required:
        raise ValueError(f"missing order-book field; expected one of {keys!r}")
    return None


def _detect_timestamp_unit(value: Decimal) -> TimestampUnit:
    magnitude = abs(value)
    if magnitude >= Decimal("1e17"):
        return "ns"
    if magnitude >= Decimal("1e14"):
        return "us"
    if magnitude >= Decimal("1e11"):
        return "ms"
    return "s"


def _normalize_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    return normalized or None


__all__ = [
    "BookLevelPayload",
    "TimestampUnit",
    "normalize_decimal",
    "normalize_interval",
    "normalize_optional_decimal",
    "normalize_ohlcv",
    "normalize_order_book_levels",
    "normalize_quality",
    "normalize_source_metadata",
    "normalize_symbol",
    "normalize_ticker",
    "normalize_timestamp",
    "normalize_trade_side",
]
