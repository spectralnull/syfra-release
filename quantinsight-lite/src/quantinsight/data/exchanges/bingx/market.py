"""Native pair identities and epoch timestamps shared by BingX REST and WebSocket feeds."""

from decimal import Decimal

from quantinsight.market_data.normalizers import normalize_decimal


def bingx_symbol(symbol: str) -> str:
    native = symbol.strip().upper().replace("/", "-")
    if "-" not in native:
        for quote in ("USDT", "USDC", "BTC", "ETH"):
            if native.endswith(quote) and len(native) > len(quote):
                native = native[:-len(quote)] + "-" + quote
                break
    if len(native.split("-")) < 2 or not all(native.split("-")) or any(c.isspace() or c == "@" for c in native):
        raise ValueError(f"invalid BingX symbol {symbol!r}, provide a native BASE-QUOTE pair")
    return native


def bingx_epoch_ms(value: object) -> int:
    text = str(value)
    if len(text) != 13 or not text.isascii() or not text.isdigit():
        raise ValueError(f"invalid BingX epoch milliseconds {value!r}")
    return int(text)


def bingx_funding_hours(value: object) -> Decimal | None:
    """Documented funding cycle configurations on USDT perpetuals."""
    if value is None or value == "":
        return None
    hours = normalize_decimal(value)
    if hours not in (1, 2, 4, 8):
        raise ValueError(f"invalid BingX fundingIntervalHours {value!r}")
    return hours
