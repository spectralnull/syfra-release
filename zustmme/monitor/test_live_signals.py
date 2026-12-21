"""Integration from native/QuantInsight decision through the durable delivery queue."""
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from ops.control_state import ControlGate
from test_shared_entries import CATALOG, CAMPAIGN, END, Feed, spec
import paper
import signal_outbox
from market import STEP
from strategy_rules import RULE_ID


class ReceiptFeed(Feed):
    def signals(self, strategy):
        signal = super().signals(strategy)
        return dict(signal, bybit_reference_price="100.12", listing_version=["BTCUSDT", 100])


class LivePublicationTest(unittest.TestCase):
    def test_monitor_pause_enrolls_factory_approvals_and_reopens_only_on_a_new_close(self):
        with TemporaryDirectory() as work, sqlite3.connect(":memory:") as db:
            root = Path(work)
            gate, feed = ControlGate(root), ReceiptFeed()
            (root / "factory.json").write_text(json.dumps(dict(campaign_id=CAMPAIGN, approved=[spec()],
                profile=dict(catalog_id=CATALOG, rule_version=RULE_ID))))
            def command(action, at):
                request = dict(action=action, requestId=str(uuid4()), expectedRevision=gate.policy()["revision"])
                return gate.store(request, lambda _: None, lambda: None, lambda p: p, now=at)
            def cycle(at):
                feed.now = at
                tick = {"event": at, "at": at, "last": "100", "mark": "100", "next_funding": END + 20 * STEP}
                with patch.object(paper, "milliseconds", return_value=at), patch.object(paper, "quote", return_value=tick):
                    return paper.cycle(db, feed, root, gate=gate)
            command("start", END - 999)
            command("pause-monitor", END - 500)
            self.assertEqual(cycle(END + 500)["admission_state"], "blocked")
            cycle(END + STEP + 500)
            command("resume-monitor", END + STEP + 600)
            self.assertFalse(cycle(END + STEP + 700)["fills"])
            self.assertEqual(feed.calls, [])
            fresh = cycle(END + 2 * STEP + 500)
            self.assertEqual([fill["action"] for fill in fresh["fills"]], ["open"])
            signals = db.execute("SELECT payload FROM live_signals.live_signal_events").fetchall()
            self.assertEqual([json.loads(event)["bar_end_ms"] for event, in signals], [END + 2 * STEP])

    def test_outbox_honors_long_windows_and_a_shorter_upstream_receipt(self):
        with TemporaryDirectory() as work, sqlite3.connect(":memory:") as db:
            signal_outbox.attach(db, Path(work))
            for seconds, delay, valid_until in ((120, 100, END + 120_001),
                                                 (3600, STEP + 100, END + 3_600_001),
                                                 (3600, 100, END + 15_001)):
                strategy = dict(spec(), entry_window_seconds=seconds)
                key = f"{seconds}:{delay}"
                receipt = dict(id=key, outcome="PASS", available_at=END + delay, valid_until=valid_until)
                signal = dict(bar_end=END, entry_key=key, entry_receipt_id=key, side="long",
                              bybit_reference_price="100", receipts={"long": receipt})
                signal_outbox.record(db, strategy, signal, [])
            events = [json.loads(raw) for raw, in db.execute(
                "SELECT payload FROM live_signals.live_signal_events ORDER BY seq")]
            self.assertEqual([(event["entry_window_seconds"], event["valid_until_ms"] - END) for event in events],
                             [(120, 120_001), (3600, 3_600_001), (3600, 15_001)])

    def test_reset_stops_publication_even_for_the_default_profile(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            gate = ControlGate(root)
            (root / "factory.json").write_text(json.dumps(dict(campaign_id=CAMPAIGN, approved=[spec()],
                profile=dict(catalog_id=CATALOG, rule_version=RULE_ID))))
            feed = ReceiptFeed()
            with sqlite3.connect(root / "paper.sqlite3") as wallet:
                feed.now = END + 500
                with patch.object(paper, "milliseconds", return_value=feed.now):
                    paper.cycle(wallet, feed, root, gate=gate)
                gate.store(dict(action="reset", requestId="be976cf3-27dd-43de-9459-cb7321ff4079",
                                expectedRevision=0), lambda p: None, lambda: None, lambda p: p)
                feed.now += STEP
                with patch.object(paper, "milliseconds", return_value=feed.now):
                    status = paper.cycle(wallet, feed, root, gate=gate)
                self.assertEqual((status["admission_state"], status["approved_count"], status["fills"]),
                                 ("blocked", 0, []))
                self.assertEqual(wallet.execute("SELECT count(*) FROM entry_decisions").fetchone()[0], 0)

    def test_paper_paused_and_restarted_publishes_one_event_including_both_variants(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            gate = ControlGate(root)
            gate.store(dict(action="pause", requestId="b6d60cdc-6323-41c9-bd05-f7ef2944c4fd",
                            expectedRevision=0), lambda p: None, lambda: None, lambda p: p, now=END-1)
            rows = [spec(hold=8), spec(hold=16)]
            (root/"factory.json").write_text(json.dumps(dict(campaign_id=CAMPAIGN, approved=rows,
                profile=dict(catalog_id=CATALOG,rule_version=RULE_ID))))
            feed = ReceiptFeed()
            for at in (END + 500, END + STEP + 500, END + STEP + 1000):
                feed.now = at
                with sqlite3.connect(root/"paper.sqlite3") as wallet:
                    with patch.object(paper, "milliseconds", return_value=at), patch.object(paper, "quote") as quote:
                        status = paper.cycle(wallet, feed, root, gate=gate)
                    self.assertFalse(status["errors"])
                    self.assertFalse(status["fills"])
                    quote.assert_not_called()
                wallet.close()
            with sqlite3.connect(root/"monitor"/"signals.sqlite3") as queue:
                [(raw,)] = queue.execute("SELECT payload FROM live_signal_events").fetchall()
                event = json.loads(raw)
                self.assertEqual(event["signal_venue"], "bybit")
                self.assertEqual(event["bybit_reference_price"], "100.12")
                self.assertEqual([v["hold_bars"] for v in event["eligible_strategies"]], [16,8])
                self.assertEqual(event["bar_end_ms"], END + STEP)
                self.assertEqual(len(feed.calls),1)
            queue.close()
