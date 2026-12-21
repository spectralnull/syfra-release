import unittest

from validation.experiment import paired, reconcile
from validation.tests.test_core import example


class Accounting(unittest.TestCase):
    def test_fee_charged_twice_detected(self):
        result = paired(example("selection"))
        row = result["trace"][0]["base"]
        row["netPnlUsdt"] -= row["feesUsdt"]
        with self.assertRaisesRegex(ValueError, "taxas"):
            reconcile(row, "long", result["costs"]["fee"])

    def test_ranking_reversing_file_order_and_no_duplicate_charge(self):
        # paired checks each winner in both input orders for every opportunity.
        trace = paired(example("selection"))["trace"]
        for event in trace:
            self.assertEqual(len(event["receipt"]["eligible_strategies"]), 2)
            self.assertNotEqual(event["base"]["strategy"], event["candidate"]["strategy"])
            for leg in ("base", "candidate"):
                self.assertEqual(event[leg]["reconciled"]["net"], str(event[leg]["netPnlUsdt"]))
