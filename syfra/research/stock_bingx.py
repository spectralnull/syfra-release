"""BingX USDT-M public observations for the selected native listing only."""

from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

from execution.venue_http import HOSTS, decimal, now_ms, request, unwrap
from .alg_runtime import link_quantinsight
from .stock_catalog import ASSETS

STEP = 900_000
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MS = timedelta(milliseconds=1)


def _market(listing, provider, clock):
    if (listing["exchange"] != "bingx" or listing["environment"] != "mainnet"
            or listing["product"] != "linear_perpetual_usdt" or listing["assetClass"] not in ASSETS
            or not listing["symbol"].endswith("-USDT") or not listing["listingId"]):
        raise ValueError("Contrato nativo BingX USDT-M inválido.")
    link_quantinsight()
    from quantinsight.data.providers.bingx_rest import BingXNormalizedProvider
    from quantinsight.market_data.models import Exchange, ExchangeProduct
    params = dict(exchange=Exchange.BINGX, product=ExchangeProduct.PERPETUALS, symbol=listing["symbol"])
    return provider or BingXNormalizedProvider(clock=lambda: EPOCH + clock() * MS), params


def _identity(listing):
    return {k: listing[k] for k in ("exchange", "environment", "symbol", "listingId", "revision")}


def _settlements(client, params, first, until, *, marks):
    result = []
    for point in client.get_funding_rate(**params, start_time=EPOCH + first * MS, end_time=EPOCH + until * MS):
        if point.settled is not True or point.symbol != params["symbol"] or not point.settlement_time:
            raise ValueError("Liquidação de funding BingX sem confirmação.")
        row = dict(symbol=point.symbol, fundingRateTimestamp=(point.settlement_time - EPOCH) // MS,
                   fundingRate=str(point.funding_rate))
        if marks:
            row["mark"] = str(decimal(point.raw_payload.get("markPrice"), positive=True))
        result.append(row)
    return result


def funding(listing, first_ms, until_ms, *, provider=None, clock=now_ms):
    """Inclusive settlement timestamps, with the venue's mark at each settlement."""
    if first_ms > until_ms:
        return []
    client, params = _market(listing, provider, clock)
    return _settlements(client, params, first_ms, until_ms, marks=True)


def capture(listing, start_ms, end_ms, *, last_only=False, provider=None, clock=now_ms):
    """Closed UTC 15-minute bars in [start, end). Retain gaps for the session checker."""
    client, params = _market(listing, provider, clock)
    if start_ms >= end_ms or start_ms % STEP or end_ms % STEP or end_ms > clock():
        raise ValueError("Janela de candles BingX inválida ou ainda não encerrada.")
    window = dict(params, interval="15m", start_time=EPOCH + start_ms * MS, end_time=EPOCH + (end_ms - STEP) * MS)

    def bars(get, *, volume=False):
        rows = []
        for candle in get(**window):
            opened = (candle.timestamp - EPOCH) // MS
            if (not candle.closed or candle.symbol != params["symbol"] or opened % STEP
                    or not start_ms <= opened < end_ms or rows and rows[-1][0] >= opened):
                raise ValueError("Candle BingX divergente ou parcial.")
            values = [opened, str(candle.open), str(candle.high), str(candle.low), str(candle.close)]
            rows.append(values + [str(candle.volume)] if volume else values)
        return rows

    data = dict(_identity(listing), startMs=start_ms, endMs=end_ms, last=bars(client.get_ohlcv, volume=True),
                mark=[], funding=[], fundingIntervalMs=listing.get("fundingIntervalMs"))
    if not last_only:
        data["mark"] = bars(client.get_mark_ohlcv)
        data["funding"] = _settlements(client, params, start_ms, end_ms - 1, marks=False)
        if not data["fundingIntervalMs"]:
            current, = client.get_funding_rate(**params)
            if current.funding_interval_hours:
                data["fundingIntervalMs"] = int(current.funding_interval_hours * 3_600_000)
    return dict(data, receivedAtMs=clock())


def quote(listing, *, provider=None, transport=request, clock=now_ms):
    """Pair the top of the native book with an observed LAST and premium snapshot."""
    client, params = _market(listing, provider, clock)
    current, = client.get_funding_rate(**params)
    path = "/openApi/swap/v2/quote/ticker?" + urlencode({"symbol": listing["symbol"]})
    ticker = unwrap(transport("GET", HOSTS["bingx", "mainnet"], path, {}, None), "bingx")
    book = client.get_order_book(**params, depth=1)
    at = clock()
    if (ticker.get("symbol") != listing["symbol"] or not book.bids or not book.asks
            or book.bids[0].price >= book.asks[0].price or book.raw_payload.get("T") is None
            or not current.next_funding_time):
        raise ValueError("Livro ou cotação BingX sem confirmação.")
    event = (book.timestamp - EPOCH) // MS
    # premiumIndex.updateTime timestamps funding. Use its receipt for the current mark.
    observed = (current.source_metadata.received_at - EPOCH) // MS
    if not all(0 <= at - t <= 1000 for t in (event, int(ticker["closeTime"]), observed)):
        raise ValueError("Cotação BingX vencida ou futura.")
    return dict(_identity(listing), at=at, event=event,
                last=str(decimal(ticker["lastPrice"], positive=True)),
                mark=str(decimal(current.raw_payload["markPrice"], positive=True)),
                bid=str(book.bids[0].price), ask=str(book.asks[0].price),
                bid_size=str(book.bids[0].quantity), ask_size=str(book.asks[0].quantity),
                next_funding=(current.next_funding_time - EPOCH) // MS)
