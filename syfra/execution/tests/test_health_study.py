"""Controlled clocks, disposable ledgers and market transports only."""

from contextlib import closing
import json
import sqlite3
import os
import shutil
import unittest
from unittest.mock import patch

from execution import health_capture as c, health_flows as flows, health_projection as view
from execution import health_service as service, observe, strategy_health as h
from execution.shadow_study import MODEL, paired
from execution.store import account_binding
from execution.tests import test_observe
from execution.tests.test_replay import T, BAR, config, book, receipt


def settings():
    return dict(
        config()["policy"],
        positionSizing="margin_per_slot",
        budgetUsdt="100",
        orderCapUsdt="100",
        bingxEntryMode="market",
        bingxEntrySpreadCapBps=150,
    )


def initial(*held):
    return dict(
        model=MODEL,
        at=T,
        initial="100",
        dedicated="100",
        policy=settings(),
        slots=1,
        cap="100",
        revision=h.digest(settings()),
        health=h.digest(h.DEFAULT),
        held=list(held),
        strikes={},
        history={},
        members={"s8": "1", "s16": "2", "other": "3"},
    )


def opportunity(key="A", sid="s8", n=100, symbol="BTC-USDT", fee="0", bid="99", ask="100"):
    terms = dict(
        instrument=dict(config()["instruments"]["BTCUSDT"], symbol=symbol),
        fee=fee,
        mode="market",
        leverage="1",
    )
    return dict(
        at=T + n,
        receipt=key,
        kind="entry",
        strategy=sid,
        side="long",
        available=T + n - 1,
        symbol=symbol,
        expires=T + n + 1000,
        due=T + n + 100,
        book=book("bingx", T + n, bid, ask),
        conditions=terms,
        revision=h.digest(settings()),
        nextFunding=T + 100000,
    )


def close(row, bid=110):
    return dict(
        at=row["due"],
        kind="close",
        receipt=row["receipt"],
        symbol=row["symbol"],
        book=book("bingx", row["due"], str(bid), str(bid + 1)),
        fee=row["conditions"]["fee"],
    )


class PairedStudy(unittest.TestCase):
    def test_identical_until_first_veto_and_exclusive_funding(self):
        x = opportunity("a", "s8", 100, fee=".001")
        y = opportunity("b", "s16", 101, "ETC-USDT", ".001")
        y["nextFunding"] = T + 150
        settle = dict(
            kind="funding",
            at=T + 150,
            receipt="b",
            symbol=y["symbol"],
            rate=".001",
            mark=105,
            nextFunding=T + 500,
        )
        events = [x, y, settle, close(x, 90), close(y, 120)]
        control = paired(initial(), events, T + 201)
        self.assertEqual(control["original"], control["shadow"])
        self.assertTrue(all(p["a"] == p["b"] for p in control["curve"]))
        result = paired(initial("s8"), events, T + 201)
        self.assertEqual(result["first"]["at"], x["at"])
        self.assertEqual(result["extra"], 1)
        self.assertGreater(result["avoided"], 9)
        self.assertLess(result["shadow"]["funding"], 0)
        self.assertGreater(result["additional"], 18)
        self.assertEqual(result["residual"], 0)
        self.assertEqual(result["applied"], 0)
        self.assertGreater(paired(initial("s8"), [x, close(x)], T + 200)["sacrificed"], 0)
        for i, e in enumerate(events):
            self.assertEqual(
                paired(initial("s8"), events[: i + 1], e["at"]), paired(initial("s8"), events, e["at"])
            )
        self.assertEqual(
            h.encode(result), h.encode(paired(initial("s8"), json.loads(h.encode(events)), T + 201))
        )

    def test_controlled_depth_and_irreversible_gap_until_backfill(self):
        x = opportunity()
        event = close(x)
        full = paired(initial(), [x, event], T + 200)
        self.assertEqual(full["matched"], 1)
        gap = paired(initial(), [x], T + 20000)
        self.assertIn("timer", gap["issue"])
        self.assertEqual(gap["at"], x["at"])
        bad = dict(event, book=dict(event["book"], receivedAt=event["at"] + 1))
        self.assertIn("issue", paired(initial(), [x, bad], T + 200))
        self.assertEqual(full, paired(initial(), [x, x, event], T + 200))
        stale = dict(x, at=T + 2200, expires=T + 2400, due=T + 2600)
        self.assertIn("issue", paired(initial(), [stale], T + 2200))
        x["book"]["asks"] = [["100", ".5"]]
        self.assertIn("Truncated", paired(initial(), [x], T + 100)["issue"])
        self.assertEqual(paired(dict(initial(), initial=40), [x], T + 100)["original"]["entries"], 1)
        x["book"]["asks"].append(["101", "5"])
        self.assertEqual(paired(initial(), [x], T + 100)["original"]["rejected"], {"depth": 1})
        x["book"]["bids"] = [["90", "5"]]
        self.assertEqual(paired(initial(), [x], T + 100)["original"]["rejected"], {"spread": 1})
        self.assertIn("issue", paired(initial(), [dict(x, revision="changed")], T + 100))

    def test_own_health_not_inherited_from_a(self):
        start = initial()
        start["history"] = {"s8": [dict(net="-1", fee=0)] * 30}
        start["strikes"] = {"s8": 1}
        x = opportunity()
        y = opportunity("y", n=201)
        result = paired(start, [x, close(x, 90), y, close(y, 190)], T + 301)
        self.assertEqual(result["suspended"], ["s8"])
        self.assertEqual(result["first"]["receipt"], "y")
        self.assertEqual(result["shadow"]["trades"], 1)
        self.assertGreater(result["sacrificed"], 0)
        self.assertEqual(result["residual"], 0)

    def test_mandate_is_not_profit(self):
        cash = dict(kind="mandate", at=T + 1, receipt="id", usdt=25)
        x = opportunity()
        a = paired(initial(), [cash, x], T + 100)["original"]
        self.assertEqual(a["equity"], 125)
        self.assertEqual(a["returnPct"], 0)


class Sidecar(unittest.TestCase):
    setUp = test_observe.Observer.setUp
    sample = test_observe.Observer.sample
    signal = test_observe.Observer.signal

    def prepare(self):
        self.db.execute(
            "UPDATE accounts SET policy=?,snapshot=?",
            (
                h.encode(settings()),
                h.encode(dict(accountId="bound", equity="120", available="120", positions=[], openOrders=[])),
            ),
        )
        self.db.execute(
            "INSERT INTO balance_allocations VALUES('a',?,'20','100')", (account_binding(self.account),)
        )
        self.assertEqual(self.sample(), "observing")
        c.write_status(service.path(self.key, "writer.json"), dict(binding=self.key, at=T, running=True))
        self.assertEqual(self.poll(T), "observing")

    def poll(self, t, segment=False):
        return service.sample(self.root, self.live, self.target, self.key, t, False, True, segment)

    def test_contemporaneous_t0_cursor_single_writer_and_exit(self):
        self.prepare()
        with service.exclusive(self.key):
            with self.assertRaises(BlockingIOError), service.exclusive(self.key):
                pass
        with service.exclusive(self.key):
            self.assertEqual(self.poll(T + 1), "observing")
        dbfile = service.path(self.key, "market.sqlite3")
        with closing(c.database(dbfile)) as market:
            self.assertEqual(view.project(self.key, T + 1)["issue"], "Waiting for opportunities")
            self.signal()
            self.db.execute("UPDATE decisions SET reason='entry dispatched'")
            event = receipt(T, "long", 8)
            event["eligible_strategies"].extend(receipt(T, "long", 16)["eligible_strategies"])
            event["eligible_strategies"][1]["net_gains_usdt"] = "2"
            self.tape.execute("UPDATE live_signal_events SET payload=?", (h.encode(event),))
            a = self.db.execute("SELECT * FROM accounts").fetchone()
            sink = c.Capture(self.live, self.key, directory=observe.DIRECTORY)
            sink.clock = lambda: T + 110
            with patch.object(c, "STREAM", sink):

                @c.traced
                def send(db, acct, seq, ev):
                    c.stage("conditions", **opportunity()["conditions"])
                    c.books(1, None, book("bingx", T + 111, "99", "100"))
                    c.stage("check", atDecision=T + 115)

                send(self.db, a, 1, event)
            with market:
                for item in sink.queue.queue:
                    c.record(market, *item)
        self.sample(T + 200)
        self.poll(T + 200)
        self.poll(T + 201)
        before = view.project(self.key, T + 201)
        self.assertEqual(before["coverage"]["expected"], 1)
        self.assertEqual(len(before["coverage"]["receipts"][0]["variants"]), 2)
        self.assertEqual(before["matched"], 1, before.get("issue"))
        self.assertEqual(before["since"], T)
        self.assertEqual(before["initial"], 100)
        self.assertEqual(before["account"]["nominal"], 120)
        self.assertIsNone(before["account"]["returnPct"])

        def market(venue, env, route, **params):
            self.assertEqual((venue, env), ("bingx", "vst"))
            if route.endswith("fundingRate"):
                return []
            if route.endswith("depth"):
                return dict(symbol="BTC-USDT", bids=[["110", "5"]], asks=[["111", "5"]], T=t)
            return dict(markPrice="109", time=t, symbol="BTC-USDT", nextFundingTime=T + 17 * BAR)

        for t in [T + 1_000, T + 2_000, T + 3_000, *range(T + 31_000, T + 8 * BAR, 60000), T + 8 * BAR]:
            service.passive_tick(self.key, "vst", lambda: t, market)
        self.db.execute("UPDATE account_runtime_worker SET heartbeat=?", (t + 20,))
        self.db.execute("UPDATE accounts SET reconciled=?", (t + 20,))
        self.sample(t + 20)
        self.poll(t + 20)
        report = view.project(self.key, t + 20)
        self.assertEqual(report["coverage"]["exitsCovered"], 1)
        self.assertEqual(report["original"]["trades"], 1, report.get("issue"))
        self.assertEqual(report["delta"]["equity"], 0)
        self.assertEqual(report["matched"], 1)
        self.assertNotIn('bound"', h.encode(view.project(self.key, t + 20, export=True)))
        self.db.execute("UPDATE accounts SET policy=?", (h.encode(dict(settings(), budgetUsdt="90")),))
        self.poll(t + 21)
        self.assertEqual(len(view.project(self.key, t + 21)["segments"]), 2)
        self.assertEqual(view.project(self.key, t + 20)["since"], T)
        self.assertNotIn("original", view.project(self.key, t + 21))

    def test_unlinked_external_fill_and_revision_are_isolated(self):
        self.prepare()
        row = (
            "a",
            "BTC-USDT",
            "private-id",
            "unknown",
            T + 1,
            h.encode(dict(qty="1", price="10", fee="1", secret="private-data")),
        )
        self.db.execute("INSERT INTO fills VALUES(?,?,?,?,?,?)", row)
        self.db.execute("UPDATE accounts SET reconciled=?", (T + 2,))
        self.poll(T + 2)
        with closing(observe.query(service.path(self.key, "study.sqlite3"))) as db:
            self.assertEqual(service.progress(db)["unlinked"], 1)
            facts = list(view.items(db, 0, T + 2, ["fill"]))
            self.assertEqual(len(facts), 1)
            self.assertNotIn("private", h.encode(facts))
        self.db.execute("""INSERT INTO orders(client_id,account,signal_symbol,symbol,campaign,receipt,
                      strategy,bar,due,purpose,side,qty,reserved,mapping,created,status)
                      VALUES('lot','a','BTCUSDT','BTC-USDT','sample','ticket','s',1,2,'entry','buy','1','1','v',1,'filled')""")
        self.db.execute("INSERT INTO external_close_fills VALUES('a','BTC-USDT','private-id','lot')")
        self.db.execute("UPDATE accounts SET reconciled=?", (T + 3,))
        self.poll(T + 3)
        with closing(observe.query(service.path(self.key, "study.sqlite3"))) as db:
            self.assertEqual(service.progress(db)["unlinked"], 0)
            facts = list(view.items(db, 0, T + 3, ["fill"]))
            self.assertEqual(len(facts), 2)
            self.assertTrue(facts[-1]["data"]["external"])
            self.assertEqual(facts[-1]["receipt"], h.digest("ticket"))

    def test_bybit_v6_bingx_t8_t16_is_one_candidate(self):
        from research.validation import V6_PRESET
        from execution.engine import eligible

        self.prepare()
        campaign = V6_PRESET + "-fixture"
        event = dict(
            receipt(T, "short", 8), campaign_id=campaign, execution_venue="bingx", rule_version=V6_PRESET
        )
        items = []
        for hold in (8, 16):
            sid = f"BTCUSDT:wick_sweep_v6a_t{hold}"
            items.append(dict(strategy=sid, symbol="BTC-USDT", id=h.digest(sid), ref=dict(source="BTCUSDT")))
        event["eligible_strategies"] = [
            dict(
                receipt(T, "short", hold)["eligible_strategies"][0],
                strategy_id=m["strategy"],
                rule_version=V6_PRESET,
                net_gains_usdt=str(hold),
            )
            for m, hold in zip(items, (8, 16))
        ]
        account = dict(self.account, campaign=campaign)
        self.tape.execute("INSERT INTO live_signal_events VALUES(1,?)", (h.encode(event),))
        with closing(c.database(service.path(self.key, "study.sqlite3"))) as db:
            state = {"passive": True}
            service.candidates(db, self.db, self.tape, self.root, account, dict(items=items), state, T + 105)
            facts = list(view.items(db, T, T + 200, ["signal"]))
            self.assertEqual(len(facts), 1)
            data = facts[0]["data"]
            self.assertEqual(data["strategy"], items[1]["strategy"])
            self.assertEqual(data["strategy"], eligible(event, account, T + 105)["strategy_id"])
            self.assertEqual(data["due"], T + 16 * BAR)
            self.assertEqual(len(state["active"]), 1)
            self.assertEqual(len(data["variants"]), 2)

    def test_wait_for_flat_and_unsettled_lots(self):
        self.prepare()
        a = self.db.execute("SELECT * FROM accounts").fetchone()
        snap = json.loads(a["snapshot"])
        status = observe.read_status(self.live, a, T)

        def start(s):
            return service.base(self.db, a, s, status, settings(), ("20", "100"), self.key, T, 0)

        for name in ("positions", "openOrders"):
            with self.assertRaises(ValueError):
                start(dict(snap, **{name: [{"status": "partial"}]}))
        row = dict(entryId="x", origin="monitor", campaignId="sample", closedAt=T)
        with patch.object(
            service, "linked_positions", return_value=([], dict(divergent=False, records=[row]))
        ):
            with self.assertRaisesRegex(ValueError, "funding"):
                start(snap)
        self.assertEqual(start(snap)["initial"], 100)

    def test_two_pre_collection_refusals_do_not_poison_t0(self):
        for seq, reason in enumerate(
            (
                "BingX execution bid/ask spread exceeds limit. Observed 20 bps",
                "Insufficient depth within the price bound.",
            ),
            1,
        ):
            event = receipt(T - 30 * BAR + seq * BAR, "long", 8)
            event["eligible_strategies"][0]["enrolled_at_ms"] = 1
            self.tape.execute("INSERT INTO live_signal_events VALUES(?,?)", (seq, h.encode(event)))
            self.db.execute(
                "INSERT INTO decisions VALUES('a',?,?,'BTCUSDT',?,'BTCUSDT:t8',?)",
                (seq, event["available_at_ms"] + 10, event["entry_receipt_id"], reason),
            )
        self.db.execute("UPDATE accounts SET cursor=2")
        self.prepare()
        with closing(c.database(service.path(self.key, "market.sqlite3"))):
            result = test_observe.read(
                self.root, self.live, dict(scope="bingx/vst/a", at=T + 2, since=0, today=0, view="book")
            )["health"]
        self.assertIn("issue", result["portfolio"])
        self.assertEqual(result["portfolio"]["refused"], {"spread": 1, "depth": 1})
        self.assertEqual(result["prospective"]["since"], T)
        self.assertEqual(result["prospective"]["signals"], 0)

    def test_engine_capture_cannot_change_dispatch_or_depth_refusal(self):
        from execution.tests.test_engine import EngineTest

        for capacity in (1, 256):
            for method in (
                "test_bingx_boundary_is_strict_and_depth_refusal_preserves_measurement",
                "test_bingx_records_one_spread_warning_on_fresh_quote_and_sends_ioc",
            ):
                engine = EngineTest(method)
                engine.setUp()
                try:
                    arm = engine.connect_arm

                    def activate():
                        value = arm()
                        account = engine.db.execute("SELECT * FROM accounts").fetchone()
                        key = observe.binding(engine.root / "live", account)
                        c.STREAM = c.Capture(engine.root / "live", key, observe.DIRECTORY, capacity)
                        return value

                    with patch.object(c, "STREAM", None), patch.object(engine, "connect_arm", activate):
                        getattr(engine, method)()
                        stages = [x[0] for x in c.STREAM.queue.queue]
                        self.assertEqual(stages[0], "receipt")
                        if capacity == 1:
                            self.assertGreater(c.STREAM.dropped, 0)
                        else:
                            self.assertIn("book", stages)
                            self.assertIn("terms", stages)
                            self.assertIn("refusal" if "depth" in method else "dispatch", stages)
                finally:
                    engine.doCleanups()

    def test_service_session_exit_restart_and_native_handoff(self):
        self.prepare()
        original = observe.read_status(self.live, self.account, T)["observation"]["started"]
        from types import SimpleNamespace

        args = SimpleNamespace(
            service=True,
            runtime=self.root,
            live=self.live,
            binding=self.key,
            watch=True,
            passive=False,
            new_segment=False,
        )
        # Exercise the entire lifecycle without launching processes in the offline matrix.
        handlers = {}
        write_status = c.write_status

        def checkpoint(path, data):
            write_status(path, data)
            if data["state"] == "observing":
                with self.assertRaises(BlockingIOError), service.exclusive(self.key):
                    pass
                handlers[service.signal.SIGTERM]()

        for at in (T + 1, T + 200):
            with (
                patch.object(
                    service.signal, "signal", side_effect=lambda sig, fn: handlers.update({sig: fn})
                ),
                patch.object(service, "legacy_running", return_value=False),
                patch.object(c, "now", return_value=at),
                patch.object(c, "write_status", side_effect=checkpoint),
            ):
                self.assertEqual(service.watch(args, self.target), 0)
            self.assertEqual(service.marker(self.key, "service", at)["state"], "stopped")
            if at == T + 1:
                self.signal()
        state = observe.read_status(self.live, self.account, T + 201)
        self.assertEqual((state["observation"]["started"], len(state["signals"])), (original, 1))
        with closing(observe.query(service.path(self.key, "study.sqlite3"))) as db:
            self.assertEqual(service.progress(db)["cursor"], 1)
        current = self.db.execute("SELECT * FROM accounts").fetchone()
        h.live_checkpoint(self.db, current, self.root / "factory.json", T + 202)
        self.assertEqual(self.sample(T + 203), "native")
        self.assertEqual(
            service.sample(self.root, self.live, self.target, self.key, T + 203, True, False),
            "native-sidecar",
        )
        self.assertEqual(observe.read_status(self.live, self.account, T + 204), state)

    def test_sqlite_wal_permissions_on_disposable_copy(self):
        src = self.root / "origin"
        folder = self.root / "copy"
        folder.mkdir(mode=0o700)
        dest = folder / "data"
        with closing(sqlite3.connect(src)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE sample(n)")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.execute("INSERT INTO sample VALUES(7)")
            db.commit()
            for suffix in ("", "-wal", "-shm"):
                shutil.copyfile(str(src) + suffix, str(dest) + suffix)
            with closing(observe.query(dest)) as read:
                self.assertEqual(read.execute("SELECT n FROM sample").fetchone()[0], 7)
            os.chmod(str(dest) + "-shm", 0)
            folder.chmod(0o500)
            try:
                if os.getuid() != 0:
                    with self.assertRaises(sqlite3.OperationalError), closing(observe.query(dest)) as read:
                        read.execute("SELECT n FROM sample").fetchone()
            finally:
                folder.chmod(0o700)
                os.chmod(str(dest) + "-shm", 0o600)
            with closing(observe.query(dest)) as read:
                self.assertEqual(read.execute("SELECT n FROM sample").fetchone()[0], 7)

    def test_wal_snapshot_reconnect_lock_storage_and_queue(self):
        dbfile = self.root / "busy.sqlite3"
        with closing(sqlite3.connect(dbfile)) as live:
            live.execute("PRAGMA journal_mode=WAL")
            live.execute("CREATE TABLE probe(n)")
            live.execute("INSERT INTO probe VALUES(1)")
            live.commit()
            with closing(observe.query(dbfile)) as ro:
                self.assertEqual(ro.execute("SELECT n FROM probe").fetchone()[0], 1)
                live.execute("UPDATE probe SET n=2")
                live.commit()
                self.assertTrue(all((self.root / ("busy.sqlite3-" + s)).exists() for s in ("wal", "shm")))
                self.assertEqual(ro.execute("SELECT n FROM probe").fetchone()[0], 1)
                with self.assertRaises(sqlite3.OperationalError):
                    ro.execute("UPDATE probe SET n=3")
            with closing(observe.query(dbfile)) as ro:
                self.assertEqual(ro.execute("SELECT n FROM probe").fetchone()[0], 2)
        with self.assertRaises(sqlite3.OperationalError), closing(observe.query(self.root / "absent")):
            pass
        busy = sqlite3.OperationalError("busy")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
        with patch.object(observe, "collect", side_effect=[busy, "stale"]):
            self.assertEqual(service.cycle(self.root, self.live, self.target, self.key, False), "stale")
        sink = c.Capture(self.live, self.key, observe.DIRECTORY, capacity=1)
        sink.enqueue("test", {}, "r")
        sink.enqueue("test", {}, "r")
        self.assertEqual(sink.dropped, 1)
        with patch.object(c, "database", side_effect=OSError(28, "disk full")):
            sink.thread.start()
            sink.close()
        self.assertGreater(sink.errors, 0)
        with closing(c.database(sink.path)) as db:
            c.record(db, "test", T, {}, "r")
            db.rollback()
            self.assertEqual(db.execute("SELECT count(*) FROM facts").fetchone()[0], 0)
            for _ in range(2):
                with db:
                    c.record(db, "test", T, {}, "r")
            self.assertEqual(db.execute("SELECT count(*) FROM facts").fetchone()[0], 1)
            c.rotate(db, sink.path, T + 1, 5)
            self.assertEqual(db.execute("SELECT count(*) FROM rotations").fetchone()[0], 1)
            self.assertEqual(list(c.archived(db, sink.path))[0]["receipt"], "r")
            with next(sink.path.parent.glob("*.gz")).open("wb") as f:
                f.write(b"corrupt")
            with self.assertRaises(OSError):
                list(c.archived(db, sink.path))

    def test_flows_no_artificial_pnl_and_utc_revisions(self):
        day = h.DAY

        def row(i, t, kind, amount, before, after, **opts):
            return dict(
                dict(
                    schema="shadow.flow.v1",
                    id=i,
                    source="bank",
                    binding=self.key,
                    asset="USDT",
                    known=t,
                    revision=1,
                    at=t,
                    kind=kind,
                    amount=amount,
                    fx=1,
                    before=before,
                    after=after,
                ),
                **opts,
            )

        dep = row("1", day - 1, "deposit", 25, 100, 125)
        out = row("2", day, "withdrawal", -5, 125, 120)
        transfer = row("3", day + 1, "transfer-in", 10, 120, 130, transfer="same")
        coverage = dict(start=day - 2, end=day + 2, known=day + 2, reconciled=True, evidence="fixture")

        def page(prev):
            return dict(
                binding=self.key,
                records=[dep, out, transfer, dict(transfer, id="4"), row("5", day + 2, "fee", -1, 130, 129)],
                next="b" if not prev else None,
                coverage=coverage,
            )

        with closing(c.database(service.path(self.key, "flows.sqlite3"))) as db:
            for _ in range(2):
                flows.ingest(db, self.key, page)
            rows, ranges = flows.postings(db, day + 2)
            self.assertEqual(len(rows), 4)
            result = flows.statement([(day - 2, 100), (day + 1, 130)], rows, ranges)
            self.assertEqual((result["flow"], result["today"], result["returnPct"]), (30, 5, 0))
            self.assertGreater(
                flows.statement([(day - 2, 100), (day + 2, 129)], rows, ranges)["adjustedDD"], 0
            )
            self.assertIsNone(flows.statement([(day - 2, 0)], [], ranges)["returnPct"])
            with self.assertRaises(ValueError):
                flows.ingest(
                    db, self.key, lambda _: dict(binding=self.key, records=[dict(dep, binding="foreign")])
                )
            corrected = dict(dep, revision=2, known=day + 3, amount=20, after=120)
            flows.ingest(db, self.key, lambda _: dict(binding=self.key, records=[corrected]))
            self.assertEqual(flows.postings(db, day + 2)[0][0]["usdt"], "25")
            self.assertEqual(flows.postings(db, day + 3)[0][0]["usdt"], "20")
