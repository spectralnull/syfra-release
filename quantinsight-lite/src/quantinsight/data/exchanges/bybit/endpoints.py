"""Bybit public market endpoints."""
from enum import Enum


class BybitBase(str, Enum):
    REST = "https://api.bybit.com"
    WS_PUBLIC_SPOT = "wss://stream.bybit.com/v5/public/spot"
    WS_PUBLIC_LINEAR = "wss://stream.bybit.com/v5/public/linear"


class BybitMarketRestEndpoint(str, Enum):
    KLINE = "GET /v5/market/kline"
    MARK_PRICE_KLINE = "GET /v5/market/mark-price-kline"
    INDEX_PRICE_KLINE = "GET /v5/market/index-price-kline"
    INSTRUMENTS_INFO = "GET /v5/market/instruments-info"
    TICKERS = "GET /v5/market/tickers"
    RECENT_PUBLIC_TRADES = "GET /v5/market/recent-trade"
    FUNDING_RATE_HISTORY = "GET /v5/market/funding/history"
    OPEN_INTEREST = "GET /v5/market/open-interest"
    RISK_LIMIT = "GET /v5/market/risk-limit"


class BybitPublicWsTopic(str, Enum):
    PUBLIC_TRADE = "publicTrade.{symbol}"
