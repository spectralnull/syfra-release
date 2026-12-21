"""Offline Paper replay through the Monitor's real approval, signal and wallet ledgers."""
from contextlib import nullcontext
from decimal import Decimal
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

import market
import paper
import sma_crossover as sma
from research_profile import DEFAULT_PROFILE, SMA_DEFAULTS, SMA_PRESET, campaign_id, normalize_profile

FIRST = 1735689600000
STEP = sma.STEP_MS
SYMBOL = "BTCUSDT"
PROFILE = normalize_profile({**DEFAULT_PROFILE, **SMA_DEFAULTS, "feeBps": 4, "slippageBps": 7})
WALLET = "00-paper-wallet"


def reference_rows():
    closes = np.r_[np.linspace(200,100,1150),np.linspace(100.2,200,150)]
    return [[str(FIRST+i*STEP),str(c),str(c+1),str(c-1),str(c),"20",str(20*c)] for i,c in enumerate(closes)]


def seed_archive(rows, cut):
    data = [{"received_at_ms":cut, "response":{"result":{
        "symbol":SYMBOL, "category":"linear", "list":[r for r in rows if int(r[0]) < cut][::-1]}}}]
    return gzip.compress(json.dumps(data).encode(),mtime=0)


def approved_snapshot(profile):
    """A prior, finite-PF approval. This particular one-trade forward replay is not its OOS."""
    catalog = '0'*64
    campaign = campaign_id(catalog, profile)
    model = sma.native_strategy(SYMBOL,profile["fixedQuoteUsdt"])
    cut = FIRST + 1100*STEP
    sha = hashlib.sha256(seed_archive(reference_rows(),cut)).hexdigest()
    row = dict(symbol=SYMBOL,history_end_ms=cut,signal_klines_sha256=sha, strategy_id=model.name, strategy_def=model.model_dump(mode="json"),
               campaign_id=campaign, rule_version=SMA_PRESET, preset=SMA_PRESET,
               source="quantinsight.registry/"+SMA_PRESET,timeframe="2h",sweep_minutes=120,exit_mode=sma.EXIT_POLICY,
               hold_bars=None,warmup_bars=sma.warmup_bars(),strategy_parameters=sma.parameters(),
               history_start_ms=FIRST,rule_hash=sma.rule_hash(),ledger_complete=True,outcome="PASS",
               net_gains_usdt="20",net_losses_usdt="10",max_drawdown_fraction=[1,100],trades=2,
               fixed_quote_usdt=profile["fixedQuoteUsdt"],fee_bps=profile["feeBps"],slippage_bps=profile["slippageBps"],
               tick_size="0.0001",quantity_step="0.00001",minimum_quantity="0.00001",minimum_notional_usdt="1")
    return {"campaign_id":campaign,"profile":{"research_profile":profile,"rule_version":SMA_PRESET,
            "catalog_id":catalog,"history_start_ms":FIRST,"sweep_minutes":120,"timeframe":"2h"},"approved":[row]}


class ReplayWallet:
    """Real wallet/decision SQL paths; only time, public candles and tickers are fixtures."""
    def __init__(self, path, profile, snapshot, candles, *, wallet_id=WALLET):
        self.path = Path(path)
        self.path.mkdir(exist_ok=True,parents=True)
        self.wallet_id = wallet_id
        self.db = sqlite3.connect(self.path / (wallet_id + ".sqlite3"))
        self.feed_db = sqlite3.connect(self.path / "observations.sqlite3")
        self.feed = market.Feed(self.feed_db)
        self.policy = {**paper.DEFAULT,"intent":"start","paperEntries":True,"paperWalletId":wallet_id,
                       "researchProfile":profile}
        self.gate = SimpleNamespace(policy=lambda:self.policy,lock=nullcontext)
        (self.path/"factory.json").write_text(json.dumps(snapshot))
        spec = snapshot["approved"][0]
        symbol = spec["symbol"]
        cut, anchor = spec["history_end_ms"], spec["history_start_ms"]
        archive = (self.path/"campaigns"/spec["campaign_id"]/"public_data"/
                   f"{symbol}.sweep-120m.{anchor}-{cut}.json.gz")
        if not archive.exists():
            archive.parent.mkdir(parents=True, exist_ok=True)
            archive.write_bytes(seed_archive(candles,cut))
        self.feed.sma_history
        with self.feed_db:
            self.feed_db.executemany("INSERT OR IGNORE INTO observed_bars_2h VALUES (?,?,?,?)",
                ((symbol,int(row[0]),json.dumps(row),int(row[0])+STEP) for row in candles if int(row[0]) >= cut))

    def close(self):
        if self.feed_db is not None:
            self.feed.close()
            self.feed_db.close()
            self.db.close()
            self.feed_db = None

    def state(self):
        return paper.ledger(self.db)

    def cycle(self, now, price):
        quote = {"at":now,"event":now,"last":str(price),"mark":str(price),"next_funding":now+365*24*3600_000}
        with (patch.object(paper,"milliseconds",return_value=now),patch.object(market,"milliseconds",return_value=now),
              patch.object(paper,"quote",return_value=quote),patch.object(market.CandleRequests,"fetch",side_effect=AssertionError("missing fixture"))):
            return paper.cycle(self.db,self.feed,self.path,self.gate,self.wallet_id)


class SmaPaperTest(unittest.TestCase):
    def test_native_signal_market_fill_bracket_dedup_and_recovery(self):
        rows = reference_rows()
        reference = sma.evaluate(SYMBOL,sma.candle_frame(rows),FIRST+1000*STEP)
        event, = (r for r in reference.values() if r["outcome"]=="PASS")
        end = event["bar_end"]
        self.assertEqual(paper.iso(end-1),"2025-04-08T21:59:59+00:00")
        self.assertAlmostEqual(float(event["features"]["planned_initial_stop"]),112.275168,places=5)
        snapshot = approved_snapshot(PROFILE)
        signal_price = float(event["features"]["reference_price"])
        with TemporaryDirectory() as tmp:
            def wallet():
                w = ReplayWallet(tmp,PROFILE,snapshot,rows)
                self.addCleanup(w.close)
                return w
            account = wallet()
            self.assertEqual(account.cycle(end-100,signal_price)["approved_count"],1)
            opened = account.cycle(end+100,signal_price)
            self.assertEqual(opened["errors"],[])
            pos, = opened["positions"]
            self.assertEqual(pos["entry_event_id"],event["event_id"])
            recorded, = opened["observations"]
            self.assertEqual(recorded["receipts"]["short"]["outcome"],"DISABLED")
            self.assertEqual(recorded["receipts"]["long"]["available_at"],end+100)
            self.assertEqual(account.db.execute("SELECT COUNT(*) FROM live_signals.live_signal_events").fetchone()[0],0)
            self.assertFalse(pos["bracket_active"])
            self.assertAlmostEqual(float(pos["entry_price"]),signal_price*1.0007,places=8)
            self.assertAlmostEqual(float(pos["stop_price"]),signal_price-4,places=8)
            account.close()
            account = wallet()
            repeat = account.cycle(end+200,signal_price)
            self.assertEqual(len(repeat["fills"]),1)
            self.assertEqual(len(repeat["observations"]),1)
            self.assertEqual(repeat["sma_crossover_protocol"],1)
            first = account.cycle(end+STEP+100,rows[(end-FIRST)//STEP][4])
            self.assertTrue(first["positions"][0]["bracket_active"])
            self.assertEqual({s["purpose"] for s in first["orders"]}, {"entry","stop","target"})
            # A stopped process catches up chronologically, regardless of a different latest ticker.
            last = account.cycle(FIRST+len(rows)*STEP+100,rows[-1][4])
            self.assertEqual(last["errors"],[])
            self.assertEqual(last["positions"],[])
            trade, = last["trades"]
            self.assertEqual(trade["entry_event_id"],event["event_id"])
            self.assertEqual(trade["exit_reason"],"take_profit")
            self.assertAlmostEqual(float(trade["exit_price"]),(signal_price+12)*.9993,places=8)
            self.assertEqual({s["purpose"]:s["status"] for s in last["orders"]},
                             {"entry":"filled","stop":"cancelled","target":"filled"})
            self.assertEqual(len(last["fills"]),2)
            self.assertEqual(account.db.execute("SELECT COUNT(*) FROM live_signals.live_signal_events").fetchone()[0],0)

    def test_recovery_accounts_for_funding_only_until_protection_fill(self):
        snapshot, rows = approved_snapshot(PROFILE), reference_rows()
        end = 1744149600000
        with TemporaryDirectory() as tmp:
            account = ReplayWallet(tmp,PROFILE,snapshot,rows)
            try:
                account.cycle(end-100,116)
                qty = Decimal(account.cycle(end+100,116)["positions"][0]["quantity"])
                st = account.state()
                due = end+2*STEP
                st["positions"][SYMBOL]["next_funding"] = due
                with account.db:
                    paper.save(account.db,st)
                def settlements(path, **params):
                    self.assertEqual(path,"funding/history")
                    times = [due, end+35*STEP]
                    return ({"list":[{"symbol":SYMBOL,"fundingRateTimestamp":str(t)} for t in times
                                     if params["startTime"] <= t <= params["endTime"]]},None,None,None)
                with patch.object(market,"public",side_effect=settlements), patch.object(
                        paper,"funding_record",return_value=(Decimal(".001"),Decimal(100))) as record:
                    last = account.cycle(end+40*STEP+100,140)
                    self.assertEqual(last["errors"],[])
                    self.assertEqual(last["trades"][0]["exit_reason"],"take_profit")
                    self.assertEqual(Decimal(last["trades"][0]["funding_usdt"]),-qty*Decimal(".1"))
                    again = account.cycle(end+40*STEP+200,140)
                    self.assertEqual(again["cash_usdt"], last["cash_usdt"])
                    self.assertEqual(again["pending_funding_count"],0)
                    record.assert_called_once_with(SYMBOL,due)
            finally:
                account.close()

    def test_two_wallets_enroll_independently_and_verified_seed_is_required(self):
        rows, snapshot = reference_rows(), approved_snapshot(PROFILE)
        # The exact UTC close from the independent, registered reference.
        end = 1744149600000
        with TemporaryDirectory() as tmp:
            accounts = [ReplayWallet(tmp,PROFILE,snapshot,rows,wallet_id=name) for name in ("first","second")]
            try:
                for account in accounts:
                    self.assertEqual(account.cycle(end-100,116)["approved_count"],1)
                receipts = []
                for account in accounts:
                    mark = account.cycle(end+100,116)
                    self.assertEqual(mark["errors"],[])
                    receipts.append(mark["positions"][0]["entry_event_id"])
                    self.assertEqual(len(account.cycle(end+200,116)["fills"]),1)
                self.assertEqual(receipts[0],receipts[1])
            finally:
                for account in accounts:
                    account.close()
        with TemporaryDirectory() as tmp:
            account = ReplayWallet(tmp,PROFILE,snapshot,rows)
            try:
                archive, = (Path(tmp)/"campaigns").rglob("*.json.gz")
                archive.write_bytes(b"corrupt")
                account.cycle(end-100,116)
                status = account.cycle(end+100,116)
                self.assertEqual(status["fills"],[])
                receipt = status["observations"][0]["receipts"]["long"]
                self.assertEqual(receipt["outcome"],"UNAVAILABLE")
                self.assertEqual(receipt["reasons"],["factory_sma_history_digest_mismatch"])
            finally:
                account.close()

    def test_admission_requires_paper_approved_definition_and_matching_policy(self):
        snapshot = approved_snapshot(PROFILE)
        row = snapshot["approved"][0]
        self.assertTrue(paper.approval(row,snapshot["campaign_id"],PROFILE))
        for invalid in ({"exit_mode":"sweep_wick_3r"},{"rule_hash":"old"},{"rule_version":"sweep"},
                        {"slippage_bps":100},{"hold_bars":2},{"strategy_def":{}},{"sweep_minutes":15}):
            self.assertFalse(paper.approval({**row,**invalid},snapshot["campaign_id"],PROFILE),invalid)
        with TemporaryDirectory() as tmp:
            account = ReplayWallet(tmp,PROFILE,snapshot,reference_rows())
            try:
                account.policy["paperEntries"] = False
                status = account.cycle(FIRST+1001*STEP+10,100)
                self.assertEqual(status["approved_count"],0)
                self.assertEqual(status["fills"],[])
            finally:
                account.close()


if __name__ == "__main__":
    unittest.main()
