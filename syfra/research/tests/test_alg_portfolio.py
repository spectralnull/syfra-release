import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal as D
from pathlib import Path

from execution.alg_consolidation import Consolidator, allocate, fingerprint
from research.alg_contract import (
    PROTOCOL,
    check_tree,
    digest,
    immutable,
    members,
    options,
    unique,
    validate_export,
    verify,
)
from research.alg_market import STEP
from research.alg_monitor import apply, inputs
from research.alg_prompt import parse
from research.alg_runtime import link
from validation.alg_lab import other

link()
from monitor.alg_portfolio import Wallet, events, quote

SYMBOL = "XYZUSDT"
TERMS = dict(currency="USDT", multiplier=1, step="0.1", minimum="0.1", minValue="5", maximum=1000)
COSTS = dict(taker_fee="0.001", maker_fee="0.0005")


def wallet(capital=1000):
    setups = [
        dict(
            index=i,
            key=str(i),
            symbol=SYMBOL,
            step=STEP * (1 + i),
            costs=COSTS,
            rules=dict(risk=dict(sizing="fixed_lots", fixed_lots=1)),
        )
        for i in range(8)
    ]
    return Wallet(
        dict(revision="test", members=setups, policy=options({}, capital)), {SYMBOL: TERMS}, "paper-1"
    )


def leg(i, *, at=STEP, kind="open", price=100):
    return dict(
        event="id-" + str(i),
        key=str(i),
        kind=kind,
        at=at,
        price=price,
        qty=1,
        reason="tp",
        execution="taker",
        side="long" if i % 2 == 0 else "short",
    )


def mark(price=100, rate=0):
    return {SYMBOL: dict(mark=price, funding=rate)}


class Portfolio(unittest.TestCase):
    def test_public_feed_closed_only_and_settlement_required(self):
        from research.alg_market import public_batches

        self.assertEqual(options(dict(paperFeed="bybit-public"), 7000)["paperFeed"], "bybit-public")
        with self.assertRaises(ValueError):
            options(dict(paperFeed="unknown"), 7000)
        now = STEP * 4 + 123
        rows = [dict(symbol=SYMBOL, fundingRateTimestamp=STEP * 4, fundingRate="0.001")]

        def read(endpoint, **params):
            self.assertEqual(params["symbol"], SYMBOL)
            if endpoint == "funding/history":
                # The public history endpoint ignores the candle keys and returns its latest
                # page, including settlements outside the closed batch.
                if "startTime" not in params or "endTime" not in params:
                    return dict(category="linear", list=rows + [
                        dict(symbol=SYMBOL, fundingRateTimestamp=0, fundingRate="0.002")
                    ]), now, now + 10, now
                self.assertEqual((params["startTime"], params["endTime"]), (3 * STEP, 4 * STEP))
                self.assertNotIn("start", params)
                self.assertNotIn("end", params)
                values = rows
            else:
                self.assertEqual(params["end"], 4 * STEP - 1)
                values = [[i * STEP, 100, 102, 97, 99, 2, 200] for i in (3, 2)]
            return dict(category="linear", symbol=SYMBOL, list=values), now, now + 10, now

        def load():
            return public_batches([SYMBOL], {SYMBOL: dict(fundingMinutes=60)}, 3 * STEP, now, read)

        batches = load()
        self.assertEqual(list(batches), [3 * STEP, 4 * STEP])
        self.assertEqual(batches[3 * STEP]["quotes"][SYMBOL]["funding"], "0")
        quote = batches[4 * STEP]["quotes"][SYMBOL]
        self.assertEqual((quote["available"], quote["funding"], quote["mark"]), (now + 10, "0.001", 99))
        rows.clear()
        with self.assertRaisesRegex(ValueError, "Funding"):
            load()
        rows.append(dict(symbol=SYMBOL, fundingRateTimestamp=0, fundingRate="0.002"))
        with self.assertRaisesRegex(ValueError, "fora da janela"):
            load()

    def test_public_single_close_with_and_without_settlement(self):
        from research.alg_market import public_batches

        for at in (3 * STEP, 4 * STEP):
            def read(endpoint, **params):
                if endpoint == "funding/history":
                    self.assertEqual((params["startTime"], params["endTime"]), (at, at))
                    rows = [] if at == 3 * STEP else [
                        dict(symbol=SYMBOL, fundingRateTimestamp=at, fundingRate="-0.001")
                    ]
                else:
                    self.assertEqual((params["start"], params["end"]), (at - STEP, at - 1))
                    rows = [[at - STEP, 100, 102, 97, 99, 2, 200]]
                return dict(category="linear", symbol=SYMBOL, list=rows), at, at + 1, at

            batch = public_batches([SYMBOL], {SYMBOL: dict(fundingMinutes=60)}, at, at + 1, read)
            self.assertEqual(batch[at]["quotes"][SYMBOL]["funding"], "0" if at == 3 * STEP else "-0.001")

    def test_shadow_and_primary_commit_together(self):
        from research.alg_monitor import advance, observation

        primary, shadow = wallet(), wallet(1)
        shadow.scope = "other"
        books = dict(paper=primary, shadow=shadow)
        with closing(sqlite3.connect(":memory:")) as db:
            advance(db, books, STEP, STEP, [leg(1)], mark(), "running")
            self.assertTrue(primary.positions)
            self.assertFalse(shadow.positions)
            self.assertEqual(observation(shadow, shadow.journal)["recent"][0]["rejected"], "margin")
            db.execute("UPDATE journal SET hash='bad' WHERE scope='other'")
            db.commit()
            with self.assertRaisesRegex(ValueError, "alterado"):
                advance(db, books, STEP * 2, STEP * 2, [], mark(), "pause")
            self.assertEqual(db.execute("SELECT MAX(at) FROM journal").fetchone()[0], STEP)

    def test_untrusted_and_revision(self):
        package = other()
        validate_export(package)
        for value in (float("inf"), float("nan"), {"credentials": "fake"}, 2**55):
            with self.assertRaises(ValueError):
                check_tree(value)
        with self.assertRaises(ValueError):
            json.loads('{"key":1,"key":2}', object_pairs_hook=unique)
        pf = package["strategy"]["strategy_def"]["_portfolio"]
        pf["members"].append(pf["members"][0])
        setups = list(members(package, [dict(id=i) for i in ("a", "b", "a")]))
        self.assertEqual(len({s["key"] for s in setups}), 3)
        pf["member_defs"][0]["strategy_def"]["_portfolio"] = {}
        with self.assertRaises(ValueError):
            validate_export(package)
        doc = dict(protocol=PROTOCOL, capital=1)
        doc["revision"] = digest(doc)
        verify(doc)
        doc["capital"] = 2
        with self.assertRaises(ValueError):
            verify(doc)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fixture"
            immutable(path, b"1")
            immutable(path, b"1")
            with self.assertRaises(ValueError):
                immutable(path, b"2")

    def test_prompt_scope_and_no_double_scale(self):
        raw = parse(
            "Capital de referência 7.000 USDT. Paper 100 USDT, proporcional, 4 workers, 180 dias. Não autorize Live."
        )
        p = options(raw, 7000)
        self.assertEqual((p["capital"], p["workers"], p["authorization"]), (100, 4, "none"))
        for params in (
            dict(reference=1),
            dict(authorization="yes"),
            dict(workers=9000),
            dict(exclude=[1, 1]),
        ):
            with self.assertRaises(ValueError):
                options(params, 7000)
        self.assertEqual(quote(dict(sizing="fixed_lots", fixed_lots=140), 10, TERMS, p)["qty"], 2)
        self.assertEqual(quote(dict(sizing="fixed_quote", fixed_quote=10), 10, TERMS, p)["qty"], 1)
        self.assertEqual(quote(dict(sizing="fixed_lots", fixed_lots=2), 10, TERMS, p)["reason"], "minQty")
        self.assertEqual(
            quote(dict(sizing="fixed_lots", fixed_lots=7), 10, TERMS, p)["reason"], "minNotional"
        )
        with self.assertRaises(ValueError):
            quote(dict(sizing="fixed_lots", fixed_lots=1), 10, dict(TERMS, multiplier=2), p)

    def test_simultaneous_restart_funding_expiry_and_reversal(self):
        book = wallet()
        batch = [leg(i) for i in reversed(range(8))]
        with closing(sqlite3.connect(":memory:")) as db:
            apply(db, book, STEP, STEP, batch + [leg(0)], mark())
            self.assertEqual(len(book.positions), 8)
            again = wallet()
            self.assertFalse(apply(db, again, STEP, STEP, batch, mark()))
            self.assertEqual(fingerprint(book.checkpoint()), fingerprint(again.checkpoint()))
            with self.assertRaises(ValueError):
                apply(db, again, 3 * STEP, 3 * STEP, [], mark())
            reverse = dict(leg(0, at=2 * STEP), side="short", event="second")
            close = leg(0, at=2 * STEP, kind="close", price=110)
            apply(db, again, 2 * STEP, 2 * STEP, [reverse, close], mark(110, "0.01"))
            self.assertEqual(again.positions["0"]["side"], "short")
            self.assertEqual(again.closed["0"][0]["net"], D("8.69"))
            self.assertEqual(again.funding, 0)
            again.reconcile()
            apply(
                db,
                again,
                3 * STEP,
                6 * STEP,
                [leg(1, at=3 * STEP, kind="close"), leg(1, at=3 * STEP)],
                mark(),
            )
            self.assertNotIn("1", again.positions)
            again.reconcile()
            self.assertEqual(len(again.report()["contracts"]), 2)
            db.execute("UPDATE journal SET hash='bad'")
            db.commit()
            with self.assertRaisesRegex(ValueError, "alterado"):
                apply(db, again, 4 * STEP, 4 * STEP, [], mark())

    def test_future_data_margin_and_eof(self):
        with self.assertRaises(ValueError):
            inputs(SYMBOL, STEP, dict(available=STEP + 1), STEP)
        book = wallet(101)
        book.tick(STEP, [leg(1), leg(0)], {}, STEP)
        self.assertEqual(list(book.positions), ["0"])
        self.assertEqual(book.rejected["1"]["margin"], 1)
        m = book.members["0"]
        row = dict(
            entry_time=STEP,
            exit_time=2 * STEP,
            entry_price=100,
            exit_price=60,
            qty=1,
            side="long",
            entry_exec="maker",
            exit_exec="taker",
            reason="eof",
        )
        a = list(events(m, dict(trades=[row])))
        b = list(events(m, dict(trades=[dict(row, reason="sl", exit_price=50)])))
        self.assertEqual(a, b[:1])
        self.assertEqual(b[-1]["at"], 3 * STEP)
        with self.assertRaises(ValueError):
            book.tick(2 * STEP, [dict(leg(1, at=2 * STEP), available=3 * STEP)], {}, 2 * STEP)


class Transport:
    def __init__(self):
        self.orders = []
        self.protect = True
        self.timeout = False

    def snapshot(self, symbol):
        return self.book

    def submit(self, order):
        self.orders.append(order)
        if self.timeout:
            raise TimeoutError()
        return self.lookup(order["clientOrderId"])

    def lookup(self, client):
        return dict(
            clientOrderId=client, status="filled", seq=2, filled=self.orders[-1]["quantity"], fee="0.123"
        )

    def reconcile_protections(self, *args):
        return self.protect


class Live(unittest.TestCase):
    def test_virtual_pause_gross_and_snapshot_change(self):
        route = self.router()
        with self.assertRaisesRegex(ValueError, "virtual"):
            route.reconcile(SYMBOL, dict(c=1, d=-1), dict(a=1, b=-1), "paused", 100, "pause")
        self.transport.book["positions"] = dict(BOTH=2)
        with self.assertRaisesRegex(ValueError, "virtual"):
            route.reconcile(SYMBOL, dict(a=8, b=-7), dict(a=2), "increase", 100)
        self.transport.book["positions"] = {}

        def changed(*_):
            self.transport.book["foreign"] = True
            return True

        route.authorize = changed
        with self.assertRaisesRegex(ValueError, "mudou"):
            route.reconcile(SYMBOL, dict(a=1), {}, "race", 100)
        self.assertEqual(self.transport.orders, [])

    def router(self, mode="one-way"):
        policy = dict(
            mode=mode, maxGross=1000, leverage=2, maxAgeMs=30, maxSpreadBps=20, feeReserve="0.001"
        )
        scope = dict(account="sim", campaign="a", revision="r", policy=policy, environment="fixture")
        self.transport = Transport()
        self.transport.book = dict(
            symbol=SYMBOL,
            account="sim",
            environment="fixture",
            mode=mode,
            owner=fingerprint(scope),
            foreign=False,
            pending=False,
            currency="USDT",
            multiplier=1,
            market=True,
            protectable=True,
            eligible=True,
            leverage=2,
            step="0.1",
            minQty="0.1",
            minValue="5",
            maxQty=20,
            positions={},
            free=1000,
            time=100,
            bid=100,
            ask="100.1",
        )
        route = Consolidator(
            ":memory:",
            scope,
            self.transport,
            lambda key, order, now: key == fingerprint(scope) and now <= 120,
        )
        self.addCleanup(route.db.close)
        return route

    def test_oneway_hedge_and_protected_partial(self):
        route = self.router()
        opposing = dict(a=1, b=-1)
        self.assertEqual(route.reconcile(SYMBOL, opposing, {}, "one", 100)["fills"], [])
        with self.assertRaises(ValueError):
            route.reconcile(SYMBOL, dict(a=1), opposing, "two", 100, "pause")
        route.reconcile(SYMBOL, dict(a=1), opposing, "two", 100)
        self.assertFalse(self.transport.orders[0]["reduceOnly"])
        self.transport.book.update(positions=dict(BOTH=1))
        route.reconcile(SYMBOL, dict(a=-1), dict(a=1), "reverse", 100)
        self.assertTrue(self.transport.orders[-1]["reduceOnly"])
        route = self.router("hedge")
        route.reconcile(SYMBOL, opposing, {}, "one", 100)
        self.assertEqual(self.transport.orders[-1]["positionSide"], "LONG")
        self.transport.book["positions"] = dict(LONG=1)
        self.transport.protect = False
        result = route.reconcile(SYMBOL, opposing, dict(a=1), "two", 100)
        self.assertEqual(result["status"], "unprotected")
        self.assertEqual(self.transport.orders[-1]["positionSide"], "SHORT")
        with self.assertRaises(ValueError):
            route.reconcile(SYMBOL, opposing, dict(a=1), "three", 100)
        alloc = allocate(dict(a=1, b=1, c=1), D("1.1"), D("0.1"), D(".01"))
        self.assertEqual(sum(D(a["fee"]) for a in alloc.values()), D(".01"))
        self.assertEqual([D(a["qty"]) for a in alloc.values()], [D(".4"), D(".4"), D(".3")])

    def test_ambiguous_order_blocks_double_delivery(self):
        route = self.router()
        self.transport.timeout = True
        with self.assertRaises(TimeoutError):
            route.reconcile(SYMBOL, dict(a=1, b=1), {}, "one", 100)
        with self.assertRaises(ValueError):
            route.reconcile(SYMBOL, dict(a=1, b=1), {}, "retry", 100)
        client = self.transport.orders[0]["clientOrderId"]
        partial = dict(clientOrderId=client, status="partial", seq=1, filled=1, fee=0.1)
        self.assertEqual(route.update(client, partial)["status"], "partial")
        self.assertEqual(route.recover(client)["status"], "filled")
        self.assertEqual(route.update(client, partial)["status"], "filled")
        self.assertEqual(len(self.transport.orders), 1)

    def test_reject_external_stale_or_unauthorized(self):
        route = self.router()
        venue = self.transport
        good = venue.book
        for patch in (
            dict(owner="unknown"),
            dict(foreign=True),
            dict(time=69),
            dict(ask=104),
            dict(positions=dict(BOTH=2)),
            dict(leverage=1),
            dict(pending=True),
            dict(multiplier=2),
            dict(eligible=False),
            dict(free=1),
        ):
            venue.book = dict(good, **patch)
            with self.assertRaises(ValueError):
                route.reconcile(SYMBOL, dict(a=1), {}, "one", 100)
        venue.book = good
        with self.assertRaises(ValueError):
            route.reconcile(SYMBOL, dict(a=1), {}, "one", 121)
        route.authorize = lambda *_: False
        with self.assertRaises(ValueError):
            route.reconcile(SYMBOL, dict(a=1), {}, "one", 100)
        self.assertEqual(venue.orders, [])

    def test_real_bingx_encoder_in_simulation_only(self):
        from execution.bingx import BingX
        from execution.alg_consolidation import BingXPortfolioTransport

        for mode in ("one-way", "hedge"):
            route = self.router(mode)
            venue = object.__new__(BingX)
            venue.allow_writes = True
            sent = []

            def call(path, params, **kwargs):
                self.assertEqual(path, "swap/v2/trade/order")
                self.assertEqual(kwargs["entry_expires_at"], 130)
                sent.append(params)
                return params

            venue.call = call
            venue.order = lambda symbol, client: dict(
                symbol=symbol, clientId=client, status="filled", filledQty=1
            )
            route.venue = BingXPortfolioTransport(
                venue,
                SYMBOL,
                self.transport.snapshot,
                lambda ack: dict(seq=1, quantity=1, fee="0.01"),
                self.transport.reconcile_protections,
            )
            result = route.reconcile(SYMBOL, dict(a=1), {}, "one", 100)
            self.assertEqual(result["status"], "filled")
            self.assertEqual(sent[0]["positionSide"], "BOTH" if mode == "one-way" else "LONG")
            self.assertEqual(sent[0]["quantity"], "1")

    def test_cancel_only_owned_partial(self):
        route = self.router()
        self.transport.timeout = True
        with self.assertRaises(TimeoutError):
            route.reconcile(SYMBOL, dict(a=1), {}, "one", 100)
        client = self.transport.orders[0]["clientOrderId"]
        reply = dict(clientOrderId=client, status="partial", seq=1, filled="0.3", fee="0.01")
        route.update(client, reply)
        canceled = []
        self.transport.cancel = canceled.append
        self.transport.lookup = lambda c: dict(reply, status="canceled", seq=2)
        with self.assertRaises(ValueError):
            route.cancel("other", 100)
        self.assertEqual(route.cancel(client, 100)["status"], "canceled")
        self.assertEqual(canceled, [client])
