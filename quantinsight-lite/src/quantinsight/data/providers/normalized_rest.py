"""Normalized Bybit public market data and common REST transport."""
from __future__ import annotations
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
import time
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import unquote
import requests
from quantinsight.config import settings
from quantinsight.data.providers.public_read import PublicReadRetry, checked_public_payload
from quantinsight.data.exchanges import build_rest_url
from quantinsight.data.exchanges.bybit.endpoints import (
    BybitBase,
    BybitMarketRestEndpoint,
)
from quantinsight.data.exchanges.bybit.open_interest import (
    BYBIT_SINGLE_SIDE_OI_BASIS,
    bybit_oi_notional_conflicts,
    bybit_single_side_open_interest,
)
from quantinsight.data.exchanges.bybit.products import bybit_category, bybit_symbol as _bybit_symbol
from quantinsight.data.exchanges.bybit.timeframes import bybit_candle_close_time, bybit_open_interest_timeframe, bybit_timeframe
from quantinsight.market_data.models import ContractType, Exchange, ExchangeProduct, FundingRatePoint, MarketDataQuality, MarketDataSourceType, MarginType, OHLCV, OpenInterestPoint, SourceMetadata
from quantinsight.market_data.historical import (
    CurrentBucketPolicy,
    HistoricalCapability,
    HistoricalPage,
    HistoricalPageOrder,
    HistoricalPaginationMode,
    HistoricalPaginationProgressError,
    HistoricalResult,
    paginate_history,
)
from quantinsight.market_data.normalizers import normalize_decimal, normalize_funding_rate, normalize_ohlcv, normalize_optional_decimal, normalize_source_metadata, normalize_timestamp


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _milliseconds(value: datetime | None) -> int | None:
    if value is None:
        return None
    normalized = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    return int(normalized.timestamp() * 1000)


def _validate_time_range(start_time: datetime | None, end_time: datetime | None) -> None:
    if start_time is None or end_time is None:
        return
    if _milliseconds(start_time) > _milliseconds(end_time):
        raise ValueError("start_time cannot be after end_time")


def _optional_positive_decimal(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    normalized = normalize_decimal(value)
    return normalized if normalized > 0 else None


def _optional_timestamp_ms(value: Any) -> datetime | None:
    if value in (None, "", 0, "0"):
        return None
    return normalize_timestamp(value, unit="ms")


def _asset_margin_type(asset: str | None) -> MarginType:
    normalized = str(asset or "").upper()
    if normalized in {"USDT", "USDC", "FDUSD", "DAI", "TUSD", "USDE"}:
        return MarginType.STABLECOIN
    if normalized in {"USD", "EUR", "GBP", "JPY", "BRL"}:
        return MarginType.FIAT
    return MarginType.COIN if normalized else MarginType.UNKNOWN


class _RESTAdapter:
    def __init__(self, *, session: requests.Session | None = None, timeout: float | None = None):
        self._read_retry = PublicReadRetry()
        self.session = session or requests.Session()
        self.timeout = settings.request_timeout if timeout is None else timeout

    def _get(self, url: str, params: Mapping[str, Any] | None = None) -> Any:
        def fetch(candidate):
            response = self._request_get(candidate, params)
            return checked_public_payload(candidate, response.json(), response)

        return self._read_retry.read((url,) * 3, fetch)

    def _request_get(self, url: str, params: Mapping[str, Any] | None) -> requests.Response:
        response = self.session.get(url, params=dict(params or {}), timeout=self.timeout)
        response.raise_for_status()
        return response

    def _historical_get(self, url: str, params: Mapping[str, Any]) -> Any:
        return self._get(url, params)

    @staticmethod
    def _source(
        endpoint: str,
        *,
        namespace: str,
        metadata: Mapping[str, Any] | None = None,
        received_at: datetime | None = None,
    ) -> SourceMetadata:
        return normalize_source_metadata(
            source_type=MarketDataSourceType.REST,
            endpoint=endpoint,
            received_at=received_at if received_at is not None else _utc_now(),
            provider=namespace.split(":", 1)[0],
            provider_namespace=namespace,
            metadata=dict(metadata or {}),
        )


def _metric_epoch_ms(value: Any) -> int:
    raw = str(value)
    if len(raw) != 13 or not raw.isascii() or not raw.isdigit():
        raise ValueError("expected a Unix millisecond market timestamp")
    return int(raw)


def _settlement_delta_hours(delta_ms: int, *, six_hour_cycle: bool = False) -> Decimal | None:
    # Binance fundingTime can lag the scheduled instant by a few milliseconds.
    # Preserve the actual epoch in the record; never turn a multi-day outage into a tenor.
    periods = (1, 2, 4, 6, 8) if six_hour_cycle else (1, 2, 4, 8)
    return next((Decimal(h) for h in periods if abs(delta_ms - h * 3_600_000) <= 1_000), None)


def normalize_bybit_kline_rows(symbol: str, product: ExchangeProduct, interval: str,
                              rows: Sequence[tuple[int, Any, SourceMetadata]]) -> tuple[OHLCV, ...]:
    """Decode Bybit V5 kline[0..6] from either paginated history or a recorded page."""
    timeframe = bybit_timeframe(product, interval)
    points = []
    for observed_ms, row, source in sorted(rows, key=lambda item: item[0]):
        open_time = normalize_timestamp(observed_ms, unit="ms")
        close_time = bybit_candle_close_time(open_time, timeframe)
        generated_ms = source.metadata["response_time_ms"]
        # When the venue omits response time, receipt may be after the
        # close even if the candle was sampled before it.
        cutoff_ms = (
            generated_ms if generated_ms not in (None, "")
            else source.metadata["request_started_at_ms"]
        )
        cutoff = normalize_timestamp(cutoff_ms, unit="ms")
        closed = close_time < cutoff
        points.append(normalize_ohlcv(
            exchange=Exchange.BYBIT, symbol=symbol, product=product, interval=timeframe.id,
            timestamp=open_time, close_time=close_time,
            open_value=row[1], high_value=row[2], low_value=row[3], close_value=row[4],
            volume=row[5], quote_volume=row[6], closed=closed,
            raw_payload=row, source_metadata=source,
            quality=MarketDataQuality.HISTORICAL if closed else MarketDataQuality.PARTIAL,
        ))
    return tuple(points)


class BybitNormalizedProvider(_RESTAdapter):
    """Bybit V5 spot and linear normalized public market-data adapter."""

    _MAX_PAGES = 10_000

    _INSTRUMENT_LIMIT = 1_000

    _FUNDING_LIMIT = 200

    _OPEN_INTEREST_LIMIT = 200

    def __init__(
        self,
        *,
        session: requests.Session | None = None,
        timeout: float | None = None,
    ):
        super().__init__(session=session, timeout=timeout)
        self._funding_interval_cache: dict[str, tuple[float, str]] = {}
        self._asset_cache: dict[tuple[ExchangeProduct, str], tuple[str, str, str]] = {}

    def _get(self, url: str, params: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
        payload = super()._get(url, params)
        if not isinstance(payload, Mapping):
            raise RuntimeError("Bybit API returned a non-object response")
        if "retCode" not in payload:
            raise RuntimeError("Bybit API response is missing retCode")
        if str(payload["retCode"]) != "0":
            raise RuntimeError(
                f"Bybit API error {payload['retCode']}: "
                f"{payload.get('retMsg') or 'unknown error'}"
            )
        if not isinstance(payload.get("result"), Mapping):
            raise RuntimeError("Bybit API response is missing an object result")
        return payload

    @staticmethod
    def _check_exchange(exchange: Exchange) -> None:
        if exchange != Exchange.BYBIT:
            raise ValueError("BybitNormalizedProvider only serves Bybit")

    _category = staticmethod(bybit_category)

    @staticmethod
    def _namespace(product: ExchangeProduct) -> str:
        return "bybit:spot" if product == ExchangeProduct.SPOT else "bybit:linear"

    @staticmethod
    def _result(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        # ``_get`` validates this once. Keeping the assertion local narrows the
        # type for payloads passed between adapter helpers.
        result = payload["result"]
        assert isinstance(result, Mapping)
        return result

    @classmethod
    def _result_list(
        cls,
        payload: Mapping[str, Any],
        *,
        endpoint: BybitMarketRestEndpoint,
    ) -> Sequence[Any]:
        rows = cls._result(payload).get("list")
        if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes, bytearray)):
            raise RuntimeError(f"Bybit {endpoint.value} response is missing a result list")
        return rows

    @staticmethod
    def _mapping_row(row: Any, *, endpoint: BybitMarketRestEndpoint) -> Mapping[str, Any]:
        if not isinstance(row, Mapping):
            raise RuntimeError(f"Bybit {endpoint.value} returned a malformed row")
        return row

    @staticmethod
    def _response_time(payload: Mapping[str, Any], *, received_at: datetime | None) -> datetime:
        value = payload.get("time")
        if value not in (None, ""):
            return normalize_timestamp(_metric_epoch_ms(value), unit="ms")
        assert received_at is not None  # REST source metadata always records receipt.
        return received_at

    @staticmethod
    def _check_result_identity(
        result: Mapping[str, Any], *, category: str, symbol: str | None = None
    ) -> None:
        if result.get("category") not in (None, category):
            raise RuntimeError("Bybit response category does not match the requested market")
        if symbol is not None and result.get("symbol", symbol) != symbol:
            raise RuntimeError("Bybit response symbol does not match the requested market")

    def _ticker_response(
        self,
        *,
        symbol: str,
        product: ExchangeProduct,
    ) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
        endpoint = BybitMarketRestEndpoint.TICKERS
        normalized_symbol = _bybit_symbol(symbol, product)
        payload = self._get(
            build_rest_url(BybitBase.REST, endpoint),
            {"category": self._category(product), "symbol": normalized_symbol},
        )
        self._check_result_identity(self._result(payload), category=self._category(product))
        rows = self._result_list(payload, endpoint=endpoint)
        for raw_row in rows:
            row = self._mapping_row(raw_row, endpoint=endpoint)
            if str(row.get("symbol", "")).upper() == normalized_symbol:
                if product is not ExchangeProduct.SPOT and "deliveryTime" in row:
                    dated = _optional_timestamp_ms(row["deliveryTime"]) is not None
                    if dated != (product is ExchangeProduct.FUTURES):
                        raise ValueError(f"Bybit {normalized_symbol} does not match product {product.value}")
                return payload, row
        raise ValueError(f"Bybit ticker response contains no data for {normalized_symbol}")

    def _ticker_source(
        self, product: ExchangeProduct, payload: Mapping[str, Any],
    ) -> SourceMetadata:
        response_time = payload.get("time")
        return self._source(
            BybitMarketRestEndpoint.TICKERS.value, namespace=self._namespace(product),
            metadata={
                "category": self._category(product),
                "requested_product": product.value,
                "response_time_ms": response_time,
                "timestamp_basis": "response_time" if response_time not in (None, "") else "received_at",
            },
        )

    def instrument_pages(self, *, exchange: Exchange, product: ExchangeProduct, page_size: int = 1000):
        """Yield (request cursor, raw V5 response) for a complete native catalog traversal."""
        self._check_exchange(exchange)
        if type(page_size) is not int or not 1 <= page_size <= self._INSTRUMENT_LIMIT:
            raise ValueError("Bybit instrument page size must be in [1, 1000]")
        category = self._category(product)
        url = build_rest_url(BybitBase.REST, BybitMarketRestEndpoint.INSTRUMENTS_INFO)
        params = {"category": category}
        if category == "linear":
            params["limit"] = page_size
        cursor = ""
        seen = set()
        for _ in range(self._MAX_PAGES):
            if cursor:
                params["cursor"] = unquote(cursor)
            payload = self._get(url, dict(params))
            result = self._result(payload)
            self._check_result_identity(result, category=category)
            yield cursor, payload
            if category == "spot":
                return
            cursor = result.get("nextPageCursor", "")
            if cursor is None or cursor == "":
                return
            if not isinstance(cursor, str) or unquote(cursor) in seen:
                raise RuntimeError("Bybit instrument pagination did not advance")
            seen.add(unquote(cursor))
        raise RuntimeError(f"Bybit instrument pagination exceeded {self._MAX_PAGES} pages")

    def _historical_rows(
        self,
        *,
        endpoint: BybitMarketRestEndpoint,
        product: ExchangeProduct,
        symbol: str,
        params: Mapping[str, Any],
        capability: HistoricalCapability,
        timestamp: Callable[[Any], int],
        start_time: datetime | None,
        end_time: datetime | None,
        limit: int | None,
        on_page: Callable[[tuple[tuple[int, Any, SourceMetadata], ...]], None] | None = None,
        uses_native_cursor: bool = False,
        metadata: Mapping[str, Any] | None = None,
        backfill_end_only: bool = False,
    ) -> HistoricalResult[tuple[int, Any, SourceMetadata]]:
        if backfill_end_only and start_time is None and end_time is not None and limit is None:
            # Preserve the sequence-only API's older end-only backfill. A full
            # final native page still hits the previous safety bound.
            limit = self._MAX_PAGES * capability.page_limit + 1
            capability = replace(capability, max_pages=self._MAX_PAGES, max_records=limit)
        category = self._category(product)
        normalized_symbol = _bybit_symbol(symbol, product)
        url = build_rest_url(BybitBase.REST, endpoint)
        page_number = 0
        native_cursor: str | None = None
        initial_end: int | None = None
        seen_cursors: set[str] = set()

        def fetch_page(cursor: int | None, opposite: int | None, page_limit: int) -> HistoricalPage:
            nonlocal page_number, native_cursor, initial_end
            page_number += 1
            if page_number == 1:
                initial_end = cursor
            request_end = initial_end if uses_native_cursor else cursor
            query = {"category": category, "symbol": normalized_symbol, **params, "limit": page_limit}
            if opposite is not None and capability.forward_cursor_parameter is not None:
                query[capability.forward_cursor_parameter] = opposite
            if request_end is not None and capability.backward_cursor_parameter is not None:
                query[capability.backward_cursor_parameter] = request_end
            if native_cursor is not None:
                query["cursor"] = native_cursor
            requested_at = _utc_now()
            payload = self._historical_get(url, query)
            result = self._result(payload)
            self._check_result_identity(result, category=category, symbol=normalized_symbol)

            source = self._source(
                endpoint.value, namespace=self._namespace(product),
                metadata={
                    "category": category,
                    "requested_product": product.value,
                    "page": page_number,
                    "request_started_at_ms": _milliseconds(requested_at),
                    "request_end_ms": request_end,
                    "response_time_ms": payload.get("time"),
                    **(metadata or {}),
                },
            )
            rows = self._result_list(payload, endpoint=endpoint)
            records = []
            for row in rows:
                if isinstance(row, Mapping) and row.get("symbol", normalized_symbol) != normalized_symbol:
                    raise RuntimeError("Bybit history row symbol does not match the requested market")
                records.append((timestamp(row), row, source))
            if not uses_native_cursor:
                return HistoricalPage(records, exhausted=len(rows) < page_limit)
            next_cursor = result.get("nextPageCursor")
            if next_cursor in (None, ""):
                return HistoricalPage(records, exhausted=True)
            if not isinstance(next_cursor, str):
                raise HistoricalPaginationProgressError("Bybit native history cursor is malformed")
            # requests re-encodes query values. The V5 token already arrives URL-encoded.
            next_cursor = unquote(next_cursor)
            if next_cursor in seen_cursors:
                raise HistoricalPaginationProgressError("Bybit native history cursor did not advance")
            seen_cursors.add(next_cursor)
            native_cursor = next_cursor
            return HistoricalPage(records)

        return paginate_history(
            capability=capability, fetch_page=fetch_page, timestamp_ms=lambda row: row[0],
            duplicate_payload=(lambda item: item[1]) if endpoint in {
                BybitMarketRestEndpoint.OPEN_INTEREST, BybitMarketRestEndpoint.FUNDING_RATE_HISTORY
            } else None,
            start_time=start_time, end_time=end_time, limit=limit, now=_utc_now(), on_page=on_page,
        )

    def _linear_assets(self, product: ExchangeProduct, symbol: str) -> tuple[str, str, str]:
        cached = self._asset_cache.get((product, symbol))
        if cached is not None:
            return cached
        stem = symbol.split("-", 1)[0]
        for quote in ("USDT", "USDC"):
            if stem.endswith(quote) and len(stem) > len(quote):
                return stem[:-len(quote)], quote, quote

        endpoint = BybitMarketRestEndpoint.INSTRUMENTS_INFO
        payload = self._get(
            build_rest_url(BybitBase.REST, endpoint), {"category": "linear", "symbol": symbol},
        )
        self._check_result_identity(self._result(payload), category="linear")
        expected_type = "LinearPerpetual" if product is ExchangeProduct.PERPETUALS else "LinearFutures"
        for raw_row in self._result_list(payload, endpoint=endpoint):
            row = self._mapping_row(raw_row, endpoint=endpoint)
            if row.get("symbol") != symbol:
                continue
            if row.get("contractType") != expected_type:
                raise ValueError(f"Bybit {symbol} does not match product {product.value}")
            base = str(row.get("baseCoin") or "").upper()
            quote = str(row.get("quoteCoin") or "").upper()
            if base and quote:
                assets = (base, quote, str(row.get("settleCoin") or quote).upper())
                self._asset_cache[(product, symbol)] = assets
                return assets
        raise ValueError(f"Bybit instrument response has no asset metadata for {symbol}")

    def _open_interest_point(
        self, *, exchange: Exchange, product: ExchangeProduct, symbol: str,
        timestamp: datetime, row: Mapping[str, Any], source: SourceMetadata,
        assets: tuple[str, str, str], historical: bool,
    ) -> OpenInterestPoint:
        amount, amount_field = bybit_single_side_open_interest(row)
        if amount is None:
            raise ValueError(f"Bybit open interest missing for {symbol}")
        base, quote, settlement = assets
        mark = normalize_optional_decimal(row.get("markPrice"), field_name="markPrice")
        if mark is not None and mark <= 0:
            raise ValueError("Bybit mark price must be positive")
        quote_notional = None
        notional_source = None
        if not historical and (quote == "USD" or _asset_margin_type(quote) is MarginType.STABLECOIN):
            quote_notional, notional_source = bybit_single_side_open_interest(row, notional=True)
            if quote_notional is None and mark is not None:
                quote_notional, notional_source = amount * mark, "single_side_oi_times_mark"
        native = normalize_decimal(row[amount_field.split("/")[0]], field_name="native open interest")
        conflicting_notional = bybit_oi_notional_conflicts(amount, quote_notional)
        if conflicting_notional:
            quote_notional = None
        source = replace(source, metadata={
            **source.metadata, "open_interest_counting_basis": BYBIT_SINGLE_SIDE_OI_BASIS,
            "native_counting_basis": "both_sides" if amount_field.endswith("/2") else "single_side",
            "notional_zero_conflict": conflicting_notional,
            "inst_id": symbol, "base_asset": base, "quote_asset": quote, "settlement_asset": settlement,
            "unit": "base_asset", "conversion_basis": ("notional_conflict" if conflicting_notional else
                                                       notional_source or "valuation_unavailable"),
            "open_interest_basis": BYBIT_SINGLE_SIDE_OI_BASIS,
            "open_interest_side": "single",
            "open_interest_field": amount_field,
            "valuation_quote": quote if notional_source is not None else None,
            "valuation_source": notional_source,
        })
        return OpenInterestPoint(
            exchange=exchange, product=product, symbol=symbol, timestamp=timestamp,
            open_interest=amount, open_interest_native=native, open_interest_base=amount,
            open_interest_usd=quote_notional, mark_price=mark, contract_size=Decimal("1"),
            unit="base_asset", asset=base, settlement_asset=settlement,
            contract_type=(
                ContractType.LINEAR_PERPETUAL
                if product is ExchangeProduct.PERPETUALS else ContractType.LINEAR_FUTURE
            ),
            margin_type=_asset_margin_type(settlement), raw_payload=row, source_metadata=source,
            quality=(MarketDataQuality.PARTIAL if conflicting_notional else
                     MarketDataQuality.HISTORICAL if historical else MarketDataQuality.REAL_TIME),
        )

    def _check_linear(self, exchange: Exchange, product: ExchangeProduct) -> None:
        self._check_exchange(exchange)
        if self._category(product) != "linear":
            raise ValueError("Bybit derivatives market data requires a linear product")

    def get_open_interest_history(
        self, *, exchange: Exchange, symbol: str, product: ExchangeProduct,
        interval: str | None = None, limit: int | None = None,
        start_time: datetime | None = None, end_time: datetime | None = None,
        on_page: Callable[[tuple[OpenInterestPoint, ...]], None] | None = None,
    ) -> HistoricalResult[OpenInterestPoint]:
        self._check_linear(exchange, product)
        _validate_time_range(start_time, end_time)
        if interval is None and start_time is None and end_time is None:
            raise ValueError("historical open interest requires an interval or range")
        timeframe = bybit_open_interest_timeframe(product, "5m" if interval is None else interval)
        normalized_symbol = _bybit_symbol(symbol, product)
        endpoint = BybitMarketRestEndpoint.OPEN_INTEREST

        def normalize_rows(rows: Sequence[tuple[int, Any, SourceMetadata]]) -> tuple[OpenInterestPoint, ...]:
            if not rows:
                return ()
            assets = self._linear_assets(product, normalized_symbol)
            return tuple(self._open_interest_point(
                exchange=exchange, product=product, symbol=normalized_symbol,
                timestamp=normalize_timestamp(timestamp, unit="ms"), row=row, source=source,
                assets=assets, historical=True,
            ) for timestamp, row, source in sorted(rows, key=lambda record: record[0]))

        raw_result = self._historical_rows(
            endpoint=endpoint, product=product, symbol=normalized_symbol,
            params={"intervalTime": timeframe.exchange_value},
            capability=HistoricalCapability(
                page_limit=self._OPEN_INTEREST_LIMIT, mode=HistoricalPaginationMode.TIMESTAMP_BACKWARD,
                page_order=HistoricalPageOrder.DESCENDING, timestamp_field="timestamp",
                forward_cursor_parameter="startTime", backward_cursor_parameter="endTime",
            ),
            timestamp=lambda row: _metric_epoch_ms(self._mapping_row(row, endpoint=endpoint)["timestamp"]),
            start_time=start_time, end_time=end_time, limit=limit, uses_native_cursor=True,
            on_page=(lambda rows: on_page(normalize_rows(rows))) if on_page is not None else None,
            metadata={"period": timeframe.id, "native_period": timeframe.exchange_value,
                      "interval_seconds": timeframe.duration_seconds, "timestamp_basis": "timestamp"},
        )
        return HistoricalResult(normalize_rows(raw_result.records), raw_result.coverage)

    def get_funding_rate(
        self, *, exchange: Exchange, symbol: str, product: ExchangeProduct,
        start_time: datetime | None = None, end_time: datetime | None = None,
        limit: int | None = None,
    ) -> Sequence[FundingRatePoint]:
        """Return live or settled funding for Bybit linear perpetuals."""
        self._check_exchange(exchange)
        if product is not ExchangeProduct.PERPETUALS:
            raise ValueError("Bybit funding rates are available for linear perpetuals only")
        if start_time is not None or end_time is not None or limit is not None:
            return self._get_funding_rate_history(
                exchange=exchange, symbol=symbol, product=product,
                start_time=start_time, end_time=end_time, limit=limit, backfill_end_only=True,
            ).records

        normalized_symbol = _bybit_symbol(symbol, product)
        payload, row = self._ticker_response(symbol=normalized_symbol, product=product)
        source = self._ticker_source(product, payload)
        if row.get("fundingRate") in (None, ""):
            raise ValueError(
                f"Bybit ticker response has no funding rate for {normalized_symbol}"
            )
        interval_hours = _optional_positive_decimal(
            row.get("fundingIntervalHour")
        )
        native_interval = row.get("fundingIntervalHour")
        interval_unit = "hours" if native_interval not in (None, "") else None
        interval_source = "ticker_funding_interval_hour"
        if interval_hours is None:
            try:
                native_interval = self._funding_interval_minutes(normalized_symbol)
                interval_unit = "minutes"
                interval_hours = Decimal(native_interval) / 60
                interval_source = "instrument_funding_interval_minutes"
            except (requests.RequestException, ValueError, RuntimeError):
                interval_source = "unavailable"
        source = replace(
            source,
            metadata={
                **source.metadata, **self._funding_identity(normalized_symbol),
                "funding_state": "predicted", "funding_interval_source": interval_source,
                "funding_interval_native": str(native_interval) if interval_unit else None,
                "funding_interval_native_unit": interval_unit,
            },
        )
        return (
            normalize_funding_rate(
                exchange=exchange,
                symbol=normalized_symbol,
                product=product,
                timestamp=self._response_time(payload, received_at=source.received_at),
                funding_rate=row["fundingRate"],
                funding_interval_hours=interval_hours,
                next_funding_time=(_metric_epoch_ms(row["nextFundingTime"])
                                   if row.get("nextFundingTime") not in (None, "") else None),
                settled=False,
                raw_payload=row,
                source_metadata=source,
                quality=MarketDataQuality.REAL_TIME,
            ),
        )

    def get_funding_rate_history(
        self, *, exchange: Exchange, symbol: str, product: ExchangeProduct,
        start_time: datetime | None = None, end_time: datetime | None = None,
        limit: int | None = None,
        on_page: Callable[[tuple[FundingRatePoint, ...]], None] | None = None,
    ) -> HistoricalResult[FundingRatePoint]:
        """Return settled funding with bounded historical coverage."""
        return self._get_funding_rate_history(
            exchange=exchange, symbol=symbol, product=product, start_time=start_time,
            end_time=end_time, limit=limit, on_page=on_page,
        )

    def _get_funding_rate_history(
        self, *, exchange: Exchange, symbol: str, product: ExchangeProduct,
        start_time: datetime | None, end_time: datetime | None, limit: int | None,
        on_page: Callable[[tuple[FundingRatePoint, ...]], None] | None = None,
        backfill_end_only: bool = False,
    ) -> HistoricalResult[FundingRatePoint]:
        self._check_exchange(exchange)
        if product is not ExchangeProduct.PERPETUALS:
            raise ValueError("Bybit funding rates are available for linear perpetuals only")
        if start_time is None and end_time is None and limit is None:
            raise ValueError("funding history requires a range or limit")
        normalized_symbol = _bybit_symbol(symbol, product)
        endpoint = BybitMarketRestEndpoint.FUNDING_RATE_HISTORY
        identity = self._funding_identity(normalized_symbol)

        def normalize_rows(rows: Sequence[tuple[int, Any, SourceMetadata]]) -> tuple[FundingRatePoint, ...]:
            ordered = sorted(rows, key=lambda record: record[0])
            points = []
            for index, (timestamp, row, source) in enumerate(ordered):
                if index > 0:
                    hours = _settlement_delta_hours(timestamp - ordered[index - 1][0])
                    interval_source = "previous_settlement_delta" if hours is not None else "unresolved_gap"
                elif len(ordered) > 1:
                    hours = _settlement_delta_hours(ordered[1][0] - timestamp)
                    interval_source = "next_settlement_delta" if hours is not None else "unresolved_gap"
                else:
                    hours, interval_source = None, "unknown"
                source = replace(source, metadata={
                    **source.metadata, **identity, "funding_interval_source": interval_source,
                    "funding_state": "realized", "timestamp_basis": "settlement",
                })
                points.append(normalize_funding_rate(
                    exchange=exchange, symbol=normalized_symbol, product=product,
                    timestamp=timestamp, timestamp_unit="ms", funding_rate=row["fundingRate"],
                    funding_interval_hours=hours, settlement_time=timestamp, settled=True,
                    raw_payload=row, source_metadata=source, quality=MarketDataQuality.HISTORICAL,
                ))
            return tuple(points)

        raw_result = self._historical_rows(
            endpoint=endpoint, product=product, symbol=normalized_symbol, params={},
            capability=HistoricalCapability(
                page_limit=self._FUNDING_LIMIT, mode=HistoricalPaginationMode.TIMESTAMP_BACKWARD,
                page_order=HistoricalPageOrder.DESCENDING, timestamp_field="fundingRateTimestamp",
                forward_cursor_parameter="startTime", backward_cursor_parameter="endTime",
                current_bucket=CurrentBucketPolicy.EXCLUDE,
            ),
            timestamp=lambda row: _metric_epoch_ms(self._mapping_row(row, endpoint=endpoint)["fundingRateTimestamp"]),
            start_time=start_time, end_time=end_time, limit=limit,
            on_page=(lambda rows: on_page(normalize_rows(rows))) if on_page is not None else None,
            backfill_end_only=backfill_end_only,
        )
        return HistoricalResult(normalize_rows(raw_result.records), raw_result.coverage)

    def _funding_identity(self, symbol: str) -> dict:
        base, quote, settlement = self._linear_assets(ExchangeProduct.PERPETUALS, symbol)
        return {"inst_id": symbol, "base_asset": base, "quote_asset": quote, "settlement_asset": settlement,
                "contract_type": ContractType.LINEAR_PERPETUAL.value}

    def _funding_interval_minutes(self, symbol: str) -> str:
        cached = self._funding_interval_cache.get(symbol)
        if cached is not None and time.monotonic() < cached[0]:
            return cached[1]
        endpoint = BybitMarketRestEndpoint.INSTRUMENTS_INFO
        payload = self._get(
            build_rest_url(BybitBase.REST, endpoint),
            {"category": "linear", "symbol": symbol},
        )
        for raw_row in self._result_list(payload, endpoint=endpoint):
            row = self._mapping_row(raw_row, endpoint=endpoint)
            if str(row.get("symbol") or "").upper() != symbol:
                continue
            if str(row.get("contractType") or "") != "LinearPerpetual":
                raise ValueError(f"Bybit {symbol} is not a linear perpetual")
            minutes = _optional_positive_decimal(row.get("fundingInterval"))
            if minutes is None:
                break
            native = str(row["fundingInterval"])
            self._funding_interval_cache[symbol] = (time.monotonic() + 300, native)
            return native
        raise ValueError(
            f"Bybit instrument response has no funding interval for {symbol}"
        )
