import http.client
import io
import socket
import ssl
import unittest
from unittest.mock import Mock, patch

from execution.venue_http import HOSTS, VenueError, VenueReadTransientError, bingx_account_reads, request


HOST = HOSTS["bingx", "mainnet"]
BALANCE = "/openApi/swap/v3/user/balance"
MODE = "/openApi/swap/v1/positionSide/dual"
ORDER = "/openApi/swap/v2/trade/order"


def response(body=b"{}", *, close=False, declared=None, status=200):
    length = len(body) if declared is None else declared
    headers = f"HTTP/1.1 {status} Test\r\nContent-Length: {length}\r\n"
    if close:
        headers += "Connection: close\r\n"
    sock = Mock()
    sock.makefile.return_value = io.BytesIO((headers + "\r\n").encode() + body)
    result = http.client.HTTPResponse(sock)
    result.begin()
    return result


class BingXReadTransportTests(unittest.TestCase):
    @patch("execution.venue_http.http.client.HTTPSConnection")
    def test_clock_sample_excludes_connection_setup_and_uses_existing_tls(self, connect):
        socket = connect.return_value
        socket.sock = None
        now = 0

        def handshake():
            nonlocal now
            now += 3200
            socket.sock = object()

        def receive():
            nonlocal now
            now += 240
            return response(b'{"code":0}')

        socket.connect.side_effect = handshake
        socket.getresponse.side_effect = receive
        with bingx_account_reads():
            for start in (3200, 3440):
                self.assertEqual(
                    request("GET", HOST, "/openApi/swap/v2/server/time", {}, None, sample_clock=lambda: now),
                    ({"code": 0}, start, start + 240),
                )
        socket.connect.assert_called_once()
        socket.close.assert_called_once()

    @patch("execution.venue_http.http.client.HTTPSConnection")
    def test_connection_reused_for_snapshot_only_and_writes_stay_separate(self, connect):
        read, write, next_account = Mock(), Mock(), Mock()
        connect.side_effect = [read, write, next_account]
        read.getresponse.side_effect = [response(), response()]
        write.getresponse.return_value = response()
        next_account.getresponse.return_value = response()

        with bingx_account_reads():
            request("GET", HOST, BALANCE, {}, None)
            request("POST", HOST, ORDER, {}, b"")
            request("GET", HOST, MODE, {}, None)
            read.close.assert_not_called()
            write.close.assert_called_once()
        read.close.assert_called_once()
        with bingx_account_reads():
            request("GET", HOST, BALANCE, {}, None)
        next_account.close.assert_called_once()
        self.assertEqual(connect.call_count, 3)
        self.assertEqual(read.request.call_count, 2)
        write.request.assert_called_once()

    @patch("execution.venue_http.http.client.HTTPSConnection")
    def test_stale_keepalive_and_truncated_json_drop_the_socket(self, connect):
        stale, short, fresh = Mock(), Mock(), Mock()
        connect.side_effect = [stale, short, fresh]
        stale.getresponse.side_effect = [response(), http.client.RemoteDisconnected("private")]
        # A valid JSON prefix still isn't the complete response advertised on the wire.
        short.getresponse.return_value = response(b"{}", declared=20)
        fresh.getresponse.return_value = response(close=True)
        with bingx_account_reads():
            request("GET", HOST, BALANCE, {}, None)
            with self.assertRaisesRegex(VenueReadTransientError, "transport connection failure$"):
                request("GET", HOST, MODE, {}, None)
            stale.close.assert_called_once()
            with self.assertRaisesRegex(VenueReadTransientError, "transport HTTP protocol failure$"):
                request("GET", HOST, MODE, {}, None)
            short.close.assert_called_once()
            self.assertEqual(request("GET", HOST, MODE, {}, None), {})
            fresh.close.assert_called_once()

    def test_only_recognized_bingx_get_with_recoverable_failure_is_retryable(self):
        temporary_dns = socket.gaierror(socket.EAI_AGAIN, "private")
        missing_host = socket.gaierror(socket.EAI_NONAME, "private")
        cases = [
            ("GET", HOST, BALANCE, temporary_dns, True),
            ("GET", HOST, BALANCE, missing_host, False),
            ("GET", HOST, MODE, TimeoutError(), True),
            ("GET", HOST, MODE, ssl.SSLCertVerificationError("private"), False),
            ("GET", HOST, MODE, 503, True),
            ("GET", HOST, MODE, 429, False),
            ("GET", HOST, MODE, 401, False),
            ("GET", HOST, "/unknown", ConnectionResetError(), False),
            ("GET", HOSTS["bybit", "mainnet"], BALANCE, TimeoutError(), False),
            ("POST", HOST, ORDER, ConnectionResetError(), False),
            ("DELETE", HOST, ORDER, 504, False),
            ("PUT", HOST, "/openApi/user/auth/userDataStream", TimeoutError(), False),
        ]
        for method, host, route, failure, retryable in cases:
            with self.subTest(method=method, route=route, failure=failure), patch(
                "execution.venue_http.http.client.HTTPSConnection"
            ) as connect:
                conn = connect.return_value
                if isinstance(failure, int):
                    conn.getresponse.return_value = response(status=failure)
                else:
                    conn.getresponse.side_effect = failure
                with self.assertRaises(VenueError) as caught:
                    request(method, host, route + "?signature=private", {}, None)
                self.assertIs(isinstance(caught.exception, VenueReadTransientError), retryable)
                self.assertNotIn("private", str(caught.exception))
                conn.request.assert_called_once()
                conn.close.assert_called_once()
