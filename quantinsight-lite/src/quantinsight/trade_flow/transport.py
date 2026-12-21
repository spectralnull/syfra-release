"""Bounded, explicitly opened transports shared by the public trade feeds."""
from __future__ import annotations

from collections import deque
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from email.utils import parsedate_to_datetime
from inspect import signature
import json
from math import isfinite
import time
import zlib

import requests

from .domain import Execution, Instrument, USDConversion

MAX_BODY = 2 * 1024 * 1024
MAX_EVENTS = 2048
FXLookup = Callable[[Instrument, int, int], USDConversion | None]


@dataclass(frozen=True)
class Frame:
    events: tuple[Execution, ...] = ()
    replies: tuple = ()
    heartbeat: bool = False


@dataclass(frozen=True)
class RestPage:
    events: tuple[Execution, ...]
    exhausted: bool
    received_at_ms: int


class RateLimited(requests.exceptions.RetryError):
    """Rate limit or IP ban. The coordinator decides whether the remaining budget admits a retry."""

    def __init__(self, retry_after_s: float | None, status: int = 429):
        super().__init__(f"public market data HTTP {status}, Retry-After={retry_after_s}")
        self.retry_after_s = retry_after_s
        self.status = status


def _retry_after(value: str | None, now_ms: int) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(value).timestamp() - now_ms / 1000
        except (TypeError, ValueError, OverflowError):
            return None
    return max(0.0, seconds) if isfinite(seconds) else None


def _json(payload: bytes | bytearray | str) -> object:
    def invalid(value):
        raise ValueError(f"invalid JSON number: {value}")

    return json.loads(payload, parse_float=Decimal, parse_constant=invalid)


def _connect(url, **options):
    # 12.x–13.x synchronous websockets used one-message handoff with backpressure.
    # Later versions expose max_queue and automatic periodic client pings.
    from websockets.sync.client import connect

    supported = signature(connect).parameters
    return connect(url, **{k: v for k, v in options.items() if k in supported})


def unpack_gzip(raw):
    """Limit decompressed as well as wire size. Accept exactly one complete gzip member."""
    if isinstance(raw, bytes) and raw.startswith(b"\x1f\x8b"):
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = decoder.decompress(raw, MAX_BODY + 1)
        if len(raw) > MAX_BODY or not decoder.eof or decoder.unused_data:
            raise ValueError("oversized, incomplete or concatenated trade frame")
    return unpack(raw)


def unpack(raw):
    if len(raw) > MAX_BODY:
        raise ValueError("oversized trade frame")
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    if raw.strip().lower() in ("ping", "pong"):
        return raw.strip()
    return _json(raw)


def _send(socket, message):
    socket.send(message if isinstance(message, str) else json.dumps(message, separators=(",", ":")))


class _BookStream:
    def __init__(self, adapter, book, socket):
        self.adapter, self.book, self.socket = adapter, book, socket
        self.pending = deque()
        self.keepalive_at = adapter.monotonic() + 15
        self.control_generation = 0

    def receive(self, timeout):
        deadline = self.adapter.monotonic() + timeout
        while not self.pending:
            now = self.adapter.monotonic()
            if now >= self.keepalive_at:
                request = self.adapter.keepalive(self.book)
                if request is not None:
                    _send(self.socket, request)
                self.keepalive_at = now + 15
            if deadline <= now:
                raise TimeoutError("no execution in receive window")
            raw = self.socket.recv(timeout=deadline-now)
            received = self.adapter.clock_ms()
            frame = self.adapter.decode(self.book, self.adapter.unpack(raw), received)
            if len(frame.events) > MAX_EVENTS or len(frame.replies) > 8:
                raise ValueError("public trade frame exceeds admission budget")
            for reply in frame.replies:
                _send(self.socket, reply)
            if frame.heartbeat:
                self.control_generation += 1
            self.pending.extend(frame.events)
        return self.pending.popleft()

    def heartbeat(self, timeout):
        return self.socket.ping().wait(timeout)


class PublicTradeAdapter:
    recovery_mode = "recent"
    recent_can_cover = False
    directional_enabled = True
    unpack = staticmethod(unpack)

    def __init__(self, *, session=None, ws_connect=None, clock_ms=None, monotonic=time.monotonic,
                 conversion_for: FXLookup | None = None):
        self._owns_session = session is None
        self.session = requests.Session() if session is None else session
        self.ws_connect = _connect if ws_connect is None else ws_connect
        self.clock_ms = clock_ms or (lambda: time.time_ns() // 1_000_000)
        self.monotonic = monotonic
        self.conversion_for = conversion_for

    def keepalive(self, book):
        return None

    def request_json(self, method, url, *, timeout, params=None, body=None):
        if not isfinite(timeout) or timeout <= 0:
            raise ValueError("positive finite request timeout required")
        deadline = self.monotonic() + timeout
        with self.session.request(method, url, params=params, json=body, timeout=timeout, stream=True,
                                  allow_redirects=False) as response:
            data = self._read_response(response, deadline)
        return _json(data)

    def _read_response(self, response, deadline):
        """Read a public response within the size/time budget, preserving exact numeric tokens."""
        if response.status_code in (418, 429):
            wait = _retry_after(response.headers.get("Retry-After"), self.clock_ms())
            if wait is None and response.status_code == 418:
                wait = 120.0
            raise RateLimited(wait, response.status_code)
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError(f"unexpected market-data status {response.status_code}")
        data = bytearray()
        for chunk in response.iter_content(65536):
            if self.monotonic() > deadline:
                raise TimeoutError("public market request exceeded budget")
            if len(data) + len(chunk) > MAX_BODY:
                raise ValueError("oversized market-data response")
            data.extend(chunk)
        return data

    @contextmanager
    def stream(self, book, *, open_timeout=10.0, max_queue=128):
        if not self.directional_enabled:
            raise ValueError("directional capture is disabled for this source")
        if not 0 < open_timeout < float("inf") or type(max_queue) is not int or not 1 <= max_queue <= 4096:
            raise ValueError("invalid WebSocket budget")
        deadline = self.monotonic() + open_timeout
        self.validate_instrument(book, timeout=open_timeout)
        remaining = deadline - self.monotonic()
        if remaining <= 0:
            raise TimeoutError("listing check exceeded connection deadline")
        with self.ws_connect(self.ws_url(book), open_timeout=remaining, close_timeout=min(3, remaining),
                             max_size=MAX_BODY, max_queue=max_queue, ping_interval=20, ping_timeout=10) as socket:
            for request in self.subscriptions(book):
                _send(socket, request)
            yield _BookStream(self, book, socket)

    def close(self):
        if self._owns_session:
            self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
