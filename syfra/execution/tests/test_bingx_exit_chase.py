import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path

from execution import bingx_exit_chase as chase, engine
from execution.store import ExecutionError, open_ledger
from execution.tests.test_engine import SimulatedVenue


class BingxCapabilityTests(unittest.TestCase):
    def test_old_worker_can_only_offer_the_capabilities_it_advertised(self):
        from contextlib import closing
        from execution.spread_audit import require_entry_worker
        from execution.worker import publish_heartbeat

        with tempfile.TemporaryDirectory() as directory, closing(open_ledger(Path(directory))) as db:
            publish_heartbeat(db, 1000)
            db.execute("UPDATE bingx_sweep_execution_worker SET heartbeat=999")
            config = {"venue": "bingx"}
            for policy in ({"exitMode": "sweep_wick_3r"}, {"bingxEntryMode": "market"}, {"bingxExitMode": "gtc_chase"}):
                with self.subTest(policy=policy), self.assertRaises(ExecutionError):
                    require_entry_worker(db, policy, 1000, account=config)
            require_entry_worker(db, {"bingxEntryMode": "passive_gtc_chase"}, 1000, account=config)
            receipt = {"campaignId": "bybit-abc-zustmme.bybit.pivot_sweep.v6-p123"}
            db.execute("UPDATE bingx_order_types_worker SET heartbeat=999")
            with self.assertRaisesRegex(ExecutionError, "V6-A"):
                require_entry_worker(db, {}, 1000, account=config, research_terms=receipt)
            publish_heartbeat(db, 2000)
            require_entry_worker(db, {}, 2000, account=config, research_terms=receipt)
            require_entry_worker(db, {"exitMode": "sweep_wick_3r", "bingxEntryMode": "market",
                                      "bingxExitMode": "gtc_chase"}, 2000, account=config)


class TargetChaseTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(folder)
        self.db = open_ledger(self.root)
        self.addCleanup(lambda: self.db.close())
        self.now = 120000
        self.v = SimulatedVenue(lambda: self.now)
        self.v.allowed.append(True)
        self.last = D(100)
        self.v.sweep_last_price = lambda symbol: self.last
        self.bid, self.ask = D("102.8"), D("103.5")
        self.v.book = lambda symbol: dict(time=self.now, receivedAt=self.now, bids=[(self.bid, 1)], asks=[(self.ask, 1)])
        self.db.execute("INSERT INTO accounts(id,venue,env,alias,uid,mode) VALUES('a','bingx','vst','a','uid','live')")
        self.snap = dict(oneWay=True, accountId="uid")
        self.pos = dict(symbol="BTC-USDT", signal_symbol="BTCUSDT", bar=10, campaign="c", due=0,
                        receipt="s", strategy="liq", mapping="v", side="buy", net=D(1))
        self.target = D(103)
        self.bracket = dict(entry="root", tick=".1")
        engine.reserve_order(self.db, client="root", account="a", purpose="entry", parent=None,
                             side="buy", qty=1, price=100, reserved=1, at=10, campaign_id="c",
                             symbol="BTC-USDT", signal_symbol="BTCUSDT", receipt="s", strategy="liq", bar=10, due=0, mapping="v")
        self.db.execute("UPDATE orders SET status='filled', filled='1' WHERE client_id='root'")
        self.db.execute("INSERT INTO sweep_brackets(entry,tick,stop,target) VALUES('root','.1','99','103')")
        self.db.execute("INSERT INTO bingx_sweep_protection(entry,exit_mode) VALUES('root','gtc_chase')")
        from execution.bingx_sweep import reserve_target
        self.client = reserve_target(self.db, self.account(), "root", self.pos, self.target, D(1), 100)
        engine.dispatch(self.db, self.v, self.client, time_in_force="GTC")
        self.v.orders[self.client].update(orderType="LIMIT", reduceOnly=True, price=self.target, positionSide="BOTH")

    def account(self):
        return engine.account_for(self.db, "a")

    def run_follow(self):
        order = self.db.execute("SELECT * FROM orders WHERE client_id=?", (self.client,)).fetchone()
        return chase.follow(self.db, self.account(), self.snap, self.v, self.bracket, self.pos, order, self.target, self.now)

    def test_latches_at_target_keeps_marketable_order_and_restarts_after_partial_cancel(self):
        self.run_follow()
        self.assertFalse(self.v.cancellations)
        self.bid = D("103.1")
        self.run_follow()
        self.assertFalse(self.v.cancellations)
        self.bid = D("102.8")
        self.run_follow()
        self.assertEqual(self.v.cancellations, [("BTC-USDT", self.client)])
        # The DELETE raced a partial fill. The next worker must wait for both
        # the terminal venue state and the updated position before replacing it.
        self.v.orders[self.client]["filledQty"] = D(".4")
        self.now += 100
        self.run_follow()
        self.assertEqual(len(self.v.calls), 1)
        self.db.execute("UPDATE orders SET status='cancelled',filled='.4' WHERE client_id=?", (self.client,))
        self.run_follow()
        self.assertEqual(len(self.v.calls), 1)
        self.db.close()
        self.db = open_ledger(self.root)
        self.pos["net"] = D(".6")
        self.bid, self.ask = D("102.6"), D("102.9")
        self.run_follow()
        self.assertEqual(self.v.calls[-1][1:4], ("sell", D(".6"), D(103)))
        self.assertTrue(self.v.calls[-1][-1])
        self.assertEqual(self.v.orders[self.v.calls[-1][4]]["timeInForce"], "GTC")
        self.run_follow()
        self.assertEqual(len(self.v.calls), 2)
        projected = engine.projection(self.db, {})["accounts"][0]["orders"]
        self.assertEqual([o["timeInForce"] for o in projected if o["purpose"] == "exit"], ["GTC", "GTC"])

    def test_short_chase_respects_maximum_buyback_price(self):
        self.pos.update(net=D(-1), side="sell")
        self.target = D(97)
        self.bid, self.ask = D("96.8"), D("97.1")
        self.last = D(97)
        self.db.execute("UPDATE orders SET price='97',side='buy' WHERE client_id=?", (self.client,))
        self.v.orders[self.client].update(price=self.target, side="buy")
        self.run_follow()
        self.assertEqual(len(self.v.cancellations), 1)
        self.now += chase.REPRICE_MS
        self.db.execute("UPDATE orders SET status='cancelled' WHERE client_id=?", (self.client,))
        self.bid, self.ask = D("97.4"), D("97.6")
        self.run_follow()
        self.assertEqual(self.v.calls[-1][1:4], ("buy", D(1), D(97)))

    def test_quiet_contract_keeps_target_and_restores_it_during_a_quote_gap(self):
        from unittest.mock import patch
        from execution.venue_http import VenueReadTransientError

        with patch.object(self.v, "sweep_last_price", side_effect=VenueReadTransientError("Stale LAST")):
            self.assertTrue(self.run_follow())
        self.assertFalse(self.v.cancellations)
        self.last = self.target
        self.run_follow()
        self.db.execute("UPDATE orders SET status='cancelled' WHERE client_id=?", (self.client,))
        with patch.object(self.v, "book", side_effect=VenueReadTransientError("Book unavailable")):
            self.run_follow()
        self.assertEqual(self.v.calls[-1][1:4], ("sell", D(1), self.target))

    def test_external_amend_or_cancel_is_never_chased(self):
        self.last = D(103)
        self.v.orders[self.client]["reduceOnly"] = False
        with self.assertRaisesRegex(ExecutionError, "differs"):
            self.run_follow()
        self.db.execute("UPDATE orders SET status='cancelled' WHERE client_id=?", (self.client,))
        self.assertFalse(self.run_follow())
        self.assertFalse(self.v.cancellations)
        self.assertEqual(len(self.v.calls), 1)

    def test_disarming_still_services_a_stop_after_the_trade_went_flat(self):
        from execution.allocation import campaign_unsettled

        self.db.execute("UPDATE orders SET status='cancelled', filled='0'")
        self.assertTrue(campaign_unsettled(self.db, "a"))
        self.assertFalse(campaign_unsettled(self.db, "another-account"))
        self.db.execute("UPDATE bingx_sweep_protection SET retired=? WHERE entry='root'", (self.now,))
        self.assertFalse(campaign_unsettled(self.db, "a"))
