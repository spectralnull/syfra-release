"""BingX public candles, order book, funding and mark price."""
from __future__ import annotations
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from time import sleep
from typing import Any
import requests
from quantinsight.data.exchanges.bingx import BingXBase, BingXSpotRestEndpoint as Spot, BingXSwapRestEndpoint as Swap
from quantinsight.data.exchanges.bingx.market import bingx_epoch_ms, bingx_funding_hours, bingx_symbol
from quantinsight.data.exchanges.urls import build_rest_url
from quantinsight.data.providers.normalized_rest import _RESTAdapter
from quantinsight.market_data.historical import HistoricalPaginationProgressError
from quantinsight.market_data.models import (
    ContractType, Exchange, ExchangeProduct, FundingRatePoint, MarketDataQuality,
    MarketTimeframe, MarkPricePoint, OHLCV, OrderBookSnapshot, TimeframeUnit,
)
from quantinsight.market_data.normalizers import (
    normalize_decimal, normalize_funding_rate, normalize_ohlcv, normalize_order_book_levels, normalize_timestamp,
)


_INTERVALS = ("1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M")
_UNITS = {
    "m": (TimeframeUnit.MINUTE, 60), "h": (TimeframeUnit.HOUR, 3600),
    "d": (TimeframeUnit.DAY, 86400), "w": (TimeframeUnit.WEEK, 604800),
    "M": (TimeframeUnit.MONTH, None),
}


def _timeframe(interval: str) -> MarketTimeframe:
    if interval not in _INTERVALS:
        raise ValueError(f"unsupported BingX candle interval {interval!r}")
    count = int(interval[:-1])
    unit, seconds = _UNITS[interval[-1]]
    return MarketTimeframe(id=interval, exchange_value=interval, value=count, unit=unit,
                           duration_seconds=count * seconds if seconds is not None else None)


_PERPETUALS = (ExchangeProduct.PERPETUALS, ExchangeProduct.SWAP, ExchangeProduct.USDS_M_FUTURES)
_MILLISECOND = timedelta(milliseconds=1)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _quality(timestamp: datetime | None, receipt: datetime) -> MarketDataQuality:
    if timestamp is None or timestamp > receipt + timedelta(seconds=5):
        return MarketDataQuality.PARTIAL
    if receipt - timestamp > timedelta(minutes=10):
        return MarketDataQuality.DELAYED
    return MarketDataQuality.REAL_TIME


def _optional_time(value: Any) -> datetime | None:
    if value in (None, "", 0, "0"):
        return None
    return normalize_timestamp(bingx_epoch_ms(value), unit="ms")


def _bounds(start: datetime | None, end: datetime | None) -> tuple[int | None, int | None]:
    first = normalize_timestamp(start) if start is not None else None
    last = normalize_timestamp(end) if end is not None else None
    if first is not None and last is not None and first > last:
        raise ValueError("start_time cannot be after end_time")
    lower = -((_EPOCH - first) // _MILLISECOND) if first is not None else None
    upper = (last - _EPOCH) // _MILLISECOND if last is not None else None
    return lower, upper


def _next_bar(opened: datetime, period: MarketTimeframe) -> datetime:
    if period.duration_seconds is None:
        if (opened.day, opened.hour, opened.minute, opened.second, opened.microsecond) != (1, 0, 0, 0, 0):
            raise ValueError("BingX returned a monthly candle outside the requested UTC calendar")
        return opened.replace(year=opened.year + (opened.month == 12), month=opened.month % 12 + 1)
    # The venue may use a different epoch for multi-day/weekly grids.
    alignment = min(86400, period.duration_seconds)
    if (opened - _EPOCH) % timedelta(seconds=alignment):
        raise ValueError("BingX candle opening does not match the requested UTC grid")
    return opened + timedelta(seconds=period.duration_seconds)


class BingXNormalizedProvider(_RESTAdapter):
    """BingX REST market data. The USDT-M family is separate from coin-M and standard futures."""

    def __init__(self, *, session: requests.Session | None = None, timeout: float | None = None,
                 clock: Callable[[], datetime] | None = None):
        super().__init__(session=session, timeout=timeout)
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    @staticmethod
    def _spot(exchange: Exchange, product: ExchangeProduct) -> bool:
        if exchange != Exchange.BINGX:
            raise ValueError("BingXNormalizedProvider only serves BingX")
        if product != ExchangeProduct.SPOT and product not in _PERPETUALS:
            raise ValueError(f"unsupported BingX product {product.value}")
        return product == ExchangeProduct.SPOT

    def _market(self, exchange: Exchange, product: ExchangeProduct, symbol: str) -> tuple[str, bool]:
        spot = self._spot(exchange, product)
        native = bingx_symbol(symbol)
        if not spot and not native.endswith("-USDT"):
            raise ValueError("BingX linear perpetuals require a USDT quote")
        return native, spot

    def _request(self, endpoint: Spot | Swap, params: dict, *, historical: bool = False):
        request = self._historical_get if historical else self._get
        url = build_rest_url(BingXBase.REST, endpoint)
        started = normalize_timestamp(self.clock())
        payload = request(url, params)
        # Some gateways report throttling/system-busy via HTTP 200. Allow one
        # extra attempt after the published 1/s interval.
        if isinstance(payload, Mapping) and str(payload.get("code")) in ("100410", "100500"):
            sleep(1)
            started = normalize_timestamp(self.clock())
            payload = request(url, params)
        received = normalize_timestamp(self.clock())
        if not isinstance(payload, Mapping) or "code" not in payload:
            raise ValueError("invalid BingX API response envelope")
        if str(payload["code"]) != "0":
            raise ValueError(f"BingX API error {payload['code']}: {payload.get('msg', '')}")
        if "data" not in payload:
            raise ValueError("BingX response is missing its data field")
        return payload["data"], started, received

    @staticmethod
    def _identified(row: Any, native: str, *, required: bool = True):
        if not isinstance(row, Mapping) or ((required or "symbol" in row) and row.get("symbol") != native):
            raise ValueError(f"unexpected BingX response for {native}")
        return row

    def _record(self, endpoint, symbol, product, timestamp, receipt, basis, **metadata):
        base, quote = symbol.rsplit("-", 1)
        source = self._source(endpoint.value, namespace="bingx:spot" if isinstance(endpoint, Spot) else "bingx:usdt_swap",
                              received_at=receipt, metadata={"timestamp_basis": basis, "inst_id": symbol,
                              "base_asset": base, "quote_asset": quote,
                              "settlement_asset": None if isinstance(endpoint, Spot) else quote,
                              "contract_type": (ContractType.SPOT if isinstance(endpoint, Spot)
                                                else ContractType.LINEAR_PERPETUAL).value, **metadata})
        return dict(exchange=Exchange.BINGX, symbol=symbol, product=product, timestamp=timestamp or receipt,
                    source_metadata=source, quality=_quality(timestamp, receipt))

    def _pages(self, endpoint, params, first, last, timestamp_of):
        """Read backwards from an inclusive end cursor. Keep exact ties and UTC page receipts."""
        if first is not None and last is not None and first > last:
            return []
        cursor = last
        result = {}
        while True:
            query = dict(params)
            if cursor is not None:
                query["endTime"] = cursor
            rows, started, received = self._request(endpoint, query, historical=first is not None or last is not None)
            if not isinstance(rows, list):
                raise ValueError("BingX time series must be an array")
            if not rows:
                break
            times = [timestamp_of(row) for row in rows]
            oldest = min(times)
            if cursor is not None and oldest > cursor:
                raise HistoricalPaginationProgressError("BingX did not advance the endTime cursor")
            for ts, row in zip(times, rows):
                if (first is None or ts >= first) and (last is None or ts <= last):
                    result.setdefault(ts, (row, started, received))
            if first is None or oldest <= first:
                break
            cursor = oldest - 1
        return [result[k] for k in sorted(result)]

    def get_ohlcv(self, *, exchange: Exchange, symbol: str, product: ExchangeProduct, interval: str,
                  start_time: datetime | None = None, end_time: datetime | None = None) -> tuple[OHLCV, ...]:
        """Return native UTC bars in ascending order with inclusive opening-time bounds.

        Availability varies by product, interval and instrument. BingX can reject
        a window outside retention. A missing interval is never filled here.
        """
        return self._candles(exchange, symbol, product, interval, start_time, end_time, mark=False)

    def get_mark_ohlcv(self, *, exchange: Exchange, symbol: str, product: ExchangeProduct, interval: str,
                       start_time: datetime | None = None, end_time: datetime | None = None) -> tuple[OHLCV, ...]:
        """Native MARK candles. Reported volume is not evidence of an executable trade."""
        return self._candles(exchange, symbol, product, interval, start_time, end_time, mark=True)

    def _candles(self, exchange, symbol, product, interval, start_time, end_time, *, mark):
        native, spot = self._market(exchange, product, symbol)
        if mark and spot:
            raise ValueError("BingX mark candles require a perpetual")
        _timeframe(interval)
        endpoint = Spot.KLINES if spot else Swap.MARK_PRICE_KLINES if mark else Swap.KLINES
        time_field = "openTime" if mark else "time"
        first, last = _bounds(start_time, end_time)
        rows = self._pages(endpoint, {"symbol": native, "interval": interval, "timeZone": "0", "limit": 500},
                           first, last, lambda row: bingx_epoch_ms(row[0] if spot else row[time_field]))
        return self._normalize_candles(native, product, interval, endpoint, rows)

    def _normalize_candles(self, native, product, interval, endpoint, rows, *, archived=False):
        spot = isinstance(endpoint, Spot)
        mark = endpoint == Swap.MARK_PRICE_KLINES
        period = _timeframe(interval)
        time_field = "openTime" if mark else "time"
        result = []
        for row, started, received in rows:
            if spot:
                t, o, h, l, c, v, last_ms, q = row[:8]
            else:
                self._identified(row, native, required=False)
                t, o, h, l, c, v = (row[k] for k in (time_field, "open", "high", "low", "close", "volume"))
                last_ms, q = row["closeTime"] if mark else None, None
            opened = normalize_timestamp(bingx_epoch_ms(t), unit="ms")
            close = _next_bar(opened, period) - _MILLISECOND
            if (spot or mark) and bingx_epoch_ms(last_ms) != (close - _EPOCH) // _MILLISECOND:
                basis = "mark" if mark else "spot"
                raise ValueError(f"BingX {basis} close time is inconsistent with its UTC bar")
            closed = close < started
            record = self._record(endpoint, native, product, opened, received, "bar_open", time_zone="UTC",
                                  finality_basis="window_elapsed_before_request",
                                  **({"request_started_at_ms": (started - _EPOCH) // _MILLISECOND,
                                      "response_time_ms": (received - _EPOCH) // _MILLISECOND} if archived else {}),
                                  **({"price_basis": "MARK", "volume_unit": "not_applicable"} if mark
                                     else {"volume_unit": "base"}))
            record["quality"] = MarketDataQuality.HISTORICAL if closed else MarketDataQuality.PARTIAL
            result.append(normalize_ohlcv(
                **record, interval=interval, open_value=o, high_value=h, low_value=l, close_value=c, volume=v,
                quote_volume=q, close_time=close, closed=closed, raw_payload=row,
            ))
        return tuple(result)

    def get_order_book(self, *, exchange: Exchange, symbol: str, product: ExchangeProduct,
                       depth: int | None = None) -> OrderBookSnapshot:
        native, spot = self._market(exchange, product, symbol)
        if depth is not None and (type(depth) is not int or depth < 1):
            raise ValueError("BingX book depth must be a positive integer")
        requested = min(depth or 20, 1000)
        limit = next(n for n in (5, 10, 20, 50, 100, 500, 1000) if n >= requested)
        endpoint = Spot.DEPTH if spot else Swap.DEPTH
        data, _, received = self._request(endpoint, {"symbol": native, "limit": limit})
        row = self._identified(data, native, required=False)
        time_key = "ts" if spot else "T"
        observed = _optional_time(row.get(time_key))
        record = self._record(endpoint, native, product, observed, received, time_key if observed else "received_at",
                              requested_depth=depth, native_depth=limit, quantity_unit="base")
        sides = []
        for side in ("bids", "asks"):
            levels = row[side]
            if not isinstance(levels, list) or len(levels) > 1000:
                raise ValueError(f"invalid BingX {side} depth")
            parsed = normalize_order_book_levels(levels, **record)
            if any(level.quantity <= 0 for level in parsed) or len({lvl.price for lvl in parsed}) != len(parsed):
                raise ValueError(f"invalid BingX {side} level")
            sides.append(tuple(sorted(parsed, key=lambda level: level.price, reverse=side == "bids")[:requested]))
        bids, asks = sides
        if not bids or not asks or bids[0].price >= asks[0].price:
            record["quality"] = MarketDataQuality.PARTIAL
        return OrderBookSnapshot(**record, bids=bids, asks=asks, depth=max(len(bids), len(asks)),
                                 sequence_id=row.get("lastUpdateId") if spot else None, raw_payload=row)

    def _swap_quote(self, exchange, product, symbol, endpoint, start_time=None, end_time=None, **metadata):
        native, spot = self._market(exchange, product, symbol)
        if spot:
            raise ValueError("BingX derivative metric requires a linear perpetual")
        if start_time is not None or end_time is not None:
            raise NotImplementedError(f"{endpoint.value} only supplies a current observation")
        data, _, received = self._request(endpoint, {"symbol": native})
        row = self._identified(data, native)
        if metadata.get("funding_interval_source") == "fundingIntervalHours":
            hours = row.get("fundingIntervalHours")
            if hours not in (None, ""):
                metadata.update(funding_interval_native=str(hours), funding_interval_native_unit="hours")
            else:
                metadata["funding_interval_source"] = "unknown"
        key = "time" if endpoint == Swap.OPEN_INTEREST else "updateTime"
        observed = _optional_time(row.get(key))
        record = self._record(endpoint, native, product, observed, received, key if observed else "received_at", **metadata)
        return row, record

    def get_mark_price(self, *, exchange: Exchange, product: ExchangeProduct, symbol: str,
                       start_time: datetime | None = None, end_time: datetime | None = None) -> tuple[MarkPricePoint, ...]:
        row, record = self._swap_quote(exchange, product, symbol, Swap.PREMIUM_INDEX, start_time, end_time)
        return (MarkPricePoint(**record, mark_price=normalize_decimal(row["markPrice"]), raw_payload=row),)

    def get_funding_rate(self, *, exchange: Exchange, product: ExchangeProduct, symbol: str,
                         start_time: datetime | None = None, end_time: datetime | None = None) -> tuple[FundingRatePoint, ...]:
        """Return the latest published premium rate or the settlements in an explicit time window.

        An end-only history request covers the preceding 30 days. A start-only
        request ends at the current UTC instant.
        """
        if start_time is None and end_time is None:
            row, record = self._swap_quote(exchange, product, symbol, Swap.PREMIUM_INDEX,
                funding_state="current", rate_field="lastFundingRate", funding_interval_source="fundingIntervalHours")
            interval = bingx_funding_hours(row.get("fundingIntervalHours"))
            return (normalize_funding_rate(
                **record, funding_rate=row["lastFundingRate"], next_funding_time=_optional_time(row.get("nextFundingTime")),
                funding_interval_hours=interval, settled=None, raw_payload=row,
            ),)
        native, spot = self._market(exchange, product, symbol)
        if spot:
            raise ValueError("BingX funding requires a linear perpetual")
        first, last = _bounds(start_time, end_time)
        # This API returns null for an end-only request even when settlements exist.
        # A 30-day window fits the documented 1000 records even at hourly funding.
        window_ms = 30 * 86400 * 1000
        if last is None:
            last = (normalize_timestamp(self.clock()) - _EPOCH) // _MILLISECOND
        if first is None:
            first = last - window_ms + 1
        cursor = first
        rows = {}
        duplicate_counts = {}
        while cursor <= last:
            upper = min(cursor + window_ms - 1, last)
            params = {"symbol": native, "limit": 1000, "startTime": cursor, "endTime": upper}
            page, _, received = self._request(Swap.FUNDING_HISTORY, params, historical=True)
            if page is not None and not isinstance(page, list):
                raise ValueError("BingX funding history must be an array")
            for row in page or ():
                ts = bingx_epoch_ms(self._identified(row, native)["fundingTime"])
                if cursor <= ts <= upper:
                    if ts in rows:
                        if row != rows[ts][0]:
                            raise ValueError("conflicting BingX settlements at the same fundingTime")
                        duplicate_counts[ts] = duplicate_counts.get(ts, 0) + 1
                    else:
                        rows[ts] = (row, received)
            cursor = upper + 1
        points = []
        previous = None
        for ts, (row, receipt) in sorted(rows.items()):
            settled = normalize_timestamp(ts, unit="ms")
            if settled > receipt:
                raise ValueError("BingX historical funding settlement is later than receipt")
            # A 4h gap could be one 4h period or several missed shorter periods.
            # The history endpoint normally omits the contract's original interval.
            hours = bingx_funding_hours(row.get("fundingIntervalHours"))
            spacing = (settled - previous) // _MILLISECOND if previous is not None else None
            record = self._record(Swap.FUNDING_HISTORY, native, product, settled, receipt, "fundingTime",
                                  funding_state="realized", rate_field="fundingRate",
                                  funding_interval_source="fundingIntervalHours" if hours is not None else "unknown",
                                  funding_interval_native=str(row["fundingIntervalHours"]) if hours is not None else None,
                                  funding_interval_native_unit="hours" if hours is not None else None,
                                  observed_spacing_ms=spacing, duplicate_count=duplicate_counts.get(ts, 0))
            record["quality"] = MarketDataQuality.HISTORICAL
            points.append(normalize_funding_rate(**record, funding_rate=row["fundingRate"], funding_interval_hours=hours,
                                                 settled=True, settlement_time=settled, raw_payload=row))
            previous = settled
        return tuple(points)
