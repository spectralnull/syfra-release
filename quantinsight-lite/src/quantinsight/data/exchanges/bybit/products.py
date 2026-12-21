"""Product and symbol routing for Bybit public market data."""

import re

from quantinsight.exchange_types import ExchangeProduct


_DELIVERY_SUFFIX = re.compile(r"-[0-9]{1,2}[A-Z]{3}[0-9]{2}$")


def bybit_category(product: ExchangeProduct) -> str:
    if product is ExchangeProduct.SPOT:
        return "spot"
    if product in {ExchangeProduct.PERPETUALS, ExchangeProduct.FUTURES}:
        return "linear"
    raise ValueError(f"unsupported Bybit market-data product: {product.value}")


def bybit_symbol(symbol: str, product: ExchangeProduct) -> str:
    if not isinstance(symbol, str):
        raise TypeError("symbol must be a string")
    normalized = symbol.strip().upper().replace("/", "").replace("_", "")
    # Standard USDT and USDC dated contracts carry a DDMMMYY suffix.
    if product is ExchangeProduct.PERPETUALS and _DELIVERY_SUFFIX.search(normalized):
        raise ValueError("Bybit dated symbol does not identify a perpetual contract")
    if product is ExchangeProduct.FUTURES and normalized.endswith(("USDT", "USDC", "PERP")):
        raise ValueError("Bybit futures require a dated contract symbol")
    if product is not ExchangeProduct.FUTURES:
        normalized = normalized.replace("-", "")
    if not normalized:
        raise ValueError("symbol cannot be empty")
    return normalized
