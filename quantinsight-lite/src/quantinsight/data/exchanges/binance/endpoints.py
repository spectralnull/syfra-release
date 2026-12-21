"""Endpoint identities for validating the price basis of recorded candles."""
from enum import Enum


class BinanceFuturesRestEndpoint(str, Enum):
    KLINES = "GET /fapi/v1/klines"
    INDEX_PRICE_KLINES = "GET /fapi/v1/indexPriceKlines"
    MARK_PRICE_KLINES = "GET /fapi/v1/markPriceKlines"
