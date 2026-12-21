import unittest
from decimal import Decimal as D
from unittest.mock import patch
from uuid import uuid4

from execution import engine
from execution.bingx_diagnostics import STREAM_CHANGED, STREAM_DISCONNECTED
from execution.bingx_stream import PrivateStream
from execution.manual_chase import chase_quote
from execution.store import ExecutionError, open_ledger
from execution.tests import test_engine
from execution.venue_http import VenueError
from execution.worker import publish_heartbeat


class PositionCloseTests(unittest.TestCase):
    def setUp(self):
        sim = self.sim = test_engine.EngineTest()
        sim.setUp()
        self.addCleanup(sim.doCleanups)
        sim.cmd("connect")
        sim.v.manual_instrument = sim.v.instrument
        def exit_contract(symbol, version):
            return {**sim.v.instrument("BTCUSDT"), "symbol": symbol, "version": version or "native"}
        sim.v.exit_instrument = exit_contract
        publish_heartbeat(sim.db, sim.t)

    def view(self):
        sim = self.sim
        return engine.projection(sim.db, {"desk": test_engine.CFG}, lambda: sim.t)["accounts"][0]

    def external(self):
        sim = self.sim
        sim.v.positions = [{"symbol": "BTC-USDT", "side": "short", "quantity": D(".5"),
                            "positionId": "venue-first", "leverage": 2, "markPrice": "100", "unrealizedPnl": "0"}]
        sim.cycle()
        return self.view()["positions"][0]["closeRef"]

    def send(self, ref, quantity=".3", kind="market", **fields):
        return self.sim.cmd("manual-close", positionRef=ref, quantity="0" + quantity, orderType=kind, **fields)

    def close_with_private_update(self, *, fill="filled", disconnect=False, limit=False, net=False):
        sim = self.sim
        sim.cmd("arm")
        sim.add_signal()
        entry = sim.cycle()["orders"][0]
        qty = D(entry["quantity"])
        sim.v.fill(entry["clientId"], qty, "filled")
        sim.t += 1000
        sim.cycle()
        publish_heartbeat(sim.db, sim.t)
        record, = self.view()["positionField"]["records"]
        terms = {"orderType": "limit", "limitPrice": "100.05"} if limit else {"orderType": "market"}
        if net:
            terms.update(intervention="NET_DRAG", side=record["side"])
        sim.cmd("manual-close", positionRef=record["closeRef"], quantity=str(qty), **terms)
        stream = PrivateStream(sim.v, "abcd1234")
        stream.connected = True
        stream.handle('{"e":"ACCOUNT_UPDATE","seq":1}', None)
        place = sim.v.place

        def execute(*args, **kwargs):
            order_id = place(*args, **kwargs)
            sim.t += 100
            if fill:
                sim.v.fill(args[4], D(".1") if fill == "partial" else qty, fill)
            stream.handle('{"e":"TRADE_UPDATE","seq":2}', None)
            if disconnect:
                stream.last_failure = STREAM_DISCONNECTED
                stream.stop()
            return order_id

        for mock in (patch.object(stream, "start"), patch.object(sim.v, "private_stream", return_value=stream),
                     patch.object(sim.v, "place", side_effect=execute)):
            mock.start()
            self.addCleanup(mock.stop)
        return stream, qty

    def test_net_requires_exact_quantity_side_worker_and_market(self):
        ref = self.external()
        self.assertTrue(self.view()["netDragSupported"])
        for params in (dict(quantity=".4"), dict(side="long"), dict(kind="limit", limitPrice="100")):
            with self.assertRaises(ExecutionError):
                self.send(ref, **{**dict(quantity=".5", side="short", intervention="NET_DRAG"), **params})
        self.sim.db.execute("DELETE FROM net_drag_worker")
        self.assertFalse(self.view()["netDragSupported"])
        with self.assertRaises(ExecutionError):
            self.send(ref, quantity=".5", side="short", intervention="NET_DRAG")
        self.assertFalse(self.sim.v.calls)

    def test_net_monitor_preserves_origin_and_blocks_old_signals_on_confirmed_fill(self):
        from execution.position_close import check_intervention
        sim = self.sim
        _, qty = self.close_with_private_update(net=True)
        queued, = self.view()["manualTickets"]
        self.assertEqual(queued["positionOrigin"], "monitor")
        self.assertEqual(queued["intervention"], "NET_DRAG")
        account = engine.account_for(sim.db, "desk")
        check_intervention(sim.db, account, "BTC-USDT", sim.t)
        sim.cycle()
        record, = self.view()["positionField"]["records"]
        self.assertEqual((record["closeRequestId"], record["origin"]), (queued["id"], "monitor"))
        self.assertEqual(sim.v.calls[-1][1:4], ("sell", qty, None))
        self.assertTrue(sim.v.calls[-1][-1])
        with self.assertRaisesRegex(ExecutionError, "predates"):
            check_intervention(sim.db, account, "BTC-USDT", sim.t)
        check_intervention(sim.db, account, "BTC-USDT", sim.t + 1)
        check_intervention(sim.db, account, "ETH-USDT", sim.t)
        check_intervention(sim.db, dict(account, uid="other"), "BTC-USDT", sim.t)
        sim.cycle()
        self.assertEqual(len(sim.v.calls), 2)

    def test_net_partial_has_no_confirmation(self):
        _, qty = self.close_with_private_update(net=True, fill="partial")
        self.sim.cycle()
        record, = self.view()["positionField"]["records"]
        self.assertEqual(D(record["quantity"]), qty - D(".1"))
        self.assertIsNone(record["closedAt"])
        self.assertNotIn("closeRequestId", record)

    def test_net_duplicate_and_timeout_do_not_repeat_dispatch(self):
        sim = self.sim
        ref = self.external()
        cmd = self.send(ref, quantity=".5", side="short", intervention="NET_DRAG")
        sim.apply(cmd)
        sim.v.fail_after_send = True
        sim.cycle()
        sim.cycle()
        self.assertEqual(len(sim.v.calls), 1)
        self.assertTrue(sim.v.calls[0][-1])
        self.assertEqual(len(self.view()["manualTickets"]), 1)

    def test_net_rechecks_venue_quantity_after_confirmation(self):
        ref = self.external()
        self.send(ref, quantity=".5", side="short", intervention="NET_DRAG")
        self.sim.v.positions[0]["quantity"] = D(".6")
        self.sim.cycle()
        self.assertFalse(self.sim.v.calls)
        self.assertEqual(self.view()["manualTickets"][0]["status"], "failed")

    def test_private_update_on_market_close_reconciles_once_without_resubmitting(self):
        sim = self.sim
        stream, qty = self.close_with_private_update()
        with (patch.object(engine, "reduce_due", wraps=engine.reduce_due) as exits,
              patch.object(sim.v, "account", wraps=sim.v.account) as reads,
              patch.object(engine, "signal_queue", side_effect=AssertionError("unexpected admission"))):
            sim.cycle()
        result = self.view()
        self.assertIsNone(result["error"])
        self.assertEqual(reads.call_count, 3)  # Initial, final position check, one fresh reconciliation.
        self.assertEqual(exits.call_count, 1)
        self.assertTrue(stream.current(stream.checkpoint()))
        self.assertEqual(result["lastReconciledMs"], sim.t)
        self.assertEqual(result["positions"], [])
        self.assertEqual(result["manualTickets"][0]["orderStatus"], "filled")
        self.assertEqual(result["positionField"]["records"][0]["closedAt"], sim.t)
        self.assertEqual(sim.v.calls[-1][1:4], ("sell", qty, None))
        self.assertTrue(sim.v.calls[-1][-1])
        sim.cycle()
        self.assertEqual(len(sim.v.calls), 2)
        self.assertEqual(len(self.view()["fills"]), 2)
        self.assertFalse(sim.v.cancellations)

    def test_private_update_on_partial_market_close_keeps_remaining_exposure(self):
        sim = self.sim
        _, qty = self.close_with_private_update(fill="partial")
        sim.cycle()
        result = self.view()
        self.assertIsNone(result["error"])
        self.assertEqual(result["manualTickets"][0]["orderStatus"], "partial")
        self.assertEqual(D(result["positions"][0]["quantity"]), qty - D(".1"))
        self.assertIsNone(result["positionField"]["records"][0]["closedAt"])
        self.assertEqual(len(sim.v.calls), 2)

    def test_stream_notification_alone_cannot_confirm_a_market_close(self):
        sim = self.sim
        _, qty = self.close_with_private_update(fill=None)
        sim.cycle()
        result = self.view()
        self.assertIsNone(result["error"])
        self.assertEqual(result["manualTickets"][0]["orderStatus"], "open")
        self.assertEqual(D(result["positions"][0]["quantity"]), qty)
        self.assertIsNone(result["positionField"]["records"][0]["closedAt"])
        sim.v.fill(sim.v.calls[-1][4], qty, "filled")
        self.assertEqual(sim.cycle()["positions"], [])
        self.assertEqual(len(sim.v.calls), 2)

    def test_limit_close_keeps_regular_reconciliation_schedule(self):
        sim = self.sim
        self.close_with_private_update(limit=True, fill=None)
        with patch.object(sim.v, "account", wraps=sim.v.account) as reads:
            self.assertEqual(sim.cycle()["error"], STREAM_CHANGED)
        self.assertEqual(reads.call_count, 2)
        self.assertIsNone(sim.cycle()["error"])
        self.assertEqual(len(sim.v.calls), 2)

    def test_second_update_during_refresh_keeps_hold_until_next_stable_cycle(self):
        sim = self.sim
        stream, _ = self.close_with_private_update()
        read = sim.v.account

        def changing(symbols):
            if len(sim.v.calls) == 2:
                stream.handle('{"e":"ACCOUNT_UPDATE","seq":3}', None)
            return read(symbols)

        with patch.object(sim.v, "account", side_effect=changing) as reads:
            self.assertEqual(sim.cycle()["error"], STREAM_CHANGED)
        self.assertEqual(reads.call_count, 3)
        self.assertFalse(stream.current(stream.checkpoint()))
        self.assertIsNone(sim.cycle()["error"])
        self.assertEqual(len(sim.v.calls), 2)

    def test_disconnected_market_close_waits_for_reconnection(self):
        sim = self.sim
        self.close_with_private_update(disconnect=True)
        with patch.object(sim.v, "account", wraps=sim.v.account) as reads:
            self.assertEqual(sim.cycle()["error"], STREAM_DISCONNECTED)
        self.assertEqual(reads.call_count, 2)
        self.assertEqual(len(sim.v.calls), 2)

    def test_failed_refresh_never_confirms_another_account_or_repeats_the_close(self):
        sim = self.sim
        stream, _ = self.close_with_private_update()
        read = sim.v.account

        def replaced(symbols):
            snapshot = read(symbols)
            if len(sim.v.calls) == 2:
                snapshot.update(accountId="other", equity="9999")
            return snapshot

        with patch.object(sim.v, "account", side_effect=replaced):
            result = sim.cycle()
        self.assertIn("different account", result["error"])
        self.assertNotEqual(result["equity"], "9999")
        self.assertFalse(stream.current(stream.checkpoint()))
        self.assertIsNone(sim.cycle()["error"])
        self.assertEqual(len(sim.v.calls), 2)

    def test_external_full_market_and_partial_limit_do_not_create_managed_exposure(self):
        sim = self.sim
        ref = self.external()
        cmd = self.send(ref, kind="limit", limitPrice="90.05")
        with self.assertRaisesRegex(ExecutionError, "pendente"):
            self.send(ref)
        sim.cycle()
        view = self.view()
        order, = view["orders"]
        self.assertEqual((order["origin"], order["purpose"], order["timeInForce"]), ("manual", "exit", "GTC"))
        client = order["clientId"]
        self.assertEqual(sim.v.calls[-1], ("BTC-USDT", "buy", D(".3"), D("90.05"), client, True))
        self.assertNotIn("closeRef", view["positions"][0])
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        sim.v.fill(client, D(".1"), "partial")
        sim.v.positions[0]["positionId"] = "venue-first"
        sim.cycle()
        self.assertFalse(sim.v.cancellations)
        self.assertEqual(engine.attributed(sim.db, "desk"), {})
        self.assertEqual(self.view()["fills"][0]["origin"], "manual")
        sim.cmd("manual-cancel", ticketId=cmd["requestId"])
        sim.cycle()
        view = self.view()
        self.assertFalse(view["positionField"]["divergent"])
        self.assertEqual(view["positions"][0]["origin"], "external")
        with self.assertRaisesRegex(ExecutionError, "posição mudou"):
            self.send(ref)
        self.send(view["positions"][0]["closeRef"], quantity=".4")
        sim.cycle()
        sim.v.fill(sim.v.calls[-1][4], D(".4"), "filled")
        sim.cycle()
        self.assertTrue(sim.v.calls[-1][-1])
        self.assertIsNone(sim.v.calls[-1][3])
        self.assertEqual(self.view()["positions"], [])
        self.assertEqual(engine.attributed(sim.db, "desk"), {})

    def test_flat_bingx_snapshot_is_visible_while_close_fill_history_is_unavailable(self):
        sim = self.sim
        sim.cmd("arm")
        sim.add_signal()
        sim.cycle()
        entry = sim.v.calls[-1][4]
        quantity = sim.v.orders[entry]["quantity"]
        sim.v.fill(entry, quantity, "filled")
        sim.v.positions.append({"symbol": "ETH-USDT", "side": "short", "quantity": D(".5"),
                                "positionId": "other-position", "leverage": 2, "markPrice": "100"})
        sim.t += 1_000
        sim.cycle()
        publish_heartbeat(sim.db, sim.t)
        established = self.view()
        refs = {p["symbol"]: p["closeRef"] for p in (*established["positions"], *established["positionField"]["records"])
                if "closeRef" in p}
        sim.cmd("manual-close", positionRef=refs["BTC-USDT"], quantity=str(quantity), orderType="market")
        sim.cycle()
        before = self.view()
        _, _, _, _, exit_order, reduce_only = sim.v.calls[-1]
        self.assertTrue(reduce_only)
        cursor = sim.db.execute("SELECT until_ms FROM history_cursor WHERE account='desk' AND symbol='BTC-USDT'").fetchone()[0]

        sim.t += 1_000
        sim.v.fill(exit_order, quantity, "filled")
        with patch.object(sim.v, "fills", side_effect=VenueError("Active fill history unavailable.")):
            sim.cycle()
        pending = self.view()
        self.assertEqual([p["symbol"] for p in pending["positions"]], ["ETH-USDT"])
        self.assertEqual(pending["positionSnapshotMs"], sim.t)
        self.assertEqual(pending["lastReconciledMs"], before["lastReconciledMs"])
        self.assertEqual(pending["entryHold"], "fill-history-pending")
        self.assertEqual(pending["error"], "Active fill history unavailable.")
        self.assertFalse(pending["positionCloseSupported"])
        self.assertNotIn("closeRef", pending["positions"][0])
        self.assertFalse(any(r["closedAt"] for r in pending["positionField"]["records"]))
        self.assertEqual(pending["manualTickets"][0]["orderStatus"], "open")
        self.assertEqual(sim.db.execute(
            "SELECT until_ms FROM history_cursor WHERE account='desk' AND symbol='BTC-USDT'").fetchone()[0], cursor)
        with self.assertRaisesRegex(ExecutionError, "conciliação do histórico"):
            self.send(refs["ETH-USDT"])

        sim.t += 1_000
        revision = sim.db.execute("SELECT revision FROM meta").fetchone()[0]
        sim.apply(dict(action="connect", accountId="desk", expectedRevision=revision, requestId=str(uuid4())))
        reconnected = self.view()
        self.assertEqual(reconnected["positionSnapshotMs"], sim.t)
        self.assertEqual(reconnected["lastReconciledMs"], before["lastReconciledMs"])
        self.assertEqual(reconnected["entryHold"], "fill-history-pending")
        self.assertEqual(reconnected["error"], pending["error"])

        sim.t += 1_000
        sim.cycle()
        restored = self.view()
        self.assertEqual(restored["lastReconciledMs"], sim.t)
        self.assertIsNone(restored["entryHold"])
        self.assertIsNone(restored["error"])
        self.assertTrue(restored["positionCloseSupported"])
        self.assertEqual(restored["positions"][0]["closeRef"], refs["ETH-USDT"])
        closed, = restored["positionField"]["records"]
        self.assertEqual(closed["entryId"], entry)
        self.assertEqual(closed["closedAt"], sim.t - 2000)
        self.assertEqual(restored["manualTickets"][0]["orderStatus"], "filled")
        self.assertEqual(len(sim.v.calls), 2)

    def test_changed_position_identity_open_order_and_invalid_terms_do_not_dispatch(self):
        sim = self.sim
        ref = self.external()
        for kwargs in ({"quantity": ".6"}, {"kind": "market", "limitPrice":"90"},
                       {"kind":"limit"}, {"kind":"limit", "limitPrice":"0"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ExecutionError):
                self.send(ref, **kwargs)
        self.send(ref, kind="limit", limitPrice="90.001")
        sim.cycle()
        self.assertIn("tick", self.view()["manualTickets"][0]["reason"])
        self.send(ref)
        sim.v.positions[0]["positionId"] = "venue-reopened"
        sim.cycle()
        self.assertEqual(self.view()["manualTickets"][0]["status"], "failed")
        self.assertFalse(sim.v.calls)
        self.send(self.view()["positions"][0]["closeRef"])
        sim.v.orders["exchange"] = {"symbol":"BTC-USDT","clientId":"exchange","status":"open","orderId":"47"}
        sim.cycle()
        self.assertFalse(sim.v.calls)
        self.assertNotIn("closeRef", self.view()["positions"][0])

    def test_bingx_immediate_limit_reductions_never_become_gtc_or_chase(self):
        sim = self.sim
        ref = self.external()
        for term in (dict(timeInForce="IOC"), dict(kind="limit", limitPrice="90", timeInForce="DAY")):
            with self.assertRaises(ExecutionError):
                self.send(ref, **term)
        for tif in ("IOC", "FOK"):
            cmd = self.send(ref, kind="limit", limitPrice="90", timeInForce=tif)
            sim.cycle()
            client = sim.v.calls[-1][4]
            self.assertEqual(sim.v.orders[client]["timeInForce"], tif)
            self.assertTrue(sim.v.calls[-1][-1])
            self.assertEqual(self.view()["orders"][0]["timeInForce"], tif)
            with self.assertRaisesRegex(ExecutionError, "GTC"):
                chase_quote(sim.db, {"desk": test_engine.CFG}, {"ticketId": cmd["requestId"], "accountId":"desk"},
                            sim.adapter, lambda: sim.t)
            sim.v.orders[client]["status"] = "cancelled"
            sim.t += 1
            sim.cycle()
        self.assertEqual(len(sim.v.calls), 2)
        self.assertFalse(sim.db.execute("SELECT * FROM resting_position_closes").fetchall())

    def test_flat_before_limit_completes_retires_only_owned_reduction(self):
        sim = self.sim
        self.send(self.external(), kind="limit", limitPrice="99")
        sim.cycle()
        client = sim.v.calls[-1][4]
        sim.v.positions[0]["positionId"] = "new-position"
        sim.cycle()
        self.assertEqual(sim.v.cancellations, [("BTC-USDT", client)])
        self.assertEqual(self.view()["orders"][0]["status"], "cancelled")

    def start_exit_chase(self, ref):
        sim = self.sim
        cmd = self.send(ref, kind="limit", limitPrice="90")
        sim.cycle()
        quote = chase_quote(sim.db, {"desk": test_engine.CFG}, {"ticketId": cmd["requestId"], "accountId":"desk"},
                            sim.adapter, lambda: sim.t)
        sim.cmd("manual-chase", ticketId=cmd["requestId"], expectedClientId=quote["clientId"],
                quotedAtMs=sim.t, mode="once", boundPrice=quote["limitPrice"], limitPrice=quote["limitPrice"],
                remainingQty=quote["remainingQty"])
        return quote["clientId"]

    def test_chase_external_exit_reprices_only_unfilled_reconciled_quantity_after_restart(self):
        sim = self.sim
        sim.cmd("arm")
        source = self.start_exit_chase(self.external())
        sim.v.fill(source, D(".1"), "partial")
        sim.v.positions[0]["positionId"] = "venue-first"
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        sim.cycle()
        self.assertEqual(sim.v.cancellations, [("BTC-USDT", source)])
        self.assertEqual(len(sim.v.calls), 2, self.view()["manualTickets"])
        _, side, qty, price, replacement, reduce = sim.v.calls[-1]
        self.assertEqual((side, qty, price, reduce), ("buy", D(".2"), D(100), True))
        self.assertEqual(sim.v.orders[replacement]["timeInForce"], "GTC")
        sim.v.fill(replacement, D(".2"), "filled")
        sim.v.positions[0]["positionId"] = "venue-first"
        sim.cycle()
        self.assertEqual(self.view()["positions"][0]["quantity"], "0.2")
        self.assertEqual(self.view()["positions"][0]["origin"], "external")
        self.assertEqual(engine.attributed(sim.db, "desk"), {})
        self.assertEqual(len(sim.v.calls), 2)

    def test_chase_does_not_reduce_reopened_exchange_position(self):
        sim = self.sim
        source = self.start_exit_chase(self.external())
        sim.v.positions[0]["positionId"] = "new-short"
        sim.cycle()
        self.assertEqual(sim.v.cancellations, [("BTC-USDT", source)])
        self.assertEqual(len(sim.v.calls), 1)
        self.assertEqual(self.view()["manualTickets"][0]["status"], "failed")

    def test_external_position_close_in_live_preserves_account_reconciliation(self):
        sim = self.sim
        sim.cmd("arm")
        ref = self.external()
        self.assertIsNone(self.view()["error"])
        self.assertEqual(self.view()["positions"][0]["origin"], "external")
        sim.t += 150_000
        sim.beat()
        publish_heartbeat(sim.db, sim.t)
        sim.cycle()
        self.assertEqual(self.view()["positions"][0]["closeRef"], ref)
        self.send(ref)
        sim.cycle()
        self.assertEqual(len(sim.v.calls), 1)
        self.assertTrue(sim.v.calls[0][-1])
        self.assertIsNone(sim.cycle()["error"])

    def test_managed_monitor_exit_maintains_position_origin_and_respects_automatic_deadline(self):
        sim = self.sim
        sim.cmd("arm")
        sim.add_signal()
        entry = sim.cycle()["orders"][0]
        sim.v.fill(entry["clientId"], D(entry["quantity"]), "filled")
        sim.cycle()
        publish_heartbeat(sim.db, sim.t)
        record = self.view()["positionField"]["records"][0]
        self.send(record["closeRef"], quantity=".2", kind="limit", limitPrice="90.05")
        sim.cycle()
        manual = sim.v.calls[-1]
        sim.v.fill(manual[4], D(".1"), "partial")
        sim.cycle()
        self.assertEqual(self.view()["positionField"]["records"][0]["origin"], "monitor")
        self.assertEqual(self.view()["fills"][0]["origin"], "manual")
        sim.t = entry["exitDueMs"]
        sim.beat()
        sim.cycle()
        self.assertIn(("BTC-USDT", manual[4]), sim.v.cancellations)
        sim.t += 10_500
        sim.beat()
        sim.cycle()
        self.assertEqual(sim.v.calls[-1][1:4], ("sell", D(entry["quantity"])-D(".1"), None))

    def test_managed_reference_also_pins_the_reported_venue_lifetime(self):
        sim = self.sim
        sim.cmd("arm")
        sim.add_signal()
        entry = sim.cycle()["orders"][0]
        sim.v.fill(entry["clientId"], D(entry["quantity"]), "filled")
        sim.v.positions[0]["positionId"] = "original"
        sim.cycle()
        publish_heartbeat(sim.db, sim.t)
        self.send(self.view()["positionField"]["records"][0]["closeRef"], quantity=".1")
        sim.v.positions[0]["positionId"] = "reopened-same-quantity"
        sim.cycle()
        self.assertEqual(self.view()["manualTickets"][0]["status"], "failed")
        self.assertEqual(len(sim.v.calls), 1)

    def test_net_bybit_confirms_market_against_native_version(self):
        sim = self.sim
        with patch.dict(test_engine.CFG, venue="bybit", environment="testnet"):
            sim.db.execute("UPDATE accounts SET venue='bybit',env='testnet'")
            sim.v.positions = [{"symbol": "BTCUSDT", "quantity": D(".5"), "side": "long", "markPrice": "100",
                                "unrealizedPnl": "0", "leverage": 2, "positionVersion": "open-1234"}]
            sim.cycle()
            ref = self.view()["positions"][0]["closeRef"]
            self.send(ref, quantity=".5", side="long", intervention="NET_DRAG")
            sim.cycle()
            self.assertEqual(sim.v.calls[-1][:4], ("BTCUSDT", "sell", D(".5"), None))
            self.assertTrue(sim.v.calls[-1][-1])

    def test_net_manual_lot_keeps_its_identity(self):
        sim = self.sim
        sim.cmd("save-allocation", manualUsdt="50", monitorUsdt="70")
        sim.cmd("manual-open", symbol="BTCUSDT", side="long", notionalUsdt="45", limitPrice="101")
        entry = sim.cycle()["manualTickets"][0]
        sim.v.fill(entry["clientId"], D(entry["quantity"]), "filled")
        sim.cycle()
        record, = self.view()["positionField"]["records"]
        cmd = sim.cmd("manual-close", positionRef=record["closeRef"], quantity=record["quantity"],
                      orderType="market", side="long", intervention="NET_DRAG")
        sim.cycle()
        sim.v.fill(sim.v.calls[-1][4], D(record["quantity"]), "filled")
        sim.cycle()
        closed, = self.view()["positionField"]["records"]
        self.assertEqual((closed["origin"], closed["entryId"], closed["closeRequestId"]),
                         ("manual", entry["clientId"], cmd["requestId"]))

    def test_bybit_external_version_and_worker_capability_required(self):
        sim = self.sim
        with patch.dict(test_engine.CFG, venue="bybit", environment="testnet"):
            sim.db.execute("UPDATE accounts SET venue='bybit',env='testnet'")
            sim.v.positions = [{"symbol":"BTCUSDT","quantity":D(".5"),"side":"long","markPrice":"100",
                                "unrealizedPnl":"0","leverage":2}]
            sim.cycle()
            self.assertNotIn("closeRef", self.view()["positions"][0])
            sim.v.positions[0]["positionVersion"] = "seq-988"
            sim.cycle()
            ref = self.view()["positions"][0]["closeRef"]
            sim.db.execute("DELETE FROM position_close_worker")
            self.assertFalse(self.view()["positionCloseSupported"])
            self.assertNotIn("closeRef", self.view()["positions"][0])
            with self.assertRaisesRegex(ExecutionError, "executor"):
                self.send(ref)

    def test_bybit_resting_partial_and_position_version_fallback(self):
        sim = self.sim
        with patch.dict(test_engine.CFG, venue="bybit", environment="testnet"):
            sim.db.execute("UPDATE accounts SET venue='bybit',env='testnet'")
            for initial, current, expected in (("open-1234","open-1234","partial"), ("seq-100","seq-101","cancelled")):
                with self.subTest(initial=initial):
                    sim.v.positions = [{"symbol":"BTCUSDT","quantity":D(".5"),"side":"long","markPrice":"100",
                                        "unrealizedPnl":"0","leverage":2,"positionVersion":initial}]
                    sim.cycle()
                    cmd = self.send(self.view()["positions"][0]["closeRef"], kind="limit", limitPrice="120")
                    sim.cycle()
                    client = sim.v.calls[-1][4]
                    sim.v.fill(client, D(".1"), "partial")
                    sim.v.positions[0]["positionVersion"] = current
                    sim.cycle()
                    self.assertEqual(sim.v.orders[client]["status"], expected)
                    sim.cmd("manual-cancel", ticketId=cmd["requestId"])
                    sim.cycle()
                    self.assertIn("closeRef", self.view()["positions"][0])
