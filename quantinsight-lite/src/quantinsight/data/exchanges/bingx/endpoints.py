"""BingX public market endpoints."""
from enum import Enum


class BingXBase(str, Enum):
    REST = "https://open-api.bingx.com"


class BingXSpotRestEndpoint(str, Enum):
    KLINES = "GET /openApi/spot/v2/market/kline"
    DEPTH = "GET /openApi/spot/v1/market/depth"


class BingXSwapRestEndpoint(str, Enum):
    CONTRACTS = "GET /openApi/swap/v2/quote/contracts"
    KLINES = "GET /openApi/swap/v3/quote/klines"
    MARK_PRICE_KLINES = "GET /openApi/swap/v1/market/markPriceKlines"
    DEPTH = "GET /openApi/swap/v2/quote/depth"
    OPEN_INTEREST = "GET /openApi/swap/v2/quote/openInterest"
    PREMIUM_INDEX = "GET /openApi/swap/v2/quote/premiumIndex"
    FUNDING_HISTORY = "GET /openApi/swap/v2/quote/fundingRate"
    TRADING_SCHEDULE = "GET /openApi/swap/v1/quote/tradingSchedule"
