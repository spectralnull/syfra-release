"""BingX USDT-M execution against explicitly paired Bybit listings."""

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import cached_property
from threading import Lock
from urllib.parse import quote, urlencode, urlsplit

from .bingx_diagnostics import bingx_failure, bingx_operation
from .bingx_permissions import income_read_slot, permission_read_slot
from .wallet_view import amount
from .catalog import plain_pair, source_reason, target_reason
from .venue_http import (
    DAY,
    Venue,
    VenueAPIError,
    VenueError,
    VenueReadTransientError,
    bingx_account_reads,
    decimal,
    digest,
    flag,
    identifier,
    one,
    request,
    rows,
    side,
    unwrap,
    validate_book,
    windows,
)

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
SERVER_TIME = "swap/v2/server/time"
BALANCE = "swap/v3/user/balance"
COMMISSION_RATE = "swap/v2/user/commissionRate"
FILL_HISTORY = "swap/v2/trade/fillHistory"
INCOME = "swap/v2/user/income"
WALLET_HISTORY = {
    "deposit": "api/v3/capital/deposit/hisrec",
    "withdrawal": "api/v3/capital/withdraw/history",
}
RECONCILIATION_READS = {
    *WALLET_HISTORY.values(),
    BALANCE, COMMISSION_RATE,
    SERVER_TIME, "account/v1/uid", "v1/account/apiPermissions", "swap/v1/positionSide/dual",
    "swap/v2/user/positions", "swap/v2/trade/leverage", "swap/v2/trade/openOrders",
    "swap/v2/trade/order", FILL_HISTORY, INCOME,
}


class BingXEntryRejected(VenueError):
    """An entry failed before transport or was explicitly refused by BingX."""


class BingXEntryExpired(BingXEntryRejected):
    """The entry was never sent or was explicitly rejected by the venue's clock check."""


class BingXSweepReceipt(str):
    """Parent order ID with optional venue-provided identity of its attached stop."""

    def __new__(cls, parent_id, stop_id, position_id):
        receipt = super().__new__(cls, parent_id)
        receipt.sweep_stop_id = stop_id
        receipt.sweep_position_id = position_id
        return receipt


def epoch_ms(stamp):
    return (stamp - EPOCH) // timedelta(milliseconds=1)


def require_fill_history_start(start_ms, at):
    if start_ms - 1 < at - 7 * DAY:
        raise VenueError("BingX fill history exceeds venue retention; manual reconciliation required")


def optional_order_flag(value):
    return flag(value) if type(value) is bool or value in ("true", "false") else None


def optional_id(value):
    return identifier(value) if value not in (None, "", 0, "0") else None


def attached_stop_info(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw, parse_float=Decimal)
        except ValueError:
            return None
    if not isinstance(raw, dict):
        return None
    return {key: raw[key] for key in ("type", "workingType", "stopPrice", "orderId", "orderID", "positionId", "positionID")
            if key in raw}


def sweep_receipt(order, parent_id, requested_stop):
    attachment = attached_stop_info(order.get("stopLoss"))
    if (not attachment or attachment.get("type") != "STOP_MARKET"
            or attachment.get("workingType") != "CONTRACT_PRICE"):
        return parent_id
    try:
        stop_id = optional_id(attachment.get("orderID") or attachment.get("orderId"))
        if not stop_id or stop_id == parent_id or decimal(attachment.get("stopPrice")) != decimal(requested_stop):
            return parent_id
        position_id = optional_id(order.get("positionID") or order.get("positionId"))
        stop_position_id = optional_id(attachment.get("positionID") or attachment.get("positionId"))
        if stop_position_id and position_id and position_id != stop_position_id:
            return parent_id
    except VenueError:
        # The parent acknowledgement remains valid even if attribution must wait for a read.
        return parent_id
    return BingXSweepReceipt(parent_id, stop_id, position_id or stop_position_id)


class BingX(Venue):
    # Each account instance replaces this with its validated server clock sample.
    _clock_offset_ms = 0
    permission_state_dir = None
    _income_uid = None

    @cached_property
    def _clock_read_lock(self):
        return Lock()

    def call(self, path, params=None, *, method="GET", public=False, permission_uid=None, entry_expires_at=None):
        if entry_expires_at is not None:
            if path != "swap/v2/trade/order" or method != "POST" or public:
                raise VenueError("Invalid BingX entry deadline")
            try:
                return self._call_once(path, params, method=method, entry_expires_at=entry_expires_at)
            except VenueAPIError as exc:
                if exc.clock_error:
                    raise BingXEntryExpired("BingX rejected the entry outside its signed time window.") from None
                raise
        if method != "GET" or path not in RECONCILIATION_READS:
            return self._call_once(path, params, method=method, public=public)

        def read():
            if path == INCOME and not public:
                with income_read_slot(self.permission_state_dir, self.host, self._income_uid):
                    return self._call_once(path, params)
            if permission_uid is not None:
                with permission_read_slot(self.permission_state_dir, self.host, permission_uid):
                    return self._call_once(path, params, method="GET", public=public)
            return self._call_once(path, params, method="GET", public=public)

        try:
            return read()
        except VenueReadTransientError:
            pass
        except VenueAPIError as exc:
            if permission_uid is not None and exc.code == "100410":
                # Other clients for this UID also consume the exchange's quota.
                time.sleep(1)
            elif not public and (exc.clock_error or exc.invalid_timestamp):
                # Only signed reconciliation GETs reach this branch. Validate
                # a fresh clock sample before re-signing the original query.
                self.call(SERVER_TIME, public=True)
            elif not public and path == FILL_HISTORY and exc.code == "109400":
                # A valid fill window can be rejected during exchange-side reconciliation.
                time.sleep(0.25)
            else:
                raise
        # Rebuild the timestamp and HMAC after recovery, including a transport reconnect.
        return read()

    def _call_once(self, path, params=None, *, method="GET", public=False, entry_expires_at=None):
        if method != "GET" and not self.allow_writes:
            raise VenueError("Observe mode cannot write")
        params = dict(params or {})
        headers = self.source_headers()
        if not public:
            headers["X-BX-APIKEY"] = self.key
            now = self.clock()
            params["timestamp"] = now + self._clock_offset_ms
            if method != "GET" or path not in (BALANCE, COMMISSION_RATE):
                params["recvWindow"] = 5000
            if entry_expires_at is not None:
                if type(entry_expires_at) is not int:
                    raise VenueError("Invalid BingX entry deadline")
                remaining = entry_expires_at - 1 - max(now, params["timestamp"])
                if remaining < 1:
                    raise BingXEntryExpired("BingX entry receipt expired before dispatch.")
                params["recvWindow"] = min(params["recvWindow"], remaining)
        ordered = sorted(params.items())
        query = urlencode(ordered, quote_via=quote)
        if not public:
            # BingX authenticates the form body as transmitted. In particular the
            # JSON in stopLoss has already been percent-encoded at this point.
            canonical = query if method == "POST" else "&".join(f"{k}={v}" for k, v in ordered)
            query += "&signature=" + digest(self.secret, canonical)
        resource = "/openApi/" + path
        body = None
        if method == "POST":
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            body = query.encode()
        elif query:
            resource += "?" + query
        if path == SERVER_TIME and method == "GET" and public:
            # Parallel signed reads can both request a fresh clock after a rejection.
            with self._clock_read_lock:
                return self._read_clock(resource, headers)
        reply = self.transport(method, self.host, resource, headers, body)
        # These signed history reads can return bare arrays instead of the swap envelope.
        if method == "GET" and not public and path in WALLET_HISTORY.values() and isinstance(reply, list):
            return reply
        # This signed GET returns its permission list at the top level on mainnet.
        if (
            path == "v1/account/apiPermissions"
            and method == "GET"
            and not public
            and isinstance(reply, dict)
            and "code" not in reply
        ):
            if "permissions" not in reply or reply.keys() & {
                "data",
                "error",
                "errorCode",
                "msg",
                "message",
                "success",
                "status",
            }:
                raise VenueError("BingX GET /openApi/v1/account/apiPermissions: invalid exchange response")
            return {"permissions": reply["permissions"]}
        try:
            return unwrap(reply, "bingx", operation=bingx_operation(method, resource))
        except VenueAPIError as exc:
            # Only explicit admission refusals on a fresh entry. Generic parameter
            # errors can describe a duplicate ID. Never infer rejection on a timeout.
            if (entry_expires_at is not None and method == "POST" and path == "swap/v2/trade/order"
                    and params.get("type") in {"MARKET", "LIMIT"} and "reduceOnly" not in params
                    and exc.code in {"100001", "109425", "109429", "110206"}
                    and reply.get("data") in (None, {}) and reply.keys() <= {"code", "data", "msg", "timestamp"}):
                raise BingXEntryRejected(str(exc)) from None
            raise

    def _read_clock(self, resource, headers):
        args = ("GET", self.host, resource, headers, None)
        if self.transport is request:
            reply, before, after = request(*args, sample_clock=self.clock)
        else:
            before = self.clock()
            reply = self.transport(*args)
            after = self.clock()
        operation = bingx_operation("GET", resource)
        data = unwrap(reply, "bingx", operation=operation)
        remote = data.get("serverTime") if isinstance(data, dict) else None
        if type(remote) is not int and not (isinstance(remote, str) and re.fullmatch(r"[0-9]{1,16}", remote)):
            raise VenueError("BingX GET /openApi/swap/v2/server/time: invalid exchange response")
        self._clock_offset_ms = self.check_clock(before, remote, after=after, operation=operation)
        return data

    def source_headers(self):
        return {"X-SOURCE-KEY": self.source_key} if self.source_key else {}

    def private_stream(self, uid):
        from .bingx_stream import for_account

        return for_account(self, uid)

    @contextmanager
    def _account_payload(self, path, params=None, *, permission_uid=None):
        # Transport and API errors already identify the operation. Translate only
        # decoding failures inside this block, without exposing private payloads.
        data = self.call(path, params, permission_uid=permission_uid)
        try:
            yield data
        except (KeyError, TypeError, ValueError, IndexError, ArithmeticError, AttributeError):
            operation = bingx_operation("GET", "/openApi/" + path)
            raise VenueError(bingx_failure(operation, "invalid exchange response", "Invalid exchange response")) from None

    def lookup_pair(self, signal_symbol):
        raise VenueError("BingX execution catalog unavailable")

    def require_current_pair(self, signal_symbol, instrument):
        pair = self.lookup_pair(signal_symbol)
        if any(pair[k] != instrument[k] for k in ("symbol", "version", "sourceListing")):
            raise VenueError("Cross-venue listing changed since instrument validation")

    def instrument(self, signal_symbol):
        pair = self.lookup_pair(signal_symbol)
        native = pair["symbol"]
        if not plain_pair(signal_symbol, native):
            raise VenueError("BingX catalog does not match the Bybit contract unit")
        source = self.bybit_contract(signal_symbol)
        reason = source_reason(source, self.clock())
        if reason:
            raise VenueError("Bybit listing unavailable: " + reason)
        source_listing = self.source_listing(source)
        if source_listing != pair["sourceListing"]:
            raise VenueError("Bybit listing changed since catalog refresh")
        target = self.contract(native, source["baseCoin"], source_listing[1], True)
        if target["version"] != pair["version"]:
            raise VenueError("BingX listing changed since catalog refresh")
        return {**target, "sourceListing": source_listing}

    def manual_instrument(self, symbol):
        base = symbol.removesuffix("USDT")
        return self.contract(base + "-USDT", base, None, True)

    def exit_instrument(self, symbol, version):
        if version is None:
            return self.contract(symbol, symbol.removesuffix("-USDT"), None, False)
        if isinstance(version, str) and version.startswith("bingx-native:"):
            target = self.contract(symbol, symbol.removesuffix("-USDT"), None, False)
            if target["version"] != version:
                raise VenueError("Stored BingX position belongs to a different listing")
            return target
        try:
            schema, signal, listed, _, _ = version.split(":")
            if schema != "pair-v1" or not plain_pair(signal, symbol):
                raise ValueError
            source_listing = int(listed)
        except (AttributeError, TypeError, ValueError):
            raise VenueError("Stored listing identity unavailable") from None
        target = self.contract(symbol, symbol.removesuffix("-USDT"), source_listing, False)
        if target["version"] != version:
            raise VenueError("Stored BingX position belongs to a different listing")
        return target

    def contract(self, native, base, source_listing, opening):
        row = one(rows(self.call("swap/v2/quote/contracts", {"symbol": native}, public=True)))
        if row["symbol"] != native or row["asset"] != base or row["currency"] != "USDT":
            raise VenueError("Cross-venue listing identity mismatch")
        if opening:
            reason = target_reason(row, self.clock())
            if reason:
                raise VenueError("BingX listing unavailable: " + reason)
        rule = self.call("swap/v1/tradingRules", {"symbol": native, "timestamp": self.clock()}, public=True)
        qprec, pprec = int(row["quantityPrecision"]), int(row["pricePrecision"])
        if not (0 <= qprec <= 18 and 0 <= pprec <= 18):
            raise VenueError("Invalid contract precision")
        listing = int(row["launchTime"])
        offline = int(row["offTime"])
        active = listing <= self.clock() and (not offline or self.clock() < offline)
        return {
            "symbol": native,
            "base": row["asset"],
            "targetLaunchTimeMs": listing,
            "step": Decimal(1).scaleb(-qprec),
            "tick": Decimal(1).scaleb(-pprec),
            "minQty": max(
                decimal(row["tradeMinQuantity"], positive=True), decimal(rule["minSizeCoin"], positive=True)
            ),
            "minNotional": max(
                decimal(row["tradeMinUSDT"], positive=True), decimal(rule["minSizeUsd"], positive=True)
            ),
            "maxQty": None,
            "canOpen": active and opening and str(row["status"]) == "1" and flag(row["apiStateOpen"]),
            "canClose": active and flag(row["apiStateClose"]),
            "version": (f"bingx-native:{native}:{identifier(row['contractId'])}:{listing}"
                        if source_listing is None else
                        f"pair-v1:{base}USDT:{source_listing}:{identifier(row['contractId'])}:{listing}"),
        }

    @cached_property
    def public_provider(self):
        # The signal runtime already installs QuantInsight. Reuse its normalized
        # native book and MARK while preserving this account's execution environment.
        try:
            from research.alg_runtime import link_quantinsight
            link_quantinsight()
            from quantinsight.data.providers.bingx_rest import BingXNormalizedProvider
        except ModuleNotFoundError:
            # A separately deployed execution worker can run on the wire contract alone.
            return None
        venue = self

        class Quotes(BingXNormalizedProvider):
            def _get(self, url, params):
                path = urlsplit(url).path.removeprefix("/openApi/")
                if path not in ("swap/v2/quote/depth", "swap/v2/quote/premiumIndex"):
                    raise VenueError("Unexpected public quote route")
                return {"code": 0, "data": venue.call(path, params, public=True)}

        return Quotes(clock=lambda: datetime.fromtimestamp(self.clock() / 1000, UTC))

    @staticmethod
    def market(symbol):
        from quantinsight.market_data.models import Exchange, ExchangeProduct

        return {"exchange": Exchange.BINGX, "product": ExchangeProduct.USDS_M_FUTURES, "symbol": symbol}

    def mark(self, symbol):
        if self.public_provider is not None:
            return one(self.public_provider.get_mark_price(**self.market(symbol))).mark_price
        quote = self.call("swap/v2/quote/premiumIndex", {"symbol": symbol}, public=True)
        if quote["symbol"] != symbol:
            raise VenueError("BingX MARK instrument mismatch")
        return decimal(quote["markPrice"], positive=True)

    def sweep_last_price(self, symbol):
        data = self.call("swap/v1/ticker/price", {"symbol": symbol}, public=True)
        ticker = one(rows(data)) if isinstance(data, list) else data
        if not isinstance(ticker, dict) or ticker.get("symbol") != symbol:
            raise VenueError("Unexpected BingX LAST price instrument")
        stamp = ticker.get("time")
        if type(stamp) not in (int, str) or not re.fullmatch(r"[0-9]{1,16}", str(stamp)):
            raise VenueError("BingX LAST price timestamp unavailable")
        age = self.clock() + self._clock_offset_ms - int(stamp)
        if not -1000 <= age <= 3000:
            raise VenueReadTransientError("BingX LAST price unavailable for sweep protection")
        return decimal(ticker.get("price"), positive=True)

    def book(self, symbol):
        if self.public_provider is not None:
            book = self.public_provider.get_order_book(**self.market(symbol), depth=50)
            meta = book.source_metadata
            if meta.metadata.get("timestamp_basis") != "T" or meta.received_at is None:
                raise VenueError("BingX book exchange timestamp unavailable")
            return validate_book(
                [(x.price, x.quantity) for x in book.bids],
                [(x.price, x.quantity) for x in book.asks],
                epoch_ms(book.timestamp),
                epoch_ms(meta.received_at),
            )
        data = self.call("swap/v2/quote/depth", {"symbol": symbol, "limit": 50}, public=True)
        if data.get("symbol", symbol) != symbol:
            raise VenueError("Mismatched BingX order book")
        result = validate_book(data["bids"], data["asks"], data["T"], self.clock())
        if data.get("lastUpdateId") is not None:
            result["sequence"] = data["lastUpdateId"]
        return result

    @staticmethod
    def order_info(r):
        states = {
            "NEW": "open",
            "PENDING": "open",
            "PARTIALLYFILLED": "partial",
            "PARTIALLY_FILLED": "partial",
            "FILLED": "filled",
            "CANCELLED": "cancelled",
            "CANCELED": "cancelled",
            "EXPIRED": "cancelled",
            "FAILED": "rejected",
            "REJECTED": "rejected",
        }
        client_id = r.get("clientOrderId") or ""
        if not isinstance(client_id, str) or not isinstance(r.get("symbol"), str) or not r["symbol"]:
            raise VenueError("Invalid BingX order identity")
        position_id = r.get("positionID") or r.get("positionId")
        created = r.get("time")
        limit = decimal(r["price"]) if r.get("price") not in (None, "") else None
        return {
            "orderId": identifier(r.get("orderID") or r["orderId"]),
            "clientId": client_id,
            "symbol": r["symbol"],
            "side": side(r["side"]),
            "status": states.get(r["status"], "unknown"),
            "quantity": decimal(r["origQty"]),
            "filledQty": decimal(r["executedQty"]),
            "orderType": r.get("type"),
            "reduceOnly": optional_order_flag(r.get("reduceOnly")),
            "closePosition": optional_order_flag(r.get("closePosition")),
            "positionSide": r.get("positionSide"),
            "positionId": optional_id(position_id),
            "triggerOrderId": optional_id(r.get("triggerOrderId")),
            "price": limit if limit is not None and limit > 0 else None,
            "timeInForce": r.get("timeInForce"),
            "workingType": r.get("workingType"),
            "stopPrice": decimal(r["stopPrice"]) if r.get("stopPrice") not in (None, "") else None,
            "stopLoss": attached_stop_info(r.get("stopLoss")),
            "createdMs": int(created) if type(created) in (int, str) and re.fullmatch(r"[0-9]{1,16}", str(created)) else None,
        }

    @staticmethod
    def futures_permission(permissions):
        if not isinstance(permissions, dict):
            raise VenueError("Unrecognized BingX API permissions response")
        if "enableFutures" in permissions:
            return flag(permissions["enableFutures"])
        codes = permissions.get("permissions")
        if not isinstance(codes, list) or any(
            type(item) not in (int, str) or not re.fullmatch(r"[0-9]+", str(item)) for item in codes
        ):
            raise VenueError("Unrecognized BingX API permission list")
        return 3 in codes or "3" in codes

    @staticmethod
    def usdt_positions(data):
        positions = []
        for row in rows(data):
            currency = row.get("currency")
            if not isinstance(currency, str) or not currency:
                raise VenueError("BingX GET /openApi/swap/v2/user/positions: invalid exchange response")
            if currency != "USDT":
                continue
            amount = decimal(row["positionAmt"])
            if not amount:
                continue
            position_side = row["positionSide"]
            if not isinstance(row.get("symbol"), str) or not row["symbol"]:
                raise VenueError("Invalid BingX position symbol")
            if position_side not in ("LONG", "SHORT", "BOTH"):
                raise VenueError("Invalid BingX position side")
            direction = (
                "short" if position_side == "SHORT" or (position_side == "BOTH" and amount < 0) else "long"
            )
            mark = row.get("markPrice")
            positions.append(
                {
                    "symbol": row["symbol"],
                    "side": direction,
                    "quantity": abs(amount),
                    "markPrice": decimal(mark, positive=True) if mark is not None else None,
                    "leverage": decimal(row["leverage"], positive=True),
                    "unrealizedPnl": decimal(row["unrealizedProfit"]),
                    "positionId": optional_id(row.get("positionId") or row.get("positionID")),
                    "avgEntryPrice": row.get("avgPrice") or None,
                    "initialMargin": row.get("initialMargin") or None,
                }
            )
        return positions

    @bingx_account_reads()
    def account(self, symbols):
        self.call(SERVER_TIME, public=True)
        with self._account_payload("account/v1/uid") as data:
            uid = identifier(data["uid"])
        account_id = self.identity(uid)
        self._income_uid = account_id
        # Both sets of reads must succeed for this account, under the worker's
        # same private-stream checkpoint. The second reader owns its TLS connection.
        with ThreadPoolExecutor(max_workers=1) as reader:
            settings = reader.submit(self._account_settings, account_id, symbols)
            exposure = self._account_exposure()
            return {"accountId": account_id, **settings.result(), **exposure}

    def _account_exposure(self):
        with self._account_payload(BALANCE) as data:
            wallet = one([r for r in rows(data) if r["asset"] == "USDT"])
            totals = {
                "walletBalance": amount(wallet.get("balance")),
                "equity": decimal(wallet["equity"]),
                "available": decimal(wallet["availableMargin"]),
                "unrealizedPnl": decimal(wallet["unrealizedProfit"]),
                "realizedPnl": decimal(wallet.get("realizedProfit", wallet.get("realisedProfit"))),
            }
        with self._account_payload("swap/v2/user/positions") as data:
            positions = self.usdt_positions(data)
        for position in positions:
            if position["markPrice"] is None:
                position["markPrice"] = self.mark(position["symbol"])
        return {**totals, "positions": positions, "openOrders": self.open_orders()}

    @bingx_account_reads()
    def reference_identity(self):
        """Read only identity and mode. No exposure, permissions or order calls."""
        self.call(SERVER_TIME, public=True)
        with self._account_payload("account/v1/uid") as data:
            identity = self.identity(identifier(data["uid"]))
        with self._account_payload("swap/v1/positionSide/dual") as data:
            if flag(data["dualSidePosition"]):
                raise VenueError("One-way required for native ROI protection")
        return identity

    def current_leverage(self, symbol):
        with self._account_payload("swap/v2/trade/leverage", {"symbol": symbol}) as data:
            if data.get("symbol", symbol) != symbol:
                raise VenueError("Mismatched BingX leverage contract")
            # The maxima are exchange limits. Only these two current settings
            # describe the leverage applicable to the prospective position.
            settings = {}
            for direction in ("long", "short"):
                value = data.get(direction + "Leverage")
                if value not in (None, ""):
                    multiplier = decimal(value)
                    if multiplier >= 1 and multiplier == multiplier.to_integral_value():
                        settings[direction] = multiplier
        return settings

    @bingx_account_reads()
    def _account_settings(self, account_id, symbols):
        with self._account_payload("v1/account/apiPermissions", permission_uid=account_id) as data:
            can_trade = self.futures_permission(data)
        with self._account_payload("swap/v1/positionSide/dual") as data:
            one_way = not flag(data["dualSidePosition"])
        with self._account_payload(COMMISSION_RATE) as data:
            taker_fee = decimal(data["commission"]["takerCommissionRate"])
        leverages = {}
        for symbol in sorted(set(symbols)):
            if not symbol.endswith("-USDT"):
                symbol = self.lookup_pair(symbol)["symbol"]
            leverages[symbol] = self.current_leverage(symbol)
        return {"oneWay": one_way, "leverages": leverages, "takerFee": taker_fee, "canTrade": can_trade}

    def order_params(self, symbol, side, qty, price, client_id, reduce_only, *, time_in_force="IOC",
                     allow_market_entry=False, sweep_stop=None):
        self.check_order(symbol, side, qty, price, client_id, reduce_only, time_in_force,
                         allow_market_entry=allow_market_entry, allow_fok=True)
        params = {
            "symbol": symbol,
            "side": side.upper(),
            "positionSide": "BOTH",
            "quantity": format(decimal(qty), "f"),
            "clientOrderId": client_id,
            "type": "MARKET" if price is None else "LIMIT",
        }
        if reduce_only:
            params["reduceOnly"] = "true"
        if price is not None:
            params.update(price=format(decimal(price), "f"), timeInForce=time_in_force)
        if sweep_stop is not None:
            if reduce_only or (time_in_force == "GTC" and not allow_market_entry):
                raise VenueError("BingX sweep stop requires an admitted opening order")
            stop = format(decimal(sweep_stop, positive=True), "f")
            # The nested stopPrice must be a JSON number. Preserve the exact decimal
            # when signing and transmitting, even for sub-cent contract ticks.
            params["stopLoss"] = '{"type":"STOP_MARKET","workingType":"CONTRACT_PRICE","stopPrice":' + stop + '}'
        return params

    def test_order(self, symbol, side, qty, price, client_id, reduce_only):
        """Operator-initiated venue validation; its receipt is never entered in the live ledger."""
        if self.host != "open-api-vst.bingx.com":
            raise VenueError("Order validation requires BingX VST")
        params = self.order_params(symbol, side, qty, price, client_id, reduce_only)
        self.call("swap/v2/trade/order/test", params, method="POST")

    def place(self, symbol, side, qty, price, client_id, reduce_only, *, time_in_force="IOC",
              sweep_stop=None, entry_expires_at=None):
        if reduce_only and entry_expires_at is not None:
            raise VenueError("BingX entry deadlines apply only to opening orders")
        try:
            params = self.order_params(symbol, side, qty, price, client_id, reduce_only, time_in_force=time_in_force,
                                       sweep_stop=sweep_stop, allow_market_entry=entry_expires_at is not None)
        except VenueError:
            if not reduce_only and entry_expires_at is not None:
                raise BingXEntryRejected("BingX entry failed local validation before dispatch.") from None
            raise
        deadline = {"entry_expires_at": entry_expires_at} if entry_expires_at is not None else {}
        data = self.call("swap/v2/trade/order", params, method="POST", **deadline)
        order = data.get("order", data)
        if order.get("clientOrderId") != client_id or order.get("symbol") != symbol:
            raise VenueError("BingX acknowledgement identity mismatch")
        parent_id = identifier(order.get("orderID") or order["orderId"])
        return sweep_receipt(order, parent_id, sweep_stop) if sweep_stop is not None else parent_id

    def place_roi(self, symbol, side, qty, client_id, target, trigger):
        params = self.order_params(symbol, side, qty, None, client_id, True)
        params.update(type="TAKE_PROFIT_MARKET", stopPrice=format(decimal(target, positive=True), "f"),
                      workingType={"last":"CONTRACT_PRICE","mark":"MARK_PRICE"}[trigger])
        result = self.call("swap/v2/trade/order", params, method="POST")
        ack = result.get("order", result)
        if ack.get("clientOrderId") != client_id or ack.get("symbol") != symbol:
            raise VenueError("BingX target acknowledgement mismatch")
        return identifier(ack.get("orderID") or ack["orderId"])

    def order(self, symbol, client_id):
        return self._lookup_order(symbol, "clientOrderId", client_id)

    def order_by_id(self, symbol, order_id):
        return self._lookup_order(symbol, "orderId", identifier(order_id))

    def sweep_exit_order(self, symbol, native_id):
        order = self.order_by_id(symbol, native_id)
        if not order or order["orderType"] != "MARKET":
            return order
        trigger = order["triggerOrderId"]
        if not trigger or trigger == order["orderId"] or order["filledQty"] <= 0:
            return None
        # A triggered stop can generate a MARKET child with its own fill order ID.
        # Resolve the exchange-provided association; the caller verifies ownership
        # and exact stop configuration on the conditional order before linking fills.
        parent = self.order_by_id(symbol, trigger)
        if (parent is None or parent["orderType"] != "STOP_MARKET" or parent["side"] != order["side"]
                or order["positionSide"] != "BOTH" or parent["positionSide"] != "BOTH"
                or (order["positionId"] and parent["positionId"] and order["positionId"] != parent["positionId"])):
            return None
        return parent

    def open_orders(self, symbol=None):
        params = {"symbol": symbol} if symbol is not None else None
        with self._account_payload("swap/v2/trade/openOrders", params) as data:
            orders = [self.order_info(row) for row in rows(data["orders"])]
        if symbol is not None and any(order["symbol"] != symbol for order in orders):
            raise VenueError("Unexpected BingX open order symbol")
        return orders

    def _lookup_order(self, symbol, key, value):
        try:
            with self._account_payload("swap/v2/trade/order", {"symbol": symbol, key: value}) as data:
                found = self.order_info(data.get("order", data))
        except VenueAPIError as exc:
            if exc.venue == "bingx" and exc.code == "109421":
                return None
            raise
        identity = found["orderId"] if key == "orderId" else found["clientId"]
        if identity != value or found["symbol"] != symbol:
            raise VenueError("Unexpected BingX order identity")
        return found

    def cancel(self, symbol, client_id):
        self.call("swap/v2/trade/order", {"symbol": symbol, "clientOrderId": client_id}, method="DELETE")

    def cancel_by_id(self, symbol, order_id):
        order_id = identifier(order_id)
        data = self.call("swap/v2/trade/order", {"symbol": symbol, "orderId": order_id}, method="DELETE")
        order = data.get("order", data) if isinstance(data, dict) else None
        if not isinstance(order, dict) or order.get("symbol") != symbol:
            raise VenueError("Unexpected BingX cancellation acknowledgement")
        if identifier(order.get("orderID") or order.get("orderId")) != order_id:
            raise VenueError("Unexpected BingX cancellation acknowledgement")

    def _fill_page(self, symbol, first, last, page):
        params = {
            "symbol": symbol, "currency": "USDT",
            # The exchange's lower bound is exclusive.
            "startTs": first - 1, "endTs": last, "pageIndex": page, "pageSize": 100,
        }
        with self._account_payload(FILL_HISTORY, params) as data:
            total = None
            if "total" in data:
                count = data["total"]
                if type(count) not in (str, int) or not re.fullmatch(r"[0-9]{1,18}", str(count)):
                    raise VenueError("Invalid fill count")
                total = int(count)
            records = data["fill_history_orders"] if "fill_history_orders" in data else data["fill_orders"]
            batch = rows(records)
            if len(batch) > 100 or (total is not None and (page - 1) * 100 + len(batch) > total):
                raise VenueError("Invalid fill count")
            return batch, total

    def fills(self, symbol, start_ms, end_ms):
        require_fill_history_start(start_ms, self.clock())
        result = {}
        pending = list(windows(start_ms, end_ms))
        while pending:
            first, last = pending.pop()
            window_ids = set()
            page = 1
            while True:
                batch, total = self._fill_page(symbol, first, last, page)
                seen = (page - 1) * 100 + len(batch)
                if (total is not None and total >= 1000) or seen >= 1000:
                    if first == last:
                        raise VenueError("Incomplete BingX fills at timestamp")
                    middle = (first + last) // 2
                    pending.extend(((first, middle), (middle + 1, last)))
                    break
                for r in batch:
                    if r["symbol"] != symbol or r["commissionAsset"] != "USDT":
                        raise VenueError("BingX fill instrument or settlement mismatch")
                    stamp = datetime.fromisoformat(r["filledTime"])
                    if stamp.tzinfo is None or not first <= epoch_ms(stamp) <= last:
                        raise VenueError("Undated BingX fill")
                    fill_id = identifier(r["tradeId"])
                    if fill_id in window_ids:
                        raise VenueError("BingX fill pagination repeated a fill")
                    window_ids.add(fill_id)
                    record = {
                        "id": fill_id,
                        "orderId": identifier(r["orderId"]),
                        "symbol": symbol,
                        "side": side(r["side"]),
                        "qty": decimal(r["qty"], positive=True),
                        "price": decimal(r["price"], positive=True),
                        "fee": -decimal(r["commission"]),
                        "feeAsset": r["commissionAsset"],
                        "pnl": decimal(r["realisedPNL"]),
                        "time": epoch_ms(stamp),
                    }
                    if result.setdefault(fill_id, record) != record:
                        raise VenueError("BingX returned conflicting fill identities")
                if len(batch) < 100 or seen == total:
                    if total is not None and total > seen:
                        raise VenueError("Incomplete BingX fill page")
                    break
                page += 1
        return list(result.values())

    def capital_identity(self):
        if self.allow_writes:
            raise VenueError("Capital history requires a read-only client")
        with self._account_payload("account/v1/uid") as data:
            self._income_uid = self.identity(data["uid"])
            return self._income_uid

    def capital_page(self, stream, first, last, limit):
        """Signed history, all instruments. Never copy addresses, raw IDs or remarks downstream."""
        if self.allow_writes or not 0 < first <= last < first + 7 * DAY or not 1 <= limit <= 1000:
            raise VenueError("Invalid capital request")
        params = dict(startTime=first, endTime=last, limit=limit)
        futures = stream == "futures"
        if futures:
            route = INCOME
            params.update(incomeType="TRANSFER")
        else:
            route = WALLET_HISTORY[stream]
            params.update(coin="USDT", status=6)
        result = []
        with self._account_payload(route, params) as data:
            if futures and data is None:
                # Some filtered income windows return null. Require independent evidence
                # from the same interval before treating it as empty.
                with self._account_payload(route, dict(startTime=first, endTime=last, limit=limit)) as raw:
                    batch = rows(raw)
                    if len(batch) >= limit:
                        return None  # caller must subdivide even if no transfers were visible
                    for entry in batch:
                        if (entry["incomeType"] not in {
                            "TRANSFER", "REALIZED_PNL", "FUNDING_FEE", "TRADING_FEE", "INSURANCE_CLEAR",
                            "TRIAL_FUND", "ADL", "SYSTEM_DEDUCTION", "GTD_PRICE",
                        } or entry["asset"] != "USDT" or not first <= int(entry["time"]) <= last):
                            raise ValueError("Unverified income window")
                    data = [entry for entry in batch if entry["incomeType"] == "TRANSFER"]
            for row in rows(data):
                if futures:
                    if row["incomeType"] != "TRANSFER" or row["asset"] != "USDT":
                        raise ValueError("Unexpected transfer")
                    value = decimal(row["income"])
                    kind = "transfer-in" if value > 0 else "transfer-out"
                    at, ref = row["time"], identifier(row["tranId"])
                else:
                    if row["coin"] != "USDT" or str(row["status"]) != "6":
                        raise ValueError("Unconfirmed wallet record")
                    kind = stream
                    value = decimal(row["amount"], positive=True)
                    if stream == "deposit":
                        at = row["insertTime"]
                        ref = [identifier(row["network"]), identifier(row["txId"])]
                    else:
                        value = -value
                        at, ref = row["applyTime"], identifier(row["id"])
                        if isinstance(at, str) and not at.isdigit():
                            stamp = datetime.fromisoformat(at)
                            at = epoch_ms(stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC))
                if type(at) not in (int, str) or not str(at).isdigit() or not first <= int(at) <= last:
                    raise ValueError("Out-of-window capital record")
                result.append(dict(kind=kind, amount=value, at=int(at), ref=ref))
        return result

    def funding(self, symbol, start_ms, end_ms):
        pending = list(windows(start_ms, end_ms))
        result = {}
        while pending:
            first, last = pending.pop()
            params = {"symbol": symbol, "incomeType": "FUNDING_FEE", "startTime": first,
                      "endTime": last, "limit": 1000}
            with self._account_payload(INCOME, params) as data:
                # Mainnet returns code 0 with an explicit data:null when a
                # filtered FUNDING_FEE interval has no settlements.
                batch = [] if data is None else rows(data)
            # The income route has no cursor. Split time ranges until the response is complete.
            if len(batch) >= 1000:
                if first == last:
                    raise VenueError("Incomplete BingX funding history at timestamp")
                middle = (first + last) // 2
                pending.extend(((first, middle), (middle + 1, last)))
                continue
            for r in batch:
                if r["symbol"] != symbol or r["incomeType"] != "FUNDING_FEE" or r["asset"] != "USDT":
                    raise VenueError("Unexpected BingX income event")
                txn = identifier(r["tranId"])
                result[txn] = {
                    "id": txn,
                    "symbol": symbol,
                    "asset": r["asset"],
                    "amount": decimal(r["income"]),
                    "time": int(r["time"]),
                }
        return list(result.values())
