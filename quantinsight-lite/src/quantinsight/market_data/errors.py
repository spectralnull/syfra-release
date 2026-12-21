"""Typed failures for normalized market-data consumers."""


class MarketDataError(Exception):
    """Base error for normalized market-data operations."""


class UnsupportedInstrumentError(MarketDataError, LookupError):
    """The requested instrument does not exist for the venue product."""


class UnsupportedTimeframeError(MarketDataError, ValueError):
    """The requested native timeframe is not supported by the venue product."""


class InactiveInstrumentError(MarketDataError, ValueError):
    """The requested instrument exists but is not currently tradable."""


class ProviderUnavailableError(MarketDataError, RuntimeError):
    """No provider is available for the requested market-data operation."""


class MarketDataNetworkError(MarketDataError, ConnectionError):
    """The provider could not be reached or returned a transport error."""


class InvalidMarketDataPayloadError(MarketDataError, ValueError):
    """A venue payload is missing or contains invalid required fields."""


class StreamDisconnectedError(MarketDataError, ConnectionError):
    """A live stream exhausted its reconnect policy."""


__all__ = [
    "InactiveInstrumentError",
    "InvalidMarketDataPayloadError",
    "MarketDataError",
    "MarketDataNetworkError",
    "ProviderUnavailableError",
    "StreamDisconnectedError",
    "UnsupportedInstrumentError",
    "UnsupportedTimeframeError",
]
