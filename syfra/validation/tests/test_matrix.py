import unittest

from validation.core import plan
from validation.matrix import CASES, declaration, evaluate
from validation.sources import registry
from validation.tests.test_core import info, specs


class Acceptance(unittest.TestCase):
    def test_every_case_reachable_and_requires_actual_success(self):
        components = registry()
        self.assertEqual(len(CASES), 23)
        for case in CASES:
            with self.subTest(regression=case.detects):
                doc = plan(declaration([case.component]), components, info(components), specs())
                results = {k: dict(status="pass", data=dict(cases=v)) for k, v in case.tests.items()}
                self.assertEqual(evaluate(case, doc, results)["status"], "pass")
                row = next(iter(results.values()))
                row["data"]["cases"] = ["wrong_test"]
                self.assertEqual(evaluate(case, doc, results)["status"], "pending")
                row["status"] = "fail"
                self.assertEqual(evaluate(case, doc, results)["status"], "fail")
