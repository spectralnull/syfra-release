from contextlib import closing, nullcontext
from decimal import Decimal as D
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import mss_signal as mss
import paper
import signal_outbox
from mss_market import MssHistory
from research_profile import DEFAULT_PROFILE, MSS_DEFAULTS, MSS_PRESET, campaign_id, normalize_profile
from test_mss_signal import FIRST, rows


class MssMonitorTest(TestCase):
    def test_fixed_anchor_matches_factory_and_each_close_publishes_once_across_restart(self):
        data = rows(647)
        symbol, campaign = "BTCUSDT", "mss-campaign"
        cut = FIRST + 576 * mss.STEP_MS
        member = SimpleNamespace(symbol_id=137, launch_time_ms=100, tick_size=D(".001"),
                                 quantity_step=D(".001"), minimum_quantity=D(".001"), minimum_notional=D(1))
        catalog = SimpleNamespace(contract_at=lambda *_a, **_k: member)
        spec = dict(symbol=symbol, campaign_id=campaign, preset=MSS_PRESET, rule_version=MSS_PRESET,
                    source=mss.SOURCE, zone_source=None, history_start_ms=FIRST, history_end_ms=cut,
                    entry_window_seconds=120, listing_version=[137, 100], tick_size=".001", quantity_step=".001",
                    minimum_quantity=".001", minimum_notional_usdt="1", net_gains_usdt="5", net_losses_usdt="1")
        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "campaigns" / campaign / "public_data" / (symbol + ".json.gz")
            path.parent.mkdir(parents=True)
            response = {"received_at_ms": cut + 100, "response": {"result": {
                "symbol": symbol, "category": "linear", "list": list(reversed(data[:576]))}}}
            with gzip.open(path, "wt") as stream:
                json.dump(dict(symbol=symbol, from_ms=FIRST, to_ms=cut, last=[response]), stream)
            spec["history_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            db_path = root / "wallet.sqlite3"
            keys, variants = [], []
            for hold in mss.HOLDS:
                native = mss.native_strategy(symbol, hold)
                variant = {**spec, "hold_bars": hold, "strategy_id": native.name,
                           "strategy_def": native.model_dump(mode="json")}
                keys.append(paper.entry_definition(variant)[0])
                variants.append(signal_outbox.variant(variant, cut))
            self.assertEqual(keys[0], keys[1])
            spec["hold_bars"] = 8

            def signal(db, end):
                history = MssHistory(db)
                history.archive_root = root / "campaigns"
                try:
                    now = end + 20
                    return history.signal(spec, now, lambda: now, lambda: catalog)
                finally:
                    history.close()

            with closing(sqlite3.connect(db_path)) as db:
                history = MssHistory(db)
                with db:
                    db.executemany("INSERT INTO observed_mss_bars_15m VALUES (?,?,?,?)", (
                        (symbol, int(row[0]), json.dumps(row), int(row[0]) + mss.STEP_MS + 10) for row in data[576:]))
                history.close()
                signal_outbox.attach(db, root)
                for index, side in ((586, "short"), (646, "long")):
                    end = FIRST + (index + 1) * mss.STEP_MS
                    decision = signal(db, end)
                    self.assertEqual(decision["side"], side)
                    self.assertEqual(decision["receipts"][side]["features"]["bar_received_ms"], end + 10)
                    self.assertEqual(decision["receipts"][side]["available_at"], end + 20)
                    self.assertEqual(decision["receipts"][side]["valid_until"], end + 120_001)
                    with db:
                        signal_outbox.record(db, spec, {**decision, "entry_key": keys[0],
                                                        "entry_receipt_id": f"receipt-{index}"}, variants)
            with closing(sqlite3.connect(db_path)) as db:
                signal_outbox.attach(db, root)
                decision = signal(db, end)
                with db:
                    signal_outbox.record(db, spec, {**decision, "entry_key": "alternate-key",
                                                    "entry_receipt_id": "duplicate-receipt"}, variants)
                payloads = [json.loads(row[0]) for row in db.execute("SELECT payload FROM live_signals.live_signal_events")]
                self.assertEqual([p["side"] for p in payloads], ["short", "long"])
                self.assertEqual([v["hold_bars"] for v in payloads[-1]["eligible_strategies"]], [8, 16])
                self.assertEqual(payloads[-1]["entry_window_seconds"], 120)
                self.assertIsNone(payloads[-1]["zone_source"])
                self.assertNotIn("exit_mode", payloads[-1])


class MssPaperMonitorTest(TestCase):
    wallet = "paper-mss"
    symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "LINKUSDT", "DOTUSDT", "UNIUSDT")

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db_path = self.root / "paper.sqlite3"
        research = {**DEFAULT_PROFILE, **MSS_DEFAULTS}
        research.pop("fixedQuoteUsdt")
        self.profile = normalize_profile(research)
        catalog = "a" * 64
        self.campaign = campaign_id(catalog, self.profile)
        self.policy = dict(paper.DEFAULT, intent="start", paperEntries=True, paperWalletId=self.wallet,
                           researchProfile=self.profile, mssPaperExecution=True)
        self.gate = SimpleNamespace(policy=lambda: dict(self.policy), lock=nullcontext)
        self.closed = FIRST + mss.STEP_MS
        self.now = self.closed + 20
        self.feed = SimpleNamespace(mss_history=SimpleNamespace(ensure=lambda *_: None), signals=self.signal)
        self.signals = []
        self.quotes = []
        clock = patch.object(paper, "milliseconds", side_effect=lambda: self.now)
        quote = patch.object(paper, "quote", side_effect=self.quote)
        for override in (clock, quote):
            override.start()
            self.addCleanup(override.stop)

    def snapshot(self, symbols):
        anchor = FIRST - 384 * mss.STEP_MS
        approved = []
        for symbol in symbols:
            for hold in mss.HOLDS:
                strategy = mss.native_strategy(symbol, hold)
                approved.append(dict(
                    symbol=symbol, campaign_id=self.campaign, preset=MSS_PRESET, rule_version=MSS_PRESET,
                    source=mss.SOURCE, strategy_id=strategy.name, strategy_def=strategy.model_dump(mode="json"),
                    zone_source=None, hold_bars=hold, timeframe="15m", sweep_minutes=15,
                    tick_size=".001", quantity_step=".001", minimum_quantity=".001", minimum_notional_usdt="1",
                    fee_bps=5.5, slippage_bps=2, strategy_parameters=self.profile["strategyParameters"],
                    backtest_sizing="available_equity", rule_hash=mss.rule_hash(), history_sha256="fixture",
                    history_start_ms=anchor, history_end_ms=FIRST, net_gains_usdt=str(hold), net_losses_usdt="1",
                    max_drawdown_fraction=[0, 1], ledger_complete=True, outcome="PASS", trades=2))
        profile = dict(rule_version=MSS_PRESET, catalog_id="a" * 64, research_profile=self.profile,
                       history_start_ms=anchor, history_end_ms=FIRST)
        (self.root / "factory.json").write_text(json.dumps(dict(campaign_id=self.campaign,
                                                                profile=profile, approved=approved)))

    def signal(self, spec):
        symbol = spec["symbol"]
        self.signals.append((symbol, self.closed))
        short = symbol == "ETHUSDT"
        side = "short" if short else "long"
        receipts = {leg: dict(id=f"{symbol}-{leg}-{self.closed}", outcome="PASS" if leg == side else "FAIL",
                              available_at=self.closed + 10, valid_until=self.closed + 120_001)
                    for leg in ("long", "short")}
        return dict(side=side, bar_end=self.closed, bybit_reference_price="100", receipts=receipts)

    def quote(self, symbol):
        self.quotes.append(symbol)
        return dict(event=self.now, at=self.now, last="100", mark="100", bid="99.8", ask="100.2",
                    next_funding=FIRST + 999 * mss.STEP_MS)

    def cycle(self, db, wallet=None):
        result = paper.cycle(db, self.feed, self.root, self.gate, wallet_id=wallet or self.wallet)
        self.assertEqual(result["errors"], [])
        return result

    def next_close(self, bars=1):
        self.closed += bars * mss.STEP_MS
        self.now = self.closed + 20

    def test_simulates_at_most_five_slots_and_one_hold_per_symbol_across_restart(self):
        self.snapshot(self.symbols)
        with closing(sqlite3.connect(self.db_path)) as db:
            self.assertEqual(self.cycle(db)["fills"], [])
            self.next_close()
            result = self.cycle(db)
            self.assertEqual(result["admission_state"], "accepting")
            self.assertTrue(result["mssPaperExecution"])
            self.assertEqual(len(result["positions"]), 5)
            self.assertEqual(len(result["fills"]), 5)
            self.assertEqual(len(result["orders"]), 5)
            self.assertEqual({row["status"] for row in result["orders"]}, {"filled"})
            self.assertEqual(set(self.quotes), {row["symbol"] for row in result["positions"]})
            self.assertEqual(len(self.quotes), 5)
            self.assertEqual(len(self.signals), 6)
            for position in result["positions"]:
                self.assertEqual(position["strategy_id"], mss.native_strategy(position["symbol"], 16).name)
                self.assertEqual(position["exit_ms"], self.closed + 16 * mss.STEP_MS)
                self.assertLessEqual(D(position["margin_usdt"]) + D(position["entry_fee"]), 200)
                self.assertEqual(position["leverage"], "1")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM live_signals.live_signal_events").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM live_signals.decisions").fetchone()[0], 6)
        with closing(sqlite3.connect(self.db_path)) as db:
            self.assertEqual(len(self.cycle(db)["fills"]), 5)
            self.assertEqual(len(self.signals), 6)
            self.policy["monitorPaused"] = True
            self.next_close(16)
            result = self.cycle(db)
            self.assertEqual(result["admission_state"], "blocked")
            self.assertEqual(result["positions"], [])
            self.assertEqual(sum(row.get("reason") == "time_exit" for row in result["fills"]), 5)

    def test_only_explicit_matching_paper_wallet_can_fill_and_expired_pulse_does_not_enter(self):
        self.snapshot(self.symbols[:1])
        for mode in ("live", "legacy", "other_wallet", "expired"):
            with self.subTest(mode=mode), closing(sqlite3.connect(":memory:")) as db:
                self.policy.update(paperEntries=mode != "live", mssPaperExecution=mode != "legacy")
                wallet = self.wallet
                if mode == "live":
                    self.policy.pop("paperWalletId", None)
                else:
                    self.policy["paperWalletId"] = self.wallet
                if mode == "other_wallet":
                    wallet = "other"
                self.cycle(db, wallet)
                self.next_close()
                if mode == "expired":
                    self.now = self.closed + 120_001
                result = self.cycle(db, wallet)
                self.assertEqual(result["fills"], [])
                self.assertEqual(result["mssPaperExecution"], mode == "expired")
                self.assertEqual(result["admission_state"], "accepting" if mode == "expired" else "signals_only")
                self.assertEqual(self.quotes, [])
                actual_live = db.execute("""SELECT COUNT(*) FROM live_signals.live_signal_events
                    WHERE json_extract(payload, '$.bar_end_ms')=?""", (self.closed,)).fetchone()[0]
                self.assertEqual(actual_live, int(mode in ("live", "legacy")))
