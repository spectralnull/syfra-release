"""Dependency-neutral exchange and product identifiers.

Both endpoint catalogs and normalized market-data contracts import these enums.
Keeping them neutral prevents transport catalogs from depending on downstream
provider or tool packages while preserving one canonical enum identity.
"""

from enum import Enum


class Exchange(str, Enum):
    BINANCE = "binance"
    BINGX = "bingx"
    BITGET = "bitget"
    BITSTAMP = "bitstamp"
    BYBIT = "bybit"
    COINBASE = "coinbase"
    HYPERLIQUID = "hyperliquid"
    KRAKEN = "kraken"
    KUCOIN = "kucoin"
    MEXC = "mexc"
    OKX = "okx"


class ExchangeProduct(str, Enum):
    SPOT = "spot"
    MARGIN = "margin"
    FUTURES = "futures"
    USDS_M_FUTURES = "usds_m_futures"
    COIN_M_FUTURES = "coin_m_futures"
    PERPETUALS = "perpetuals"
    SWAP = "swap"
    OPTIONS = "options"
    DERIVATIVES = "derivatives"
    EARN = "earn"
    FUNDING = "funding"
    BROKER = "broker"
    P2P = "p2p"
    TRAVEL_RULE = "travel_rule"
    COPY_TRADING = "copy_trading"
    CONVERT = "convert"
    HYPEREVM = "hyperevm"
    VAULTS = "vaults"
    STAKING = "staking"
    BORROW_LEND = "borrow_lend"
    HIP3 = "hip3"


__all__ = ["Exchange", "ExchangeProduct"]
