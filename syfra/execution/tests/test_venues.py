import gzip
import hmac
import http.client
import json
import os
import socket
import ssl
import threading
import tempfile
import unittest
from decimal import Decimal as D
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from execution.bingx_stream import HEARTBEAT_TIMEOUT, PrivateStream
from execution.bingx_diagnostics import (
    STREAM_APP_STALE, STREAM_CHANGED, STREAM_CONNECTING, STREAM_DISCONNECTED, STREAM_LEASE, STREAM_STALE,
    is_bingx_request_diagnostic,
)
from execution.bybit import BYBIT_API_MESSAGES, USDT_WALLET_UNVERIFIED, BybitEntryExpired
from execution.venue_http import VenueAPIError, VenueError, VenueReadTransientError, request, unwrap
from execution.venues import build_venue
from execution.vst_check import validate

STAMP = 1700000000000
CLIENT = "syfratest"
HUGE_ID = "208538852319689523312345"
WS_OP = SimpleNamespace(OPCODE_TEXT=1, OPCODE_BINARY=2, OPCODE_CLOSE=8, OPCODE_PING=9, OPCODE_PONG=10)


class Wire:
    def __init__(self, responses):
        self.responses = responses
        self.raw_responses = {}
        self.calls = []

    def __call__(self, method, host, path, headers, body):
        url = urlsplit(path)
        query = parse_qs(url.query)
        key = (method, url.path)
        self.calls.append((method, host, url.path, query, headers, body))
        if key in self.raw_responses:
            return self.raw_responses[key]
        if key not in self.responses:
            raise AssertionError(key)
        value = self.responses[key]
        value = value(query) if callable(value) else value
        if url.path.startswith("/openApi"):
            return {"code": 0, "data": value}
        return {"retCode": 0, "result": value}


class Adapters(unittest.TestCase):
    def test_bingx_ip_refusal_has_actionable_local_message(self):
        with self.assertRaisesRegex(VenueError, "100419: o IP de origem") as cm:
            unwrap({"code": 100419, "msg": "IP does not match the IP whitelist; private details"}, "bingx")
        self.assertNotIn("private details", str(cm.exception))
        with self.assertRaisesRegex(VenueError, "^bingx API code 100419$"):
            unwrap({"code": 100419, "msg": "different reason"}, "bingx")

    def test_bingx_account_failure_identifies_the_route_without_upstream_text_or_secrets(self):
        venue, wire = self.venue("bingx", {})
        path = "swap/v3/user/balance"
        key = ("GET", "/openApi/" + path)
        wire.raw_responses[key] = {"code": 109400, "msg": "unknown parameter; secret", "data": {"uid": 12345}}
        with self.assertRaises(VenueError) as caught:
            venue.call(path, {"private": "sensitive"})
        message = str(caught.exception)
        self.assertEqual(message, "BingX GET /openApi/swap/v3/user/balance: API code 109400 (invalid request parameters)")
        self.assertTrue(is_bingx_request_diagnostic(message))
        wire.raw_responses[key] = {"code": 100419, "msg": "IP not in whitelist; secret"}
        with self.assertRaisesRegex(VenueError, "100419: o IP de origem") as caught:
            venue.call(path)
        self.assertNotIn("secret", str(caught.exception))
        self.assertTrue(is_bingx_request_diagnostic(str(caught.exception)))

    def test_bingx_reports_specific_parameter_evidence_without_recording_raw_messages(self):
        operation = "GET /openApi/swap/v3/user/balance"
        cases = [
            (100421, "", "missing or mismatched timestamp", True),
            (109400, "Timestamp for this request is outside of the recvWindow", "outside the acceptance window", True),
            (109400, "bad timestamp", "invalid timestamp parameter", False),
            (109400, "recvWindow must be less than or equal to 5000", "invalid recvWindow parameter", False),
            (109400, "invalid parameters", "invalid request parameters", False),
        ]
        for code, upstream, public, retry_clock in cases:
            with self.subTest(code=code, upstream=upstream), self.assertRaises(VenueAPIError) as caught:
                unwrap({"code": code, "msg": upstream + "; signature=PRIVATE"}, "bingx", operation=operation)
            self.assertEqual(caught.exception.clock_error, retry_clock)
            self.assertIn(public, str(caught.exception))
            self.assertNotIn("PRIVATE", str(caught.exception))
            self.assertTrue(is_bingx_request_diagnostic(str(caught.exception)))

    def test_bingx_order_lookup_distinguishes_order_not_found_from_invalid_parameters(self):
        venue, wire = self.venue("bingx", {})
        key = ("GET", "/openApi/swap/v2/trade/order")
        wire.raw_responses[key] = {"code": 109421}
        self.assertIsNone(venue.order("SOL-USDT", CLIENT))
        wire.raw_responses[key] = {"code": 109400, "msg": "secret"}
        with self.assertRaisesRegex(VenueError, "API code 109400") as caught:
            venue.order("SOL-USDT", CLIENT)
        self.assertTrue(is_bingx_request_diagnostic(str(caught.exception)))
        self.assertEqual(len(wire.calls), 2)

    def test_bingx_pending_order_can_be_reconciled_by_acknowledged_native_id(self):
        path = "/openApi/swap/v2/trade/order"
        row = {"symbol": "TAO-USDT", "side": "BUY", "status": "PENDING", "origQty": "0.18022",
               "executedQty": "0", "orderId": int(HUGE_ID), "clientOrderId": CLIENT}
        venue, wire = self.venue("bingx", {("GET", path): {"order": row}})
        wire.raw_responses["GET", path] = {"code": 109421}
        self.assertIsNone(venue.order("TAO-USDT", CLIENT))
        del wire.raw_responses["GET", path]
        found = venue.order_by_id("TAO-USDT", HUGE_ID)
        self.assertEqual((found["status"], found["orderId"], found["clientId"]), ("open", HUGE_ID, CLIENT))
        self.assertEqual(found["filledQty"], D(0))
        query = wire.calls[-1][3]
        self.assertEqual((query["symbol"], query["orderId"]), (["TAO-USDT"], [HUGE_ID]))
        self.assertNotIn("clientOrderId", query)
        for field, value in (("symbol", "SOL-USDT"), ("orderId", "12345")):
            with self.subTest(field=field), patch.dict(row, {field: value}):
                with self.assertRaisesRegex(VenueError, "Unexpected BingX order identity"):
                    venue.order_by_id("TAO-USDT", HUGE_ID)
        wire.raw_responses["GET", path] = {"code": 109421}
        self.assertIsNone(venue.order_by_id("TAO-USDT", HUGE_ID))
        wire.raw_responses["GET", path] = {"code": 109400}
        with self.assertRaisesRegex(VenueAPIError, "109400"):
            venue.order_by_id("TAO-USDT", HUGE_ID)

    def test_bingx_cancels_only_the_requested_native_id_and_verifies_its_ack(self):
        path = "/openApi/swap/v2/trade/order"
        ack = {"symbol": "TAO-USDT", "orderID": int(HUGE_ID)}
        venue, wire = self.venue("bingx", {("DELETE", path): {"order": ack}}, True)
        venue.cancel_by_id("TAO-USDT", HUGE_ID)
        query = wire.calls[-1][3]
        self.assertEqual((query["symbol"], query["orderId"]), (["TAO-USDT"], [HUGE_ID]))
        self.assertNotIn("clientOrderId", query)
        with patch.dict(ack, {"orderID": "12345"}), self.assertRaisesRegex(VenueError, "acknowledgement"):
            venue.cancel_by_id("TAO-USDT", HUGE_ID)
        self.assertEqual(len(wire.calls), 2)
        observe, read_wire = self.venue("bingx", {})
        with self.assertRaisesRegex(VenueError, "Observe mode"):
            observe.cancel_by_id("TAO-USDT", HUGE_ID)
        self.assertFalse(read_wire.calls)

    def test_bingx_open_orders_snapshot_can_be_requested_for_one_symbol(self):
        path = "/openApi/swap/v2/trade/openOrders"
        row = {"symbol": "TAO-USDT", "side": "BUY", "status": "PENDING", "origQty": "0.18022",
               "executedQty": "0", "orderId": int(HUGE_ID), "clientOrderId": CLIENT}
        venue, wire = self.venue("bingx", {("GET", path): {"orders": [row]}})
        found, = venue.open_orders("TAO-USDT")
        self.assertEqual(wire.calls[-1][3]["symbol"], ["TAO-USDT"])
        self.assertEqual((found["clientId"], found["orderId"]), (CLIENT, HUGE_ID))
        with patch.dict(row, {"symbol": "OTHER-USDT"}), self.assertRaisesRegex(VenueError, "symbol"):
            venue.open_orders("TAO-USDT")

    def test_bingx_transport_diagnostics_hide_wire_details_and_do_not_retry_writes(self):
        cases = (
            (TimeoutError, "timeout"),
            (socket.gaierror, "DNS failure"),
            (ssl.SSLError, "TLS failure"),
            (ConnectionRefusedError, "connection failure"),
            (http.client.RemoteDisconnected, "connection failure"),
            (http.client.BadStatusLine, "HTTP protocol failure"),
            (OSError, "unavailable"),
        )
        for error, label in cases:
            with self.subTest(error=error), patch("execution.venue_http.http.client.HTTPSConnection") as cls:
                conn = cls.return_value
                conn.getresponse.side_effect = error("upstream echoed secret")
                with self.assertRaises(VenueError) as caught:
                    request("POST", "open-api.bingx.com", "/openApi/swap/v2/trade/order?signature=secret",
                            {"X-BX-APIKEY": "secret"}, b"clientOrderId=secret")
                self.assertEqual(str(caught.exception), "BingX POST /openApi/swap/v2/trade/order: transport " + label)
                self.assertTrue(is_bingx_request_diagnostic(str(caught.exception)))
                conn.request.assert_called_once()
                conn.close.assert_called_once()

    def test_unrecognized_operation_and_untrusted_response_do_not_enter_diagnostics(self):
        for method, path in (
            ("GET", "/private/secret"),
            ("GET", "/openApi/swap/v3/user/balance/secret"),
            ("secret", "/openApi/swap/v3/user/balance"),
        ):
            with self.subTest(path=path), patch("execution.venue_http.http.client.HTTPSConnection") as cls:
                cls.return_value.getresponse.side_effect = TimeoutError("secret")
                with self.assertRaisesRegex(VenueError, "^Exchange transport unavailable$"):
                    request(method, "open-api.bingx.com", path, {}, None)
        for detail in ({"code": "secret", "msg": "secret"}, {"code": 0, "secret": "value"}):
            venue, wire = self.venue("bingx", {})
            wire.raw_responses["GET", "/openApi/swap/v3/user/balance"] = detail
            with self.assertRaises(VenueError) as caught:
                venue.call("swap/v3/user/balance")
            self.assertEqual(str(caught.exception), "BingX GET /openApi/swap/v3/user/balance: invalid exchange response")

    def test_http_status_and_non_json_body_on_known_routes(self):
        for status, detail in ((503, "HTTP 503"), (200, "invalid exchange response")):
            with self.subTest(status=status), patch("execution.venue_http.http.client.HTTPSConnection") as cls:
                response = cls.return_value.getresponse.return_value
                response.status = status
                response.read.return_value = b"private bad body"
                with self.assertRaises(VenueError) as caught:
                    request("GET", "open-api.bingx.com", "/openApi/swap/v3/user/balance?signature=secret", {}, None)
                self.assertEqual(str(caught.exception), "BingX GET /openApi/swap/v3/user/balance: " + detail)
                self.assertTrue(is_bingx_request_diagnostic(str(caught.exception)))

    def venue(self, name, data, write=False, **options):
        wire = Wire(data)
        config = dict(
            venue=name,
            environment="vst" if name == "bingx" else "testnet",
            api_key_ref="SYFRA_TEST_KEY",
            secret_key_ref="SYFRA_TEST_SECRET",
            **options,
        )
        with patch.dict(os.environ, SYFRA_TEST_KEY="public", SYFRA_TEST_SECRET="test-secret"):
            return build_venue(config, allow_writes=write, transport=wire, clock=lambda: STAMP), wire

    def test_bingx_signature_exact_ids_ioc_and_reduction(self):
        response = {"order": {"orderID": HUGE_ID, "symbol": "SOL-USDT", "clientOrderId": CLIENT}}
        venue, wire = self.venue("bingx", {("POST", "/openApi/swap/v2/trade/order"): response}, True)
        self.assertEqual(venue.place("SOL-USDT", "buy", D("2.00"), D("3.10"), CLIENT, False), HUGE_ID)
        _method, host, _, query, headers, body = wire.calls[0]
        self.assertEqual(host, "open-api-vst.bingx.com")
        self.assertEqual(query, {})
        fields = parse_qs(body.decode())
        self.assertEqual(
            fields["signature"], ["9613ac3df270c3eca770ea699fa155dba9cf9d55009e5ccd077a5dca500257a6"]
        )
        self.assertNotIn("reduceOnly", fields)
        self.assertEqual(headers["X-BX-APIKEY"], "public")
        venue.place("SOL-USDT", "sell", D(2), None, CLIENT, True)
        fields = parse_qs(wire.calls[-1][-1].decode())
        self.assertEqual(
            [fields[k][0] for k in ("type", "side", "positionSide", "reduceOnly")],
            ["MARKET", "SELL", "BOTH", "true"],
        )

    def test_bybit_signature_and_observe_mode(self):
        venue, wire = self.venue(
            "bybit", {("GET", "/v5/order/realtime"): {"list": []}, ("GET", "/v5/order/history"): {"list": []}}
        )
        self.assertIsNone(venue.order("BTCUSDT", CLIENT))
        venue.call("GET", "order/history", {"category": "linear", "symbol": "BTCUSDT"})
        self.assertEqual(
            wire.calls[-1][4]["X-BAPI-SIGN"],
            "ae7139726029e191f5edcae822305eaaa8a2b415aba3cdea80d1d275812d63dd",
        )
        for name in ("bingx", "bybit"):
            venue, wire = self.venue(name, {})
            with self.assertRaises(VenueError):
                venue.place("BTCUSDT", "buy", D(1), D(10), CLIENT, False)
            with self.assertRaises(VenueError):
                venue.cancel("BTCUSDT", CLIENT)
            self.assertFalse(wire.calls)

    def test_bybit_lookup_recovers_recent_terminal_orders_by_exact_identity(self):
        for method, field, value in (("order", "orderLinkId", CLIENT), ("sweep_exit_order", "orderId", HUGE_ID)):
            for status, normalized, filled in (
                ("Cancelled", "cancelled", "0.5"), ("Rejected", "rejected", "0"), ("Deactivated", "cancelled", "0"),
            ):
                with self.subTest(method=method, status=status):
                    def history(query):
                        self.assertEqual(query["category"], ["linear"])
                        self.assertEqual(query["symbol"], ["BTCUSDT"])
                        self.assertEqual(query[field], [value])
                        if "orderStatus" not in query:
                            return {"list": []}
                        self.assertEqual(set(query["orderStatus"][0].split(",")), {"Cancelled", "Rejected", "Deactivated"})
                        if "cursor" not in query:
                            return {"list": [], "nextPageCursor": "page+2="}
                        self.assertEqual(query["cursor"], ["page+2="])
                        return {"list": [{"symbol": "BTCUSDT", "orderId": HUGE_ID, "orderLinkId": CLIENT,
                                          "side": "Sell", "qty": "2", "cumExecQty": filled, "orderStatus": status}]}

                    venue, wire = self.venue("bybit", {
                        ("GET", "/v5/order/realtime"): {"list": []}, ("GET", "/v5/order/history"): history,
                    })
                    info = getattr(venue, method)("BTCUSDT", value)
                    self.assertEqual((info["status"], info["venueStatus"], info["filledQty"]), (normalized, status, D(filled)))
                    self.assertEqual([(c[2], "orderStatus" in c[3]) for c in wire.calls], [
                        ("/v5/order/realtime", False), ("/v5/order/history", False),
                        ("/v5/order/history", True), ("/v5/order/history", True),
                    ])

    def test_bybit_does_not_apply_restricted_history_cap_to_filled_orders(self):
        filled = {"symbol": "BTCUSDT", "orderId": HUGE_ID, "orderLinkId": CLIENT, "side": "Buy",
                  "qty": "1", "cumExecQty": "1", "orderStatus": "Filled"}
        for in_realtime in (True, False):
            with self.subTest(in_realtime=in_realtime):
                venue, wire = self.venue("bybit", {
                    ("GET", "/v5/order/realtime"): {"list": [filled] if in_realtime else []},
                    ("GET", "/v5/order/history"): {"list": [filled]},
                })
                self.assertEqual(venue.order("BTCUSDT", CLIENT)["status"], "filled")
                self.assertEqual(len(wire.calls), 1 if in_realtime else 2)
                self.assertTrue(all("orderStatus" not in c[3] for c in wire.calls))

    def test_bybit_terminal_lookup_rejects_conflicting_identity(self):
        row = {"symbol": "ETHUSDT", "orderId": HUGE_ID, "orderLinkId": CLIENT, "side": "Sell", "qty": "1",
               "cumExecQty": "0", "orderStatus": "Rejected"}
        venue, _ = self.venue("bybit", {
            ("GET", "/v5/order/realtime"): {"list": []},
            ("GET", "/v5/order/history"): lambda q: {"list": [row] if "orderStatus" in q else []},
        })
        for symbol, field, value in (("BTCUSDT", "order", CLIENT), ("ETHUSDT", "order", "other-client"),
                                     ("ETHUSDT", "sweep_exit_order", "other-native")):
            with self.subTest(symbol=symbol, field=field, value=value), self.assertRaisesRegex(VenueError, "identity"):
                getattr(venue, field)(symbol, value)

    @patch("execution.venue_http.http.client.HTTPSConnection")
    def test_bybit_mainnet_clock_sample_excludes_tls_and_signs_with_checked_offset(self, connect):
        venue, _ = self.venue("bybit", {})
        venue.host, venue.transport = "api.bybit.com", request
        now = STAMP
        venue.clock = lambda: now
        conn = connect.return_value
        conn.sock = None

        def handshake():
            nonlocal now
            now += 3400
            conn.sock = object()

        def receive():
            nonlocal now
            now += 100
            response = Mock(status=200, length=0)
            remote = now - 50 + 270
            response.read.return_value = json.dumps(
                {"retCode": 0, "result": {"timeNano": str(remote * 1_000_000)}}
            ).encode()
            return response

        conn.connect.side_effect = handshake
        conn.getresponse.side_effect = receive
        venue._sync_clock()
        wire = Wire({("GET", "/v5/user/query-api"): {}})
        venue.transport = wire
        venue.call("GET", "user/query-api", {})
        self.assertEqual(wire.calls[0][4]["X-BAPI-TIMESTAMP"], str(now + 270))
        self.assertEqual(conn.request.call_args.args, ("GET", "/v5/market/time"))
        self.assertEqual(conn.request.call_args.kwargs["headers"], {})

    def test_bybit_timestamp_error_retries_only_a_signed_get_and_only_once(self):
        expired = {"retCode": 10002, "retMsg": "private upstream details"}
        clock = {"retCode": 0, "result": {"timeNano": str((STAMP + 400) * 1_000_000)}}
        venue, _ = self.venue("bybit", {}, write=True)
        for method, code, calls in (("GET", 10002, 3), ("GET", 10005, 1), ("POST", 10002, 1)):
            with self.subTest(method=method, code=code):
                venue.transport = Mock(side_effect=[{**expired, "retCode": code}, clock, expired])
                with self.assertRaises(VenueAPIError) as caught:
                    venue.call(method, "user/query-api" if method == "GET" else "order/create", {})
                self.assertEqual(str(caught.exception), BYBIT_API_MESSAGES[str(code)])
                self.assertEqual(venue.transport.call_count, calls)
                if calls == 3:
                    first, sample, retry = venue.transport.call_args_list
                    self.assertEqual(sample.args[2:], ("/v5/market/time", {}, None))
                    self.assertEqual(int(retry.args[3]["X-BAPI-TIMESTAMP"]), STAMP + 400)
                    self.assertNotEqual(first.args[3]["X-BAPI-SIGN"], retry.args[3]["X-BAPI-SIGN"])

    def test_bybit_connection_errors_use_only_the_verified_code(self):
        venue, _ = self.venue("bybit", {})
        for code in ("-2015", "33004", "10003", "10004", "10005", "10010", "10006", "10016", "999"):
            with self.subTest(code=code):
                venue.transport = Mock(return_value={"retCode": int(code), "retMsg": "private URL and account ID"})
                with self.assertRaises(VenueAPIError) as caught:
                    venue.call("GET", "user/query-api", {})
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(str(caught.exception), BYBIT_API_MESSAGES.get(code, "bybit API code " + code))
                venue.transport.assert_called_once()

    def test_manual_gtc_and_ioc_are_signed_as_confirmed_on_both_venues(self):
        response = {"order": {"orderID": HUGE_ID, "symbol": "BTC-USDT", "clientOrderId": CLIENT}}
        for name, path, symbol, ack in (
            ("bingx", "/openApi/swap/v2/trade/order", "BTC-USDT", response),
            ("bybit", "/v5/order/create", "BTCUSDT", {"orderId": HUGE_ID, "orderLinkId": CLIENT}),
        ):
            venue, wire = self.venue(name, {("POST", path): ack}, True)
            for tif in ("GTC", "IOC"):
                venue.place(symbol, "sell", D(".0016"), D(58350), CLIENT, False, time_in_force=tif)
                raw = wire.calls[-1][-1]
                if name == "bingx":
                    params = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
                else:
                    params = json.loads(raw)
                self.assertEqual(params["timeInForce"], tif)
                self.assertEqual(params["price"], "58350")
                self.assertEqual(params.get("quantity", params.get("qty")), "0.0016")
            venue.place(symbol, "buy", D(".0016"), D("58350"), CLIENT, True, time_in_force="GTC")
            raw = wire.calls[-1][-1]
            if name == "bingx":
                params = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
                self.assertEqual((params["positionSide"], params["reduceOnly"]), ("BOTH", "true"))
            else:
                params = json.loads(raw)
                self.assertEqual((params["positionIdx"], params["reduceOnly"]), (0, True))
            self.assertEqual((params["timeInForce"], params["price"]), ("GTC", "58350"))
            with self.assertRaises(VenueError):
                venue.place(symbol, "sell", D(1), None, CLIENT, True, time_in_force="GTC")
            self.assertEqual(len(wire.calls), 3)

    def test_bybit_order_one_way_and_environments(self):
        venue, wire = self.venue(
            "bybit",
            {
                ("POST", "/v5/order/create"): {"orderId": HUGE_ID, "orderLinkId": CLIENT},
                ("GET", "/v5/market/orderbook"): {
                    "s": "BTCUSDT",
                    "a": [["11", "2"]],
                    "b": [["10", "1.5"]],
                    "ts": STAMP,
                },
            },
            True,
        )
        for direction, close in [("sell", False), ("buy", True)]:
            self.assertEqual(
                venue.place("BTCUSDT", direction, D("0.02"), None if close else D(10), CLIENT, close),
                HUGE_ID,
            )
            p = json.loads(wire.calls[-1][-1])
            self.assertEqual(
                (p["side"], p["orderType"], p["reduceOnly"], p["positionIdx"]),
                (direction.title(), "Market" if close else "Limit", close, 0),
            )
        venue.signal_book("BTCUSDT")
        self.assertEqual(wire.calls[-1][1], "api.bybit.com")
        self.assertFalse(wire.calls[-1][4])

    def test_bybit_monitor_market_request_carries_the_native_slippage_guard(self):
        venue, wire = self.venue("bybit", {("POST", "/v5/order/create"): {"orderId": HUGE_ID, "orderLinkId": CLIENT}}, True)
        for side, guard in [("buy", ("Percent", D("0.02"))), ("sell", ("TickSize", 3))]:
            venue.place("BTCUSDT", side, D("0.003"), None, CLIENT, False, market_slippage=guard)
            payload = json.loads(wire.calls[-1][-1])
            self.assertEqual(payload, {
                "category": "linear", "symbol": "BTCUSDT", "orderType": "Market", "positionIdx": 0,
                "side": side.title(), "qty": "0.003", "orderLinkId": CLIENT, "reduceOnly": False,
                "slippageToleranceType": guard[0], "slippageTolerance": str(guard[1]),
            })
        with self.assertRaises(VenueError):
            venue.place("BTCUSDT", "buy", D("0.003"), None, CLIENT, False)
        self.assertEqual(len(wire.calls), 2)

    def test_bybit_monitor_create_is_only_valid_until_the_signal_deadline(self):
        venue, wire = self.venue("bybit", {("POST", "/v5/order/create"): {"orderId": HUGE_ID, "orderLinkId": CLIENT}},
                                 write=True)
        # The exchange compares the UTC deadline to its signed, corrected clock.
        venue._clock_offset_ms = 7
        venue.place("BTCUSDT", "buy", D(".01"), D("100"), CLIENT, False, entry_expires_at=STAMP+408)
        headers = wire.calls[0][4]
        self.assertEqual(int(headers["X-BAPI-TIMESTAMP"]) + int(headers["X-BAPI-RECV-WINDOW"]), STAMP+407)
        with self.assertRaisesRegex(VenueError, "expired before dispatch"):
            venue.place("BTCUSDT", "buy", D(".01"), D("100"), CLIENT, False, entry_expires_at=STAMP+7)
        self.assertEqual(len(wire.calls), 1)
        venue.place("BTCUSDT", "sell", D(".01"), None, CLIENT, True)
        self.assertEqual(wire.calls[-1][4]["X-BAPI-RECV-WINDOW"], "5000")
        wire.raw_responses[("POST", "/v5/order/create")] = {"retCode": 10002, "retMsg": "outside receive window"}
        with self.assertRaisesRegex(BybitEntryExpired, "Bybit rejected the entry outside its signed time window"):
            venue.place("BTCUSDT", "buy", D(".01"), D("100"), CLIENT, False, entry_expires_at=STAMP+408)
        self.assertEqual(len(wire.calls), 3)

    def test_bybit_monitor_top_book_uses_public_ticker_for_the_requested_environment(self):
        venue, wire = self.venue("bybit", {})
        path = "/v5/market/tickers"
        ticker = {"symbol": "WAVESUSDT", "bid1Price": "0.1507", "bid1Size": "2.6",
                  "ask1Price": "0.1508", "ask1Size": "1.4", "lastPrice": "0.1511"}
        wire.raw_responses["GET", path] = {
            "retCode": 0, "time": STAMP - 247, "result": {"category": "linear", "list": [ticker]},
        }
        for reference, host in ((False, "api-testnet.bybit.com"), (True, "api.bybit.com")):
            book = venue.monitor_top_book("WAVESUSDT", reference=reference)
            self.assertEqual(book, {
                "bids": [(D("0.1507"), D("2.6"))], "asks": [(D("0.1508"), D("1.4"))],
                "time": STAMP - 247, "receivedAt": STAMP,
            })
            self.assertEqual(wire.calls[-1], (
                "GET", host, path, {"category": ["linear"], "symbol": ["WAVESUSDT"]},
                {"Cache-Control": "no-cache"}, None,
            ))

    def test_bybit_monitor_top_book_rejects_unusable_ticker_snapshots(self):
        venue, wire = self.venue("bybit", {})
        ticker = {"symbol": "WAVESUSDT", "bid1Price": "0.1507", "bid1Size": "2",
                  "ask1Price": "0.1508", "ask1Size": "1"}
        result = {"category": "linear", "list": [ticker]}
        replies = [
            {"result": result, "time": stamp} for stamp in (None, True, str(STAMP), 0, -1)
        ] + [
            {"time": STAMP, "result": {**result, "category": "spot"}},
            {"time": STAMP, "result": {**result, "list": [ticker, ticker]}},
            {"time": STAMP, "result": {**result, "list": []}},
        ]
        for field, value in (("symbol", "BTCUSDT"), ("ask1Size", "0"), ("bid1Price", None),
                             ("ask1Price", "0.1506")):
            replies.append({"time": STAMP, "result": {**result, "list": [{**ticker, field: value}]}})
        for reply in replies:
            with self.subTest(reply=reply):
                wire.raw_responses["GET", "/v5/market/tickers"] = {"retCode": 0, **reply}
                with self.assertRaises(VenueError):
                    venue.monitor_top_book("WAVESUSDT")

    def test_bybit_chase_amends_only_price_and_reads_back_original_order_terms(self):
        path = ("POST", "/v5/order/amend")
        row = dict(orderId=HUGE_ID, orderLinkId=CLIENT, orderStatus="PartiallyFilled", symbol="BTCUSDT",
                   side="Sell", qty="2", cumExecQty=".4", price="87321.123", orderType="Limit", timeInForce="GTC")
        venue, wire = self.venue("bybit", {path: {"orderId": HUGE_ID, "orderLinkId": CLIENT},
                                           ("GET", "/v5/order/realtime"): {"list": [row]}}, True)
        for closing in (False, True):
            row["reduceOnly"] = closing
            self.assertEqual(venue.amend_price("BTCUSDT", CLIENT, HUGE_ID, D(row["price"])), HUGE_ID)
            method, host, endpoint, _, headers, body = wire.calls[-1]
            self.assertEqual((method, host, endpoint), ("POST", "api-testnet.bybit.com", "/v5/order/amend"))
            self.assertEqual(json.loads(body), {"category": "linear", "symbol": "BTCUSDT",
                                                "orderId": HUGE_ID, "price": row["price"]})
            signed = (str(STAMP) + "public5000").encode() + body
            self.assertEqual(headers["X-BAPI-SIGN"], hmac.new(b"test-secret", signed, sha256).hexdigest())
            result = venue.order("BTCUSDT", CLIENT)
            self.assertEqual((result["price"], result["quantity"], result["filledQty"], result["status"]),
                             (D(row["price"]), D(2), D(".4"), "partial"))
            self.assertEqual((result["orderType"], result["timeInForce"], result["reduceOnly"]),
                             ("Limit", "GTC", closing))
        row.update(price="0", reduceOnly="unknown")
        self.assertIsNone(venue.order_info(row)["price"])
        self.assertIsNone(venue.order_info(row)["reduceOnly"])

    def test_bybit_chase_never_retries_an_amend_or_accepts_an_ambiguous_ack(self):
        path = ("POST", "/v5/order/amend")
        venue, wire = self.venue("bybit", {path: {"orderId": "other", "orderLinkId": CLIENT}}, True)

        def amend():
            venue.amend_price("BTCUSDT", CLIENT, HUGE_ID, D(100))

        with self.assertRaisesRegex(VenueError, "identity mismatch"):
            amend()
        wire.responses[path] = {"orderId": HUGE_ID, "orderLinkId": "other"}
        with self.assertRaisesRegex(VenueError, "identity mismatch"):
            amend()
        wire.raw_responses[path] = {"retCode": 10002, "retMsg": "private exchange details"}
        with self.assertRaises(VenueAPIError) as failure:
            amend()
        self.assertNotIn("private exchange details", str(failure.exception))
        self.assertEqual(len(wire.calls), 3)
        venue.allow_writes = False
        with self.assertRaisesRegex(VenueError, "Observe"):
            amend()
        self.assertEqual(len(wire.calls), 3)

    def test_bybit_testnet_sizes_from_testnet_but_checks_mainnet_signal_listing(self):
        target = {
            "symbol": "BTCUSDT",
            "contractType": "LinearPerpetual",
            "baseCoin": "BTC",
            "quoteCoin": "USDT",
            "settleCoin": "USDT",
            "status": "Trading",
            "symbolId": "123",
            "launchTime": "500",
            "lotSizeFilter": {
                "qtyStep": "0.001",
                "minOrderQty": "0.001",
                "minNotionalValue": "2",
                "maxOrderQty": "100",
                "maxMktOrderQty": "10",
            },
            "priceFilter": {"tickSize": "0.01"},
        }
        source = {**target, "symbolId": "456", "launchTime": "700", "priceFilter": {"tickSize": "0.1"}}

        def response(method, host, path, headers, body):
            self.assertEqual(method, "GET")
            self.assertIn("/v5/market/instruments-info?", path)
            self.assertFalse(headers)
            row = {"api.bybit.com": source, "api-testnet.bybit.com": target}[host]
            return {"retCode": 0, "result": {"list": [row]}}

        venue, _ = self.venue("bybit", {})
        venue.transport = Mock(side_effect=response)
        contract = venue.instrument("BTCUSDT")
        self.assertEqual(
            (contract["sourceListing"], contract["tick"], contract["version"]),
            ([456, 700], D("0.01"), "bybit:BTCUSDT:500"),
        )
        venue.transport.reset_mock()
        self.assertEqual(venue.manual_instrument("BTCUSDT")["version"], "bybit:BTCUSDT:500")
        self.assertEqual([args.args[1] for args in venue.transport.call_args_list], ["api-testnet.bybit.com"])
        venue.host = "api.bybit.com"
        venue.transport.reset_mock()
        contract = venue.instrument("BTCUSDT")
        self.assertEqual((contract["sourceListing"], contract["tick"]), ([456, 700], D("0.1")))
        venue.transport.assert_called_once()

    def test_bybit_uta_cash_margin_and_per_symbol_mode(self):
        def positions(params):
            return (
                {"list": [{"symbol": "BTCUSDT", "positionIdx": 2, "leverage": "3"}]}
                if "symbol" in params
                else {"list": []}
            )

        data = {
            ("GET", "/v5/market/time"): {"timeNano": str(STAMP * 1_000_000)},
            ("GET", "/v5/account/info"): {"marginMode": "REGULAR_MARGIN"},
            ("GET", "/v5/user/query-api"): {
                "userID": "123",
                "readOnly": 0,
                "permissions": {"ContractTrade": ["Order"]},
            },
            ("GET", "/v5/account/wallet-balance"): {
                "list": [
                    {
                        "accountType": "UNIFIED",
                        "totalAvailableBalance": "81",
                        "coin": [
                            {
                                "coin": "USDT",
                                "walletBalance": "102",
                                "equity": "100",
                                "usdValue": "90",
                                "locked": "2",
                                "totalOrderIM": "1",
                                "totalPositionIM": "1",
                                "unrealisedPnl": "-2",
                                "cumRealisedPnl": "-7.005",
                            }
                        ],
                    }
                ]
            },
            ("GET", "/v5/position/list"): positions,
            ("GET", "/v5/account/fee-rate"): {"list": [{"symbol": "BTCUSDT", "takerFeeRate": "0.0004"}]},
            ("GET", "/v5/order/realtime"): {"list": []},
        }
        venue, wire = self.venue("bybit", data)
        snap = venue.account(["BTCUSDT"])
        self.assertEqual(snap["realizedPnl"], D("-7.005"))
        self.assertEqual(snap["walletBalance"], D("102"))
        info = data["GET", "/v5/user/query-api"]
        for flag, scopes in ((1, {"ContractTrade": ["Order"]}), (0, {}), (0, {"ContractTrade": "Order"})):
            with self.subTest(read_only=flag, scopes=scopes):
                info.update(readOnly=flag, permissions=scopes)
                self.assertFalse(venue.account([])["canTrade"])
        info.update(readOnly=0, permissions={"ContractTrade": ["Order"]})
        wallet_fixture = data["GET", "/v5/account/wallet-balance"]["list"][0]
        funded = wallet_fixture["coin"][0]
        # A segregated USDT balance can be zero even with account-level USD availability.
        wallet_fixture["coin"] = [dict(funded, equity="0", usdValue="0", totalPositionIM="0",
                                       totalOrderIM="0", locked="0", unrealisedPnl="0")]
        flat = venue.account([])
        self.assertEqual((flat["equity"], flat["available"]), (D(0), D(0)))
        self.assertIn(("GET", venue.host, "/v5/account/wallet-balance",
                       {"accountType": ["UNIFIED"], "coin": ["USDT"]}), [c[:4] for c in wire.calls])
        for wrong_coins in ([], [dict(funded, coin="USDC")], [funded, funded]):
            with self.subTest(coins=wrong_coins):
                wallet_fixture["coin"] = wrong_coins
                with self.assertRaises(VenueError) as caught:
                    venue.account([])
                self.assertEqual(str(caught.exception), USDT_WALLET_UNVERIFIED)
        wallet_fixture["coin"] = [funded]
        del data["GET", "/v5/account/wallet-balance"]["list"][0]["coin"][0]["cumRealisedPnl"]
        self.assertIsNone(venue.account(["BTCUSDT"])["realizedPnl"])
        self.assertEqual(
            (
                snap["canTrade"],
                snap["oneWay"],
                snap["equity"],
                snap["available"],
                snap["leverages"]["BTCUSDT"],
                snap["takerFee"],
            ),
            (True, False, 100, 90, 3, D(".0004")),
        )
        self.assertTrue(all(v[0] == "GET" and v[1] == "api-testnet.bybit.com" for v in wire.calls))
        native = {"symbol":"BTCUSDT","positionIdx":0,"leverage":"3","markPrice":"100","unrealisedPnl":"0",
                  "size":"1","side":"Buy","openTime":"5000","seq":874}
        data["GET","/v5/position/list"] = {"list":[native]}
        self.assertEqual(venue.account(["BTCUSDT"])["positions"][0]["positionVersion"], "open-5000")
        native["seq"] += 1
        self.assertEqual(venue.account(["BTCUSDT"])["positions"][0]["positionVersion"], "open-5000")
        native["openTime"] = 0
        self.assertEqual(venue.account(["BTCUSDT"])["positions"][0]["positionVersion"], "seq-875")
        data["GET","/v5/position/list"] = positions
        wallet = data["GET", "/v5/account/wallet-balance"]["list"][0]
        wallet["totalAvailableBalance"] = ""
        wallet["coin"][0].update(
            walletBalance="77.5",
            equity="99.2",
            totalPositionIM="11",
            totalOrderIM="9.25",
            locked="3.01",
            bonus="0.02",
        )
        with self.assertRaisesRegex(VenueError, "cross-margin"):
            venue.account(["BTCUSDT"])
        data["GET", "/v5/account/info"]["marginMode"] = "ISOLATED_MARGIN"
        self.assertEqual(venue.account(["BTCUSDT"])["available"], D("54.22"))
        data["GET", "/v5/account/info"]["marginMode"] = "PORTFOLIO_MARGIN"
        with self.assertRaisesRegex(VenueError, "isolated or cross"):
            venue.account(["BTCUSDT"])
        data["GET", "/v5/account/info"]["marginMode"] = "ISOLATED_MARGIN"
        data["GET", "/v5/position/list"] = lambda p: {
            "list": [{"symbol": "BTCUSDT", "positionIdx": 0, "leverage": ""}] if "symbol" in p else []
        }
        with self.assertRaisesRegex(VenueError, "contract leverage"):
            venue.account(["BTCUSDT"])
        data["GET", "/v5/market/time"] = {"timeNano": str((STAMP + 1001) * 1_000_000)}
        with self.assertRaisesRegex(VenueError, "clock"):
            venue.account(["BTCUSDT"])

    def test_vst_validation_route_and_host_source_key(self):
        with patch.dict(os.environ, REGISTERED_SOURCE="syfra-vst-test"):
            venue, wire = self.venue(
                "bingx",
                {("POST", "/openApi/swap/v2/trade/order/test"): {}},
                True,
                source_key_ref="REGISTERED_SOURCE",
            )
        venue.instrument = Mock(
            return_value={
                "symbol": "LINK-USDT",
                "step": D(".0001"),
                "tick": D(".1"),
                "canOpen": True,
                "minQty": D(".0001"),
                "minNotional": D(2),
            }
        )
        factory = Mock(return_value=venue)
        with self.assertRaisesRegex(VenueError, "VST"):
            validate({"venue": "bingx", "environment": "mainnet"}, "BTCUSDT", "buy", "1", "100", factory)
        factory.assert_not_called()
        config = {"venue": "bingx", "environment": "vst"}
        with self.assertRaisesRegex(VenueError, "increment"):
            validate(config, "BTCUSDT", "buy", ".00011", "100", factory)
        validate(config, "LINKUSDT", "buy", ".002", "100000", factory)
        self.assertEqual(len(wire.calls), 1)
        method, host, path, _, headers, body = wire.calls[0]
        self.assertEqual(
            (method, host, path), ("POST", "open-api-vst.bingx.com", "/openApi/swap/v2/trade/order/test")
        )
        self.assertEqual(headers["X-SOURCE-KEY"], "syfra-vst-test")
        p = parse_qs(body.decode())
        self.assertEqual((p["positionSide"], p["quantity"], p["timeInForce"]), (["BOTH"], ["0.002"], ["IOC"]))
        self.assertEqual(p["symbol"], ["LINK-USDT"])
        venue.host = "open-api.bingx.com"
        with self.assertRaisesRegex(VenueError, "VST"):
            venue.test_order("BTC-USDT", "buy", D(1), D(100), CLIENT, False)
        self.assertEqual(len(wire.calls), 1)

    def test_bingx_book_uses_local_environment_and_exchange_time(self):
        raw = {"symbol": "BTC-USDT", "asks": [["101", "3"]], "bids": [["100", "4"]], "T": STAMP}
        venue, wire = self.venue("bingx", {("GET", "/openApi/swap/v2/quote/depth"): raw})
        book = venue.book("BTC-USDT")
        self.assertEqual((book["bids"], book["asks"]), ([(100, 4)], [(101, 3)]))
        self.assertEqual(wire.calls[-1][1], "open-api-vst.bingx.com")
        self.assertNotIn("X-BX-APIKEY", wire.calls[-1][4])
        raw.pop("T")
        with self.assertRaises((ValueError, KeyError)):
            venue.book("BTC-USDT")

    def test_bingx_discovered_pair_rechecks_both_listings_and_closes_without_catalog(self):
        bybit = {
            "symbol": "AVAXUSDT",
            "contractType": "LinearPerpetual",
            "baseCoin": "AVAX",
            "quoteCoin": "USDT",
            "settleCoin": "USDT",
            "status": "Trading",
            "launchTime": 100,
            "deliveryTime": "0",
            "isPreListing": False,
            "symbolType": "",
            "priceFilter": {"tickSize": "0.1"},
            "lotSizeFilter": {"qtyStep": "0.001", "minOrderQty": "0.001", "minNotionalValue": "5"},
        }
        bingx = {
            "symbol": "AVAX-USDT",
            "asset": "AVAX",
            "currency": "USDT",
            "size": "0.01",
            "tradeMinQuantity": "0.0001",
            "tradeMinUSDT": "2",
            "quantityPrecision": 4,
            "pricePrecision": 1,
            "apiStateOpen": "true",
            "apiStateClose": "true",
            "status": 1,
            "contractId": "100",
            "launchTime": 200,
            "offTime": 0,
        }
        data = {
            ("GET", "/v5/market/instruments-info"): {"list": [bybit]},
            ("GET", "/openApi/swap/v2/quote/contracts"): [bingx],
            ("GET", "/openApi/swap/v1/tradingRules"): {"minSizeCoin": "0.0001", "minSizeUsd": "3"},
        }
        venue, wire = self.venue("bingx", data)
        with self.assertRaisesRegex(VenueError, "catalog unavailable"):
            venue.instrument("AVAXUSDT")
        self.assertEqual(wire.calls, [])
        pair = {
            "symbol": "AVAX-USDT",
            "version": "pair-v1:AVAXUSDT:100:100:200",
            "sourceListing": [None, 100],
        }
        venue.lookup_pair = Mock(return_value=pair)
        info = venue.instrument("AVAXUSDT")
        self.assertEqual(
            (info["canOpen"], info["canClose"], info["step"], info["minNotional"]),
            (True, True, D("0.0001"), 3),
        )
        self.assertEqual((info["sourceListing"], info["targetLaunchTimeMs"]), ([None, 100], 200))
        self.assertEqual(
            [call[3]["symbol"] for call in wire.calls], [["AVAXUSDT"], ["AVAX-USDT"], ["AVAX-USDT"]]
        )
        bybit["symbolId"] = 30
        with self.assertRaisesRegex(VenueError, "Bybit listing changed"):
            venue.instrument("AVAXUSDT")
        pair["sourceListing"] = [30, 100]
        with self.assertRaisesRegex(VenueError, "changed since instrument validation"):
            venue.require_current_pair("AVAXUSDT", info)
        updated = venue.instrument("AVAXUSDT")
        venue.require_current_pair("AVAXUSDT", updated)
        bingx["contractId"] = "101"
        with self.assertRaisesRegex(VenueError, "BingX listing changed"):
            venue.instrument("AVAXUSDT")
        with self.assertRaisesRegex(VenueError, "different listing"):
            venue.exit_instrument("AVAX-USDT", updated["version"])
        bingx["contractId"] = "100"
        bingx["apiStateOpen"] = "false"
        with self.assertRaises(VenueError):
            venue.instrument("AVAXUSDT")
        del data["GET", "/v5/market/instruments-info"]
        venue.lookup_pair.side_effect = VenueError("No verified cross-venue listing")
        closed = venue.exit_instrument("AVAX-USDT", updated["version"])
        self.assertEqual(
            (closed["canOpen"], closed["canClose"], closed["version"]), (False, True, updated["version"])
        )
        with self.assertRaises(VenueError):
            venue.instrument("1000AVAXUSDT")
        bingx["apiStateOpen"] = "true"
        manual = venue.manual_instrument("AVAXUSDT")
        self.assertEqual(manual["version"], "bingx-native:AVAX-USDT:100:200")
        self.assertTrue(venue.exit_instrument("AVAX-USDT", manual["version"])["canClose"])
        bingx["contractId"] = "102"
        with self.assertRaisesRegex(VenueError, "different listing"):
            venue.exit_instrument("AVAX-USDT", manual["version"])
        bingx["asset"] = "OTHER"
        with self.assertRaises(VenueError):
            venue.exit_instrument("AVAX-USDT", info["version"])

    @staticmethod
    def bingx_account_data():
        return {
            ("GET", "/openApi/swap/v2/server/time"): {"serverTime": STAMP},
            ("GET", "/openApi/account/v1/uid"): {"uid": "12345"},
            ("GET", "/openApi/v1/account/apiPermissions"): {"enableFutures": "false"},
            ("GET", "/openApi/swap/v3/user/balance"): [
                {
                    "asset": "USDT",
                    "equity": "451.000001",
                    "balance": "450.000001",
                    "availableMargin": "340",
                    "unrealizedProfit": "1",
                    "realisedProfit": "-1",
                }
            ],
            ("GET", "/openApi/swap/v1/positionSide/dual"): {"dualSidePosition": "false"},
            ("GET", "/openApi/swap/v2/user/commissionRate"): {
                "commission": {"takerCommissionRate": "0.0005"}
            },
            ("GET", "/openApi/swap/v2/user/positions"): [
                {
                    "symbol": "SOL-USDT",
                    "currency": "USDT",
                    "positionSide": "SHORT",
                    "positionAmt": "1",
                    "leverage": 2,
                    "unrealizedProfit": "-1",
                }
            ],
            ("GET", "/openApi/swap/v2/quote/premiumIndex"): {"symbol": "SOL-USDT", "markPrice": "87"},
            ("GET", "/openApi/swap/v2/trade/leverage"): {
                "longLeverage": 2, "shortLeverage": 3, "maxLongLeverage": 75, "maxShortLeverage": 50,
            },
            ("GET", "/openApi/swap/v2/trade/openOrders"): {"orders": []},
        }

    def test_bingx_account_signs_with_measured_clock_and_only_documented_fields(self):
        data = self.bingx_account_data()
        data["GET", "/openApi/swap/v2/server/time"] = {"serverTime": str(STAMP - 610)}
        data["GET", "/openApi/swap/v2/user/positions"].append({"currency": "USDC"})
        venue, wire = self.venue("bingx", data)
        snapshot = venue.account([])
        self.assertEqual([p["symbol"] for p in snapshot["positions"]], ["SOL-USDT"])
        totals = ("/openApi/swap/v3/user/balance", "/openApi/swap/v2/user/commissionRate")
        signed = {path: query for _, _, path, query, _, _ in wire.calls if "signature" in query}
        for path in totals:
            expected = f"timestamp={STAMP - 610}"
            self.assertEqual(signed[path], {
                "timestamp": [str(STAMP - 610)],
                "signature": [hmac.new(b"test-secret", expected.encode(), sha256).hexdigest()],
            })
        self.assertEqual(set(signed["/openApi/swap/v2/user/positions"]), {"timestamp", "signature", "recvWindow"})
        self.assertEqual(venue.clock(), STAMP)
        del data["GET", "/openApi/swap/v2/user/positions"][0]["currency"]
        with self.assertRaisesRegex(VenueError, "positions: invalid exchange response"):
            venue.account([])

    def test_account_exposure_and_settings_overlap_on_separate_reused_connections(self):
        data = self.bingx_account_data()
        venue, _ = self.venue("bingx", data)
        venue.transport = request
        concurrent_reads = threading.Barrier(2, timeout=3)
        connections = []

        def connect(host, timeout):
            socket = Mock()
            owner = threading.get_ident()
            paths = []
            connections.append((socket, paths))

            def send(method, path, body, headers):
                self.assertEqual(threading.get_ident(), owner)
                self.assertEqual(method, "GET")
                path = urlsplit(path).path
                paths.append(path)
                if path in ("/openApi/swap/v3/user/balance", "/openApi/v1/account/apiPermissions"):
                    concurrent_reads.wait()
                payload = json.dumps({"code": 0, "data": data[method, path]}).encode()
                socket.getresponse.return_value = SimpleNamespace(
                    status=200, length=0, will_close=False, read=lambda _: payload, close=lambda: None,
                )

            socket.request.side_effect = send
            return socket

        with patch("execution.venue_http.http.client.HTTPSConnection", side_effect=connect):
            snap = venue.account(["SOL-USDT"])
        self.assertEqual((snap["available"], snap["leverages"]["SOL-USDT"]["short"]), (340, 3))
        self.assertEqual(len(connections), 2)
        exposure, settings = [paths for _, paths in connections]
        self.assertEqual(exposure[:3], ["/openApi/swap/v2/server/time", "/openApi/account/v1/uid",
                                        "/openApi/swap/v3/user/balance"])
        self.assertEqual(exposure[-1], "/openApi/swap/v2/trade/openOrders")
        self.assertEqual(settings[0], "/openApi/v1/account/apiPermissions")
        self.assertEqual(settings[-1], "/openApi/swap/v2/trade/leverage")
        for socket, _ in connections:
            socket.close.assert_called_once()

    def test_bingx_snapshot_reports_the_exact_route_for_malformed_successful_responses(self):
        for route, payload in (
            ("account/v1/uid", {"private-field": "SENSITIVE"}),
            ("v1/account/apiPermissions", {"permissions": "SENSITIVE"}),
            ("swap/v3/user/balance", [{"asset": "USDT", "equity": "9"}]),
            ("swap/v1/positionSide/dual", {"dualSidePosition": []}),
            ("swap/v2/user/commissionRate", {"commission": None}),
            ("swap/v2/user/positions", [{"currency": "USDT", "positionAmt": 1}]),
            ("swap/v2/trade/leverage", {"longLeverage": "SENSITIVE", "shortLeverage": 1}),
            ("swap/v2/trade/leverage", {"symbol": "OTHER-USDT", "longLeverage": 1, "shortLeverage": 1}),
            ("swap/v2/trade/openOrders", {"orders": [{"symbol": {}}]}),
        ):
            with self.subTest(route=route):
                data = self.bingx_account_data()
                data["GET", "/openApi/" + route] = payload
                venue, wire = self.venue("bingx", data)
                with self.assertRaises(VenueError) as error:
                    venue.account(["SOL-USDT"])
                self.assertEqual(str(error.exception), "BingX GET /openApi/" + route + ": invalid exchange response")
                self.assertTrue(is_bingx_request_diagnostic(str(error.exception)))
                self.assertTrue(all(c[0] == "GET" for c in wire.calls))

    def test_bingx_reconciliation_retries_disconnects_with_fresh_signatures_once(self):
        venue, wire = self.venue("bingx", {})
        now = STAMP
        venue.clock = lambda: now

        def recover(query):
            nonlocal now
            now += 300
            if len(wire.calls) == 1:
                raise VenueReadTransientError("transport connection failure")
            return {"dualSidePosition": False}

        wire.responses["GET", "/openApi/swap/v1/positionSide/dual"] = recover
        self.assertEqual(venue.call("swap/v1/positionSide/dual"), {"dualSidePosition": False})
        self.assertEqual([c[3]["timestamp"] for c in wire.calls], [[str(STAMP)], [str(STAMP + 300)]])
        self.assertNotEqual(wire.calls[0][3]["signature"], wire.calls[1][3]["signature"])

        venue.transport = Mock(side_effect=VenueReadTransientError("transport connection failure"))
        with self.assertRaises(VenueReadTransientError):
            venue.call("v1/account/apiPermissions")
        self.assertEqual(venue.transport.call_count, 2)

    def test_bingx_recalibrates_only_after_a_confirmed_clock_error_on_reads(self):
        venue, _ = self.venue("bingx", {}, write=True)
        skew = {"code": 100421, "msg": "timestamp mismatch"}
        balance = "swap/v3/user/balance"
        venue.transport = Mock(side_effect=[
            skew,
            {"code": 0, "data": {"serverTime": STAMP + 200}},
            {"code": 0, "data": []},
        ])
        self.assertEqual(venue.call(balance), [])
        paths = [urlsplit(c.args[2]) for c in venue.transport.call_args_list]
        self.assertEqual([p.path for p in paths], [
            "/openApi/" + balance, "/openApi/swap/v2/server/time", "/openApi/" + balance,
        ])
        self.assertEqual([parse_qs(paths[i].query)["timestamp"][0] for i in (0, 2)], [str(STAMP), str(STAMP + 200)])
        self.assertNotIn("X-BX-APIKEY", venue.transport.call_args_list[1].args[3])

        for method, response in (
            ("GET", {"code": 109400, "msg": "unclassified parameters"}),
            ("POST", skew), ("DELETE", skew),
        ):
            with self.subTest(method=method):
                venue.transport = Mock(return_value=response)
                with self.assertRaises(VenueError):
                    venue.call(balance if method == "GET" else "swap/v2/trade/order", method=method)
                venue.transport.assert_called_once()

        bad_clock = {"code": 0, "data": {"serverTime": STAMP + 4000}}
        venue.transport = Mock(side_effect=[skew, bad_clock, bad_clock])
        with self.assertRaisesRegex(VenueError, r"clock out of tolerance \(offset 4000 ms\)") as caught:
            venue.call(balance)
        self.assertTrue(is_bingx_request_diagnostic(str(caught.exception)))
        self.assertEqual([urlsplit(c.args[2]).path for c in venue.transport.call_args_list],
                         ["/openApi/" + balance] + ["/openApi/swap/v2/server/time"] * 2)

    def test_bingx_retries_one_uncertain_clock_sample_before_signed_account_reads(self):
        venue, wire = self.venue("bingx", self.bingx_account_data())
        ticks = iter([STAMP, STAMP + 2800, STAMP + 2900, STAMP + 3100])
        venue.clock = lambda: next(ticks, STAMP + 3100)
        samples = iter([STAMP + 2500, STAMP + 2800])
        path = "/openApi/swap/v2/server/time"
        wire.responses["GET", path] = lambda _: {"serverTime": next(samples)}
        venue.account([])
        self.assertEqual([c[2] for c in wire.calls[:2]], [path, path])
        self.assertEqual(wire.calls[2][3]["timestamp"], [str(STAMP + 2900)])

    def test_bingx_rejects_two_slow_clock_reads_without_signing_or_updating_offset(self):
        venue, wire = self.venue("bingx", self.bingx_account_data())
        ticks = iter([STAMP, STAMP + 2501, STAMP + 3000, STAMP + 5700])
        venue.clock = lambda: next(ticks)
        with self.assertRaisesRegex(VenueError, r"round trip 2700 ms") as caught:
            venue.account([])
        self.assertTrue(is_bingx_request_diagnostic(str(caught.exception)))
        self.assertFalse(is_bingx_request_diagnostic(str(caught.exception) + "?private"))
        self.assertEqual([c[2] for c in wire.calls], ["/openApi/swap/v2/server/time"] * 2)
        self.assertEqual(venue._clock_offset_ms, 0)

    def test_bingx_account_details_mode_permissions_and_fingerprint(self):
        venue, _ = self.venue("bingx", self.bingx_account_data())
        account = venue.account(["SOL-USDT"])
        self.assertEqual(
            (account["oneWay"], account["canTrade"], account["available"], account["leverages"]["SOL-USDT"]),
            (True, False, 340, {"long": 2, "short": 3}),
        )
        self.assertEqual(account["accountId"], sha256(b"12345").hexdigest())
        self.assertEqual(account["positions"][0]["side"], "short")
        self.assertEqual(account["positions"][0]["markPrice"], 87)
        venue.expected_uid = sha256(b"67890").hexdigest()
        with self.assertRaises(VenueError):
            venue.account([])

    def test_bingx_missing_direction_does_not_inherit_the_opposite_value_or_contract_maximum(self):
        for current in (None, "", 0, "0.1"):
            with self.subTest(current=current):
                data = self.bingx_account_data()
                data["GET", "/openApi/swap/v2/trade/leverage"] = {
                    "longLeverage": 1, "shortLeverage": current, "maxShortLeverage": 50,
                }
                venue, wire = self.venue("bingx", data)
                self.assertEqual(venue.account(["SOL-USDT"])["leverages"]["SOL-USDT"], {"long": 1})
                self.assertTrue(all(method == "GET" for method, *_ in wire.calls))

    def test_bingx_preflight_reads_flat_permission_codes_and_realized_profit(self):
        data = self.bingx_account_data()
        balance = data["GET", "/openApi/swap/v3/user/balance"][0]
        del balance["realisedProfit"]
        balance["realizedProfit"] = "-1.25"
        venue, wire = self.venue("bingx", data)
        for codes, can_trade in (([1], False), ([1, 3], True), ([13], False)):
            with self.subTest(codes=codes):
                wire.raw_responses["GET", "/openApi/v1/account/apiPermissions"] = {"permissions": codes}
                account = venue.account([])
                self.assertIs(account["canTrade"], can_trade)
                self.assertEqual(account["realizedPnl"], D("-1.25"))
                self.assertEqual(account["walletBalance"], D("450.000001"))
        self.assertTrue(all(call[0] == "GET" for call in wire.calls))

    def test_permission_rate_limit_rechecks_the_signed_get_once_and_keeps_denied_permission(self):
        venue, wire = self.venue("bingx", self.bingx_account_data())
        key = ("GET", "/openApi/v1/account/apiPermissions")
        wire.raw_responses[key] = {"code": 100410, "msg": "untrusted request details"}
        def after_pause(_):
            wire.raw_responses[key] = {"permissions": [2]}
        with patch("execution.bingx.time.sleep", side_effect=after_pause) as pause:
            self.assertFalse(venue.account([])["canTrade"])
        pause.assert_called_once_with(1)
        self.assertEqual(sum((c[0], c[2]) == key for c in wire.calls), 2)
        self.assertTrue(all(c[0] == "GET" for c in wire.calls))

        wire.calls.clear()
        wire.raw_responses[key] = {"code": 100410}
        with patch("execution.bingx.time.sleep") as pause, self.assertRaises(VenueAPIError) as error:
            venue.account([])
        pause.assert_called_once_with(1)
        self.assertTrue(is_bingx_request_diagnostic(str(error.exception)))
        self.assertIn("request rate limit exceeded", str(error.exception))
        self.assertEqual(sum((c[0], c[2]) == key for c in wire.calls), 2)

    def test_permission_reads_from_separate_adapters_share_the_same_uid_quota(self):
        with tempfile.TemporaryDirectory() as directory:
            first, _ = self.venue("bingx", self.bingx_account_data())
            second, wire = self.venue("bingx", self.bingx_account_data())
            first.permission_state_dir = second.permission_state_dir = directory
            wire.raw_responses["GET", "/openApi/v1/account/apiPermissions"] = {"permissions": [3]}
            with patch("execution.bingx_permissions.time.monotonic_ns", return_value=10_000_000_000), \
                    patch("execution.bingx_permissions.time.sleep") as wait:
                self.assertFalse(first.account([])["canTrade"])
                self.assertTrue(second.account([])["canTrade"])
                wait.assert_called_once_with(0.55)

    def test_bingx_income_paces_transfers_and_funding_per_uid_and_defers_without_sleeping(self):
        from execution.bingx_permissions import IncomeDeferred
        uid = ("GET", "/openApi/account/v1/uid")
        route = ("GET", "/openApi/swap/v2/user/income")
        with tempfile.TemporaryDirectory() as directory:
            reader, left = self.venue("bingx", {uid: {"uid": 123}, route: []})
            history, right = self.venue("bingx", {uid: {"uid": 123}, route: []})
            other, _ = self.venue("bingx", {uid: {"uid": 456}, route: []})
            for client in (reader, history, other):
                client.permission_state_dir = directory
                client.capital_identity()
            with patch("execution.bingx_permissions.time.monotonic_ns", return_value=10_000_000_000) as tick, \
                    patch("execution.bingx_permissions.time.sleep") as wait:
                self.assertEqual(history.capital_page("futures", STAMP-100, STAMP, 100), [])
                left.raw_responses[route] = {"code": 100410}
                with self.assertRaises(VenueAPIError):
                    reader.funding("BTC-USDT", STAMP-100, STAMP)
                wait.assert_called_once_with(0.26)
                self.assertEqual(other.funding("BTC-USDT", STAMP-100, STAMP), [])
                tick.return_value += 4_999_999_999
                with self.assertRaises(IncomeDeferred):
                    history.capital_page("futures", STAMP-100, STAMP, 100)
                self.assertEqual(len(right.calls), 2)
                tick.return_value += 1
                self.assertEqual(history.funding("BTC-USDT", STAMP-100, STAMP), [])
                wait.assert_called_once_with(0.26)
            self.assertTrue(all(row[0] == "GET" for row in left.calls + right.calls))

    def test_bingx_preflight_refuses_malformed_or_unsuccessful_permissions(self):
        venue, wire = self.venue("bingx", self.bingx_account_data())
        route = ("GET", "/openApi/v1/account/apiPermissions")
        for response in (
            {"permissions": "13"},
            {},
            {"code": 0, "data": {}},
            {"code": 0, "data": {"permissions": "13"}},
        ):
            with self.subTest(response=response):
                wire.raw_responses[route] = response
                with self.assertRaises(VenueError):
                    venue.account([])
        wire.raw_responses[route] = {"code": 100001, "permissions": [3], "msg": "private detail"}
        with self.assertRaisesRegex(VenueError, "100001") as cm:
            venue.account([])
        self.assertNotIn("private detail", str(cm.exception))
        wire.raw_responses["GET", "/openApi/account/v1/uid"] = {"uid": "12345", "permissions": [3]}
        wire.raw_responses[route] = {"code": 0, "data": {"enableFutures": "true"}}
        with self.assertRaises(VenueError):
            venue.account([])

    def test_bingx_empty_fill_history_and_malformed_pages(self):
        key = ("GET", "/openApi/swap/v2/trade/fillHistory")
        venue, wire = self.venue("bingx", {})
        for key_name in ("fill_history_orders", "fill_orders"):
            for page in ({key_name: [], "total": 0}, {key_name: [], "total": "0"}, {key_name: []}):
                with self.subTest(page=page):
                    wire.responses[key] = page
                    self.assertEqual(venue.fills("BTC-USDT", STAMP - 1000, STAMP), [])
            for bad in ({key_name: None}, {key_name: None, "total": 0}, {key_name: {}, "total": 0},
                        {key_name: [], "total": False}, {key_name: ["bad"], "total": 1},
                        {key_name: [{}], "total": 0}, {}):
                with self.subTest(page=bad):
                    wire.responses[key] = bad
                    with self.assertRaisesRegex(VenueError, "GET /openApi/swap/v2/trade/fillHistory: invalid exchange response"):
                        venue.fills("BTC-USDT", STAMP - 1000, STAMP)
        wire.responses[key] = {"fill_history_orders": [], "total": 1}
        with self.assertRaisesRegex(VenueError, "Incomplete BingX fill page"):
            venue.fills("BTC-USDT", STAMP - 1000, STAMP)

    def test_bingx_fill_history_retries_one_parameter_rejection(self):
        key = ("GET", "/openApi/swap/v2/trade/fillHistory")
        success = {"code": 0, "data": {"fill_history_orders": [], "total": 0}}
        rejected = {"code": 109400, "msg": "invalid request parameters"}
        for second in (success, rejected):
            with self.subTest(second=second):
                venue, wire = self.venue("bingx", {})

                def read(*args):
                    wire.raw_responses[key] = rejected if not wire.calls else second
                    return wire(*args)

                with (patch.object(venue, "transport", side_effect=read),
                      patch.object(venue, "clock", side_effect=iter((STAMP, STAMP, STAMP + 250))),
                      patch("execution.bingx.time.sleep")):
                    if second is rejected:
                        with self.assertRaisesRegex(VenueAPIError, "109400"):
                            venue.fills("BTC-USDT", STAMP - 1000, STAMP)
                    else:
                        self.assertEqual(venue.fills("BTC-USDT", STAMP - 1000, STAMP), [])
                first, second_call = [call[3] for call in wire.calls]
                self.assertEqual(first["pageIndex"], second_call["pageIndex"])
                self.assertEqual((first["startTs"], first["endTs"]), (second_call["startTs"], second_call["endTs"]))
                self.assertNotEqual(first["timestamp"], second_call["timestamp"])
                self.assertNotEqual(first["signature"], second_call["signature"])

    def test_bingx_invalid_timestamp_resigns_the_same_income_window_once(self):
        venue, _ = self.venue("bingx", {})
        venue.transport = Mock(side_effect=[
            {"code": 109400, "msg": "Invalid timestamp parameter; signature=PRIVATE"},
            {"code": 0, "data": {"serverTime": STAMP - 123}},
            {"code": 0, "data": [{"symbol": "ETH-USDT", "asset": "USDT", "incomeType": "FUNDING_FEE",
                                 "tranId": "42", "time": STAMP - 500, "income": "-0.025"}]},
        ])
        result = venue.funding("ETH-USDT", STAMP - 1000, STAMP)
        self.assertEqual([(r["id"], r["amount"]) for r in result], [("42", D("-0.025"))])
        first, sample, retry = [c.args for c in venue.transport.call_args_list]
        self.assertEqual(sample[0:3:2], ("GET", "/openApi/swap/v2/server/time"))
        self.assertNotIn("X-BX-APIKEY", sample[3])
        for call, offset in ((first, 0), (retry, -123)):
            method, _, url, _, body = call
            self.assertEqual((method, urlsplit(url).path, body), ("GET", "/openApi/swap/v2/user/income", None))
            query, signature = urlsplit(url).query.split("&signature=")
            self.assertEqual(signature, hmac.new(b"test-secret", query.encode(), sha256).hexdigest())
            self.assertEqual(parse_qs(query), {"symbol": ["ETH-USDT"], "incomeType": ["FUNDING_FEE"],
                "startTime": [str(STAMP - 1000)], "endTime": [str(STAMP)], "limit": ["1000"],
                "timestamp": [str(STAMP + offset)], "recvWindow": ["5000"]})

    def test_bingx_invalid_timestamp_read_recovery_is_bounded_and_fails_closed(self):
        venue, _ = self.venue("bingx", {})
        bad = {"code": "109400", "msg": "timestamp is invalid, signature=PRIVATE"}
        clock = {"code": 0, "data": {"serverTime": STAMP}}
        for replies, expected in (
            ([bad, clock, bad], "invalid timestamp parameter"),
            ([bad, {"code": 0, "data": {}}], "invalid exchange response"),
            ([{"code": 109400, "msg": "invalid parameters"}], "invalid request parameters"),
            ([{"code": 109400, "msg": "invalid recvWindow"}], "invalid recvWindow parameter"),
        ):
            with self.subTest(expected=expected):
                venue.transport = Mock(side_effect=replies)
                with self.assertRaisesRegex(VenueError, expected) as caught:
                    venue.funding("BTC-USDT", STAMP - 1000, STAMP)
                self.assertNotIn("PRIVATE", str(caught.exception))
                self.assertTrue(is_bingx_request_diagnostic(str(caught.exception)))
                self.assertEqual(venue.transport.call_count, len(replies))

    def test_bingx_invalid_timestamp_does_not_replay_or_reclassify_writes(self):
        venue, _ = self.venue("bingx", {}, write=True)
        for kwargs in ({"method": "POST", "entry_expires_at": STAMP + 1000}, {"method": "POST"},
                       {"method": "DELETE"}, {"method": "GET", "public": True}):
            with self.subTest(kwargs=kwargs):
                venue.transport = Mock(return_value={"code": 109400, "msg": "bad timestamp"})
                with self.assertRaises(VenueAPIError) as caught:
                    venue.call("swap/v2/trade/order", **kwargs)
                self.assertFalse(caught.exception.clock_error)
                venue.transport.assert_called_once()

    def test_bingx_empty_funding_interval_requires_a_successful_income_response(self):
        route = ("GET", "/openApi/swap/v2/user/income")
        venue, wire = self.venue("bingx", {route: None})
        self.assertEqual(venue.funding("BTC-USDT", STAMP - 1000, STAMP), [])
        self.assertEqual(wire.calls[-1][3]["incomeType"], ["FUNDING_FEE"])
        for reply in ({"code": 109400, "data": None}, {"code": 0}, {"data": None},
                      {"code": 0, "data": {}}, {"code": 0, "data": [None]}):
            with self.subTest(reply=reply):
                wire.raw_responses[route] = reply
                with self.assertRaisesRegex(VenueError, "GET /openApi/swap/v2/user/income:"):
                    venue.funding("BTC-USDT", STAMP - 1000, STAMP)

    def test_realized_fills_and_funding_from_separate_native_ids(self):
        row = {
            "tradeId": HUGE_ID,
            "orderId": "9007199254740999",
            "side": "SELL",
            "price": "100",
            "qty": "0.045",
            "commission": "-0.001",
            "realisedPNL": "2",
            "symbol": "ETH-USDT",
            "commissionAsset": "USDT",
            "filledTime": "2023-11-15T06:13:20.000+08:00",
        }

        def page(query):
            self.assertNotIn("lastFillId", query)
            i = int(query["pageIndex"][0])
            return {
                "fill_history_orders": [
                    dict(row, tradeId=str(i * 1000 + n)) for n in range(100 if i == 1 else 1)
                ],
                "total": 101,
            }

        venue, _ = self.venue(
            "bingx",
            {
                ("GET", "/openApi/swap/v2/trade/fillHistory"): page,
                ("GET", "/openApi/swap/v2/user/income"): [
                    {
                        "symbol": "ETH-USDT",
                        "asset": "USDT",
                        "tranId": "fund-1",
                        "incomeType": "FUNDING_FEE",
                        "income": "-0.025",
                        "time": STAMP,
                    }
                ],
            },
        )
        result = venue.fills("ETH-USDT", STAMP - 1000, STAMP)
        self.assertEqual(
            (len(result), result[0]["fee"], result[0]["pnl"], result[0]["orderId"]),
            (101, D("0.001"), 2, "9007199254740999"),
        )
        self.assertEqual(venue.funding("ETH-USDT", STAMP - 1000, STAMP)[0]["amount"], D("-0.025"))

        def journal(q):
            return {
                "list": [
                    {
                        "tradeId": HUGE_ID,
                        "id": "fund",
                        "orderId": "order",
                        "side": "Buy",
                        "tradePrice": "2",
                        "qty": "8",
                        "fee": "0.1",
                        "cashFlow": "1.3",
                        "currency": "USDT",
                        "funding": "-0.22",
                        "symbol": "BTCUSDT",
                        "transactionTime": STAMP,
                        "type": q["type"][0],
                    }
                ]
            }

        bybit, _ = self.venue("bybit", {("GET", "/v5/account/transaction-log"): journal})
        self.assertEqual(bybit.fills("BTCUSDT", STAMP - 10, STAMP)[0]["id"], HUGE_ID)
        self.assertEqual(bybit.funding("BTCUSDT", STAMP - 10, STAMP)[0]["amount"], D("-0.22"))

    def test_transport_refuses_redirect_and_error_does_not_leak_signed_query(self):
        with patch("http.client.HTTPSConnection") as cls:
            res = cls.return_value.getresponse.return_value
            res.status = 302
            with self.assertRaisesRegex(VenueError, "^Exchange HTTP 302$"):
                request(
                    "GET",
                    "open-api.bingx.com",
                    "/private?signature=should-not-appear",
                    {"X-BX-APIKEY": "secret"},
                    None,
                )
            self.assertEqual(cls.call_count, 1)
            cls.return_value.close.assert_called_once()

    def test_stream_buffers_order_changes_until_fresh_rest_read(self):
        venue, _ = self.venue("bingx", {})
        s = PrivateStream(venue, "uid")
        sock = Mock()
        s.connected = True
        s.handle(gzip.compress(b"Ping"), sock)
        sock.send.assert_called_once_with("Pong")
        stable = s.checkpoint()
        self.assertTrue(s.confirm(stable))
        update = {"e": "TRADE_UPDATE", "o": {"i": HUGE_ID, "X": "PARTIALLY_FILLED", "z": "0.025"}}
        s.handle(gzip.compress(json.dumps(update).encode()), sock)
        self.assertFalse(s.current(stable))
        fresh = s.checkpoint()
        s.handle(json.dumps(update), sock)
        self.assertTrue(s.confirm(fresh))
        self.assertTrue(s.current(fresh))
        with self.assertRaises(VenueError):
            s.handle('{"e":"listenKeyExpired"}', sock)
        s.stop()
        self.assertIsNone(s.checkpoint())

    def test_late_ping_cannot_revalidate_the_rest_checkpoint_across_a_heartbeat_gap(self):
        venue, _ = self.venue("bingx", {})
        stream = PrivateStream(venue, "uid")
        self.assertEqual(stream.reconciliation_reason(), STREAM_CONNECTING)
        with patch("execution.bingx_stream.time.monotonic", return_value=20.0) as tick:
            stream.connected = True
            stream.last_rx = 20.0
            token = stream.checkpoint()
            self.assertTrue(stream.confirm(token))
            tick.return_value = 39.0
            stream.handle("Ping", Mock())
            self.assertFalse(stream.confirm(token))
            self.assertFalse(stream.current(token))
            self.assertEqual(stream.reconciliation_reason(), STREAM_CHANGED)
            self.assertTrue(stream.confirm(stream.checkpoint()))

    def test_stream_records_the_failed_stage_without_keeping_session_or_driver_secrets(self):
        for lease in (False, True):
            with self.subTest(lease=lease):
                venue, _ = self.venue("bingx", {("GET", "/openApi/account/v1/uid"): {"uid": "123"}})
                stream = PrivateStream(venue, sha256(b"123").hexdigest())
                def close_test(_):
                    stream.halt.set()
                driver = SimpleNamespace(create_connection=Mock(side_effect=OSError("SENSITIVE URL")))
                with (patch.dict("sys.modules", websocket=driver), patch.object(stream.halt, "wait", close_test),
                      patch.object(stream, "listen_key", side_effect=ValueError("SENSITIVE") if lease else None,
                                   return_value="localkey")):
                    stream.run()
                self.assertEqual(stream.reconciliation_reason(), STREAM_LEASE if lease else STREAM_DISCONNECTED)
                self.assertIsNone(stream.checkpoint())

    def test_unknown_lease_envelope_cannot_extend_a_private_stream(self):
        venue, wire = self.venue("bingx", {})
        stream = PrivateStream(venue, "uid")
        path = "/openApi/user/auth/userDataStream"
        wire.raw_responses["POST", path] = {"listenKey": "localtestlistenkey"}
        key = stream.listen_key("POST")
        for invalid in ({"error": "SENSITIVE"}, {"code": 100001, "msg": "SENSITIVE"}, None):
            wire.raw_responses["PUT", path] = invalid
            with self.assertRaises(VenueError) as caught:
                stream.listen_key("PUT", key)
            self.assertEqual(str(caught.exception), STREAM_LEASE)
        wire.raw_responses["PUT", path] = {}
        stream.listen_key("PUT", key)

    def test_socket_probe_distinguishes_a_silent_feed_without_extending_private_freshness(self):
        for answer, reason in (("match", STREAM_APP_STALE), ("wrong", STREAM_STALE), ("none", STREAM_STALE)):
            with self.subTest(answer=answer), patch("execution.bingx_stream.time.monotonic", return_value=10.) as tick:
                stream = PrivateStream(None, "uid")
                stream.connected = True
                stream.last_rx = tick()
                token = stream.checkpoint()
                self.assertTrue(stream.confirm(token))
                sock = Mock()

                def receive(*, control_frame):
                    self.assertTrue(control_frame)
                    remaining = sock.settimeout.call_args.args[0]
                    if sock.recv_data.call_count == 2 and answer != "none":
                        tick.return_value += 0.2
                        return WS_OP.OPCODE_PONG, sock.ping.call_args.args[0] if answer == "match" else b"wrong"
                    tick.return_value += remaining
                    raise TimeoutError

                sock.recv_data.side_effect = receive
                driver = SimpleNamespace(ABNF=WS_OP, WebSocketTimeoutException=TimeoutError)
                with self.assertRaises(VenueError) as caught:
                    stream._receive(sock, driver)
                self.assertEqual(str(caught.exception), reason)
                self.assertEqual(stream.reconciliation_reason(), reason)
                self.assertEqual(tick(), 10. + HEARTBEAT_TIMEOUT)
                sock.ping.assert_called_once()
                self.assertIsNone(stream.checkpoint())
                self.assertFalse(stream.current(token))

    def test_lease_failure_immediately_invalidates_reader_and_rest_checkpoint(self):
        stream = PrivateStream(None, "uid")
        stream.connected = True
        stream.socket = sock = Mock()
        stream.handle("Ping", sock)
        token = stream.checkpoint()
        self.assertTrue(stream.confirm(token))
        closed = Mock()
        closed.wait.return_value = closed.is_set.return_value = False
        with patch.object(stream, "listen_key", side_effect=OSError("PRIVATE")):
            stream._renew_lease(sock, "private-key", closed)
        sock.shutdown.assert_called_once()
        self.assertFalse(stream.current(token))
        self.assertEqual(stream.reconciliation_reason(), STREAM_LEASE)

    def test_expired_heartbeat_reconnects_and_requires_a_new_rest_confirmation(self):
        venue, _ = self.venue("bingx", {("GET", "/openApi/account/v1/uid"): {"uid": "123"}})
        stream = PrivateStream(venue, sha256(b"123").hexdigest())
        first, second = Mock(), Mock()
        now = 10.
        checkpoints = []
        old_token = None

        def goes_silent(*, control_frame):
            nonlocal now, old_token
            if first.recv_data.call_count == 1:
                return WS_OP.OPCODE_TEXT, b"Ping"
            if old_token is None:
                old_token = stream.checkpoint()
                checkpoints.append(stream.confirm(old_token))
            now += first.settimeout.call_args.args[0]
            raise TimeoutError

        def restored(*, control_frame):
            if second.recv_data.call_count == 1:
                checkpoints.append(stream.checkpoint() is None)
                return WS_OP.OPCODE_BINARY, gzip.compress(b"Ping")
            new_token = stream.checkpoint()
            checkpoints.extend((not stream.current(old_token), not stream.current(new_token),
                                stream.confirm(new_token), stream.current(new_token)))
            return WS_OP.OPCODE_CLOSE, b""

        first.recv_data.side_effect = goes_silent
        second.recv_data.side_effect = restored
        connect = Mock(side_effect=[first, second])
        driver = SimpleNamespace(ABNF=WS_OP, create_connection=connect, WebSocketTimeoutException=TimeoutError)
        outcomes = []

        def reconnect(_):
            outcomes.append(stream.reconciliation_reason())
            if connect.call_count >= 2:
                stream.halt.set()

        with (patch.dict("sys.modules", websocket=driver), patch.object(stream, "listen_key", return_value="localkey"),
              patch("execution.bingx_stream.time.monotonic", lambda: now), patch.object(stream.halt, "wait", reconnect)):
            stream.run()
        self.assertEqual(checkpoints, [True] * 6)
        self.assertEqual(outcomes, [STREAM_STALE, STREAM_DISCONNECTED])
        self.assertEqual(connect.call_count, 2)
        first.ping.assert_called_once()

    def test_stream_refreshes_and_reconnects_in_same_environment(self):
        venue, wire = self.venue(
            "bingx",
            {
                ("GET", "/openApi/account/v1/uid"): {"uid": "123"},
                ("POST", "/openApi/user/auth/userDataStream"): {"listenKey": "localtestlistenkey"},
                ("PUT", "/openApi/user/auth/userDataStream"): {},
                ("DELETE", "/openApi/user/auth/userDataStream"): {},
            },
            True,
        )
        stream = PrivateStream(venue, sha256(b"123").hexdigest())
        sock1, sock2 = Mock(), Mock()
        renewing, answered = threading.Event(), threading.Event()
        tokens = []
        checkpoints = []

        def slow_renewal(query):
            renewing.set()
            return {} if answered.wait(2) else {"code": 1}

        def ping_then_expire(*, control_frame):
            if sock1.recv_data.call_count == 1 and renewing.wait(2):
                return WS_OP.OPCODE_BINARY, gzip.compress(b"Ping")
            token = stream.checkpoint()
            tokens.append(token)
            checkpoints.append(stream.confirm(token))
            return WS_OP.OPCODE_TEXT, b'{"e":"listenKeyExpired"}'

        def stop_after_reconnection(*, control_frame):
            if sock2.recv_data.call_count == 1:
                checkpoints.append(stream.checkpoint() is None)
                return WS_OP.OPCODE_BINARY, gzip.compress(b"Ping")
            checkpoints.extend((not stream.current(tokens[0]), stream.confirm(stream.checkpoint())))
            stream.halt.set()
            return WS_OP.OPCODE_CLOSE, b""

        wire.responses["PUT", "/openApi/user/auth/userDataStream"] = slow_renewal
        sock1.recv_data.side_effect = ping_then_expire
        sock1.send.side_effect = lambda msg: answered.set() if msg == "Pong" else None
        sock2.recv_data.side_effect = stop_after_reconnection
        connect = Mock(side_effect=[sock1, sock2])
        with (
            patch.dict(
                "sys.modules",
                websocket=SimpleNamespace(create_connection=connect, WebSocketTimeoutException=TimeoutError, ABNF=WS_OP),
            ),
            patch("execution.bingx_stream.LEASE_RENEW_INTERVAL", .03),
            patch.object(stream.halt, "wait", side_effect=lambda _: stream.halt.set() if connect.call_count >= 2 else None),
        ):
            stream.run()
        self.assertEqual(
            [c[0] for c in wire.calls], ["GET", "POST", "PUT", "DELETE", "GET", "POST", "DELETE"]
        )
        self.assertEqual(connect.call_count, 2)
        self.assertTrue(answered.is_set())
        self.assertEqual(checkpoints, [True] * 4)
        for call in connect.call_args_list:
            self.assertEqual(urlsplit(call.args[0]).hostname, "vst-open-api-ws.bingx.com")
            self.assertEqual(call.kwargs["redirect_limit"], 0)
        for method, host, path, query, headers, _ in wire.calls:
            self.assertEqual(host, "open-api-vst.bingx.com")
            if "userDataStream" in path:
                self.assertEqual(headers, {"X-BX-APIKEY": "public"})
                self.assertEqual("listenKey" in query, method != "POST")
        self.assertIsNone(stream.checkpoint())


if __name__ == "__main__":
    unittest.main()
