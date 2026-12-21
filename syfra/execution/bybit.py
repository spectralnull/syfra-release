"""Bybit V5 Unified, linear USDT execution. Amounts and exchange IDs stay exact."""

import json
import re
from urllib.parse import urlencode

from .wallet_view import amount
from .venue_http import (
    HOSTS,
    Venue,
    VenueAPIError,
    VenueError,
    decimal,
    digest,
    identifier,
    one,
    request,
    rows,
    side,
    unwrap,
    validate_book,
    windows,
)


BYBIT_API_MESSAGES = {
    code: f"Bybit API {code}: {detail}"
    for code, detail in {
        "-2015": "The API key has expired. Renew the key in Bybit.",
        "33004": "The derivatives API key has expired. Renew the key in Bybit.",
        "10002": "Request outside the exchange time window. Check the host clock.",
        "10003": "Invalid API key for this environment. Check the key and its Bybit network.",
        "10004": "Signature rejected. Verify the secret paired with this HMAC API key.",
        "10005": "Permission denied. Check the permissions granted to this API key.",
        "10010": "Source IP mismatch. Verify the IP restriction for this API key.",
        "10028": "Use a Bybit Unified Trading Account for this connection.",
        "10006": "API rate limit reached. Wait before retrying.",
        "429": "Trading service is busy. Try again later.",
        "10000": "Exchange request timed out. Try again later.",
        "10016": "Exchange service error. Try again later.",
    }.items()
}
USDT_WALLET_UNVERIFIED = "Bybit did not confirm the requested Unified USDT wallet balance."


class BybitEntryExpired(VenueError):
    """The entry expired locally or Bybit explicitly refused its signed request."""


class Bybit(Venue):
    _clock_offset_ms = 0

    @staticmethod
    def available_usdt(margin_mode, wallet, coin):
        if margin_mode not in ("ISOLATED_MARGIN", "REGULAR_MARGIN"):
            raise VenueError(
                "Bybit execution requires verified isolated or cross margin and contract leverage"
            )
        zero = decimal(0)
        locked = [decimal(coin.get(field)) for field in ("totalPositionIM", "totalOrderIM", "locked")]
        if any(value < zero for value in locked):
            raise VenueError("Invalid Bybit committed margin")
        committed = sum(locked, zero)
        if margin_mode == "ISOLATED_MARGIN":
            bonus = decimal(coin.get("bonus"))
            if bonus < zero:
                raise VenueError("Invalid Bybit bonus")
            return max(zero, decimal(coin.get("walletBalance")) - committed - bonus)
        # Cross reports account availability in USD. Convert and cap at the free
        # amount of USDT, so collateral in other currencies cannot enlarge the budget.
        if wallet.get("totalAvailableBalance") in ("", None):
            raise VenueError("Bybit cross-margin available balance is unavailable")
        total_usd = max(zero, decimal(wallet["totalAvailableBalance"]))
        equity = decimal(coin["equity"])
        free = max(zero, equity - committed)
        return min(free, total_usd * equity / decimal(coin["usdValue"], positive=True)) if free else zero

    @staticmethod
    def contract_leverage(row):
        if row.get("leverage") in (None, ""):
            raise VenueError("Bybit contract leverage is unavailable")
        return decimal(row["leverage"], positive=True)

    def call(self, method, path, params, *, entry_expires_at=None):
        if method != "GET" and not self.allow_writes:
            raise VenueError("Observe mode cannot write")
        try:
            return self._signed_request(method, path, params, entry_expires_at=entry_expires_at)
        except VenueAPIError as exc:
            if entry_expires_at is not None and exc.code == "10002":
                raise BybitEntryExpired("Bybit rejected the entry outside its signed time window.") from None
            if method != "GET" or exc.code != "10002":
                raise
        self._sync_clock()
        return self._signed_request(method, path, params)

    def _signed_request(self, method, path, params, *, entry_expires_at=None):
        now = self.clock()
        stamp = now + self._clock_offset_ms
        window = 5000
        if entry_expires_at is not None:
            # Bybit accepts up to and including stamp + recv_window. The signal's
            # expiry is exclusive and applies even if TLS or network delivery stalls.
            window = min(window, entry_expires_at - 1 - stamp)
            if now >= entry_expires_at or window < 1:
                raise BybitEntryExpired("Bybit entry receipt expired before dispatch.")
        stamp, window = str(stamp), str(window)
        payload = urlencode(params) if method == "GET" else json.dumps(params, separators=(",", ":"))
        headers = {
            "X-BAPI-API-KEY": self.key,
            "X-BAPI-TIMESTAMP": stamp,
            "X-BAPI-RECV-WINDOW": window,
            "X-BAPI-SIGN": digest(self.secret, stamp + self.key + window + payload),
        }
        if method == "GET":
            path += "?" + payload
            body = None
        else:
            headers["Content-Type"] = "application/json"
            body = payload.encode()
        reply = self.transport(method, self.host, "/v5/" + path, headers, body)
        try:
            return unwrap(reply, "bybit")
        except VenueAPIError as exc:
            message = BYBIT_API_MESSAGES.get(exc.code)
            if message is None:
                raise
            raise VenueAPIError("bybit", exc.code, message) from None

    def _sync_clock(self):
        args = ("GET", self.host, "/v5/market/time", {}, None)
        if self.transport is request:
            reply, before, after = request(*args, sample_clock=self.clock)
        else:
            before = self.clock()
            reply = self.transport(*args)
            after = self.clock()
        result = unwrap(reply, "bybit")
        nanos = result.get("timeNano") if isinstance(result, dict) else None
        if not re.fullmatch(r"[0-9]{1,20}", str(nanos)):
            raise VenueError("Invalid Bybit server time")
        self._clock_offset_ms = self.check_clock(before, int(nanos) // 1_000_000, after=after)

    def paged(self, path, params):
        seen = set()
        page = dict(params)
        while True:
            result = self.call("GET", path, page)
            yield from rows(result["list"])
            cursor = result.get("nextPageCursor")
            if not cursor:
                return
            if not isinstance(cursor, str) or cursor in seen:
                raise VenueError("Bybit history pagination did not advance")
            seen.add(cursor)
            page["cursor"] = cursor

    def instrument(self, signal_symbol):
        source = self.bybit_contract(signal_symbol)
        if source["status"] != "Trading":
            raise VenueError("Signal listing is unavailable")
        target = source
        if self.host != "api.bybit.com":
            target = self.bybit_contract(signal_symbol, self.host)
        if any(row.get("symbolType") == "stock" for row in (source, target)):
            raise VenueError("Stock perpetual requires a reviewed listing and separate admission.")
        return {**self.contract(target), "sourceListing": self.source_listing(source)}

    def exit_instrument(self, symbol, version):
        return self.contract(self.bybit_contract(symbol, self.host))

    def manual_instrument(self, symbol):
        return self.contract(self.bybit_contract(symbol, self.host))

    @staticmethod
    def contract(row):
        lot = row["lotSizeFilter"]
        return {
            "symbol": row["symbol"],
            "base": row["baseCoin"],
            "step": decimal(lot["qtyStep"], positive=True),
            "tick": decimal(row["priceFilter"]["tickSize"], positive=True),
            "minQty": decimal(lot["minOrderQty"], positive=True),
            "minNotional": decimal(lot["minNotionalValue"], positive=True),
            "maxQty": decimal(lot["maxOrderQty"], positive=True),
            "maxMarketQty": decimal(lot["maxMktOrderQty"], positive=True),
            "canOpen": row["status"] == "Trading",
            "canClose": row["status"] == "Trading",
            "version": f"bybit:{row['symbol']}:{int(row['launchTime'])}",
        }

    def book(self, symbol):
        return self.bybit_book(symbol, self.host)

    def monitor_top_book(self, symbol, *, reference=False):
        """Read executable size at each best price from a separate public ticker snapshot."""
        host = HOSTS["bybit", "mainnet"] if reference else self.host
        query = urlencode({"category": "linear", "symbol": symbol})
        reply = self.transport("GET", host, "/v5/market/tickers?" + query, {"Cache-Control": "no-cache"}, None)
        received = self.clock()
        data = unwrap(reply, "bybit")
        if not isinstance(data, dict) or data.get("category") != "linear":
            raise VenueError("Unexpected Bybit ticker category")
        ticker = one(rows(data.get("list")))
        if ticker.get("symbol") != symbol:
            raise VenueError("Mismatched Bybit ticker symbol")
        # V5 tickers have no per-row timestamp. The envelope timestamps this particular response.
        stamp = reply.get("time")
        if type(stamp) is not int or stamp <= 0:
            raise VenueError("Invalid Bybit ticker response timestamp")
        return validate_book(
            [(ticker.get("bid1Price"), ticker.get("bid1Size"))],
            [(ticker.get("ask1Price"), ticker.get("ask1Size"))],
            stamp, received,
        )

    @staticmethod
    def order_info(r):
        states = {
            "New": "open",
            "Untriggered": "open",
            "Triggered": "open",
            "PartiallyFilled": "partial",
            "Filled": "filled",
            "Cancelled": "cancelled",
            "PartiallyFilledCanceled": "cancelled",
            "Deactivated": "cancelled",
            "Rejected": "rejected",
        }
        kind = r.get("orderType")
        if kind not in ("Limit", "Market"):
            kind = None
        price = None
        if kind == "Limit" and r.get("price") not in (None, ""):
            try:
                price = decimal(r["price"], positive=True)
            except VenueError:
                # Keep the order visible for reconciliation if Chase cannot verify its price.
                pass
        tif = r.get("timeInForce")
        reduce_only = r.get("reduceOnly")
        return {
            "orderId": identifier(r["orderId"]),
            "clientId": r.get("orderLinkId") or "",
            "status": states.get(r["orderStatus"], "unknown"),
            "venueStatus": r["orderStatus"],
            "symbol": r["symbol"],
            "side": side(r["side"]),
            "quantity": decimal(r["qty"]),
            "filledQty": decimal(r["cumExecQty"]),
            "orderType": kind,
            "stopOrderType": r.get("stopOrderType"),
            "triggerPrice": r.get("triggerPrice"),
            "triggerBy": r.get("triggerBy"),
            "positionIdx": r.get("positionIdx"),
            "price": price,
            "timeInForce": tif if tif in ("GTC", "IOC", "FOK", "PostOnly") else None,
            "reduceOnly": reduce_only if isinstance(reduce_only, bool) else None,
        }

    def account(self, symbols):
        self._sync_clock()
        info = self.call("GET", "user/query-api", {})
        account_id = self.identity(info["userID"])
        permissions = info.get("permissions")
        contract_scopes = permissions.get("ContractTrade") if isinstance(permissions, dict) else None
        can_trade = (str(info.get("readOnly")) == "0" and isinstance(contract_scopes, list)
                     and "Order" in contract_scopes)
        margin_mode = self.call("GET", "account/info", {}).get("marginMode")
        balance = self.call("GET", "account/wallet-balance", {"accountType": "UNIFIED", "coin": "USDT"})
        wallets = rows(balance.get("list")) if isinstance(balance, dict) else []
        if len(wallets) != 1 or wallets[0].get("accountType") != "UNIFIED":
            raise VenueError(USDT_WALLET_UNVERIFIED)
        wallet = wallets[0]
        coins = rows(wallet.get("coin"))
        if len(coins) != 1 or coins[0].get("coin") != "USDT":
            raise VenueError(USDT_WALLET_UNVERIFIED)
        coin = coins[0]
        equity = decimal(coin["equity"])
        free = self.available_usdt(margin_mode, wallet, coin)
        filters = {"category": "linear", "settleCoin": "USDT", "limit": 200}
        observed = list(self.paged("position/list", filters))
        positions = []
        for p in observed:
            quantity = decimal(p["size"])
            if quantity:
                positions.append(
                    {
                        "symbol": p["symbol"],
                        "quantity": quantity,
                        "side": "long" if side(p["side"]) == "buy" else "short",
                        "markPrice": decimal(p["markPrice"], positive=True),
                        "leverage": self.contract_leverage(p),
                        "unrealizedPnl": decimal(p["unrealisedPnl"]),
                        "avgEntryPrice": p.get("avgPrice") or None,
                        "initialMargin": p.get("positionIM") or None,
                        "stopLoss": p.get("stopLoss") or "0",
                        "takeProfit": p.get("takeProfit") or "0",
                        "positionVersion": ("open-" + str(p["openTime"]) if str(p.get("openTime", "")).isdigit()
                                            and int(p["openTime"]) > 0 else
                                            "seq-" + str(p["seq"]) if str(p.get("seq", "")).isdigit() else None),
                    }
                )
        # Bybit specifies the position mode per contract. With symbol, even flat
        # positions are returned; an empty settleCoin result cannot prove one-way.
        leverages, fees = {}, []
        one_way = all(str(r["positionIdx"]) == "0" for r in observed)
        for symbol in sorted(set(symbols)):
            params = {"category": "linear", "symbol": symbol}
            mode = list(self.paged("position/list", params))
            if not mode or any(r["symbol"] != symbol for r in mode):
                raise VenueError("Bybit position mode unavailable")
            one_way &= all(str(r["positionIdx"]) == "0" for r in mode)
            leverages[symbol] = max(self.contract_leverage(r) for r in mode)
            fee = one(
                [
                    r
                    for r in rows(self.call("GET", "account/fee-rate", params)["list"])
                    if r["symbol"] == symbol
                ]
            )
            fees.append(decimal(fee["takerFeeRate"]))
        open_orders = [
            self.order_info(r) for r in self.paged("order/realtime", {**filters, "limit": 50, "openOnly": 0})
        ]
        return {
            "accountId": account_id,
            "walletBalance": amount(coin.get("walletBalance")),
            "equity": equity,
            "available": free,
            "positions": positions,
            "openOrders": open_orders,
            "oneWay": one_way,
            "leverages": leverages,
            "takerFee": max(fees) if fees else None,
            "canTrade": can_trade,
            "unrealizedPnl": decimal(coin["unrealisedPnl"]),
            "realizedPnl": decimal(coin["cumRealisedPnl"])
            if coin.get("cumRealisedPnl") not in (None, "")
            else None,
        }

    def place(self, symbol, side, qty, price, client_id, reduce_only, *, time_in_force="IOC", market_slippage=None,
              entry_expires_at=None, sweep_stop=None):
        self.check_order(symbol, side, qty, price, client_id, reduce_only, time_in_force,
                         allow_market_entry=market_slippage is not None)
        params = {
            "category": "linear",
            "symbol": symbol,
            "side": side.title(),
            "qty": format(decimal(qty), "f"),
            "orderLinkId": client_id,
            "positionIdx": 0,
            "orderType": "Market" if price is None else "Limit",
            "reduceOnly": reduce_only,
        }
        if price is not None:
            params.update(price=format(decimal(price), "f"), timeInForce=time_in_force)
        if sweep_stop is not None:
            if price is None or reduce_only or market_slippage is not None or (time_in_force == "GTC" and entry_expires_at is None):
                raise VenueError("Sweep stop requires an admitted Bybit opening limit order")
            params.update(stopLoss=format(decimal(sweep_stop, positive=True), "f"), slTriggerBy="LastPrice",
                          tpslMode="Full", slOrderType="Market")
        if market_slippage is not None:
            if price is not None or reduce_only:
                raise VenueError("Bybit market-entry slippage requires a market opening order")
            kind, raw = market_slippage
            value = decimal(raw, positive=True)
            if kind == "TickSize" and value == value.to_integral_value() and 1 <= value <= 10000:
                tolerance = str(int(value))
            elif kind == "Percent" and decimal("0.01") <= value <= 10 and value * 100 == int(value * 100):
                tolerance = format(value, ".2f")
            else:
                raise VenueError("Invalid Bybit market-entry slippage tolerance")
            params.update(slippageToleranceType=kind, slippageTolerance=tolerance)
        receipt = self.call("POST", "order/create", params, entry_expires_at=entry_expires_at)
        if receipt.get("orderLinkId") != client_id:
            raise VenueError("Bybit acknowledgement identity mismatch")
        return identifier(receipt["orderId"])

    def place_roi(self, symbol, side, qty, client_id, target, trigger):
        self.check_order(symbol, side, qty, None, client_id, True, "IOC")
        params = dict(category="linear", symbol=symbol, side=side.title(), orderType="Market",
                      qty=format(decimal(qty, positive=True), "f"), positionIdx=0, orderLinkId=client_id,
                      reduceOnly=True, closeOnTrigger=True, triggerPrice=format(decimal(target, positive=True), "f"),
                      triggerDirection=1 if side == "sell" else 2,
                      triggerBy={"last":"LastPrice","mark":"MarkPrice"}[trigger])
        response = self.call("POST", "order/create", params)
        if response.get("orderLinkId") != client_id:
            raise VenueError("Bybit target acknowledgement mismatch")
        return identifier(response["orderId"])

    def sweep_exit_order(self, symbol, native_id):
        return self._lookup_order(symbol, "orderId", native_id)

    def set_sweep_bracket(self, symbol, stop, target):
        params = {
            "category": "linear", "symbol": symbol, "positionIdx": 0, "tpslMode": "Full",
            "stopLoss": format(decimal(stop, positive=True), "f"), "slTriggerBy": "LastPrice",
            "slOrderType": "Market",
        }
        if target is not None:
            params.update(takeProfit=format(decimal(target, positive=True), "f"),
                          tpTriggerBy="LastPrice", tpOrderType="Market")
        self.call("POST", "position/trading-stop", params)

    def sweep_last_price(self, symbol):
        query = urlencode({"category": "linear", "symbol": symbol})
        reply = self.transport("GET", self.host, "/v5/market/tickers?" + query, {"Cache-Control": "no-cache"}, None)
        data = unwrap(reply, "bybit")
        ticker = one(rows(data["list"]))
        age = self.clock() + self._clock_offset_ms - int(reply["time"])
        if data.get("category") != "linear" or ticker.get("symbol") != symbol or not -1000 <= age <= 3000:
            raise VenueError("Bybit LAST price unavailable for sweep protection")
        return decimal(ticker["lastPrice"], positive=True)

    def amend_price(self, symbol, client_id, venue_id, price):
        """Amend only the limit price. The acknowledgement must be reconciled before another amendment."""
        if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9]{1,32}USDT", symbol):
            raise VenueError("Invalid Bybit amendment symbol")
        if not isinstance(client_id, str) or not re.fullmatch(r"[a-z0-9]{1,36}", client_id):
            raise VenueError("Invalid Bybit amendment order identity")
        order_id = identifier(venue_id)
        receipt = self.call("POST", "order/amend", {
            "category": "linear", "symbol": symbol, "orderId": order_id,
            "price": format(decimal(price, positive=True), "f"),
        })
        if (not isinstance(receipt, dict) or receipt.get("orderLinkId") != client_id
                or identifier(receipt.get("orderId")) != order_id):
            raise VenueError("Bybit amendment acknowledgement identity mismatch")
        return order_id

    def order(self, symbol, client_id):
        return self._lookup_order(symbol, "orderLinkId", client_id)

    def _lookup_order(self, symbol, id_field, order_id):
        params = {"category": "linear", "symbol": symbol, id_field: order_id}
        # Keep the ordinary history lookup for fills. Mixing fills into the restricted
        # status filter would subject them to its shared 10,000-order result cap.
        queries = (
            ("order/realtime", params),
            ("order/history", params),
            ("order/history", {**params, "orderStatus": "Cancelled,Rejected,Deactivated"}),
        )
        for path, query in queries:
            found = list(self.paged(path, query))
            if found:
                order = self.order_info(one(found))
                identity = order["orderId"] if id_field == "orderId" else order["clientId"]
                if identity != order_id or order["symbol"] != symbol:
                    raise VenueError("Unexpected Bybit order identity")
                return order
        return None

    def cancel(self, symbol, client_id):
        self.call("POST", "order/cancel", {"category": "linear", "symbol": symbol, "orderLinkId": client_id})

    def _journal(self, symbol, kind, start, end):
        for first, last in windows(start, end):
            params = {
                "accountType": "UNIFIED",
                "category": "linear",
                "currency": "USDT",
                "type": kind,
                "startTime": first,
                "endTime": last,
                "limit": 50,
            }
            for r in self.paged("account/transaction-log", params):
                if r["symbol"] == symbol and r["type"] == kind and r["currency"] == "USDT":
                    yield r

    def fills(self, symbol, start_ms, end_ms):
        # The account transaction log carries trade ID, execution price, actual fee
        # and cash flow (realized P&L before fees) on the same economic record.
        return [
            {
                "id": identifier(r["tradeId"]),
                "orderId": identifier(r["orderId"]),
                "symbol": symbol,
                "side": side(r["side"]),
                "qty": decimal(r["qty"], positive=True),
                "price": decimal(r["tradePrice"], positive=True),
                "fee": decimal(r["fee"]),
                "feeAsset": r["currency"],
                "pnl": decimal(r["cashFlow"]),
                "time": int(r["transactionTime"]),
            }
            for r in self._journal(symbol, "TRADE", start_ms, end_ms)
        ]

    def funding(self, symbol, start_ms, end_ms):
        return [
            {
                "id": identifier(r["id"]),
                "symbol": symbol,
                "amount": decimal(r["funding"]),
                "asset": r["currency"],
                "time": int(r["transactionTime"]),
            }
            for r in self._journal(symbol, "SETTLEMENT", start_ms, end_ms)
        ]
