"""Private stream invalidates a REST reconciliation if anything changes during its read.

The venue does not offer a global event sequence. Keep native facts in the REST
ledger and buffer distinct stream changes until a full, uninterrupted read.
"""

import gzip
import hashlib
import io
import json
import logging
import re
import secrets
import threading
import time
from collections import OrderedDict
from urllib.parse import urlencode

from .bingx_diagnostics import (
    STREAM_APP_STALE, STREAM_CHANGED, STREAM_CONNECTING, STREAM_DISCONNECTED, STREAM_FAILURES, STREAM_FRAME, STREAM_IDENTITY,
    STREAM_LEASE, STREAM_STALE,
)
from .venue_http import VenueError

WS_HOSTS = {
    "open-api.bingx.com": "open-api-swap.bingx.com",
    "open-api-vst.bingx.com": "vst-open-api-ws.bingx.com",
}
LOG = logging.getLogger(__name__)
HEARTBEAT_TIMEOUT = 18
LEASE_RENEW_INTERVAL = 25 * 60


def decode_wire(raw):
    if isinstance(raw, bytes):
        if raw.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as compressed:
                raw = compressed.read(1_000_001)
        if len(raw) > 1_000_000:
            raise VenueError("Private stream message too large")
        raw = raw.decode()
    if raw == "Ping":
        return "Ping"
    if not isinstance(raw, str) or not raw or len(raw) > 1_000_000:
        raise VenueError("Invalid private stream frame")
    message = json.loads(raw)
    if not isinstance(message, dict):
        raise VenueError("Invalid private stream message")
    return message


class PrivateStream:
    def __init__(self, venue, uid):
        self.venue = venue
        self.uid = uid
        self.lock = threading.Condition()
        self.halt = threading.Event()
        self.thread = None
        self.socket = None
        self.version = 0
        self.confirmed = None
        self.connected = False
        self.seen = OrderedDict()
        self.pending = set()
        self.last_rx = None
        self.probe_answered = False
        self.last_failure = None

    def start(self):
        with self.lock:
            if self.thread is None and not self.halt.is_set():
                self.thread = threading.Thread(target=self.run, name="bingx-private-stream", daemon=True)
                self.thread.start()

    def stop(self):
        self.halt.set()
        with self.lock:
            self.connected = False
            self.version += 1
            sock = self.socket
            self.lock.notify_all()
        if sock:
            try:
                sock.shutdown()
            except Exception:  # noqa: BLE001 -- socket errors can include a private URL
                LOG.debug("BingX private socket already closed")

    def alive(self):
        return (self.connected and not self.halt.is_set() and self.last_rx is not None
                and time.monotonic() - self.last_rx < HEARTBEAT_TIMEOUT)

    def checkpoint(self, timeout=0):
        with self.lock:
            if timeout:
                self.lock.wait_for(lambda: self.alive() or self.halt.is_set(), timeout)
            return self.version if self.alive() else None

    def reconciliation_reason(self):
        with self.lock:
            if self.alive():
                return STREAM_CHANGED
            if self.connected:
                if self.last_rx is None:
                    return STREAM_CONNECTING
                return STREAM_APP_STALE if self.probe_answered else STREAM_STALE
            return self.last_failure or STREAM_CONNECTING

    def confirm(self, token):
        with self.lock:
            if not self.alive() or token != self.version:
                return False
            self.pending.clear()
            self.confirmed = token
            return True

    def current(self, token):
        with self.lock:
            return self.alive() and self.version == token == self.confirmed

    def _received(self):
        # A late frame may arrive between recv timeouts. A previous REST token
        # cannot cross that heartbeat gap even if the socket is still open.
        now = time.monotonic()
        if self.last_rx is None:
            self.lock.notify_all()
        elif self.connected and now - self.last_rx >= HEARTBEAT_TIMEOUT:
            self.version += 1
            self.lock.notify_all()
        self.last_rx = now
        self.probe_answered = False

    def handle(self, raw, sock):
        try:
            message = decode_wire(raw)
        except (ValueError, OSError, EOFError):
            raise VenueError(STREAM_FRAME) from None
        if message == "Ping":
            sock.send("Pong")
            with self.lock:
                self._received()
            return
        if message.get("e") == "listenKeyExpired" or str(message.get("code", "0")) != "0":
            raise VenueError(STREAM_LEASE)
        # Configuration heartbeats can repeat unchanged every five seconds. Keep the
        # last payload per symbol; an A→B→A sequence must invalidate twice.
        msg_type = message.get("e")
        if msg_type == "ACCOUNT_CONFIG_UPDATE":
            fields = message.get("ac")
            if not isinstance(fields, dict) or not isinstance(fields.get("s"), str):
                raise VenueError(STREAM_FRAME)
            key = ("config", fields["s"])
            fingerprint = json.dumps(fields, sort_keys=True)
        else:
            # Duplicated order notifications neither duplicate fills nor invalidate
            # an already-reconciled snapshot. Never retain raw listen keys.
            fingerprint = hashlib.sha256(json.dumps(message, sort_keys=True).encode()).digest()
            key = ("update", fingerprint)
        with self.lock:
            self._received()
            if self.seen.get(key) == fingerprint:
                return
            self.seen[key] = fingerprint
            if len(self.seen) > 4096:
                self.seen.popitem(last=False)
            if len(self.pending) >= 4096:
                raise VenueError("Private stream buffer full")
            self.pending.add(key)
            self.version += 1

    def listen_key(self, method, key=None):
        headers = self.venue.source_headers()
        headers["X-BX-APIKEY"] = self.venue.key
        path = "/openApi/user/auth/userDataStream"
        if key is not None:
            path += "?" + urlencode({"listenKey": key})
        response = self.venue.transport(method, self.venue.host, path, headers, None)
        if not isinstance(response, dict):
            raise VenueError(STREAM_LEASE)
        if "code" in response:
            if str(response["code"]) != "0":
                raise VenueError(STREAM_LEASE)
        elif response and (method != "POST" or set(response) not in ({"listenKey"}, {"data"})):
            raise VenueError(STREAM_LEASE)
        if method == "POST":
            payload = response.get("data") or response
            key = payload.get("listenKey") if isinstance(payload, dict) else None
            if not isinstance(key, str) or not re.fullmatch("[A-Za-z0-9_-]{16,256}", key):
                raise VenueError(STREAM_LEASE)
        return key

    def _renew_lease(self, sock, key, closed):
        # REST can block on DNS/TLS or a slow response; the reader must still
        # answer Ping and process account changes during renewal.
        while not closed.wait(LEASE_RENEW_INTERVAL):
            try:
                self.listen_key("PUT", key)
            except Exception:  # noqa: BLE001 -- the driver may include the private URL
                with self.lock:
                    if closed.is_set() or self.socket is not sock:
                        return
                    self.connected = False
                    self.last_failure = STREAM_LEASE
                    self.version += 1
                    self.lock.notify_all()
                try:
                    sock.shutdown()
                except Exception:  # noqa: BLE001
                    LOG.debug("BingX private socket already closed")
                return

    def _receive(self, sock, driver):
        opened = time.monotonic()
        probe = None
        while not self.halt.is_set():
            with self.lock:
                if not self.connected:
                    raise VenueError(self.last_failure or STREAM_DISCONNECTED)
                since = self.last_rx if self.last_rx is not None else opened
                age = time.monotonic() - since
                if age >= HEARTBEAT_TIMEOUT:
                    raise VenueError(STREAM_APP_STALE if self.probe_answered else STREAM_STALE)
            probe_at = HEARTBEAT_TIMEOUT / 2
            if probe is None and age >= probe_at:
                probe = secrets.token_bytes(8)
                sock.settimeout(HEARTBEAT_TIMEOUT - age)
                sock.ping(probe)
                continue  # Account for time spent writing before the next read.
            # recv() swallows control frames. Read them explicitly so that a
            # responsive WebSocket gateway cannot mask a silent account feed.
            sock.settimeout((probe_at if probe is None else HEARTBEAT_TIMEOUT) - age)
            try:
                opcode, data = sock.recv_data(control_frame=True)
            except (TimeoutError, driver.WebSocketTimeoutException):
                continue
            if opcode == driver.ABNF.OPCODE_PONG:
                if probe is not None and data == probe:
                    with self.lock:
                        self.probe_answered = True
            elif opcode == driver.ABNF.OPCODE_PING:
                continue  # websocket-client has already replied at the protocol layer.
            elif opcode in (driver.ABNF.OPCODE_TEXT, driver.ABNF.OPCODE_BINARY):
                self.handle(data, sock)
                probe = None
            elif opcode == driver.ABNF.OPCODE_CLOSE:
                raise VenueError(STREAM_DISCONNECTED)
            else:
                raise VenueError(STREAM_FRAME)

    def run(self):
        delay = 1
        while not self.halt.is_set():
            sock = key = renewer = None
            closed = threading.Event()
            failure = STREAM_DISCONNECTED
            try:
                import websocket

                # Resolve identity against the current credential before listening;
                # registry/account changes cannot attach this pool to another UID.
                failure = STREAM_IDENTITY
                if self.venue.identity(self.venue.call("account/v1/uid")["uid"]) != self.uid:
                    raise VenueError("Private stream belongs to another account")
                host = WS_HOSTS[self.venue.host]
                failure = STREAM_LEASE
                key = self.listen_key("POST")
                failure = STREAM_DISCONNECTED
                sock = websocket.create_connection(
                    "wss://" + host + "/swap-market?" + urlencode({"listenKey": key}),
                    redirect_limit=0,
                    timeout=10,
                    http_no_proxy=[host],
                    suppress_origin=True,
                    enable_multithread=True,
                )
                with self.lock:
                    self.socket = sock
                    self.connected = True
                    self.last_failure = None
                    self.last_rx = None
                    self.probe_answered = False
                    self.seen.clear()
                    self.pending.clear()
                    self.version += 1
                    self.lock.notify_all()
                renewer = threading.Thread(target=self._renew_lease, args=(sock, key, closed),
                                           name="bingx-listen-key", daemon=True)
                renewer.start()
                delay = 1
                self._receive(sock, websocket)
            except Exception as exc:  # noqa: BLE001 -- driver messages can include the session URL
                if isinstance(exc, VenueError) and str(exc) in STREAM_FAILURES:
                    failure = str(exc)
                LOG.debug("%s", failure)
            finally:
                closed.set()
                with self.lock:
                    if sock is not None and self.socket is sock and self.last_failure == STREAM_LEASE:
                        failure = STREAM_LEASE
                    self.socket = None
                    self.connected = False
                    self.last_failure = failure
                    self.version += 1
                    self.lock.notify_all()
                if sock:
                    try:
                        sock.close(timeout=1)
                    except Exception:  # noqa: BLE001 -- suppress session URL in driver errors
                        LOG.debug("BingX private socket close did not complete")
                if renewer and renewer.ident is not None:
                    renewer.join()
                if key:
                    try:
                        self.listen_key("DELETE", key)
                    except (OSError, ValueError, KeyError, TypeError):
                        LOG.debug("BingX private stream lease will expire")
            self.halt.wait(delay)
            delay = min(30, delay * 2)


_pool_lock = threading.Lock()
_pool = {}


def for_account(venue, uid):
    ident = (venue.host, uid)
    with _pool_lock:
        stream = _pool.get(ident)
        if stream and (
            stream.halt.is_set() or stream.venue.key != venue.key or stream.venue.secret != venue.secret
        ):
            stream.stop()
            stream = None
        if stream is None:
            stream = _pool[ident] = PrivateStream(venue, uid)
        return stream


def stop_account(environment, uid):
    host = "open-api.bingx.com" if environment == "mainnet" else "open-api-vst.bingx.com"
    with _pool_lock:
        stream = _pool.pop((host, uid), None)
    if stream:
        stream.stop()
