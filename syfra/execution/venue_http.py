"""Common wire format and validation for the private execution adapters."""

import errno
import hashlib
import hmac
import http.client
import itertools
import json
import re
import socket
import ssl
import time
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from .bingx_diagnostics import (
    INVALID_TIMESTAMP, IP_REFUSAL, RATE_LIMIT, TIMESTAMP_MISMATCH, TIMESTAMP_WINDOW, bingx_failure, bingx_operation,
    bingx_parameter_error,
)

HOSTS = {
    ("bybit", "mainnet"): "api.bybit.com",
    ("bybit", "testnet"): "api-testnet.bybit.com",
    ("bingx", "mainnet"): "open-api.bingx.com",
    ("bingx", "vst"): "open-api-vst.bingx.com",
}
DAY = 86_400_000


class VenueError(ValueError):
    """Only safe, locally constructed messages may cross the worker boundary."""


class VenueReadTransientError(VenueError):
    """The BingX adapter may re-sign and retry this read once."""


class VenueAPIError(VenueError):
    def __init__(self, venue, code, message, *, clock_error=False, invalid_timestamp=False):
        super().__init__(message)
        self.venue = venue
        self.code = code
        self.clock_error = clock_error
        # An invalid parameter alone does not establish that an order expired.
        self.invalid_timestamp = invalid_timestamp


def now_ms():
    return time.time_ns() // 1_000_000


def decimal(value, *, positive=False):
    try:
        result = Decimal(str(value))
    except (ValueError, InvalidOperation):
        raise VenueError("Invalid exchange decimal") from None
    if not result.is_finite() or (positive and result <= 0):
        raise VenueError("Invalid exchange decimal")
    return result


def flag(value):
    if value is True or value == "true":
        return True
    if value is False or value == "false":
        return False
    raise VenueError("Exchange returned an unknown permission or mode")


def identifier(value):
    if type(value) not in (str, int) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", str(value)):
        raise VenueError("Missing exchange identifier")
    return str(value)


def side(value):
    value = str(value).lower()
    if value not in ("buy", "sell"):
        raise VenueError("Unknown order side")
    return value


def rows(value):
    if not isinstance(value, list) or any(not isinstance(v, dict) for v in value):
        raise VenueError("Invalid exchange list")
    return value


def one(items):
    if len(items) != 1:
        raise VenueError("Missing or ambiguous exchange record")
    return items[0]


def windows(start, end):
    if not 0 < start <= end:
        raise VenueError("Invalid history range")
    while start <= end:
        last = min(start + 7 * DAY - 1, end)
        yield start, last
        start = last + 1


_account_connections = ContextVar("bingx_account_connections", default=None)


@contextmanager
def bingx_account_reads():
    """Reuse TLS only during one synchronous account read, including the initial clock check."""
    connections = {}
    token = _account_connections.set(connections)
    try:
        yield
    finally:
        _account_connections.reset(token)
        for conn in connections.values():
            conn.close()


def transport_failure(exc):
    if isinstance(exc, TimeoutError):
        return "transport timeout", True
    if isinstance(exc, socket.gaierror):
        return "transport DNS failure", exc.errno == socket.EAI_AGAIN
    if isinstance(exc, ssl.SSLError):
        return "transport TLS failure", isinstance(exc, (ssl.SSLEOFError, ssl.SSLZeroReturnError))
    # RemoteDisconnected is both ConnectionError and BadStatusLine.
    if isinstance(exc, ConnectionError) or getattr(exc, "errno", None) in (
        errno.EHOSTUNREACH, errno.ENETUNREACH, errno.ENETRESET,
    ):
        return "transport connection failure", True
    if isinstance(exc, http.client.HTTPException):
        return "transport HTTP protocol failure", isinstance(exc, http.client.IncompleteRead)
    return "transport unavailable", False


def request(method, host, path, headers, body, *, sample_clock=None):
    # HTTPSConnection never follows a redirect or retries an ambiguous write.
    operation = None
    if host in (HOSTS["bingx", "mainnet"], HOSTS["bingx", "vst"]):
        operation = bingx_operation(method, path)
    bingx_read = method == "GET" and operation is not None
    connections = _account_connections.get() if bingx_read else None
    conn = connections.pop(host, None) if connections is not None else None
    result = None
    try:
        if conn is None:
            conn = http.client.HTTPSConnection(host, timeout=5)
        if sample_clock is not None:
            # The exchange can only sample its clock after it receives the HTTP request.
            # DNS and the TLS handshake are outside the round trip used for its midpoint.
            if conn.sock is None:
                conn.connect()
            before = sample_clock()
        conn.request(method, path, body=body, headers=headers)
        result = conn.getresponse()
        if result.status != 200:
            status = result.status if type(result.status) is int and 100 <= result.status <= 599 else None
            legacy = f"Exchange HTTP {status}" if status is not None else "Invalid exchange response"
            error = VenueReadTransientError if bingx_read and status in (502, 503, 504) else VenueError
            raise error(bingx_failure(operation, f"HTTP {status}", legacy))
        raw = result.read(8_000_001)
        if sample_clock is not None:
            after = sample_clock()
        if len(raw) > 8_000_000:
            raise VenueError(
                bingx_failure(operation, "exchange response too large", "Exchange response too large")
            )
        # HTTPResponse.read(amt) can return a short body without raising IncompleteRead.
        if type(result.length) is int and result.length > 0:
            raise http.client.IncompleteRead(b"", result.length)
        if (
            not raw
            and method in ("PUT", "DELETE")
            and path.split("?")[0] == "/openApi/user/auth/userDataStream"
        ):
            return {}
        payload = json.loads(raw, parse_float=Decimal)
        if connections is not None and not result.will_close:
            connections[host] = conn
            conn = None
        return (payload, before, after) if sample_clock is not None else payload
    except (OSError, http.client.HTTPException) as exc:
        detail, transient = transport_failure(exc)
        error = VenueReadTransientError if bingx_read and transient else VenueError
        raise error(bingx_failure(operation, detail, "Exchange transport unavailable")) from None
    except (UnicodeError, json.JSONDecodeError):
        message = bingx_failure(operation, "invalid exchange response", "Invalid exchange response")
        raise VenueError(message) from None
    finally:
        if result is not None:
            result.close()
        if conn is not None:
            conn.close()


def digest(secret, payload):
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def unwrap(reply, venue, *, operation=None):
    code_field, payload_field = ("code", "data") if venue == "bingx" else ("retCode", "result")
    if not isinstance(reply, dict):
        raise VenueError(bingx_failure(operation, "invalid exchange response", "Invalid exchange envelope"))
    code = str(reply.get(code_field, ""))
    if code != "0":
        if not re.fullmatch(r"-?[0-9]{1,10}", code):
            legacy = f"{venue} response has a missing or malformed API status code"
            raise VenueError(bingx_failure(operation, "invalid exchange response", legacy))
        legacy = f"{venue} API code {code}"
        detail = f"API code {code}"
        if venue == "bingx" and code == "100410":
            detail = RATE_LIMIT
        if venue == "bingx" and code == "109400":
            detail = bingx_parameter_error(reply.get("msg"))
        if venue == "bingx" and code == "100421":
            detail = TIMESTAMP_MISMATCH
        if venue == "bingx" and code == "100419":
            message = str(reply.get("msg", "")).lower()
            if "ip" in message and ("whitelist" in message or "white list" in message):
                detail = legacy = IP_REFUSAL
        raise VenueAPIError(venue, code, bingx_failure(operation, detail, legacy),
                            clock_error=detail in (TIMESTAMP_MISMATCH, TIMESTAMP_WINDOW),
                            invalid_timestamp=detail == INVALID_TIMESTAMP)
    if payload_field not in reply:
        raise VenueError(bingx_failure(operation, "invalid exchange response", "Exchange result missing"))
    return reply[payload_field]


def validate_book(bids, asks, stamp, received):
    def levels(raw, descending):
        if not isinstance(raw, list):
            raise VenueError("Invalid order book")
        parsed = [(decimal(p, positive=True), decimal(q, positive=True)) for p, q in raw]
        if not parsed or any(
            (a <= b if descending else a >= b) for (a, _), (b, _) in itertools.pairwise(parsed)
        ):
            raise VenueError("Unordered or empty book")
        return parsed

    bids, asks = levels(bids, True), levels(asks, False)
    if bids[0][0] >= asks[0][0] or int(stamp) <= 0:
        raise VenueError("Crossed or undated book")
    return {"bids": bids, "asks": asks, "time": int(stamp), "receivedAt": received}


class Venue:
    def __init__(
        self,
        venue,
        environment,
        key,
        secret,
        allow_writes,
        transport=request,
        clock=now_ms,
        expected_uid=None,
    ):
        self.venue = venue
        self.host = HOSTS[venue, environment]
        self.key, self.secret = key, secret
        self.allow_writes = allow_writes
        self.transport, self.clock = transport, clock
        self.expected_uid = expected_uid
        self.source_key = None

    def identity(self, uid):
        uid = identifier(uid)
        result = hashlib.sha256(uid.encode()).hexdigest()
        if self.expected_uid and not hmac.compare_digest(self.expected_uid, result):
            raise VenueError("Exchange account identity mismatch")
        return result

    def check_clock(self, before, remote, *, after=None, operation=None):
        after = self.clock() if after is None else after
        elapsed = after - before
        offset = int(remote) - (before + after) // 2
        if not 0 <= elapsed <= 2500:
            detail = f"round trip {elapsed} ms"
        elif abs(offset) > 1000:
            detail = f"offset {offset} ms"
        else:
            return offset
        if operation:
            raise VenueReadTransientError(bingx_failure(
                operation, f"clock out of tolerance ({detail})", "Exchange clock out of tolerance",
            ))
        raise VenueError("Exchange clock out of tolerance")

    def bybit_market(self, path, params, host=None):
        data = self.transport(
            "GET", host or HOSTS["bybit", "mainnet"], "/v5/market/" + path + "?" + urlencode(params), {}, None
        )
        return unwrap(data, "bybit")

    def bybit_contract(self, symbol, host=None):
        data = self.bybit_market("instruments-info", {"category": "linear", "symbol": symbol}, host)
        row = one(rows(data["list"]))
        if (
            row["symbol"] != symbol
            or row["contractType"] != "LinearPerpetual"
            or row["quoteCoin"] != "USDT"
            or row["settleCoin"] != "USDT"
            or symbol != row["baseCoin"] + "USDT"
        ):
            raise VenueError("Instrument is not the requested linear USDT perpetual")
        return row

    def bybit_book(self, symbol, host):
        data = self.bybit_market("orderbook", {"category": "linear", "symbol": symbol, "limit": 50}, host)
        if data["s"] != symbol:
            raise VenueError("Mismatched order book")
        return validate_book(data["b"], data["a"], data["ts"], self.clock())

    @staticmethod
    def source_listing(row):
        raw_id = row.get("symbolId")
        return [int(raw_id) if raw_id not in (None, "") else None, int(row["launchTime"])]

    def signal_book(self, signal_symbol):
        return self.bybit_book(signal_symbol, HOSTS["bybit", "mainnet"])

    def check_order(self, symbol, direction, qty, price, client_id, reduce_only, time_in_force="IOC", *,
                    allow_market_entry=False, allow_fok=False):
        if not self.allow_writes:
            raise VenueError("Observe mode cannot submit or cancel orders")
        if not re.fullmatch(r"[a-z0-9]{1,36}", client_id) or not re.fullmatch(r"[A-Z0-9-]{3,40}", symbol):
            raise VenueError("Invalid order identity")
        if (
            direction not in ("buy", "sell")
            or type(reduce_only) is not bool
            or (price is None and not reduce_only and not allow_market_entry)
            or (time_in_force not in ("GTC", "IOC") and not (allow_fok and time_in_force == "FOK"))
            or (time_in_force != "IOC" and price is None)
        ):
            raise VenueError("Invalid order intent")
        decimal(qty, positive=True)
        if price is not None:
            decimal(price, positive=True)
