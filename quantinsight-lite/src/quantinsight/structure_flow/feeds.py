"""Price basis, finality and publication clocks of normalized candles."""
from __future__ import annotations
from datetime import UTC, datetime
from quantinsight.data.exchanges.binance.endpoints import BinanceFuturesRestEndpoint as BinanceREST
from quantinsight.data.exchanges.bingx import BingXSwapRestEndpoint as BingXREST
from quantinsight.data.exchanges.bybit.endpoints import BybitMarketRestEndpoint as BybitREST
from quantinsight.market_data.models import ExchangeProduct, OHLCV, MarketDataSourceType
from .common import Candle, book_for, clock


_REST_BASIS = {
    "bingx": {BingXREST.KLINES.value: "LAST", BingXREST.MARK_PRICE_KLINES.value: "MARK"},
    "binance": {BinanceREST.KLINES.value: "LAST", BinanceREST.MARK_PRICE_KLINES.value: "MARK",
                BinanceREST.INDEX_PRICE_KLINES.value: "INDEX"},
    "bybit": {BybitREST.KLINE.value: "LAST", BybitREST.MARK_PRICE_KLINE.value: "MARK",
              BybitREST.INDEX_PRICE_KLINE.value: "INDEX"},
}


def _ms(dt, *, ceiling=False):
    if dt is None or dt.utcoffset() is None:
        raise ValueError("explicit UTC-aware source timestamp required")
    micros = (dt - datetime(1970, 1, 1, tzinfo=UTC)) // datetime.resolution
    return (micros + (999 if ceiling else 0)) // 1000


def _minutes(interval):
    if interval.endswith(("m", "h")) and interval[:-1].isdigit():
        return int(interval[:-1]) * (60 if interval.endswith("h") else 1)
    raise ValueError("unexpected canonical interval")


def candle_from_ohlcv(row: OHLCV, *, available_at_ms: int, revision: int = 1,
                      price_basis: str = "LAST", clock_kind: str | None = None,
                      received_at_ms: int | None = None) -> Candle:
    """Map a native OHLCV publication. An observed REST vintage requires proof of a post-close poll."""
    if row.product is not ExchangeProduct.PERPETUALS or row.closed is None:
        raise ValueError("expected explicit candle finality and perpetual product")
    book = book_for(row.exchange.value, row.symbol)
    source = row.source_metadata
    namespace = {"binance": "binance:usds_m", "bybit": "bybit:linear", "bingx": "bingx:usdt_swap"}[book.venue]
    if book.venue == "bingx" and source.metadata.get("inst_id") != book.symbol:
        raise ValueError("BingX native instrument mismatch")
    if source.provider_namespace != namespace or source.metadata.get("category", "linear") != "linear":
        raise ValueError("source namespace does not identify the native perpetual product")
    start = _ms(row.open_time)
    minutes = _minutes(row.interval)
    end = start + minutes * 60_000
    live = source.source_type == MarketDataSourceType.WEBSOCKET
    source_event = _ms(row.event_time, ceiling=True) if row.event_time else None
    if live:
        if book.venue == "bingx":
            raise ValueError("BingX requires native REST kline evidence")
        channel = source.stream
        expected = (f"{row.symbol.lower()}@kline_{row.interval}" if book.venue == "binance"
                    else f"kline.{minutes}.{row.symbol}")
        if price_basis != "LAST" or channel != expected or source.received_at is None:
            raise ValueError("expected native LAST kline stream with local receipt")
        if source_event is None or source_event < (end - 1 if row.closed else start):
            raise ValueError("venue publication precedes the declared candle state")
    elif source.source_type == MarketDataSourceType.REST:
        channel = source.endpoint or ""
        key = "GET " + channel if channel.startswith("/") else channel
        if _REST_BASIS[book.venue].get(key) != price_basis:
            raise ValueError("price basis does not match the native kline endpoint")
    else:
        raise ValueError("expected native REST or WebSocket OHLCV provenance")
    mode = clock_kind or ("observed" if live else "reconciled")
    if source.received_at is not None:
        receipt = _ms(source.received_at, ceiling=True)
        if received_at_ms is not None and receipt != received_at_ms:
            raise ValueError("conflicting receipts")
    elif received_at_ms is not None:
        receipt = received_at_ms
    else:
        raise ValueError("supply the receipt for this download or explicitly simulated capture")
    if mode == "observed" and not live:
        requested = source.metadata.get("request_started_at_ms")
        if (source.received_at is None or not row.closed or requested is None
                or not end <= clock(requested) <= receipt):
            raise ValueError("observed REST vintage requires a recorded post-close request and local receipt")
    if row.close_time is not None and _ms(row.close_time) != end - 1:
        raise ValueError("native inclusive candle end differs from its UTC interval")
    last_trade = source.metadata.get("last_trade_at_ms")
    if last_trade is not None and source_event is not None and clock(last_trade) > source_event:
        raise ValueError("last matched trade exceeds venue publication")
    return Candle(book, minutes, price_basis, start, end, row.open, row.high, row.low, row.close,
                  receipt, available_at_ms, channel, revision, row.closed, mode,
                  last_trade, source_event)
