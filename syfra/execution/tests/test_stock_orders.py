"""Recorded depth only. No credentials, subscriptions or real accounts."""
from contextlib import closing
from copy import deepcopy
from decimal import Decimal as D
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from execution import engine, signal_tape, strategy_health
from execution.stock_orders import stored_route, mapping_version
from execution.stock_replay import Replay
from execution.store import ExecutionError
from research import stock_catalog as catalogs, stock_universe as stocks
from research.alg_runtime import quantinsight_root

STEP = 900000


def sample():
    return json.loads((quantinsight_root() / "tests/fixtures/stock_perpetuals.json").read_bytes())


def book(item, at, price="100"):
    return {**{key: item[key] for key in ("exchange", "environment", "symbol", "listingId")},
            "time": at, "receivedAt": at, "bids": [[str(D(price)-D(".01")), "100"]], "asks": [[price, "100"]]}


def evidence(spec, at):
    r = spec["stockRoute"]
    target = r["mapping"]
    scope = dict(accountId=r["accountId"], venue=r["destination"], environment=r["environment"],
                 binding="simulation/" + r["accountId"])
    snapshot = dict(scope, listingId=target["listingId"], campaign=spec["campaign_id"], oneWay=True,
                    allowed=True, protected=True, atMs=at, maxLeverage=5, maxQty="100", minQty="0.01",
                    minNotional="5", available="200", takerFee=target["takerFeeRate"] or "0.00055",
                    leverages={target["symbol"]: {"long": 1, "short": 1}}, fundingIntervalMs=28800000)
    policy = dict(budgetUsdt="200", maxPositions=2, maxQuoteAgeMs=1000, maxSpreadBps=15,
                  bingxEntrySpreadCapBps=15, maxSlippageBps=2, maxBasisBps=20, orderCapUsdt="200",
                  positionSizing="margin_per_slot", maxLeverage=1, exactLeverage=True)
    return scope, policy, snapshot


def exercise_monitor_receipt(root, spec, signal):
    """Called from the real Monitor subprocess with its persisted, original decision."""
    record = spec["stockRoute"]
    at = signal["receipts"][signal["side"]]["available_at"] + 1
    scope, policy, snapshot = evidence(spec, at)
    px = str(signal["reference_price" if record["source"] == "bingx" else "bybit_reference_price"])
    source = book(record["instrument"], at, px)
    target = book(record["mapping"], at, px)
    with closing(Replay(root, scope)) as exchange:
        result = exchange.enter(spec, signal, source, target, policy, snapshot, at)
        assert result["status"] == "filled" and result["authorization"] == "none"
        assert result["stockRoute"]["revision"] == signal["stockRoute"]["revision"]
        print("IOC", result["symbol"], result["filledQty"], "simulation", signal["entry_receipt_id"])


class StockOrders(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sample = sample()
        catalogs.import_sample(self.root, self.sample)
        self.bar = (self.sample["atMs"] // STEP + 1)*STEP
        self.at = self.bar+100
        self.select()

    def select(self, account="sim", destination="bingx", source="bybit", mode="paper", campaign="c"):
        symbol = "NVDAUSDT" if source == "bybit" else "NCSKNVDA2USD-USDT"
        choice = dict(source=source, destination=destination, filter="list", symbols=[symbol])
        target = dict(accountId=account, venue="paper" if mode == "paper" else destination)
        u = stocks.resolve(self.root, choice, target, self.at)
        route = self.route = stocks.route(u, symbol)
        self.spec = dict(stockRoute=route, symbol=symbol, campaign_id=campaign, strategy_id=symbol+":test",
                         entry_window_seconds=30, hold_bars=2)
        self.signal = dict(stockRoute=route, side="long", bar_end=self.bar, entry_receipt_id="original",
                           receipts={"long": dict(outcome="PASS", available_at=self.at-1, valid_until=self.bar+30001,
                                                   id=source+"/decision")})
        self.scope, self.policy, self.snap = evidence(self.spec, self.at)
        self.reference = book(route["instrument"], self.at)
        self.book = book(route["mapping"], self.at)
        self.replay = Replay(self.root, self.scope, mode=mode)
        self.addCleanup(self.replay.close)

    def enter(self, **kwargs):
        return self.replay.enter(self.spec, self.signal, self.reference, self.book, self.policy,
                                 self.snap, self.at, **kwargs)

    def test_partial_cancel_restart_dedupe_reduction_and_net(self):
        first = self.enter(fill_bound=".2")
        self.assertEqual((first["status"], first["filledQty"]), ("cancelled", "0.2"))
        key = first["clientId"]
        self.replay.close()
        self.select(campaign="other", source="bingx")
        with self.assertRaisesRegex(ExecutionError, "duplicate"):
            self.enter()
        self.select(account="other")
        self.assertEqual(self.enter()["status"], "filled")
        self.select()
        self.assertEqual(engine.attributed(self.replay.db, "sim")[key]["net"], D(".2"))
        bars = [self.bar, self.bar+STEP]
        due = self.bar+2*STEP
        self.assertEqual(self.replay.advance(key, bars, None, due)["status"], "pending_exit")
        updated = deepcopy(self.sample)
        updated["atMs"] = due+1
        for row in updated["bingx"]:
            row.update(apiStateOpen="false")
        catalogs.import_sample(self.root, updated)
        end = book(self.route["mapping"], due+2, "102")
        result = self.replay.advance(key, bars, end, due+2, fill_bound=".1")
        self.assertTrue(result["protected"])
        self.assertEqual(result["dueMs"], due)
        result = self.replay.advance(key, bars, book(self.route["mapping"], due+3, "102"), due+3)
        self.assertFalse(result["protected"])
        outcome = self.replay.settlement(key, [], due+3)
        self.assertEqual(outcome["status"], "settled")
        self.assertEqual(D(outcome["netUsdt"]), D(".398")-D("40.398")*D(".0005"))
        self.assertFalse(engine.attributed(self.replay.db, "sim"))

    def test_close_only_during_pause_then_first_reopening(self):
        key = self.enter()["clientId"]
        bars = [self.bar, self.bar+STEP]
        due = self.bar+2*STEP
        updated = deepcopy(self.sample)
        updated["atMs"] = due
        for row in updated["schedules"]:
            row["sessions"].append(dict(startTime=due, endTime=due+500, type="MAINTENANCE"))
        catalogs.import_sample(self.root, updated)
        pending = self.replay.advance(key, bars, book(self.route["mapping"], due), due)
        self.assertEqual(pending["status"], "pending_exit")
        self.assertTrue(pending["protected"])
        self.assertEqual(self.replay.advance(key, bars, book(self.route["mapping"], due+500), due+500)["status"], "filled")

    def test_snapshot_identity_books_spread_expiry_and_duplicate(self):
        for key, invalid in (("binding","swapped"), ("accountId","other"), ("venue","bybit"), ("environment","vst"),
                             ("listingId","999"), ("protected",False), ("allowed",False), ("maxLeverage",".5")):
            original = self.snap[key]
            self.snap[key] = invalid
            with self.subTest(key=key), self.assertRaises(ExecutionError):
                self.enter()
            self.snap[key] = original
        for change in ({"listingId": "999"}, {"time": self.at+1}, {"asks": [["110","10"]]},
                       {"asks":[["100",".001"]]}, {"symbol":"NVDA-USDT"}):
            self.book = dict(book(self.route["mapping"], self.at), **change)
            with self.subTest(change=change), self.assertRaises(ExecutionError):
                self.enter()
        self.book = book(self.route["mapping"], self.at, "110")
        with self.assertRaisesRegex(ExecutionError, "price difference"):
            self.enter()
        self.book = book(self.route["mapping"], self.at)
        self.signal["receipts"]["long"]["valid_until"] = self.at
        with self.assertRaisesRegex(ExecutionError, "expired"):
            self.enter()
        self.assertEqual(self.replay.db.execute("SELECT count(*) FROM orders").fetchone()[0], 0)
        self.select()
        self.assertEqual(self.enter(fill_bound=0)["status"], "cancelled")
        with self.assertRaisesRegex(ExecutionError, "duplicate"):
            self.enter()

    def test_simulated_live_bybit_bingx_and_missing_funding(self):
        for venue in ("bybit", "bingx"):
            self.select(account="live-"+venue, destination=venue, mode="live_simulated")
            ack = self.enter()
            self.assertEqual(ack["status"], "filled")
            self.assertEqual(ack["simulation"], "live_simulated")
            self.assertEqual(ack["authorization"], "none")
            key = ack["clientId"]
            through = (self.at//28800000+1)*28800000
            self.assertEqual(self.replay.settlement(key, [], through)["status"], "missing_funding")
            rate = dict(self.book, time=through, availableAtMs=through, mark="100", rate=".0001")
            settled = self.replay.settlement(key, [rate], through)
            self.assertEqual(settled["status"], "open")
            self.assertLess(D(settled["fundingUsdt"]), 0)
            self.assertIsNone(settled["netUsdt"])
            with self.assertRaisesRegex(ExecutionError, "conflicting"):
                self.replay.settlement(key, [dict(rate, rate=".001")], through)

    def test_identity_in_health_tape_and_no_crypto_permission(self):
        self.assertEqual(stored_route(mapping_version(self.route)), self.route)
        with self.assertRaises(ExecutionError):
            stored_route(mapping_version(self.route)+"x")
        self.assertEqual(strategy_health.freeze(self.spec, {})["factory"]["stockRoute"], self.route)
        event = signal_tape.project("c", (1, "NVDAUSDT",self.bar,"key",json.dumps(self.signal),"[]"))
        self.assertEqual(event["stockRoute"], self.route)
        with self.assertRaisesRegex(ExecutionError, "cripto"):
            engine.eligible(event, {}, self.at)

    def test_no_live_dispatch_and_destination_only_roi(self):
        from unittest.mock import Mock
        with self.assertRaisesRegex(ExecutionError,"invalid_fill_step"):
            self.enter(fill_bound=".0001")
        self.snap["positions"] = [{"symbol":self.book["symbol"]}]
        with self.assertRaisesRegex(ExecutionError,"exposure"):
            self.enter()
        self.snap["positions"] = []
        self.spec["roi_exit"] = dict(takeProfit=dict(enabled=True,triggerPrice="last",roiPct=15,
                                                     type="roi_on_initial_margin",basis="gross",closePct=100),
                                     timeExit=dict(enabled=True,bars=8),combination="first_trigger")
        ack = self.enter()
        entry = ack["clientId"]
        fake = Mock()
        with self.assertRaisesRegex(ExecutionError,"simulação"):
            engine.dispatch(self.replay.db, fake, entry)
        fake.place.assert_not_called()
        row = self.replay.db.execute("SELECT mapping FROM orders WHERE client_id=?",(entry,)).fetchone()
        self.assertEqual(engine.order_mapping(row[0])["stockRoute"],self.route)
        at = self.at+1000
        trigger = dict(self.book, type="last", price="115",atMs=at-1,availableAtMs=at)
        with self.assertRaisesRegex(ExecutionError,"invalid_roi"):
            self.replay.advance(entry,[],None,at,trigger=dict(trigger,exchange="bybit"))
        with self.assertRaisesRegex(ExecutionError,"invalid_roi"):
            self.replay.advance(entry,[],None,at,trigger=dict(trigger,availableAtMs=at+1))
        p = self.replay.advance(entry,[],None,at,trigger=trigger)
        self.assertEqual((p["status"],p["reason"],p["dueMs"]),("pending_exit","take_profit",at))
        self.assertEqual(self.replay.advance(entry,[],book(self.route["mapping"],at+1,"115"),at+1)["status"],"filled")

    def test_native_bingx_and_shadow_reject_other_listing(self):
        from execution import shadow_portfolio as shadow
        self.select(source="bingx",destination="bingx",account="native")
        self.assertEqual(self.enter()["symbol"], "NCSKNVDA2USD-USDT")
        route = self.route
        sig = dict(receipt="test",symbol=self.book["symbol"],stockRoute=route,time=self.at,
                   strategy=self.spec["strategy_id"],side="long")
        facts = dict(sig, entryAt=self.at, entry="100", entryFeeRate=".0005", leverage=1, step=".001",
                     minQty=".015", minValue=2)
        with self.assertRaisesRegex(ValueError,"listing mismatch"):
            shadow.modeled_events(sig,dict(facts,stockRoute=dict(route,revision="new")),self.at)
        event, = shadow.modeled_events(sig,facts,self.at)
        wallet = shadow.Wallet(dict(initial=200, slots=2))
        self.assertIsNone(wallet.open(event,False))
        other = deepcopy(route)
        other["mapping"]["symbol"] = "another"
        self.assertEqual(wallet.open(dict(event,stockRoute=other,symbol="another"),False),"contract")
        with self.assertRaisesRegex(ValueError,"listing changed"):
            wallet.update(dict(event,stockRoute=other,kind="mark"))
