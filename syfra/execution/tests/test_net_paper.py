"""The executor owns quantities and idempotency. No feed, service or real wallet."""
from contextlib import closing, nullcontext
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from execution.paper_close import close_positions, runtime_modules


class PaperNetTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "paper.sqlite3"
        self.at = 1780000000543
        self.request = dict(action="paper-close", intervention="NET_DRAG", walletId="default",
                            requestId=str(uuid4()), symbol="BTCUSDT", side="long", openedMs=self.at-1000,
                            expectedRevision=0, campaignId="alpha", strategyId="test", quantity="2")
        self.spec = dict(campaign_id="alpha", strategy_id="test", symbol="BTCUSDT", fee_bps=0,
                         tick_size="0.01", slippage_bps=0, sweep_minutes=15)
        self.position = dict(symbol="BTCUSDT", spec=self.spec, strategy_id="test", campaign_id="alpha",
                             price="30", mark_price="30", side="long", quantity="2", funding_posted="0",
                             opened_ms=self.at-1000, opened_at="2026-05-28T20:26:39Z", mark_at_ms=self.at-1000,
                             entry_fee="0", next_funding=self.at+10000)
        self.state = dict(cash="100", positions={"BTCUSDT": self.position}, seen={}, enrolled={},
                          funding=[], last_exit={}, initial_balance_usdt="100")
        if os.environ.get("SYFRA_TEST_PAPER_RUNTIME"):
            self.wallets, self.paper, _ = runtime_modules(Path(os.environ["SYFRA_TEST_PAPER_RUNTIME"]))
            frozen = patch.object(self.paper, "milliseconds", return_value=self.at)
            frozen.start()
            self.addCleanup(frozen.stop)
            with closing(sqlite3.connect(self.path)) as db, db:
                self.paper.ledger(db)
        else:
            self.wallets = SimpleNamespace(WalletError=ValueError, db_path=lambda *_: self.path,
                selection=lambda _: (0, "default", ["default"]), selection_lock=lambda *a, **k: nullcontext(),
                readonly=sqlite3.connect, held=lambda _: False, status=lambda _: {})
            orders = SimpleNamespace(book=lambda q: (Decimal(q["bid"]), Decimal(q["ask"])),
                                     ticket=lambda *a: {}, filled=Mock())
            self.paper = SimpleNamespace(paper_orders=orders, milliseconds=lambda: self.at, iso=str,
                fill_price=lambda price, *_: price, position_zone_source=lambda _: None, log_fill=Mock(),
                adjust=lambda st, value: st.update(cash=str(Decimal(st["cash"])+value)),
                ledger=lambda db: json.loads(db.execute("SELECT value FROM wallet").fetchone()[0]),
                save=lambda db, st: db.execute("UPDATE wallet SET value=?", (json.dumps(st),)),
                portfolio_view=lambda *_: {}, reversal=SimpleNamespace(trace=Mock()))
            with closing(sqlite3.connect(self.path)) as db, db:
                db.executescript("CREATE TABLE wallet(id INTEGER, value TEXT); CREATE TABLE trades(symbol, opened, value);")
        self.quote = Mock(side_effect=self.market)
        self.write()

    def write(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM wallet")
            db.execute("INSERT INTO wallet VALUES(1,?)", (json.dumps(self.state),))
            db.execute("CREATE TABLE IF NOT EXISTS reversal_events(id PRIMARY KEY, value)")

    def market(self, _, symbol):
        return {"list": [dict(symbol=symbol, bid1Price="31", ask1Price="32")]}, None, self.at, self.at

    def submit(self, **changes):
        return close_positions(self.folder, {**self.request, **changes}, self.wallets, self.paper, self.quote)

    def test_full_replay_preserves_origin_and_supersedes_old_intent(self):
        self.position["origin"] = "manual"
        self.state["reversal_pending"] = {"old": dict(spec=self.spec, bar_end=self.at-1, event="x", id="old")}
        self.write()
        self.submit()
        self.submit()
        self.assertEqual(self.quote.call_count, 1)
        with closing(sqlite3.connect(self.path)) as db:
            ledger = self.paper.ledger(db)
            self.assertEqual(Decimal(ledger["cash"]), 102)
            self.assertEqual(ledger["last_exit"], {"BTCUSDT": self.at})
            self.assertFalse(ledger["positions"] or ledger["reversal_pending"])
            trade, = [json.loads(r[0]) for r in db.execute("SELECT value FROM trades")]
            self.assertEqual([trade[k] for k in ("actor", "method", "intervention", "position_origin")],
                             ["USER", "MARKET", "NET_DRAG", "manual"])
            self.assertEqual(trade["request_id"], self.request["requestId"])
        with self.assertRaises(self.wallets.WalletError):
            self.submit(side="short")

    def test_wrong_selection_or_lot_cannot_quote(self):
        for fields in (dict(expectedRevision=1), dict(side="short"), dict(quantity="1.99"),
                       dict(campaignId="other"), dict(openedMs=123), dict(walletId="other"),
                       dict(strategyId="new"), dict(intervention="anything"), dict(orderType="limit")):
            with self.subTest(fields=fields), self.assertRaises(self.wallets.WalletError):
                self.submit(**fields)
        self.quote.assert_not_called()

    def test_partial_during_quote_never_reverses(self):
        def reduced(*args, **kwargs):
            self.position["quantity"] = "1"
            self.write()
            return self.market(*args, **kwargs)
        self.quote.side_effect = reduced
        with self.assertRaises(self.wallets.WalletError):
            self.submit()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(self.paper.ledger(db)["positions"]["BTCUSDT"]["quantity"], "1")
            self.assertFalse(db.execute("SELECT * FROM trades").fetchall())

    def test_quote_timeout_preserves_exposure_then_reconciles(self):
        self.quote.side_effect = TimeoutError
        with self.assertRaises(self.wallets.WalletError):
            self.submit()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(self.paper.ledger(db)["positions"]["BTCUSDT"]["quantity"], "2")
        self.quote.side_effect = self.market
        self.submit()
        with closing(sqlite3.connect(self.path)) as db:
            trade = json.loads(db.execute("SELECT value FROM trades").fetchone()[0])
            self.assertEqual(trade["position_origin"], "monitor")
