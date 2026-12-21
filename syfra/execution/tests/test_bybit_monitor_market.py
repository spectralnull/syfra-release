import json
import unittest
from contextlib import contextmanager
from decimal import Decimal as D
from unittest.mock import patch

from execution.bybit import BybitEntryExpired
from execution.engine import bybit_market_slippage, entry_books
from execution.quote_retries import WAITING
from execution.store import ExecutionError
from execution.tests import test_engine


class MarketVenue(test_engine.SimulatedVenue):
    def __init__(self, clock):
        super().__init__(clock)
        self.listed = {"BTCUSDT": "BTCUSDT"}
        self.tolerances = []
        self.entry_expiries = []
        self.max_market_qty = D("0.240")

    def instrument(self, symbol):
        return {**super().instrument(symbol), "maxMarketQty": self.max_market_qty}

    def monitor_top_book(self, symbol, *, reference=False):
        raise AssertionError("Unexpected Bybit ticker request")

    def place(self, symbol, side, qty, price, client_id, reduce_only, *, time_in_force="IOC", market_slippage=None,
              entry_expires_at=None):
        self.tolerances.append(market_slippage)
        self.entry_expiries.append(entry_expires_at)
        return super().place(symbol, side, qty, price, client_id, reduce_only, time_in_force=time_in_force)


class BybitMonitorMarketTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(test_engine.CFG, venue="bybit", environment="mainnet"))
        self.sim = sim = test_engine.EngineTest()
        sim.setUp()
        self.addCleanup(sim.doCleanups)
        self.venue = sim.v = MarketVenue(lambda: sim.t)
        sim.connect_arm()

    def configure_policy(self, **terms):
        # Exercise the dispatcher independently of the research consent UI.
        db = self.sim.db
        policy = json.loads(db.execute("SELECT policy FROM accounts WHERE id='desk'").fetchone()[0])
        policy.update(terms)
        db.execute("UPDATE accounts SET policy=? WHERE id='desk'", (json.dumps(policy),))

    def enable_market(self, **terms):
        self.configure_policy(bybitEntryMode="market", **terms)

    def waves_long(self):
        sim = self.sim
        self.configure_policy(maxQuoteAgeMs=1000)
        self.venue.listed["WAVESUSDT"] = "WAVESUSDT"
        bar = 100 * test_engine.BAR
        sim.add_signal(bar=bar, symbol="WAVESUSDT")
        with sim.src:
            sim.src.execute("""UPDATE live_signal_events SET payload=json_set(payload,
                '$.available_at_ms', ?, '$.entry_window_seconds', 120, '$.valid_until_ms', ?)""",
                            (bar + 12_326, bar + 120_001))
        sim.t = bar + 19_326
        sim.beat()
        book = self.venue.book("WAVESUSDT")
        stale_depth = {**book, "time": sim.t - 2637, "receivedAt": sim.t - 1}
        # Different price from the depth response to verify repricing before dispatch.
        top = {**book, "bids": [(D(101), D(10))], "asks": [(D("101.05"), D(10))]}
        return stale_depth, top

    def assert_waves_long_sent_once(self, *, market):
        if market:
            self.enable_market()
        depth, ticker = self.waves_long()
        with (patch.object(self.venue, "book", return_value=depth) as read_depth,
              patch.object(self.venue, "monitor_top_book", return_value=ticker) as read_top,
              patch("execution.engine.time.sleep") as sleep):
            view = self.sim.cycle()
        self.assertEqual(len(self.venue.calls), 1, (view["activity"], view["error"]))
        self.assertEqual(read_depth.call_count, 1)
        self.assertEqual(read_top.call_count, 1)
        self.assertEqual(read_top.call_args.args[0], "WAVESUSDT")
        sleep.assert_not_called()
        self.sim.cycle()
        self.assertEqual(len(self.venue.calls), 1)
        order, = view["orders"]
        self.assertEqual(order["symbol"], "WAVESUSDT")
        self.assertEqual(self.venue.calls[0][1], "buy")
        self.assertEqual(self.venue.entry_expiries, [100 * test_engine.BAR + 120_001])
        if market:
            self.assertEqual((order["orderType"], self.venue.tolerances), ("Market", [("Percent", D(".10"))]))
        else:
            self.assertEqual((order["orderType"], D(order["limitPrice"])), ("Limit", D("101.15")))

    def test_bybit_ioc_reprices_waves_from_current_ticker_after_old_depth(self):
        self.assert_waves_long_sent_once(market=False)

    def test_bybit_market_reprices_waves_from_current_ticker_after_old_depth(self):
        self.assert_waves_long_sent_once(market=True)

    def test_stale_ticker_and_stale_final_depth_do_not_dispatch(self):
        stale, _ = self.waves_long()
        with (patch.object(self.venue, "book", return_value=stale) as depth,
              patch.object(self.venue, "monitor_top_book", return_value=stale) as ticker,
              patch("execution.engine.time.sleep")):
            view = self.sim.cycle()
        self.assertEqual((depth.call_count, ticker.call_count), (2, 1))
        self.assertEqual(view["activity"][0]["reason"], WAITING)
        self.assertEqual((self.venue.calls, view["orders"]), ([], []))

    def test_wide_spread_on_current_ticker_blocks_order(self):
        stale, top = self.waves_long()
        top["asks"] = [(D(110), D(10))]
        with (patch.object(self.venue, "book", return_value=stale),
              patch.object(self.venue, "monitor_top_book", return_value=top)):
            view = self.sim.cycle()
        self.assertIn("bid/ask spread exceeds limit", view["activity"][0]["reason"])
        self.assertEqual((self.venue.calls, view["orders"]), ([], []))

    def test_insufficient_best_level_requires_new_full_depth(self):
        stale, top = self.waves_long()
        top["asks"] = [(D("101.05"), D(".002"))]
        with (patch.object(self.venue, "book", side_effect=[stale, top]) as depth,
              patch.object(self.venue, "monitor_top_book", return_value=top),
              patch("execution.engine.time.sleep")):
            view = self.sim.cycle()
        self.assertEqual(depth.call_count, 2)
        self.assertIn("Insufficient depth", view["activity"][0]["reason"])
        self.assertEqual((self.venue.calls, view["orders"]), ([], []))

    def test_minimum_notional_applies_at_ticker_price(self):
        stale, top = self.waves_long()
        instrument = {**self.venue.instrument("WAVESUSDT"), "minNotional": D(101)}
        with (patch.object(self.venue, "book", return_value=stale),
              patch.object(self.venue, "monitor_top_book", return_value=top) as ticker,
              patch.object(self.venue, "instrument", return_value=instrument)):
            view = self.sim.cycle()
        self.assertEqual(ticker.call_count, 1)
        self.assertIn("Quantity below venue minimum", view["activity"][0]["reason"])
        self.assertEqual((self.venue.calls, view["orders"]), ([], []))

    def test_ticker_arriving_after_deadline_cannot_open(self):
        stale, top = self.waves_long()

        def after_expiry(symbol, *, reference=False):
            self.sim.t = 100 * test_engine.BAR + 120_001
            self.sim.beat()
            return {**top, "time": self.sim.t, "receivedAt": self.sim.t}

        with (patch.object(self.venue, "book", return_value=stale),
              patch.object(self.venue, "monitor_top_book", side_effect=after_expiry)):
            view = self.sim.cycle()
        self.assertIn("expired before dispatch", view["activity"][0]["reason"])
        self.assertEqual((self.venue.calls, view["orders"]), ([], []))

    def test_dispatch_lock_delay_reprices_before_reserving_order(self):
        _, top = self.waves_long()
        waits = 0

        @contextmanager
        def slow_dispatch_lock(*_):
            nonlocal waits
            if not waits:
                self.sim.t += 1_001
            waits += 1
            yield

        def current_ticker(_symbol):
            self.assertEqual(self.sim.db.execute("SELECT count(*) FROM orders").fetchone()[0], 0)
            return {**top, "time": self.sim.t, "receivedAt": self.sim.t}

        with (patch.object(self.venue, "book", return_value=top) as depth,
              patch.object(self.venue, "monitor_top_book", side_effect=current_ticker) as ticker,
              patch("execution.engine.dispatch_lock", slow_dispatch_lock)):
            view = self.sim.cycle()
        self.assertEqual((depth.call_count, ticker.call_count), (1, 1))
        self.assertEqual(len(self.venue.calls), 1, view["activity"])
        self.assertEqual(len(view["orders"]), 1)

    def test_expiry_at_signing_releases_reservation_without_ambiguous_order(self):
        self.waves_long()
        with patch.object(self.venue, "place", side_effect=BybitEntryExpired("Bybit entry receipt expired before dispatch.")):
            view = self.sim.cycle()
        self.assertEqual(self.venue.calls, [])
        self.assertEqual(view["orders"][0]["status"], "rejected")
        self.assertIn("expired before dispatch", view["activity"][0]["reason"])
        self.assertIsNone(view["error"])

    def test_testnet_ticker_reads_mainnet_reference_and_testnet_destination_separately(self):
        def ticker(symbol, *, reference=False):
            return (symbol, "mainnet" if reference else "testnet")

        with patch.object(self.venue, "monitor_top_book", side_effect=ticker):
            books = entry_books(self.venue, {"venue": "bybit", "env": "testnet"},
                                "BTCUSDT", "BTCUSDT", top_only=True)
        self.assertEqual(books, (("BTCUSDT", "mainnet"), ("BTCUSDT", "testnet")))

    def test_market_buy_sized_for_market_lot_and_partial_fill_closes_at_due_time(self):
        sim = self.sim
        self.enable_market()
        sim.add_signal()
        view = sim.cycle()
        self.assertEqual(len(self.venue.calls), 1, (view["activity"], view["error"]))
        symbol, side, qty, price, client, reduce = self.venue.calls[0]
        self.assertEqual((symbol, side, qty, price, reduce), ("BTCUSDT", "buy", self.venue.max_market_qty, None, False))
        self.assertEqual(self.venue.tolerances, [("Percent", D("0.10"))])
        order = view["orders"][0]
        self.assertEqual((order["orderType"], order["limitPrice"]), ("Market", None))
        row = sim.db.execute("SELECT reserved, due FROM orders WHERE client_id=?", (client,)).fetchone()
        self.assertGreater(D(row["reserved"]), D(0))
        self.venue.fill(client, D("0.120"), "cancelled")
        sim.cycle()
        sim.t = row["due"]
        sim.beat()
        sim.cycle()
        self.assertEqual(len(self.venue.calls), 2)
        self.assertEqual(self.venue.calls[1][1:4], ("sell", D("0.120"), None))
        self.assertTrue(self.venue.calls[1][-1])
        self.assertIsNone(self.venue.tolerances[1])

    def test_ten_monitor_margin_slots_use_each_bybit_contracts_confirmed_leverage(self):
        sim = self.sim
        self.enable_market(positionSizing="margin_per_slot", budgetUsdt="1000", orderCapUsdt="100",
                           maxPositions=10, maxLeverage="10")
        sim.db.execute("UPDATE balance_allocations SET monitor='1000',manual='0'")
        self.venue.max_market_qty = D(100)
        read_account = self.venue.account
        symbols = [f"COIN{i}USDT" for i in range(11)]
        settings = {symbol: D(5 if i % 2 else 10) for i, symbol in enumerate(symbols)}
        self.venue.listed.update({s: s for s in symbols})

        def confirmed(contract_ids):
            return {**read_account(contract_ids), "leverages": {s: settings[s] for s in contract_ids}}

        with patch.object(self.venue, "account", side_effect=confirmed):
            for symbol in symbols:
                sim.add_signal(symbol=symbol)
                view = sim.cycle()
        self.assertIsNone(view["error"])
        self.assertEqual(len(self.venue.calls), 10)
        self.assertIn("already reserved", view["activity"][0]["reason"])
        legs = sim.db.execute("SELECT symbol,qty,reserved,notional,leverage FROM orders JOIN monitor_margin_entries USING(client_id)")
        for leg in legs:
            self.assertEqual(D(leg["leverage"]), settings[leg["symbol"]])
            self.assertGreater(D(leg["reserved"]), D("99.9"))
            self.assertLessEqual(D(leg["reserved"]), D(100))
            nominal = D(leg["notional"])
            self.assertGreater(nominal, 97 * settings[leg["symbol"]])
            self.assertLess(nominal, 100 * settings[leg["symbol"]])
            self.assertEqual(nominal / D(leg["leverage"]) + nominal * D(".002"), D(leg["reserved"]))
        self.assertLessEqual(D(view["allocation"]["monitorUsedUsdt"]), D(1000))
        self.assertEqual(D(view["allocation"]["manualUsedUsdt"]), 0)

    def test_short_with_lost_ack_is_reconciled_without_a_second_order(self):
        self.enable_market()
        self.sim.add_signal(side="short")
        self.venue.fail_after_send = True
        self.sim.cycle()
        self.sim.cycle()
        self.assertEqual(len(self.venue.calls), 1)
        self.assertEqual((self.venue.calls[0][1], self.venue.calls[0][3], self.venue.calls[0][-1]), ("sell", None, False))
        self.assertEqual(self.venue.tolerances, [("Percent", D("0.10"))])

    def test_legacy_bybit_entry_still_sends_priced_ioc(self):
        self.sim.add_signal()
        view = self.sim.cycle()
        self.assertEqual(len(self.venue.calls), 1, view["activity"])
        self.assertIsNotNone(self.venue.calls[0][3])
        self.assertEqual(self.venue.tolerances, [None])
        self.assertEqual(view["orders"][0]["orderType"], "Limit")

    def test_tolerance_rounds_down_or_uses_ticks_without_widening_the_policy(self):
        book = self.venue.book("BTCUSDT")
        inst = self.venue.instrument("BTCUSDT")
        def guard(buy, tick, bps):
            return bybit_market_slippage({**test_engine.POLICY, "maxSlippageBps": bps}, {**inst, "tick": D(tick)},
                                         book, book, buy, self.sim.t)

        for buy in (True, False):
            with self.subTest(buy=buy):
                self.assertEqual(guard(buy, "0.04", "2.9"), ("Percent", D("0.02")))
                self.assertEqual(guard(buy, "0.001", "0.3"), ("TickSize", 3))
                with self.assertRaises(ExecutionError):
                    guard(buy, "0.01", "0.3")
