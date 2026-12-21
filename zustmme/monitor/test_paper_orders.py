"""Forward Bybit depth, simulated orders and protected exits in an isolated paper wallet."""
from contextlib import closing
from decimal import Decimal as D
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import paper
import paper_orders as orders
from market import STEP
import wallets
from test_wallets import request


NOW = 100 * STEP


def book(bid="100", ask="100.1", *, at=NOW + 10, last=None):
    return dict(bid=bid, ask=ask, last=last or bid, mark=bid, at=at, event=at, next_funding=at + 10 * STEP)


def candidate(entry="market", exit="market", *, risk=None):
    out = dict(symbol="BTCUSDT", strategy_id="s", campaign_id="demo", fixed_quote_usdt=250, fee_bps=5.5,
               slippage_bps=2, tick_size=".01", quantity_step=".001", minimum_quantity=".001",
               minimum_notional_usdt=5, entry_window_seconds=120, max_positions=20, hold_bars=8,
               paper_execution=dict(entryMode=entry, exitMode=exit, maxSpreadBps=15,
                                    leverage=10, positionSizing="margin_per_slot"))
    if risk is not None:
        out.update(exit_mode=orders.BRACKET, risk_multiple=risk, hold_bars=None)
    return out


def receipt(side="long"):
    return dict(side=side, bar_end=NOW, receipts={side: dict(id="signal-" + side, available_at=NOW + 1,
                valid_until=NOW + 120001, features={"exit_mode": orders.BRACKET,
                "sweep_stop_price": "95" if side == "long" else "103", "zone_source": "pivot_proxy"})})


class PaperOrders(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.folder / "wallet.sqlite3"
        self.restart()
        self.obs = {}

    def restart(self):
        self.db = self.enterContext(closing(sqlite3.connect(self.path)))
        self.st = paper.ledger(self.db)

    def enter(self, spec, side="long", q=None):
        with self.db:
            ok = paper.enter(self.db, self.st, spec, receipt(side), q or book(), self.obs)
            paper.save(self.db, self.st)
        return ok

    def advance(self, sym, q):
        with self.db:
            orders.advance_entry(self.db, self.st, sym, q, paper.open_position, paper.marked_equity(self.st))
            paper.save(self.db, self.st)

    def mark(self, sym, q):
        with self.db:
            paper.update_position(self.db, self.st, self.st["positions"][sym], q)
            paper.save(self.db, self.st)

    def test_market_entry_uses_its_side_book_and_slot_margin(self):
        self.assertTrue(self.enter(candidate()))
        pos, = self.st["positions"].values()
        self.assertEqual(pos["price"], "100.13")
        self.assertLessEqual(D(pos["margin_usdt"]) + D(pos["entry_fee"]), 50)
        self.assertGreater(D(pos["quantity"]) * D(pos["price"]), 495)
        self.assertEqual(pos["leverage"], "10")
        self.assertEqual(orders.load(self.db, self.obs["paper_order_id"])["status"], "filled")
        self.mark("BTCUSDT", book("106", "106.02", at=NOW+8*STEP))
        self.assertFalse(self.st["positions"])
        close, = [o for o in orders.recent(self.db) if o["purpose"] == "exit"]
        self.assertEqual((close["mode"], close["fill_price"]), ("market", "105.97"))
        fills = [json.loads(row[0]) for row in self.db.execute("SELECT value FROM fills ORDER BY id")]
        self.assertEqual([(f["action"], f["leverage"]) for f in fills], [("open", "10"), ("close", "10")])

    def test_twenty_slots_include_both_working_orders_and_open_positions(self):
        for i in range(20):
            policy = candidate("market" if i % 2 else "limit_gtc")
            self.assertTrue(self.enter(dict(policy, symbol=f"T{i}USDT")))
        self.assertEqual((len(self.st["positions"]), len(self.st["pending_entries"])), (10, 10))
        self.assertLessEqual(orders.committed(self.st), D(self.st["cash"]))
        self.assertFalse(self.enter(dict(candidate(), symbol="EXTRAUSDT")))
        self.assertEqual(self.obs["paper_entry_reason"], "position_limit_reached")

    def test_gtc_survives_restart_reserves_a_slot_and_expires_exactly_once(self):
        spec = candidate("limit_gtc")
        spec["max_positions"] = 1
        self.assertTrue(self.enter(spec))
        reserve = orders.committed(self.st)
        self.assertGreater(reserve, 990)
        self.assertFalse(self.enter(dict(spec, symbol="ETHUSDT")))
        self.assertEqual(self.obs["paper_entry_reason"], "position_limit_reached")
        self.db.close()
        self.restart()
        self.assertEqual(orders.committed(self.st), reserve)
        # Replaying the admission quote cannot fill or reprice a resting order.
        self.advance("BTCUSDT", book("99", "99.9"))
        self.assertFalse(self.st["positions"])
        self.advance("BTCUSDT", book("99", "99.9", at=NOW+120001))
        self.assertEqual(orders.committed(self.st), 0)
        order, = orders.recent(self.db)
        self.assertEqual((order["status"], order["reason"]), ("cancelled", "entry_window_expired"))
        self.assertFalse(self.st["positions"])
        self.assertFalse(self.enter(spec))
        self.assertEqual(self.obs["paper_entry_reason"], "order_already_recorded")

    def test_spread_blocks_admission_and_a_pending_entry_fill(self):
        spec = candidate("limit_gtc")
        self.assertFalse(self.enter(spec, q=book("100", "100.16")))
        self.assertEqual(self.obs["paper_entry_reason"], "spread_exceeds_limit")
        self.assertTrue(self.enter(spec))
        self.advance("BTCUSDT", book("98", "99.98", at=NOW+11))
        self.assertFalse(self.st["positions"])
        self.advance("BTCUSDT", book("99.98", "99.99", at=NOW+12))
        self.assertEqual(self.st["positions"]["BTCUSDT"]["price"], "100")

    def test_monitor_override_bounded_chase_and_signal_deadline(self):
        settings = {"entry": {"mode": "chase_continuous", "expirySeconds": 15, "maxAttempts": 2},
                    "exit": {"mode": "chase_once", "expirySeconds": 5}}
        native = candidate()
        spec = orders.with_execution_methods(native, settings)
        self.assertEqual(native["paper_execution"]["entryMode"], "market")
        self.assertTrue(self.enter(spec, "short"))
        for i in range(3):
            self.advance("BTCUSDT", book(str(D("99.9")-i), str(D("99.91")-i), at=NOW+11+i))
        order_id = self.obs["paper_order_id"]
        row = orders.load(self.db, order_id)
        self.assertEqual((row["amendments"],row["limit_price"]), (2,"98.91"))
        self.db.close()
        self.restart()
        self.advance("BTCUSDT", book("97.9", "97.91", at=NOW+15010))
        self.assertEqual(orders.load(self.db, order_id)["status"], "open")
        self.advance("BTCUSDT", book("101", "101.01", at=NOW+15012))
        self.assertEqual(orders.load(self.db, order_id)["reason"], "chase_window_expired")
        self.assertEqual(orders.committed(self.st), 0)
        spec = dict(spec, symbol="ETHUSDT", entry_window_seconds=5)
        self.assertTrue(self.enter(spec))
        self.advance("ETHUSDT", book(at=NOW+5001))
        self.assertEqual(orders.load(self.db, self.obs["paper_order_id"])["reason"], "entry_window_expired")

    def test_expired_target_is_not_reopened_and_stop_remains_armed(self):
        methods = {"entry": {"mode": "market"}, "exit": {"mode": "chase_once", "expirySeconds": 2}}
        self.assertTrue(self.enter(orders.with_execution_methods(candidate(risk=3), methods)))
        p = self.st["positions"]["BTCUSDT"]
        self.mark("BTCUSDT", book("116", "116.01", at=NOW+20))
        self.mark("BTCUSDT", book("115.9", "115.91", at=NOW+21))
        self.assertEqual(orders.load(self.db,p["target_order_id"])["amendments"], 1)
        # Timer runs even when the exchange event is repeated.
        self.mark("BTCUSDT", dict(book("116", "116.01", at=NOW+2021), event=NOW+21))
        self.db.close()
        self.restart()
        self.mark("BTCUSDT", book("120", "120.01", at=NOW+2021))
        self.assertEqual(orders.load(self.db,p["target_order_id"])["reason"], "chase_window_expired")
        self.assertEqual(orders.load(self.db,p["stop_order_id"])["status"], "waiting_trigger")
        self.mark("BTCUSDT", book("94", "94.01", at=NOW+2022))
        self.assertFalse(self.st["positions"])
        self.assertEqual(orders.load(self.db,p["target_order_id"])["reason"], "chase_window_expired")

    def test_ioc_partial_entry_and_target_then_stop_account_exactly_once(self):
        spec = orders.with_execution_methods(candidate(risk=3), {"entry":{"mode":"ioc"},"exit":{"mode":"ioc"}})
        self.assertTrue(self.enter(spec, q=dict(book(), ask_size="0.7014")))
        p = self.st["positions"]["BTCUSDT"]
        self.assertEqual(D(p["quantity"]), D(".701"))
        self.assertEqual(orders.load(self.db,p["entry_order_id"])["status"], "partially_filled_cancelled")
        self.mark("BTCUSDT", dict(book("116", "116.01", at=NOW+15), bid_size=".255"))
        self.assertEqual(D(p["quantity"]), D(".446"))
        self.assertEqual(D(orders.load(self.db,p["stop_order_id"])["quantity"]), D(".446"))
        self.assertEqual(orders.load(self.db,p["target_order_id"])["status"], "partially_filled_cancelled")
        self.assertEqual(D(p["margin_usdt"]), D(".446")*D(p["price"])/10)
        self.db.close()
        self.restart()
        self.mark("BTCUSDT", dict(book("116", "116.01", at=NOW+16), bid_size="5"))
        self.assertEqual(D(self.st["positions"]["BTCUSDT"]["quantity"]), D(".446"))
        self.mark("BTCUSDT", book("94", "94.01", at=NOW+17))
        self.assertFalse(self.st["positions"])
        trade = json.loads(self.db.execute("SELECT value FROM trades").fetchone()[0])
        self.assertEqual(D(trade["quantity"]), D(".701"))
        self.assertEqual(D(trade["net_before_funding"]), D(self.st["cash"]) - 1000)
        self.assertEqual(orders.load(self.db,p["target_order_id"])["reason"], "ioc_remainder_cancelled")

    def test_funding_accrued_before_partial_ioc_is_apportioned_at_settlement(self):
        import market

        spec = orders.with_execution_methods(candidate(risk=3), {"entry":{"mode":"ioc"},"exit":{"mode":"ioc"}})
        self.assertTrue(self.enter(spec, q=dict(book(), ask_size="1", next_funding=NOW+15)))
        self.mark("BTCUSDT", dict(book("116", "116.01", at=NOW+20), bid_size=".25"))
        history = ({"list":[{"symbol":"BTCUSDT", "fundingRateTimestamp":str(NOW+15)}]}, None, None, None)
        with patch.object(market, "public", return_value=history), \
                patch.object(paper, "funding_record", return_value=(D(".01"),D("100"))):
            paper.reconcile(self.st, self.db)
        pos = self.st["positions"]["BTCUSDT"]
        self.assertEqual(D(pos["funding_posted"]), -1)
        self.assertEqual(D(pos["closed_funding"]), D("-.25"))
        self.mark("BTCUSDT", book("94", "94.01", at=NOW+22))
        trade = json.loads(self.db.execute("SELECT value FROM trades").fetchone()[0])
        self.assertEqual(D(trade["funding_usdt"]), -1)
        self.assertEqual(D(trade["net_before_funding"]) - 1, D(self.st["cash"]) - 1000)

    def test_ioc_is_cancelled_immediately_without_size(self):
        self.assertTrue(self.enter(candidate(entry="ioc")))
        self.assertFalse(self.st["positions"])
        self.assertEqual(orders.committed(self.st), 0)
        self.assertEqual(orders.load(self.db,self.obs["paper_order_id"])["reason"], "ioc_unfilled")

    def test_gtc_chase_once_and_continuous_use_distinct_limits(self):
        for i, (mode, expected, amendments) in enumerate((("limit_gtc", "100.1", 0),
                ("chase_once", "99.91", 1), ("chase_continuous", "99.81", 2))):
            with self.subTest(mode=mode):
                spec = dict(candidate(mode), symbol=f"C{i}USDT")
                self.assertTrue(self.enter(spec, "short"))
                self.advance(spec["symbol"], book("99.9", "99.91", at=NOW+11))
                self.advance(spec["symbol"], book("99.8", "99.81", at=NOW+12))
                order = orders.load(self.db, self.obs["paper_order_id"])
                self.assertEqual((order["limit_price"], order["amendments"]), (expected, amendments))
                self.advance(spec["symbol"], book("100.1", "100.12", at=NOW+13))
                self.assertEqual(self.st["positions"][spec["symbol"]]["price"], expected)

    def test_rr_calculated_from_fill_and_other_leg_cancelled_for_both_directions(self):
        for i, multiple in enumerate([3, 6, 10, 20]):
            for side in ("long", "short"):
                sym = f"{side}{i}USDT"
                with self.subTest(multiple=multiple, side=side):
                    q = book("100", "100.01")
                    self.assertTrue(self.enter(dict(candidate(risk=multiple), symbol=sym), side, q))
                    p = self.st["positions"][sym]
                    entry, stop, target = map(D, (p["entry_price"], p["stop_price"], p["target_price"]))
                    self.assertEqual(target, entry + multiple * (entry - stop))
                    self.assertIsNone(p["exit_ms"])
                    self.mark(sym, book(str(target), str(target + D(".01")), at=NOW+20))
                    self.assertEqual(orders.load(self.db, p["target_order_id"])["status"], "filled")
                    self.assertEqual(orders.load(self.db, p["stop_order_id"])["status"], "cancelled")
                    self.assertNotIn(sym, self.st["positions"])

    def test_stop_preempts_pending_target_chase_across_restart(self):
        self.assertTrue(self.enter(candidate(exit="chase_continuous", risk=3)))
        p = self.st["positions"]["BTCUSDT"]
        self.mark("BTCUSDT", book("116", "116.01", at=NOW+12))
        self.assertEqual(orders.load(self.db, p["target_order_id"])["status"], "open")
        self.mark("BTCUSDT", book("114", "114.01", at=NOW+13))
        self.assertEqual(orders.load(self.db, p["target_order_id"])["limit_price"], p["target_price"])
        self.db.close()
        self.restart()
        self.mark("BTCUSDT", book("93", "93.01", at=NOW+14))
        close, = list(self.db.execute("SELECT value FROM fills WHERE json_extract(value,'$.action')='close'"))
        self.assertEqual(json.loads(close[0])["reason"], "stop_loss")
        self.assertEqual(orders.load(self.db, p["stop_order_id"])["status"], "filled")
        self.assertEqual(orders.load(self.db, p["target_order_id"])["status"], "cancelled")

    def test_passive_stops_latch_suspend_working_target_and_resume_after_restart(self):
        for i, (mode, expected, count) in enumerate((("limit_gtc", "95.20", 0),
                ("chase_once", "95.10", 1), ("chase_continuous", "95.08", 2))):
            with self.subTest(stop_mode=mode):
                spec = dict(candidate(exit="chase_continuous", risk=3), symbol=f"STOP{i}USDT")
                spec["paper_execution"]["stopMode"] = mode
                sym = spec["symbol"]
                self.assertTrue(self.enter(spec))
                p = self.st["positions"][sym]
                self.mark(sym, book("116", "116.01", at=NOW+11))
                self.assertEqual(orders.load(self.db, p["target_order_id"])["status"], "open")
                reserve = orders.committed(self.st)
                self.mark(sym, book("94.90", "95.20", last="94.90", at=NOW+12))
                self.assertEqual(orders.committed(self.st), reserve)
                self.assertEqual(orders.load(self.db, p["target_order_id"])["status"], "suspended")
                self.assertEqual(orders.load(self.db, p["stop_order_id"])["triggered_ms"], NOW+12)
                self.db.close()
                self.restart()
                self.mark(sym, book("95.00", "95.10", last="95.05", at=NOW+13))
                self.mark(sym, book("94.98", "95.08", last="95.03", at=NOW+14))
                stop = orders.load(self.db, p["stop_order_id"])
                self.assertEqual((stop["mode"], stop["status"], stop["limit_price"], stop["amendments"]),
                                 (mode, "open", expected, count))
                self.assertEqual(orders.committed(self.st), reserve)
                self.mark(sym, book("116.0", "116.01", at=NOW+15))
                self.assertNotIn(sym, self.st["positions"])
                self.assertEqual(orders.load(self.db, p["target_order_id"])["status"], "cancelled")
                self.assertEqual(orders.load(self.db, p["stop_order_id"])["fill_price"], expected)
                close, = self.db.execute("SELECT value FROM fills WHERE json_extract(value,'$.action')='close' AND json_extract(value,'$.symbol')=?", (sym,))
                self.assertEqual(json.loads(close[0])["reason"], "stop_loss")

    def test_short_market_stop_latches_without_bbo_and_fills_once_when_ask_recovers(self):
        spec = candidate(risk=3)
        spec["paper_execution"]["stopMode"] = "market"
        self.assertTrue(self.enter(spec, "short"))
        p = self.st["positions"]["BTCUSDT"]
        self.mark("BTCUSDT", dict(book("104", "104.01", at=NOW+12), ask=None))
        self.assertEqual(orders.load(self.db, p["stop_order_id"])["status"], "open")
        self.assertEqual(orders.load(self.db, p["target_order_id"])["status"], "suspended")
        self.mark("BTCUSDT", book("99", "99.02", at=NOW+13))
        self.assertFalse(self.st["positions"])
        self.assertEqual(orders.load(self.db, p["stop_order_id"])["fill_price"], "99.04")
        self.assertEqual(orders.load(self.db, p["target_order_id"])["status"], "cancelled")

    def test_timed_chase_once_exit_keeps_position_until_bid_crosses(self):
        self.assertTrue(self.enter(candidate(exit="chase_once")))
        self.mark("BTCUSDT", book("105", "105.01", at=NOW+8*STEP))
        self.mark("BTCUSDT", book("104", "104.01", at=NOW+8*STEP+10))
        self.mark("BTCUSDT", book("103", "103.01", at=NOW+8*STEP+20))
        pos = self.st["positions"]["BTCUSDT"]
        order = orders.load(self.db, pos["exit_order_id"])
        self.assertEqual((order["status"], order["limit_price"], order["amendments"]), ("open", "104.01", 1))
        self.mark("BTCUSDT", book("104.02", "104.03", at=NOW+8*STEP+30))
        self.assertFalse(self.st["positions"])

    def test_approved_six_r_campaign_enters_from_factory_snapshot_on_bound_wallet(self):
        from factory.candidates import sweep_strategy
        from research_profile import DEFAULT_PROFILE, campaign_id
        from test_shared_entries import CATALOG, Feed, spec

        class BookFeed(Feed):
            def signals(self, strategy):
                sig = super().signals(strategy)
                sig["receipts"]["long"]["features"] = {"sweep_stop_price": "95", "exit_mode": orders.BRACKET}
                return dict(sig, bybit_reference_price="100.0", listing_version=["BTCUSDT", 100])

        entry = candidate(risk=6)["paper_execution"]
        profile = dict(DEFAULT_PROFILE, exitMode="sweep_wick_3r", riskRewardMultiple=6,
                       paperExecution=entry, maxPositions=20, entryWindowSeconds=120)
        campaign = campaign_id(CATALOG, profile)
        strategy = sweep_strategy("BTCUSDT", None, profile["fixedQuoteUsdt"], 6)
        feed = BookFeed()
        row = dict(spec(), hold_bars=None, exit_mode=orders.BRACKET, risk_multiple=6, paper_execution=entry,
                   strategy_id=strategy.name, strategy_def=strategy.model_dump(mode="json"), campaign_id=campaign)
        self.assertTrue(paper.approval(row, campaign, profile))
        self.assertFalse(paper.approval(dict(row, risk_multiple=3), campaign, profile))
        (self.folder / "factory.json").write_text(json.dumps(dict(campaign_id=campaign, approved=[row],
          profile=dict(rule_version=paper.RULE_ID, catalog_id=CATALOG, research_profile=profile))))
        policy = dict(paper.DEFAULT, paperWalletId="bound", researchProfile=profile, paperEntries=True,
                      monitorExecution={"entry":{"mode":"market"}, "exit":{"mode":"ioc"}})
        def cycle(at, wallet):
            feed.now = at
            with patch.object(paper, "DEFAULT", policy), patch.object(paper, "milliseconds", return_value=at), \
                    patch.object(paper, "quote", return_value=book(at=at)):
                return paper.cycle(self.db, feed, self.folder, wallet_id=wallet)
        cycle(NOW-STEP+10, "bound")
        self.assertFalse(cycle(NOW+10, "other")["positions"])
        with self.db:
            state = paper.ledger(self.db)
            state["selected_after_ms"] = NOW+15
            paper.save(self.db, state)
        snap = cycle(NOW+20, "bound")
        self.assertFalse(snap["errors"])
        self.assertEqual(snap["approved_count"], 1)
        self.assertEqual(snap["monitor_methods_protocol"], 1)
        pos, = snap["positions"]
        self.assertEqual(orders.load(self.db,pos["target_order_id"])["mode"], "ioc")
        self.assertEqual(pos["strategy_id"], strategy.name)
        self.assertEqual(D(pos["target_price"]), D(pos["entry_price"]) + 6*(D(pos["entry_price"]) - D("95")))
        self.assertEqual([(s["purpose"], s["status"]) for s in reversed(snap["orders"])],
                         [("stop", "waiting_trigger"), ("target", "waiting_trigger"), ("entry", "filled")])
        self.assertIsNotNone(snap["observations"][0]["paper_order_id"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM live_signals.live_signal_events").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM live_signals.decisions").fetchone()[0], 1)

    def test_pinned_campaign_ledger_is_independent_of_selected_portfolio(self):
        folder = self.folder / "monitor"
        wallets.command(folder, request("paper-create", "campaign", 0, initialCapitalUsdt="1000"))
        wallets.command(folder, request("paper-create", "other", 1, initialCapitalUsdt="3000"))
        class FixtureFeed:
            def __init__(self, db): pass
            def prepare(self, symbols, *, sweep_minutes=15): pass
            def close(self): pass
        with patch.object(sys, "argv", ["paper", "--state-dir", str(self.folder), "--once"]), \
                patch.object(paper.ControlGate, "policy", return_value=dict(paper.DEFAULT, paperWalletId="campaign")), \
                patch.object(paper, "Feed", FixtureFeed):
            paper.main()
        campaign = json.loads((folder / "status.json").read_text())
        displayed = json.loads((folder / "portfolio.json").read_text())
        self.assertEqual((campaign["wallet_id"], campaign["cash_usdt"]), ("campaign", 1000))
        self.assertEqual((displayed["wallet_id"], displayed["cash_usdt"]), ("other", 3000))
