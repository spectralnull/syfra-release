"""Local SQLite with a scripted venue. The adapter never opens a socket."""
from decimal import Decimal as D
import json
import unittest
from unittest.mock import patch

from execution import roi_protection as protection
from execution.tests import test_engine as base
from execution.store import open_ledger, encode
from execution.bybit import Bybit
from execution.bingx import BingX


class Live(unittest.TestCase):
    def setUp(self):
        self.h = h = base.EngineTest()
        self.addCleanup(h.doCleanups)
        h.setUp()
        h.connect_arm()
        api = protection.api()
        config = api.validate(dict(takeProfit=dict(enabled=True, roiPct=15)))
        account = h.db.execute("SELECT * FROM accounts WHERE id='desk'").fetchone()
        h.db.execute("UPDATE accounts SET policy=? WHERE id='desk'",
                     (encode(dict(json.loads(account["policy"]), exitPolicy=config)),))
        self.calls = []
        self.timeout = False

        def place(symbol, side, qty, client, target, trigger):
            self.calls.append((symbol, side, qty, target, trigger))
            native = h.v.place(symbol,side,qty,None,client,True)
            h.v.orders[client].update(orderType="TAKE_PROFIT_MARKET",positionSide="BOTH",
                                      workingType="CONTRACT_PRICE",stopPrice=target)
            if self.timeout:
                raise TimeoutError()
            return native

        h.v.place_roi = place
        h.add_signal()
        self.order = h.cycle()["orders"][0]
        self.entry = self.order["clientId"]
        self.qty = D(self.order["quantity"])

    def target(self):
        return self.h.db.execute("SELECT * FROM roi_targets WHERE entry=?",(self.entry,)).fetchone()

    def fill(self):
        h=self.h
        h.v.fill(self.entry,self.qty,"filled")
        h.t += 100
        h.cycle()

    def test_timeout_restart_and_external_cancel(self):
        self.timeout = True
        self.fill()
        h=self.h
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.calls[0][3],"107.5")
        h.db.close()
        h.db = open_ledger(h.root/"live")
        h.t += 100
        h.cycle()
        self.assertEqual(self.target()["state"],"armed")
        h.v.cancel("BTC-USDT",self.target()["child"])
        h.cycle()
        self.assertEqual(self.target()["state"],"external_cancel")
        h.cycle()
        self.assertEqual(len(self.calls),1)

    def test_partial_and_replacement(self):
        h=self.h
        half=D(".4")
        h.v.fill(self.entry,half,"partial")
        h.t += 100
        h.cycle()
        self.assertEqual(self.calls[0][2],half)
        h.v.fill(self.entry,self.qty-half,"filled")
        h.v.executions[-1]["price"]="101"
        h.t += 200
        h.cycle()
        self.assertEqual(len(self.calls),1)
        h.cycle()
        self.assertEqual(len(self.calls),2)
        self.assertEqual(self.calls[-1][2],self.qty)
        self.assertGreater(D(self.calls[-1][3]),D(self.calls[0][3]))

    def test_manual_reduction_cannot_rearm(self):
        self.fill()
        h=self.h
        h.cycle()
        entry=h.db.execute("SELECT * FROM orders WHERE client_id=?",(self.entry,)).fetchone()
        account=h.db.execute("SELECT * FROM accounts WHERE id='desk'").fetchone()
        self.assertTrue(protection.manual(h.db,account,entry,h.v,h.t))
        h.cycle()
        self.assertEqual(self.target()["state"],"manual")
        self.assertEqual(len(self.calls),1)

    def test_external_partial_or_full_reduction_with_target(self):
        self.fill()
        h = self.h
        h.cycle()
        child = self.target()["child"]
        h.t += 1000
        partial = self.qty/2
        h.v.positions[0]["quantity"] = partial
        h.v.executions.append(dict(h.v.executions[0], time=h.t, qty=partial, id="ext1",
                                   orderId="outside", side="sell"))
        h.t += 1000
        h.cycle()
        self.assertEqual(self.target()["state"], "manual")
        self.assertEqual(h.v.orders[child]["status"], "cancelled")
        h.cycle()
        h.t += 1000
        h.v.positions.clear()
        h.v.executions.append(dict(h.v.executions[-1], time=h.t, id="ext2"))
        h.t += 1000
        h.cycle()
        self.assertEqual(self.target()["state"], "closed")
        self.assertEqual(len(self.calls), 1)

    def test_cancel_lost_before_timer(self):
        self.fill()
        h = self.h
        h.cycle()
        h.t = self.order["exitDueMs"]+10
        with patch.object(h.v,"cancel",side_effect=TimeoutError):
            h.cycle()
        self.assertEqual(self.target()["state"], "timer_cancel")
        h.t += 11000
        h.cycle()
        self.assertEqual(len(h.v.calls), 2)
        self.assertEqual(len(h.v.cancellations), 1)
        h.t += 11000
        h.cycle()
        self.assertEqual(len(h.v.calls), 3)

    def test_edited_target_never_cancelled(self):
        self.fill()
        h = self.h
        h.cycle()
        h.v.orders[self.target()["child"]]["stopPrice"] = "121.50"
        h.t = self.order["exitDueMs"]+10
        h.cycle()
        self.assertEqual(self.target()["state"], "external_change")
        self.assertFalse(h.v.cancellations)
        self.assertEqual(len(h.v.calls), 2)

    def test_target_filled_no_timer(self):
        self.fill()
        h=self.h
        h.v.fill(self.target()["child"],self.qty,"filled")
        h.t += 100
        h.cycle()
        h.t = self.order["exitDueMs"]+10
        h.cycle()
        self.assertEqual(self.target()["state"],"closed")
        self.assertEqual(len(h.v.calls),2)

    def test_timer_waits_for_cancel(self):
        self.fill()
        h=self.h
        h.cycle()
        h.t = self.order["exitDueMs"]+10
        h.cycle()
        self.assertEqual(len(h.v.calls),2)
        self.assertEqual(self.target()["state"],"timer_cancel")
        h.t += 11000
        h.cycle()
        self.assertEqual(len(h.v.calls),3)
        self.assertTrue(h.v.calls[-1][-1])

    def test_replaced_lot_cannot_inherit_a_timer(self):
        self.fill()
        h = self.h
        h.cycle()
        for seq, side in enumerate(("sell", "buy")):
            h.t += 100
            h.v.executions.append(dict(h.v.executions[0], time=h.t, side=side,
                                       id="outside-"+side, orderId=str(50+seq)))
        h.t = self.order["exitDueMs"]+10
        h.cycle()
        h.t += 11000
        h.cycle()
        self.assertEqual(len(h.v.calls), 2)
        self.assertFalse(h.v.cancellations)

    def test_external_leverage_change_is_not_a_new_goal(self):
        self.fill()
        original = self.target()["goal"]
        self.h.v.positions[0]["leverage"]=5
        self.h.cycle()
        self.assertEqual(self.target()["state"],"external_change")
        self.assertEqual(self.target()["goal"],original)
        self.assertEqual(len(self.calls),1)


class Transport(unittest.TestCase):
    def test_target_parity_across_transports(self):
        import sys
        from importlib.util import find_spec
        if not find_spec("mm_engine"):
            self.skipTest("Factory environment required")
        from research.alg_runtime import WORKER
        from research.tests.test_roi_policy import terms, STEP, SPEC, fixture
        from factory.roi_replay import replay
        # Factory and Monitor are independent processes, each with its own market module.
        with patch.dict(sys.modules), patch.object(sys, "path", [str(WORKER/"monitor"), *sys.path]):
            sys.modules.pop("market", None)
            from test_paper_orders import PaperOrders, candidate, book, NOW

        count = 0
        for lev in (1, 2, 5, 10, 20, 50):
            for side in ('long', 'short'):
                sign = 1 if side == 'long' else -1
                for basis in ('last', 'mark'):
                    t = terms(basis=basis)
                    p = fixture()
                    del p['backtestSizing']
                    p['fixedQuoteUsdt'] = 200
                    p['paperExecution']['leverage'] = lev
                    x = PaperOrders()
                    x.setUp()
                    try:
                        spec = candidate()
                        spec.update(roi_exit=t, max_positions=5)
                        spec['paper_execution']['leverage'] = lev
                        x.st['cash'] = '200'
                        self.assertTrue(x.enter(spec, side, book('99.99', '100.01', last='100')), x.obs)
                        pos = x.st['positions']['BTCUSDT']
                        pg = pos['roi']
                        assert D(pg['initialMargin']) <= 40
                        data = {i: (D(100), D(100)) for i in range(0, 11 * STEP, STEP)}
                        tape = {i: (D(100), D(130), D(70), D(100)) for i in range(0, 11 * STEP, 60000)}
                        source = ({'last': tape, 'mark': tape}, 60000, {})
                        out = replay((data, data, {}, 100 * STEP), {0: sign}, SPEC, 'BTCUSDT', t, source, 0, 11 * STEP, p)
                        row, = out['trade_ledger']
                        assert row['exit_reason'] == 'take_profit'
                        fg = row['roi']
                        for k in ('entryPrice', 'quantity', 'targetPrice', 'initialMargin', 'leverage', 'grossTargetUsdt', 'triggerPrice', 'side'):
                            assert fg[k] == pg[k], (k, fg[k], pg[k])
                        goal = D(pg['targetPrice'])
                        quote = book(str(goal - D('.01')), str(goal + D('.01')), at=NOW + 5000, last=str(goal))
                        quote['mark'] = str(goal)
                        x.mark('BTCUSDT', quote)
                        tr = json.loads(x.db.execute('SELECT value FROM trades').fetchone()[0])
                        assert tr['exit_reason'] == 'take_profit', tr.keys()
                        for cls, sym, key in [(BingX, 'BTC-USDT', 'stopPrice'), (Bybit, 'BTCUSDT', 'triggerPrice')]:
                            venue = object.__new__(cls)
                            venue.allow_writes = True
                            client = 'sf' + '3' * 32
                            reply = dict(orderId='123', clientOrderId=client, orderLinkId=client, symbol=sym)
                            with patch.object(cls, 'call', return_value=reply) as send:
                                venue.place_roi(sym, 'sell' if sign == 1 else 'buy', D(pg['quantity']), client, pg['targetPrice'], basis)
                                sent = send.call_args.args[-1]
                                assert D(sent[key]) == goal and sent['reduceOnly'] in ('true', True)
                        count += 1
                    finally:
                        x.doCleanups()
        self.assertEqual(count, 24)

    def test_reductions(self):
        for cls, symbol in [(BingX,"BTC-USDT"),(Bybit,"BTCUSDT")]:
            venue=object.__new__(cls)
            venue.allow_writes=True
            for side in ("buy","sell"):
                for source in ("last","mark"):
                    client="sf"+"4"*32
                    reply=dict(orderId="123",clientOrderId=client,orderLinkId=client,symbol=symbol)
                    with patch.object(cls,"call",return_value=reply) as send:
                        venue.place_roi(symbol,side,D(".01"),client,"105.05",source)
                        params=send.call_args.args[-1]
                        self.assertIn(params["reduceOnly"],(True,"true"))
                        if cls is BingX:
                            self.assertEqual(params["type"],"TAKE_PROFIT_MARKET")
                            self.assertEqual(params["workingType"],"MARK_PRICE" if source=="mark" else "CONTRACT_PRICE")
                        else:
                            self.assertEqual(params["triggerDirection"],1 if side=="sell" else 2)
                            self.assertEqual(params["positionIdx"],0)
