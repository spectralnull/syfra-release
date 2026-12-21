import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from execution import signal_outbox


class Publication(unittest.TestCase):
    def test_eligible_variants_and_receipt_share_transaction_across_wallets(self):
        specs = [
            {
                "campaign_id": "campaign",
                "symbol": "BTCUSDT",
                "hold_bars": h,
                "strategy_id": f"btc{h}",
                "net_gains_usdt": "2.483",
                "net_losses_usdt": "1.23",
                "zone_source": "pivot_proxy",
                "rule_version": "v5",
            }
            for h in (8, 16)
        ]
        end = 900_000
        signal = {
            "side": "long",
            "bar_end": end,
            "bybit_reference_price": "98765.50",
            "entry_key": "key",
            "entry_receipt_id": "pair",
            "receipts": {
                "long": {
                    "id": "side-id",
                    "outcome": "PASS",
                    "available_at": end + 400,
                    "valid_until": end + 60400,
                },
                "short": {"outcome": "FAIL"},
            },
        }
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            with sqlite3.connect(root / "wallet-a") as db:
                signal_outbox.attach(db, root)
                self.assertEqual(signal_outbox.pending(db, "campaign", specs, end - 100, end - 900000), [])
                variants = [
                    signal_outbox.variant(*s)
                    for s in signal_outbox.pending(db, "campaign", specs, end + 500, end)
                ]
                self.assertEqual(len(variants), 2)
                with self.assertRaisesRegex(ValueError, "interrupt"), db:
                    signal_outbox.record(db, specs[0], signal, variants)
                    raise ValueError("interrupt")
                self.assertEqual(
                    db.execute("SELECT count(*) FROM live_signals.live_signal_events").fetchone()[0], 0
                )
                with db:
                    signal_outbox.record(db, specs[0], signal, variants)
            db.close()
            with sqlite3.connect(root / "wallet-b") as other:
                signal_outbox.attach(other, root)
                self.assertEqual(signal_outbox.pending(other, "campaign", specs, end + 800, end), [])
                self.assertEqual(signal_outbox.original(other, ("campaign", "BTCUSDT", end, "key")), signal)
                with other:
                    signal_outbox.record(other, specs[0], signal, variants)
                rows = other.execute("SELECT payload FROM live_signals.live_signal_events").fetchall()
                self.assertEqual(len(rows), 1)
                event = json.loads(rows[0][0])
                self.assertEqual([s["strategy_id"] for s in event["eligible_strategies"]], ["btc8", "btc16"])
                self.assertEqual(event["bybit_reference_price"], "98765.50")
                self.assertEqual(event["signal_venue"], "bybit")
                simulated = dict(signal, entry_key="paper-key")
                with other:
                    signal_outbox.record(other, dict(specs[0], paper_execution={"entryMode": "market"}),
                                         simulated, variants)
                self.assertEqual(signal_outbox.original(other, ("campaign", "BTCUSDT", end, "paper-key")), simulated)
                self.assertEqual(other.execute("SELECT count(*) FROM live_signals.live_signal_events").fetchone()[0], 1)
                invalid = dict(
                    signal,
                    entry_key="expired",
                    receipts={
                        "long": {
                            "id": "late",
                            "outcome": "PASS",
                            "available_at": end + 30001,
                            "valid_until": end + 90001,
                        }
                    },
                )
                with other:
                    signal_outbox.record(other, specs[0], invalid, variants)
                self.assertEqual(
                    other.execute("SELECT count(*) FROM live_signals.live_signal_events").fetchone()[0], 1
                )
            other.close()
