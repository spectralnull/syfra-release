import hashlib
import hmac
import json
import unittest
from decimal import Decimal
from unittest.mock import Mock
from urllib.parse import parse_qsl

from execution.bingx import BingX, BingXEntryExpired, attached_stop_info
from execution.venue_http import VenueError


class BingXSweepTransportTests(unittest.TestCase):
    now = 1_700_000_000_000
    symbol = "BTC-USDT"
    client = "sweepentry1"

    def setUp(self):
        self.transport = Mock(return_value={"code": 0, "data": {"order": {
            "orderId": 9211056789123456789, "clientOrderId": self.client, "symbol": self.symbol,
        }}})
        self.adapter = BingX("bingx", "vst", "fixture", "test", True, self.transport, lambda: self.now)

    def test_market_stop_is_signed_with_exact_bybit_price_and_exchange_deadline(self):
        stop = Decimal("0.001234567890123456")
        for side in ("buy", "sell"):
            with self.subTest(side=side):
                order = self.adapter.place(self.symbol, side, 1, None, self.client, False,
                                           sweep_stop=stop, entry_expires_at=self.now + 45)
                self.assertEqual(order, "9211056789123456789")
                method, _, path, _, wire = self.transport.call_args.args
                self.assertEqual((method, path), ("POST", "/openApi/swap/v2/trade/order"))
                params = dict(parse_qsl(wire.decode()))
                signature = params.pop("signature")
                unsigned, transmitted = wire.rsplit(b"&signature=", 1)
                self.assertIn(b"stopLoss=%7B%22", unsigned)
                self.assertEqual(transmitted.decode(), signature)
                self.assertEqual(hmac.new(b"test", unsigned, hashlib.sha256).hexdigest(), signature)
                self.assertEqual(params["type"], "MARKET")
                self.assertEqual(params["side"], side.upper())
                self.assertEqual(params["positionSide"], "BOTH")
                self.assertEqual(params["recvWindow"], "44")
                self.assertNotIn("price", params)
                self.assertNotIn("timeInForce", params)
                self.assertEqual(json.loads(params["stopLoss"], parse_float=Decimal),
                                 {"type": "STOP_MARKET", "workingType": "CONTRACT_PRICE", "stopPrice": stop})

    def test_bingx_verifies_raw_form_including_the_encoded_stop(self):
        def verify(method, host, path, headers, body):
            unsigned, signature = body.rsplit(b"&signature=", 1)
            if hmac.new(b"test", unsigned, hashlib.sha256).hexdigest().encode() != signature:
                return {"code": 100001, "msg": "Signature verification failed", "data": {}}
            return {"code": 0, "data": {"order": {"clientOrderId": self.client, "symbol": "ZRO-USDT",
                                                  "orderId": "123"}}}
        self.transport.side_effect = verify
        for price in (None, Decimal("0.6583")):
            for stop in (None, Decimal("0.6912")):
                with self.subTest(price=price, stop=stop):
                    self.assertEqual(self.adapter.place("ZRO-USDT", "sell", Decimal("300.744"), price,
                                                        self.client, False, sweep_stop=stop,
                                                        entry_expires_at=self.now + 120000), "123")
        self.assertEqual(self.transport.call_count, 4)

    def test_limit_validity_is_native_for_both_sides_and_reductions(self):
        for tif in ("IOC", "FOK", "GTC"):
            for side in ("buy", "sell"):
                for reduce in (False, True):
                    self.adapter.place(self.symbol, side, 1, Decimal("1.23"), self.client, reduce, time_in_force=tif)
                    params = dict(parse_qsl(self.transport.call_args.args[-1].decode()))
                    self.assertEqual((params["type"], params["timeInForce"], params["price"]), ("LIMIT", tif, "1.23"))
                    self.assertEqual(params.get("reduceOnly"), "true" if reduce else None)
        with self.assertRaises(VenueError):
            self.adapter.place(self.symbol, "sell", 1, None, self.client, True, time_in_force="FOK")
        self.assertEqual(self.transport.call_count, 12)

    def test_deadline_and_bad_intent_are_checked_before_post(self):
        # The exchange clock sample may be slightly ahead of the host.
        self.adapter._clock_offset_ms = 100
        with self.assertRaises(BingXEntryExpired):
            self.adapter.place(self.symbol, "buy", 1, None, self.client, False,
                               sweep_stop=99, entry_expires_at=self.now + 100)
        for price, reducing, tif, stop in [(None, False, "IOC", None), (98, True, "GTC", 96),
                                            (98, False, "GTC", 96), (98, False, "IOC", "NaN")]:
            with self.subTest(price=price, reducing=reducing, tif=tif, stop=stop):
                with self.assertRaises(VenueError):
                    self.adapter.place(self.symbol, "buy", 1, price, self.client, reducing,
                                       time_in_force=tif, sweep_stop=stop)
        self.transport.assert_not_called()

    def test_gtc_chase_attaches_stop_with_signed_signal_deadline(self):
        self.adapter.place(self.symbol, "sell", 1, 100, self.client, False, time_in_force="GTC",
                           sweep_stop=101, entry_expires_at=self.now + 300)
        params = dict(parse_qsl(self.transport.call_args.args[-1].decode()))
        self.assertEqual((params["timeInForce"], params["price"], params["recvWindow"]), ("GTC", "100", "299"))
        self.assertEqual(json.loads(params["stopLoss"])["type"], "STOP_MARKET")

    def test_venue_rejection_of_signed_time_window_never_replays_market_entry(self):
        self.transport.return_value = {"code": 109400, "msg": "Timestamp for this request is outside of the recvWindow"}
        with self.assertRaises(BingXEntryExpired):
            self.adapter.place(self.symbol, "buy", 1, None, self.client, False,
                               sweep_stop=99, entry_expires_at=self.now + 1000)
        self.transport.assert_called_once()

    def test_ioc_attaches_stop_while_standing_exit_is_plain_reduce_only_gtc(self):
        self.adapter.place(self.symbol, "sell", 1, 100, self.client, False, sweep_stop=101,
                           entry_expires_at=self.now + 1000)
        params = dict(parse_qsl(self.transport.call_args.args[-1].decode()))
        self.assertEqual((params["type"], params["timeInForce"], params["price"]), ("LIMIT", "IOC", "100"))
        self.assertEqual(json.loads(params["stopLoss"])["stopPrice"], 101)
        self.adapter.place(self.symbol, "buy", 1, 97, self.client, True, time_in_force="GTC")
        params = dict(parse_qsl(self.transport.call_args.args[-1].decode()))
        self.assertEqual((params["type"], params["timeInForce"], params["price"], params["reduceOnly"]),
                         ("LIMIT", "GTC", "97", "true"))
        self.assertNotIn("stopLoss", params)

    def test_protection_evidence_keeps_native_ids_and_strict_flags(self):
        row = {"orderId": 9211056789123456789, "symbol": self.symbol, "side": "SELL",
               "status": "NEW", "type": "STOP_MARKET", "positionSide": "BOTH", "positionID": 9211056789123456788,
               "origQty": "0.2", "executedQty": "0", "stopPrice": "96.3", "reduceOnly": "true",
               "closePosition": "false", "workingType": "CONTRACT_PRICE", "time": self.now}
        self.transport.return_value = {"code": 0, "data": {"order": row}}
        order = self.adapter.sweep_exit_order(self.symbol, str(row["orderId"]))
        self.assertEqual((order["positionId"], order["createdMs"], order["orderType"], order["stopPrice"]),
                         (str(row["positionID"]), self.now, "STOP_MARKET", Decimal("96.3")))
        self.assertEqual((order["workingType"], order["side"], order["reduceOnly"], order["closePosition"]),
                         ("CONTRACT_PRICE", "sell", True, False))
        self.assertIsNone(self.adapter.order_info({**row, "reduceOnly": "unknown"})["reduceOnly"])
        self.assertIsNone(self.adapter.order_info({**row, "positionID": "0"})["positionId"])

    def test_last_price_checks_symbol_timestamp_and_accepts_singleton(self):
        ticker = {"symbol": self.symbol, "time": self.now, "price": "125.90"}
        self.transport.return_value = {"code": 0, "data": [ticker]}
        self.assertEqual(self.adapter.sweep_last_price(self.symbol), Decimal("125.90"))
        for key, bad in [("symbol", "OTHER-USDT"), ("time", self.now - 5000), ("time", "unknown"), ("price", 0)]:
            with self.subTest(key=key, bad=bad), self.assertRaises(VenueError):
                self.transport.return_value = {"code": 0, "data": {**ticker, key: bad}}
                self.adapter.sweep_last_price(self.symbol)

    def test_attachment_evidence_can_be_an_encoded_object_with_large_order_id(self):
        native_id = 9211056789123456789
        raw = '{"type":"STOP_MARKET","stopPrice":0.001234567890123456,"orderId":' + str(native_id) + '}'
        self.assertEqual(attached_stop_info(raw), {"type": "STOP_MARKET", "orderId": native_id,
                                                  "stopPrice": Decimal("0.001234567890123456")})
        self.assertIsNone(attached_stop_info("null"))
        self.assertIsNone(attached_stop_info("malformed"))

    def test_sweep_ack_identifies_only_the_matching_stop_distinct_from_its_parent(self):
        order = self.transport.return_value["data"]["order"]
        order["positionID"] = "129"
        stop = {"type": "STOP_MARKET", "workingType": "CONTRACT_PRICE", "stopPrice": "99.12", "orderID": "652"}
        for override, eligible in [({}, True), ({"orderID": 0}, False), ({"orderID": order["orderId"]}, False),
                                  ({"workingType": "MARK_PRICE"}, False), ({"stopPrice": "99.32"}, False)]:
            with self.subTest(override=override):
                order["stopLoss"] = {**stop, **override}
                ack = self.adapter.place(self.symbol, "buy", 1, None, self.client, False, sweep_stop="99.12",
                                         entry_expires_at=self.now + 5000)
                self.assertEqual(ack, str(order["orderId"]))
                self.assertEqual(getattr(ack, "sweep_stop_id", None), "652" if eligible else None)
                self.assertEqual(getattr(ack, "sweep_position_id", None), "129" if eligible else None)

    def test_market_child_of_triggered_stop_resolves_only_explicit_same_position_link(self):
        child = {"type": "MARKET", "orderId": "848", "triggerOrderId": "843", "symbol": self.symbol,
                 "status": "FILLED", "side": "SELL", "positionID": "331", "positionSide": "BOTH",
                 "origQty": "1", "executedQty": "1"}
        parent = {**child, "type": "STOP_MARKET", "orderId": "843", "triggerOrderId": "0", "reduceOnly": True}
        for overrides, expected in [({}, "843"), ({"positionID": "fake"}, None),
                                    ({"type": "TRIGGER_MARKET"}, None), ({"side": "BUY"}, None)]:
            with self.subTest(overrides=overrides):
                self.transport.side_effect = [
                    {"code": 0, "data": {"order": child}}, {"code": 0, "data": {"order": {**parent, **overrides}}},
                ]
                found = self.adapter.sweep_exit_order(self.symbol, child["orderId"])
                self.assertEqual(found and found["orderId"], expected)
