import json
from decimal import Decimal, Context, localcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

import derivative_inputs as d
from quantinsight.trade_flow import Execution, SQLiteFlowStore, TradeSide


class DerivativeInputsTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixtures = Path(d._archive().__file__).parents[1] / "tests" / "fixtures" / "structure_flow"
        cls.catalog = d.load_bybit_universe(cls.fixtures / "bybit_crypto_universe_20261127.json.gz")

    def test_real_aligned_reconciled_eth_matches_archive_cashflows(self):
        days = (self.fixtures / "bybit_ethusdt_flow_20261126.json.gz",)
        replay = d._archive().DailyReplay.open(days)
        native = next(r for r in replay.iter_receipts(15) if r.evaluation_end_ms == 1795665600000)
        row = d._receipt(native)
        self.assertFalse(row["reasons"])
        self.assertEqual(row["perspective"], "reconciled")
        self.assertEqual(row["funding_rate"], "0.00006831")
        self.assertGreater(row["available_at_ms"], row["end_ms"])
        with localcontext(Context(prec=34)):
            buy, sell = Decimal("17075.57"), Decimal("20160.21")
            a, b = Decimal("374314.9"), Decimal("373806.04")
            self.assertEqual(Decimal(row["cvd_normalized_delta"]), (buy-sell)/(buy+sell))
            self.assertEqual(Decimal(row["oi_change_pct"]), (b-a)*100/a)
        with self.assertRaisesRegex(ValueError,"trade_archive_listing_or_date_mismatch"):
            d._replay(days, (1,), "BTCUSDT", "incorrect", (1795651200000,))

    def test_live_admission_publication_and_settlement_boundary(self):
        symbol = "BTCUSDT"
        cut = self.catalog.available_at_ms
        end = (cut // d.TWO_HOURS + 2) * d.TWO_HOURS
        now = end+200
        with TemporaryDirectory() as tmp, self.catalog.activate(cut, max_age_ms=d.DAY):
            base = Path(tmp)
            folder = base / "derivatives" / "live"
            folder.mkdir(parents=True)
            member = self.catalog.contract_at(symbol, decision_at_ms=cut,max_age_ms=d.DAY)
            book = d.book_for("bybit",symbol)
            metadata = dict(symbol=symbol, segment="simulated_clock_test", metadata_known_ms=cut,
                            listing=[symbol,member.base_asset,member.launch_time_ms,member.symbol_id])
            meta = folder / (symbol+".json")
            meta.write_text(json.dumps(metadata))
            with SQLiteFlowStore(folder / (symbol+".sqlite"), clock_ms=lambda:end, reorder_ms=0) as store:
                trade = Execution(book,"only_buy",end-100,end,end,"backfill","100","2",TradeSide.BUY)
                store.ingest(book,[trade],covered=(end-d.TWO_HOURS,end),now_ms=end)
            live = d.LiveInputs(base)
            self.addCleanup(live.close)
            with mock.patch.object(d,"_metrics",return_value=([],[])), mock.patch.object(d,"_now",return_value=now):
                packet = live._collect(self.catalog,symbol,end,None)
                live.cache[symbol] = packet
                self.assertIsNone(live.peek(symbol,end,now-1)["cvd_normalized_delta"])
                result = live.peek(symbol,end,now)
                self.assertEqual(result["cvd_normalized_delta"], "1")
                self.assertIsNone(result["funding_rate"])
                self.assertIsNone(result["oi_change_pct"])
                self.assertEqual(result["perspective"],"as_known")
                packet["next_funding_ms"] = end+2*d.STEP
                self.assertEqual(live.peek(symbol,end+d.STEP,end+d.STEP+1)["cvd_normalized_delta"],"1")
                self.assertIsNone(live.peek(symbol,end+2*d.STEP,end+2*d.STEP+1)["cvd_normalized_delta"])
                self.assertEqual(live.peek(symbol,end,end+30_001)["reasons"],["decision_deadline_exceeded"])
                meta.write_text(json.dumps(dict(metadata,listing=None)))
                with self.assertRaisesRegex(ValueError,"journal_listing_mismatch"):
                    live._collect(self.catalog,symbol,end,None)

    def test_missing_collector_does_not_return_an_entry(self):
        with TemporaryDirectory() as tmp:
            live = d.LiveInputs(tmp)
            self.addCleanup(live.close)
            live.prepare([],d.TWO_HOURS*20)
            row = live.peek("BTCUSDT",d.TWO_HOURS*20,d.TWO_HOURS*20+1)
            self.assertTrue(row["reasons"])
            self.assertTrue(all(row[k] is None for k in d.FIELDS))
