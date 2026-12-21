import json
import tempfile
import unittest
from pathlib import Path

from execution.engine import projection
from execution.order_view import order_executions
from execution.position_view import linked_positions, recent_fills
from execution.store import open_ledger


class PositionViewTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = open_ledger(Path(folder.name))
        self.addCleanup(self.db.close)
        self.db.execute("INSERT INTO accounts(id,venue,env,alias) VALUES('fixture','bingx','vst','fixture')")
        self.bar = 0

    def order(self, entry, side, filled, parent=None, symbol="BTC-USDT", status="filled"):
        self.bar += 1
        self.db.execute(
            """
            INSERT INTO orders(client_id,account,signal_symbol,symbol,campaign,receipt,strategy,bar,due,
               purpose,parent,side,qty,reserved,mapping,created,status,venue_id,filled)
            VALUES(?, 'fixture','BTCUSDT',?,'campaign','signal',?,?,99,?,?,?,?,'100','v',?,?,?,?)
        """,
            (
                entry,
                symbol,
                parent or entry,
                self.bar,
                "exit" if parent else "entry",
                parent,
                side,
                filled,
                self.bar,
                status,
                entry + "-ex",
                filled,
            ),
        )

    def fill(self, order, id, side, qty, time, pnl="0", price="100", symbol="BTC-USDT"):
        trade = {
            "id": id,
            "orderId": order + "-ex",
            "symbol": symbol,
            "qty": qty,
            "price": price,
            "side": side,
            "fee": "0.2",
            "feeAsset": "USDT",
            "pnl": pnl,
            "time": time,
        }
        self.db.execute(
            "INSERT OR IGNORE INTO fills VALUES('fixture',?,?,?,?,?)",
            (symbol, id, order + "-ex", time, json.dumps(trade)),
        )

    def visible(self, qty=None, side="long"):
        snap = (
            []
            if qty is None
            else [
                {
                    "symbol": "BTC-USDT",
                    "quantity": qty,
                    "side": side,
                    "markPrice": "110",
                    "unrealizedPnl": "4",
                }
            ]
        )
        return linked_positions(self.db, "fixture", snap)

    def test_cancelled_manual_sell_and_separate_exchange_fill_appear_as_two_orders(self):
        self.order("gtc", "sell", "0.0000", status="cancelled")
        self.db.execute("UPDATE orders SET qty='0.0016',price='58490',receipt='manual:gtc'")
        self.fill("market", "trade", "sell", "0.0016", 2000, price="58242.9")
        config = {"fixture": {"venue": "bingx", "environment": "vst", "alias": "fixture"}}
        view = projection(self.db, config)["accounts"][0]
        local, = view["orders"]
        self.assertEqual((local["origin"], local["orderId"], local["status"], local["filledQty"]),
                         ("manual", "gtc-ex", "cancelled", "0.0000"))
        self.assertNotIn("confirmedFillQty", local)
        self.assertEqual(view["exchangeExecutions"], [{
            "symbol": "BTC-USDT", "orderId": "market-ex", "side": "sell", "time": 2000,
            "filledQty": "0.0016", "avgFillPrice": "58242.9", "origin": "external", "fillCount": 1,
        }])
        # A later fill for the actual local ID is shown exactly once, on that order.
        self.fill("gtc", "late", "sell", "0.0003", 3000, price="58490")
        view = projection(self.db, config)["accounts"][0]
        self.assertEqual(view["orders"][0]["confirmedFillQty"], "0.0003")
        self.assertEqual([o["orderId"] for o in view["exchangeExecutions"]], ["market-ex"])

    def test_venue_fills_are_grouped_before_paging_and_scoped_to_account_and_contract(self):
        self.fill("common", "earliest", "buy", "1", 1, price="70")
        for n in range(103):
            self.fill(str(n), "other-" + str(n), "buy", "1", n + 10)
        self.fill("common", "last", "buy", "2", 800, price="100")
        self.fill("common", "sol", "sell", "5", 900, price="23", symbol="SOL-USDT")
        self.db.execute("""INSERT INTO fills SELECT 'elsewhere',symbol,id,order_id,time,payload
                           FROM fills WHERE id='earliest'""")
        self.order("pending", "buy", "0", status="unknown")
        groups = order_executions(self.db, "fixture", [])
        self.assertEqual(len(groups), 100)
        self.assertEqual([(r["symbol"], r["orderId"], r["filledQty"], r["avgFillPrice"],
                           r["fillCount"], r["origin"]) for r in groups[:2]], [
            ("SOL-USDT", "common-ex", "5", "23", 1, "external"),
            ("BTC-USDT", "common-ex", "3", "90", 2, "unknown"),
        ])
        self.order("common", "sell", "0")
        # An older, or hidden, local order still owns its ID outside the Orders page.
        groups = order_executions(self.db, "fixture", [])
        self.assertNotIn(("BTC-USDT", "common-ex"), [(r["symbol"], r["orderId"]) for r in groups])

    def test_out_of_order_partial_fills_full_close_then_separate_reverse(self):
        self.order("first", "buy", "3")
        self.fill("first", "b", "buy", "2", 20, price="115")
        self.fill("first", "a", "buy", "1", 10)
        self.fill("first", "a", "buy", "1", 10)
        self.order("reduce", "sell", "1", "first")
        self.fill("reduce", "c", "sell", "1", 30, pnl="4")
        observed, field = self.visible("2")
        self.assertEqual(observed[0]["strategyId"], "first")
        (r,) = field["records"]
        self.assertEqual((r["quantity"], r["realizedPnl"], r["entryPrice"]), ("2", "4", "110"))
        self.assertEqual([e["kind"] for e in field["events"]], ["open", "adjust", "adjust"])
        self.order("last", "sell", "2", "first")
        self.fill("last", "d", "sell", "2", 40, pnl="2")
        self.order("second", "sell", "1")
        self.fill("second", "e", "sell", "1", 45)
        self.db.execute("INSERT INTO history_cursor VALUES('fixture','BTC-USDT',50)")
        _, field = self.visible("1", "short")
        by_id = {r["entryId"]: r for r in field["records"]}
        self.assertEqual((by_id["first"]["closedAt"], by_id["first"]["netPnl"]), (40, "5.2"))
        self.assertEqual((by_id["second"]["closedAt"], by_id["second"]["side"]), (None, "short"))
        self.assertEqual([e["kind"] for e in field["events"]], ["open", "adjust", "adjust", "close", "open"])
        self.db.execute("INSERT INTO funding VALUES('fixture','BTC-USDT','z',26,'{}')")
        self.assertNotIn("netPnl", self.visible("1", "short")[1]["records"][-1])

    def test_same_contract_multiple_strategies_and_unattributed_or_divergent_snapshot(self):
        self.order("A", "buy", "1")
        self.order("B", "buy", "1")
        self.fill("A", "a", "buy", "1", 10)
        self.fill("B", "b", "buy", "1", 20)
        observed, field = self.visible("2")
        self.assertNotIn("strategyId", observed[0])
        self.assertEqual([r["entryId"] for r in field["records"]], ["A", "B"])
        self.assertTrue(all("unrealizedPnl" not in r for r in field["records"]))
        for qty in [None, "3"]:
            obs, broken = self.visible(qty)
            self.assertTrue(broken["divergent"])
            self.assertEqual(broken["events"], [])
            self.assertEqual(broken["records"], [])
            self.assertTrue(all("strategyId" not in p for p in obs))

    def test_sweep_levels_follow_exact_monitor_entry_with_legacy_ledger_fallback(self):
        for entry in ("sweep", "timed", "manual"):
            self.order(entry, "buy", "1")
            self.fill(entry, entry + "-fill", "buy", "1", 10)
        self.db.execute("UPDATE orders SET receipt='manual:ticket' WHERE client_id='manual'")
        self.db.execute("INSERT INTO sweep_brackets(entry,stop,tick) VALUES('sweep','97.5','0.1')")
        self.db.execute("INSERT INTO sweep_brackets(entry,stop,tick,target) VALUES('manual','91','0.1','127')")
        observed, field = self.visible("3")
        self.assertNotIn("plannedStop", observed[0])
        lots = {r["entryId"]: r for r in field["records"]}
        self.assertEqual((lots["sweep"]["plannedStop"], lots["sweep"]["plannedTarget"]), ("97.5", None))
        self.assertNotIn("plannedStop", lots["timed"])
        self.assertNotIn("plannedStop", lots["manual"])
        self.db.execute("UPDATE sweep_brackets SET target='107.5' WHERE entry='sweep'")
        self.assertEqual(next(r for r in self.visible("3")[1]["records"] if r["entryId"] == "sweep")["plannedTarget"], "107.5")
        observed, unmatched = self.visible("4")
        self.assertFalse(unmatched["records"])
        self.assertNotIn("plannedTarget", observed[0])
        for table in ("bingx_sweep_protection", "bingx_target_chases", "sweep_brackets"):
            self.db.execute("DROP TABLE IF EXISTS " + table)
        self.assertTrue(all("plannedStop" not in r for r in self.visible("3")[1]["records"]))

    def test_unfilled_order_does_not_create_exposure_and_old_open_retains_all_fills(self):
        self.order("pending", "buy", "0", status="open")
        self.assertEqual(self.visible()[1]["records"], [])
        self.order("old", "buy", "2")
        self.fill("old", "old-first", "buy", "1", 1)
        self.fill("old", "old-second", "buy", "1", 2)
        for i in range(110):
            entry = "c" + str(i)
            self.order(entry, "sell", "1", symbol="X-USDT")
            self.fill(entry, entry + "-a", "sell", "1", 10 + i * 2, symbol="X-USDT")
            self.order(entry + "-exit", "buy", "1", entry, symbol="X-USDT")
            self.fill(entry + "-exit", entry + "-b", "buy", "1", 11 + i * 2, symbol="X-USDT")
        _, field = self.visible("2")
        self.assertEqual(len(field["records"]), 101)
        self.assertEqual(field["records"][0]["fillIds"], ["old-first", "old-second"])

    def test_reported_fill_without_confirmed_trade_withholds_strategy_attribution(self):
        self.order("known", "buy", "2")
        self.fill("known", "first", "buy", "2", 10)
        self.order("unseen", "buy", "1")
        observed, field = self.visible("2")
        self.assertTrue(field["divergent"])
        self.assertFalse(field["events"])
        self.assertNotIn("strategyId", observed[0])

    def test_one_net_exposure_retains_fill_backed_manual_and_monitor_lots(self):
        self.order("manual", "buy", "2")
        self.db.execute("UPDATE orders SET receipt='manual:ticket' WHERE client_id='manual'")
        self.fill("manual", "man-fill", "buy", "2", 10)
        self.order("campaign", "buy", "1")
        self.fill("campaign", "mon-fill", "buy", "1", 11)
        native, field = self.visible("3")
        self.assertFalse(field["divergent"])
        self.assertEqual(native[0]["origin"], "shared")
        records = {row["entryId"]: row for row in field["records"]}
        self.assertEqual(set(records), {"manual", "campaign"})
        self.assertEqual((records["manual"]["origin"], records["manual"]["notional"]), ("manual", "220"))
        self.assertEqual((records["campaign"]["origin"], records["campaign"]["notional"]), ("monitor", "110"))
        self.assertTrue(all("unrealizedPnl" not in row and "margin" not in row for row in records.values()))
        uncertain, divergent = self.visible("4")
        self.assertTrue(divergent["divergent"])
        self.assertEqual((divergent["records"], uncertain[0]["origin"]), ([], "unknown"))

    def test_manual_entry_and_reduction_keep_the_same_origin_in_positions_and_fills(self):
        self.order("operator", "sell", "2")
        self.db.execute("UPDATE orders SET receipt='manual:request',due=0 WHERE client_id='operator'")
        self.fill("operator", "open", "sell", "2", 10)
        self.order("reduce", "buy", "1", parent="operator")
        self.fill("reduce", "partial-close", "buy", "1", 20)
        snap, field = self.visible("1", side="short")
        entry = field["records"][0]
        self.assertEqual((entry["origin"], entry["manualEntryId"], entry["exitDueMs"]), ("manual", "operator", None))
        self.assertEqual(snap[0]["origin"], "manual")
        self.assertEqual([f["origin"] for f in recent_fills(self.db, "fixture")], ["manual", "manual"])
        self.db.execute("UPDATE orders SET receipt='test:legacy',due=99 WHERE client_id='operator'")
        _, field = self.visible("1", side="short")
        self.assertEqual((field["records"][0]["origin"], field["records"][0]["exitDueMs"]), ("manual", 99))
        self.db.execute("UPDATE orders SET receipt='original-monitor-receipt' WHERE client_id='operator'")
        _, field = self.visible("1", side="short")
        self.assertEqual(field["records"][0]["origin"], "monitor")
        self.assertNotIn("manualEntryId", field["records"][0])

    def test_confirmed_exchange_close_maps_exact_fills_and_keeps_order_origin(self):
        self.order("operator", "sell", "3")
        self.db.execute("UPDATE orders SET receipt='manual:open' WHERE client_id='operator'")
        self.fill("operator", "opened", "sell", "3", 10)
        self.fill("bingx", "one", "buy", "1", 30, pnl="3", price="97")
        self.fill("bingx", "two", "buy", "2", 31, pnl="5", price="97.5")
        self.fill("bingx", "other", "buy", "1", 32, pnl="0", price="100")
        self.db.executemany(
            "INSERT INTO external_close_fills(account,symbol,fill_id,entry_id) VALUES('fixture','BTC-USDT',?,'operator')",
            [("one",), ("two",)],
        )
        self.db.execute("INSERT INTO history_cursor VALUES('fixture','BTC-USDT',100)")
        snap, field = self.visible()
        self.assertEqual(snap, [])
        self.assertFalse(field["divergent"])
        position, = field["records"]
        self.assertEqual((position["entryId"], position["origin"], position["closeOrigin"]),
                         ("operator", "manual", "external"))
        self.assertEqual((position["quantity"], position["closedAt"], position["realizedPnl"], position["netPnl"]),
                         ("3", 31, "8", "7.4"))
        self.assertEqual(position["fillIds"], ["opened", "one", "two"])
        self.assertEqual(position["orderIds"], ["operator-ex", "bingx-ex"])
        self.assertEqual([e["kind"] for e in field["events"]], ["open", "adjust", "close"])
        self.assertEqual([f["origin"] for f in recent_fills(self.db, "fixture")], ["external"] * 3 + ["manual"])
        order, = order_executions(self.db, "fixture", [])
        self.assertEqual((order["orderId"], order["filledQty"], order["origin"]), ("bingx-ex", "4", "external"))
        self.order("later", "buy", "0", status="unknown")
        self.fill("another", "unverified", "buy", "1", 500)
        by_id = {f["id"]: f["origin"] for f in recent_fills(self.db, "fixture")}
        self.assertEqual((by_id["two"], by_id["unverified"]), ("external", "unknown"))
        origins = {o["orderId"]: o["origin"] for o in order_executions(self.db, "fixture", [])}
        self.assertEqual(origins, {"bingx-ex": "external", "another-ex": "unknown"})

    def test_older_ledger_never_assumes_unlinked_fill_closes_position(self):
        self.db.execute("DROP TABLE external_close_fills")
        self.order("operator", "sell", "2")
        self.fill("operator", "opened", "sell", "2", 10)
        self.fill("venue", "exit", "buy", "2", 30)
        _, field = self.visible()
        self.assertTrue(field["divergent"])
        self.assertEqual(field["records"], [])

    def test_unattributed_or_ambiguous_fills_do_not_inherit_a_local_origin(self):
        self.fill("unknown", "fill", "buy", "1", 10)
        self.assertEqual(recent_fills(self.db, "fixture")[0]["origin"], "external")
        self.assertEqual(self.visible("1")[0][0]["origin"], "external")
        self.order("inflight", "buy", "0", status="unknown")
        self.assertEqual(recent_fills(self.db, "fixture")[0]["origin"], "unknown")
        self.assertEqual(self.visible("1")[0][0]["origin"], "unknown")
        self.order("duplicate", "buy", "1")
        self.db.execute("UPDATE orders SET venue_id='unknown-ex'")
        self.assertEqual(recent_fills(self.db, "fixture")[0]["origin"], "unknown")
