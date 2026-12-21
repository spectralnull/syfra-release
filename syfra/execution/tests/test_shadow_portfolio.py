"""Paired, synthetic destination tapes. No real balances, receipts or transports."""

import json
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path

from execution import shadow_portfolio as sp
from execution import strategy_health as h

TERMS = dict(initial="100", slots=1, maxAgeMs=30)


def entry(stamp, key, hold=False, **overrides):
    row = dict(
        kind="entry",
        at=stamp,
        receipt=key,
        symbol=key,
        side="long",
        strategy=key,
        proposed=hold,
        price=10,
        fee=0,
        leverage=1,
        step=1,
        minQty=1,
        minValue=1,
    )
    return {**row, **overrides}


def close(stamp, key, price, **overrides):
    row = dict(kind="close", at=stamp, receipt=key, symbol=key, price=price, fee=0, fundingComplete=True)
    return {**row, **overrides}


class Shadow(unittest.TestCase):
    def test_released_slot_compounds_independently(self):
        events = [
            entry(1, "A", True),
            entry(2, "B"),
            close(3, "A", 9),
            close(4, "B", 12),
            entry(5, "C"),
            close(6, "C", 11),
        ]
        result = sp.compare(TERMS, events, 6)
        self.assertEqual(result["original"]["equity"], 99)
        self.assertEqual(result["shadow"]["equity"], 132)
        self.assertEqual(result["delta"]["equity"], 33)
        self.assertEqual(result["avoided"], 10)
        self.assertEqual(result["extra"], 1)
        self.assertEqual(result["delta"]["ddPct"], -10)
        self.assertEqual(result["first"]["at"], 1)
        self.assertEqual(result["original"]["rejected"], {"slots": 1})
        self.assertEqual(result["shadow"]["rejected"], {"health": 1})
        self.assertEqual(result["shadow"]["peakMargin"], 120)

    def test_adverse_effect_is_reported_and_missing_is_not_zero(self):
        events = [entry(1, "A", True), close(2, "A", 11)]
        r = sp.compare(TERMS, events, 2)
        self.assertEqual(r["sacrificed"], 10)
        self.assertEqual(r["delta"]["equity"], -10)
        self.assertIsNone(r["shadow"]["pf"])
        self.assertIsNone(r["shadow"]["expectancy"])
        self.assertEqual(r["shadow"]["fees"], 0)
        with self.assertRaisesRegex(ValueError, "settlement"):
            sp.compare(TERMS, [events[0], dict(events[1], fundingComplete=False)], 2)
        with self.assertRaisesRegex(ValueError, "destination"):
            sp.compare(TERMS, [events[0], entry(2, "B", unavailable=True)], 2)

    def test_short_funding_costs_and_marked_drawdown(self):
        rows = [
            entry(1, "Z", side="short", leverage=2, fee="0.001"),
            dict(kind="mark", at=2, receipt="Z", symbol="Z", mark=11, fundingComplete=True),
            dict(kind="funding", at=3, receipt="Z", symbol="Z", mark=10, rate="0.01"),
            close(4, "Z", 9, fee="0.001"),
        ]
        r = sp.compare(TERMS, rows, 4)
        self.assertEqual(r["original"], r["shadow"])
        a = r["original"]
        self.assertEqual(a["dd"], D("19.19"))
        self.assertEqual(a["fees"], D("0.361"))
        self.assertEqual(a["funding"], D("1.9"))
        self.assertEqual(a["equity"], D("120.539"))
        self.assertEqual(a["margin"], 0)
        self.assertEqual(sp.compare(TERMS, rows, 2)["original"]["equity"], D("80.81"))
        with self.assertRaisesRegex(ValueError, "open mark"):
            sp.compare(TERMS, rows[:2], 33)

    def test_duplicates_order_and_no_future_leak(self):
        rows = [entry(1, "X"), close(2, "X", 10)]
        expected = sp.compare(TERMS, rows, 2)
        self.assertEqual(expected, sp.compare(TERMS, [rows[0], *rows, entry(3, "future", True)], 2))
        for invalid in (
            [rows[0], dict(rows[0], price=11)],
            rows[::-1],
            [entry(1, "X", capacity=4)],
            [entry(1, "X", side="other")],
        ):
            with self.assertRaises(ValueError):
                sp.compare(TERMS, invalid, 2)

    def test_historical_p0_has_no_retroactive_veto_or_cross_variant_votes(self):
        events = []
        for i in range(32):
            key = str(i)
            events += [
                entry(2 * i + 1, key, True, strategy="novel", symbol="same", price="1", step="0.01"),
                close(2 * i + 2, key, "0.999", symbol="same"),
            ]
        events += [
            entry(65, "other", True, strategy="unrelated", symbol="same"),
            close(66, "other", 10, symbol="same"),
        ]
        r = sp.compare(TERMS, events, 66, policy=h.DEFAULT)
        self.assertEqual(r["original"]["trades"], 33)
        self.assertEqual(r["shadow"]["trades"], 32)
        self.assertEqual(r["first"]["at"], 63)
        self.assertEqual(r["first"]["strategy"], "novel")
        self.assertIsNone(sp.compare(TERMS, events, 62, policy=h.DEFAULT)["first"])

    def test_digest_bound_execution_tape_and_cost_timing(self):
        facts = dict(
            schema="shadow.destination.v1",
            scope="s",
            campaign="c",
            receipt="hash",
            strategy="novel",
            symbol="X",
            side="long",
            entryAt=2,
            exitAt=7,
            entry=10,
            exit=9,
            entryFeeRate=0,
            exitFeeRate=0,
            step=1,
            minQty=1,
            minValue=1,
            capacity=20,
            leverage=1,
            fundingComplete=True,
            received=8,
            evidence="fixture",
        )
        signal = dict(receipt="hash", strategy="novel", symbol="X", side="long", time=1, proposed=True)
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "tape.jsonl"
            file.write_text(json.dumps(facts))
            self.assertEqual(sp.destination_file(file, "s", "c", 7), {})
            with self.assertRaises(ValueError):
                sp.destination_file(file, "other", "c", 8)
            evidence = sp.destination_file(file, "s", "c", 8)
            events = sp.modeled_events(signal, evidence["hash"], 8)
            self.assertEqual(sp.compare(TERMS, events, 8)["delta"]["equity"], 10)
            with self.assertRaises(ValueError):
                sp.modeled_events(dict(signal, side="short"), facts, 8)
            file.write_text(json.dumps(dict(facts, received=6)))
            with self.assertRaises(ValueError):
                sp.destination_file(file, "s", "c", 8)

    def test_margins_minimums_and_concurrent_contracts(self):
        r = sp.compare(
            dict(TERMS, slots=2, fixed=60),
            [
                entry(1, "x"),
                entry(2, "y", symbol="x"),
                entry(3, "z"),
                close(4, "x", 10),
                entry(5, "q", minValue=61),
            ],
            5,
        )
        self.assertEqual(r["shadow"]["rejected"], dict(contract=1, margin=1, minimum=1))
        self.assertEqual(r["original"]["equity"], 100)
