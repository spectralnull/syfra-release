"""Bybit V5 public individual executions for Spot and linear USDT perpetuals."""
from requests.exceptions import HTTPError

from quantinsight.data.exchanges.bybit.endpoints import BybitBase, BybitMarketRestEndpoint, BybitPublicWsTopic
from quantinsight.data.exchanges.bybit.products import bybit_category
from quantinsight.data.exchanges.urls import build_rest_url
from quantinsight.exchange_types import Exchange, ExchangeProduct

from .domain import Execution, TradeSide, bybit_linear_listing
from .transport import Frame, PublicTradeAdapter, RateLimited


def _category(book):
    if book.identity.exchange is not Exchange.BYBIT or book.product not in (ExchangeProduct.SPOT, ExchangeProduct.PERPETUALS):
        raise ValueError("expected Bybit Spot or linear perpetual")
    return bybit_category(book.product)


def _uint(value, field):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    raise ValueError(f"invalid Bybit {field}")


def _result(payload, category):
    if not isinstance(payload, dict) or type(payload.get("retCode")) is not int:
        raise ValueError("invalid Bybit REST envelope")
    if payload["retCode"] in (10006, 10429):
        raise RateLimited(1)
    if payload["retCode"] == 10009:
        raise RateLimited(600)
    if payload["retCode"] != 0:
        raise ValueError(f"Bybit rejected public request ({payload['retCode']})")
    result = payload.get("result")
    if not isinstance(result, dict) or result.get("category") != category or not isinstance(result.get("list"), list):
        raise ValueError("unexpected Bybit REST category or result")
    return result["list"]


class BybitAdapter(PublicTradeAdapter):
    """The recent endpoint supplies a suffix with no historical cursor."""
    recovery_mode = "recent"
    recent_can_cover = True

    def request_json(self, method, url, **options):
        try:
            return super().request_json(method, url, **options)
        except HTTPError as exc:
            # Bybit documents a 10 minute IP cooldown on access-too-frequent 403.
            if exc.response is not None and exc.response.status_code == 403:
                raise RateLimited(600, 403) from exc
            raise

    def ws_url(self, book):
        return (BybitBase.WS_PUBLIC_SPOT if _category(book) == "spot" else BybitBase.WS_PUBLIC_LINEAR).value

    def subscriptions(self, book):
        _category(book)
        topic = BybitPublicWsTopic.PUBLIC_TRADE.value.format(symbol=book.symbol)
        return ({"op": "subscribe", "args": [topic]},)

    def keepalive(self, book):
        return {"op": "ping"}

    def validate_instrument(self, book, *, timeout):
        category = _category(book)
        endpoint = build_rest_url(BybitBase.REST, BybitMarketRestEndpoint.INSTRUMENTS_INFO)
        payload = self.request_json("GET", endpoint, timeout=timeout, params={"category": category, "symbol": book.symbol})
        rows = _result(payload, category)
        if len(rows) != 1 or not isinstance(rows[0], dict):
            raise ValueError("expected a single Bybit instrument definition")
        row = rows[0]
        if (row.get("symbol"), row.get("baseCoin"), row.get("quoteCoin"), row.get("status")) != (
            book.symbol, book.base_asset, book.quote_asset, "Trading"
        ):
            raise ValueError("Bybit instrument identity or trading status changed")
        listing = bybit_linear_listing(book.symbol) if category == "linear" else None
        if listing is not None:
            listing.check_native(row, observed_at_ms=_uint(payload.get("time"), "instrument response timestamp"))
        elif category == "linear" and (row.get("contractType"), row.get("settleCoin"), row.get("deliveryTime")) != (
            "LinearPerpetual", book.quote_asset, "0"
        ):
            raise ValueError("expected an active USDT-settled Bybit perpetual")
        if category == "spot" and row.get("contractType") not in ("", None):
            raise ValueError("Bybit spot returned contract metadata")
        return book

    def _execution(self, book, row, received_ms, *, live, stream_ms=None):
        if not isinstance(row, dict) or row.get("s" if live else "symbol") != book.symbol:
            raise ValueError("unexpected Bybit trade symbol")
        native_id = row.get("i" if live else "execId")
        # Both the numeric-looking Spot IDs and UUID-like derivatives IDs are native strings.
        if not isinstance(native_id, str) or not native_id or native_id.strip() != native_id:
            raise ValueError("invalid Bybit execution ID")
        taker = row.get("S" if live else "side")
        if taker not in ("Buy", "Sell"):
            raise ValueError("invalid Bybit taker side")
        flags = []
        for key, flag in ((("BT" if live else "isBlockTrade"), "block"), (("RPI" if live else "isRPITrade"), "rpi")):
            value = row.get(key)
            if type(value) is not bool:
                raise ValueError(f"missing or invalid Bybit {key}")
            if value:
                flags.append(flag)
        timestamp = _uint(row.get("T" if live else "time"), "trade time")
        seq = str(_uint(row["seq"], "cross sequence")) if "seq" in row else None
        return Execution(
            book, native_id, timestamp, received_ms, received_ms, "live" if live else "backfill",
            row.get("p" if live else "price"), row.get("v" if live else "size"),
            TradeSide.BUY if taker == "Buy" else TradeSide.SELL,
            underlying_count=1, flags=tuple(flags), stream_event_ms=stream_ms, source_sequence=seq,
            source_channel="publicTrade" if live else "recent-trade",
            observation_kind="snapshot" if live else "update",
            conversion=self.conversion_for(book, timestamp, received_ms) if self.conversion_for else None,
        )

    def decode(self, book, message, received_ms):
        _category(book)
        if not isinstance(message, dict):
            raise ValueError("invalid Bybit WebSocket message")
        op = message.get("op")
        if op == "subscribe":
            if message.get("success") is not True:
                raise ValueError("Bybit WebSocket subscription rejected")
            return Frame()
        if op == "ping" and message.get("success") is True and message.get("ret_msg") == "pong":
            return Frame(heartbeat=True)
        expected_topic = BybitPublicWsTopic.PUBLIC_TRADE.value.format(symbol=book.symbol)
        if message.get("topic") != expected_topic or message.get("type") != "snapshot":
            raise ValueError("unexpected Bybit topic or trade message type")
        rows = message.get("data")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 1024:
            raise ValueError("invalid Bybit publicTrade batch")
        stream_ms = _uint(message.get("ts"), "publication time")
        return Frame(events=tuple(self._execution(book, row, received_ms, live=True, stream_ms=stream_ms) for row in rows))

    def fetch_recent(self, book, *, limit, timeout):
        category = _category(book)
        if type(limit) is not int or limit < 1:
            raise ValueError("Bybit limit must be a positive integer")
        size = min(limit, 60 if category == "spot" else 1000)
        endpoint = build_rest_url(BybitBase.REST, BybitMarketRestEndpoint.RECENT_PUBLIC_TRADES)
        payload = self.request_json("GET", endpoint, params={"category": category, "symbol": book.symbol, "limit": size},
                                    timeout=timeout)
        received = self.clock_ms()
        rows = _result(payload, category)
        if len(rows) > size:
            raise ValueError("oversized Bybit recent trades response")
        events = tuple(self._execution(book, row, received, live=False) for row in rows)
        if len({event.native_id for event in events}) != len(events):
            raise ValueError("duplicate IDs in Bybit recent trades page")
        if any(a.event_time_ms < b.event_time_ms for a, b in zip(events, events[1:])):
            raise ValueError("unexpected Bybit recent trade time order")
        # A repeated seq within or across messages is valid. Equal T does not establish sub-ms match order.
        return tuple(sorted(events, key=lambda event: (event.event_time_ms, event.native_id)))
