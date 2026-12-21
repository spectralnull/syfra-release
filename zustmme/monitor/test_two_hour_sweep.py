import gzip
import json
import sqlite3
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing, nullcontext
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import quantinsight
from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot

import market
import paper
from factory.candidates import sweep_strategy
from research_profile import DEFAULT_PROFILE, campaign_id
from test_shared_entries import spec


TWO_HOURS = 120 * 60_000


def bybit_row(stamp, index, side):
    # A unique pivot at bar 36 becomes known after another 20 closes. Bar 69
    # traverses that pivot's outside edge and closes back behind its body.
    op = Decimal(100) + index * Decimal("0.02")
    hi, lo, cl = op + Decimal(".1"), op - Decimal(".1"), op + Decimal(".01")
    if index == 36:
        op, hi, lo, cl = (99, 100, 95, 98) if side == "long" else (101, 105, 100, 102)
    if index == 69:
        if side == "long":
            lo = 94
        else:
            hi = 106
    return [str(x) for x in (stamp, op, hi, lo, cl, 1)]


class TwoHourSweepTests(unittest.TestCase):
    def test_closed_native_bars_and_isolated_cache(self):
        end = 80 * TWO_HOURS
        with closing(sqlite3.connect(":memory:")) as db:
            feed = market.Feed(db)
            self.addCleanup(feed.close)
            old = bybit_row(end - TWO_HOURS, 0, "short")
            db.execute("insert into observed_bars values(?,?,?,?)", ("XRPUSDT", int(old[0]), json.dumps(old), end))
            late_15m = Future()
            feed.requests["XRPUSDT"] = (end, late_15m)
            feed.prepare([], sweep_minutes=120)
            # This delayed 15m HTTP response must never enter the new 2h feed.
            late_15m.set_result(({"symbol":"XRPUSDT","list":[old]}, end, end+2, end+1))
            self.assertEqual(feed.requests, {})
            with patch("market.public") as http:
                feed.candles.request("XRPUSDT", end, 384)
                self.assertEqual(http.call_args.kwargs["interval"], 120)
                self.assertEqual(http.call_args.kwargs["end"], end-1)

            def store(rows):
                feed.store_capture("XRPUSDT", ({"symbol":"XRPUSDT","list":rows}, end+1, end+3, end+2), end)

            closed = bybit_row(end-TWO_HOURS, 69, "long")
            store([bybit_row(end, 70, "long"), closed])
            stamp, payload = db.execute("select opened,payload from observed_bars_2h").fetchone()
            self.assertEqual((stamp, json.loads(payload)), (end-TWO_HOURS, closed))
            self.assertEqual(json.loads(db.execute("select payload from observed_bars").fetchone()[0]), old)
            with self.assertRaisesRegex(ValueError, "unaligned or incomplete"):
                store([closed, bybit_row(end-3*TWO_HOURS, 67, "long")])
            with self.assertRaisesRegex(ValueError, "unaligned or incomplete"):
                store([bybit_row(end-2*TWO_HOURS+market.STEP, 68, "long")])
            # Return to 15m, then to 2h again. Reuse each interval's persisted
            # row across the switch rather than refetching or using its neighbor.
            with patch("market.milliseconds", return_value=int(old[0])+market.STEP+1), \
                 patch.object(ThreadPoolExecutor, "submit", side_effect=AssertionError("15m cache not reused")):
                feed.prepare(["XRPUSDT"], sweep_minutes=15)
            with patch("market.milliseconds", return_value=end+3000), \
                 patch.object(ThreadPoolExecutor, "submit", side_effect=AssertionError("2h cache not reused")):
                feed.prepare(["XRPUSDT"], sweep_minutes=120)
                self.assertEqual(json.loads(db.execute("select payload from observed_bars_2h").fetchone()[0]), closed)

    def test_actual_quantinsight_sweeps_drive_paper_once_on_the_two_hour_close(self):
        fixtures = Path(quantinsight.__file__).resolve().parents[2] / "tests/fixtures/structure_flow"
        with gzip.open(fixtures / "bybit_crypto_universe_20261127.json.gz", "rt") as stream:
            catalog = BybitUniverseSnapshot.from_dict(json.load(stream))
        end = (catalog.available_at_ms // TWO_HOURS + 1) * TWO_HOURS
        member = catalog.contract_at("XRPUSDT", decision_at_ms=end+1500, max_age_ms=market.DAY)
        profile = dict(DEFAULT_PROFILE, timeframe="2h",
                       paperExecution={"entryMode":"market", "exitMode":"market"})
        campaign = campaign_id(catalog.snapshot_id, profile)
        gate = SimpleNamespace(policy=lambda: dict(paper.DEFAULT, intent="start", researchProfile=profile),
                               lock=nullcontext)
        definition = sweep_strategy("XRPUSDT", 8, 250, sweep_minutes=120)
        row = dict(spec("XRPUSDT"), campaign_id=campaign, sweep_minutes=120, strategy_id=definition.name,
                   strategy_def=definition.model_dump(mode="json"), tick_size=str(member.tick_size),
                   quantity_step=str(member.quantity_step), minimum_quantity=str(member.minimum_quantity),
                   minimum_notional_usdt=str(member.minimum_notional), paper_execution=profile["paperExecution"])
        snapshot = dict(campaign_id=campaign, approved=[row],
                        profile=dict(rule_version=paper.RULE_ID, catalog_id=catalog.snapshot_id,
                                     research_profile=profile, sweep_minutes=120))
        self.assertTrue(paper.approval(row, campaign, profile))
        self.assertFalse(paper.approval(dict(row, sweep_minutes=15), campaign, profile))

        for side in ("long", "short"):
            with self.subTest(side=side), TemporaryDirectory() as temp, closing(sqlite3.connect(":memory:")) as db:
                folder = Path(temp)
                (folder/"factory.json").write_text(json.dumps(snapshot))
                feed = market.Feed(db, sweep_minutes=120)
                self.addCleanup(feed.close)
                feed.catalog = catalog

                def cycle(at):
                    tick = dict(at=at, event=at, last="101.38", mark="101.38", bid="101.37", ask="101.39",
                                bid_size="1000", ask_size="1000", next_funding=end+market.DAY)
                    with patch("market.milliseconds", return_value=at), patch("paper.milliseconds", return_value=at), \
                         patch("paper.quote", return_value=tick):
                        return paper.cycle(db, feed, folder, gate, wallet_id="00-paper-wallet")

                for i in range(70):
                    stamp = end - (70-i)*TWO_HOURS
                    bar = bybit_row(stamp, i, side)
                    if i == 69:
                        # The same final wick is not a signal while the 2h candle is still forming.
                        before = cycle(end-100)
                        self.assertFalse(before["observations"])
                        self.assertFalse(before["positions"])
                    recv = stamp + TWO_HOURS + 1000
                    feed.store_capture("XRPUSDT", ({"symbol":"XRPUSDT", "list":[bar]}, recv-1,recv,recv), stamp+TWO_HOURS)

                observed = cycle(end+1500)
                self.assertEqual(observed["errors"], [])
                pos, = observed["positions"]
                self.assertEqual((pos["side"],pos["exit_ms"]), (side,end + 8*TWO_HOURS))
                obs, = observed["observations"]
                self.assertEqual((obs["bar_end"],obs["receipts"][side]["outcome"]), (end,"PASS"))
                self.assertEqual(obs["sweep_minutes"], 120)
                self.assertEqual(obs["receipts"][side]["features"]["zone_source"], "pivot_proxy")
                self.assertEqual(db.execute("select count(*) from live_signals.live_signal_events").fetchone()[0], 0)
                # A fresh Monitor on the same ledger does not repeat the decision/fill on a 15m boundary.
                feed.close()
                feed = market.Feed(db)
                self.addCleanup(feed.close)
                feed.catalog = catalog
                restarted = cycle(end+market.STEP+1000)
                self.assertEqual((restarted["errors"],len(restarted["fills"]),len(restarted["observations"])), ([],1,1))

                due = pos["exit_ms"]
                tick = dict(last="101.38", mark="101.38", bid="101.37", ask="101.39", bid_size="1000",
                            ask_size="1000", next_funding=end+market.DAY)
                errors = []
                for stamp, open_count in ((due-1, 1), (due, 0)):
                    state = paper.manage_positions(db, paper.ledger(db), errors,
                                                  lambda _: dict(tick, at=stamp, event=stamp))
                    self.assertEqual(len(state["positions"]), open_count)
                self.assertEqual(errors, [])
                self.assertEqual(paper.recent(db, "fills", 1)[0]["action"], "close")
