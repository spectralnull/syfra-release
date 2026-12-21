import unittest
from decimal import Decimal
from unittest.mock import patch

from execution import engine
from execution.store import open_ledger
from execution.tests import test_sweep_bracket
from execution.venue_http import VenueError


class SweepOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.case = case = test_sweep_bracket.SweepTests()
        self.addCleanup(case.doCleanups)
        case.setUp()

    def test_manual_close_and_reopen_same_quantity_side_average_after_restart(self):
        case = self.case
        sim, venue = case.sim, case.v
        qty = case.open()
        venue.fill(case.client, qty, "filled")
        # The Bybit account snapshot looks identical after replacing this position, except
        # that the replacement has no SL/TP. Only the fill history distinguishes ownership.
        for n, side in enumerate(("sell", "buy")):
            sim.t += 1
            venue.executions.append({**venue.executions[0], "side": side, "id": f"manual-{n}",
                                     "orderId": f"external-{n}", "time": sim.t})
        venue.stop = venue.target = "0"
        sim.db.close()
        sim.db = open_ledger(sim.root / "live")
        for last in (Decimal("101"), Decimal("104")):
            venue.last = last
            result = sim.cycle()
            self.assertIn("Conflicting fills", result["error"])
        self.assertEqual(venue.sets, [])
        self.assertEqual(len(venue.calls), 1)
        self.assertEqual(venue.positions[0]["quantity"], qty)

    def test_retired_symbol_does_not_block_protecting_open_sweep(self):
        case = self.case
        sim, venue = case.sim, case.v
        qty = case.open()
        venue.fill(case.client, qty, "filled")
        old = "OLDUSDT"
        engine.reserve_order(sim.db, client="retired-order", account="desk", signal_symbol=old, symbol=old,
                             campaign_id="old", receipt="retired-signal", strategy="old-rule", bar=sim.t-1,
                             due=sim.t-1, purpose="entry", parent=None, side="buy", qty=1, price=1, reserved=1,
                             mapping="old", at=sim.t-1)
        sim.db.execute("UPDATE orders SET status='cancelled' WHERE client_id='retired-order'")
        real_account, real_funding = venue.account, venue.funding
        def account(symbols):
            if old in symbols:
                raise VenueError("Retired contract unavailable")
            return real_account(symbols)
        def funding(symbol, start, end):
            if symbol == old:
                raise VenueError("Archived funding unavailable")
            return real_funding(symbol, start, end)
        with patch.object(venue, "account", side_effect=account), patch.object(venue, "funding", side_effect=funding):
            sim.cycle()
            state = sim.cycle()
        self.assertIsNone(state["error"])
        self.assertEqual(venue.sets, [("BTCUSDT", Decimal(99), Decimal(103))])
        self.assertIn("Archived funding unavailable", sim.db.execute(
            "SELECT error FROM history_backfill WHERE account='desk' AND symbol=?", (old,)).fetchone()[0])
