import unittest

from validation.checks import preservation
from validation.experiment import Unsupported
from validation.tests.test_core import example


class Observation(unittest.TestCase):
    def setUp(self):
        self.change = example("health")
        self.rows = self.change["observations"]

    def measure(self, rows):
        return preservation(dict(self.change, observations=rows), {"subjects": ["diagnostics"]})

    def test_sustained_frequency_and_no_false_performance_attribution(self):
        result = self.measure(self.rows)
        self.assertEqual(result["outcome"], "investigate")
        self.assertEqual(result["alerts"], [dict(layer="frequency", at=180, consecutive=2)])
        self.assertEqual(result["nextReview"], 300)
        self.assertEqual(result["covered"], 3)
        self.assertEqual(result["findings"][-1]["layers"], ["data"])

    def test_isolated_disturbances_coverage_and_persistence(self):
        row = self.rows[0]
        self.assertEqual(self.measure([row])["outcome"], "unobserved")
        self.assertEqual(self.measure([dict(row, auditor=False)])["outcome"], "investigate")
        stable = [dict(row, at=i * 60) for i in range(3)]
        self.assertEqual(self.measure(stable)["outcome"], "observed")
        for update, layer in ((dict(latency=10), "latency"), (dict(observedNet=0), "performance"),
                              (dict(actual=0), "execution"), (dict(data=False), "data")):
            series = stable + [dict(row, at=t, **update) for t in (180, 240)]
            self.assertEqual(self.measure(series[:-1])["outcome"], "watch")
            self.assertEqual(self.measure(series)["alerts"][0]["layer"], layer)
        self.assertEqual(self.measure([row, self.rows[2]])["alerts"][0]["layer"], "cadence")
        for bad in (dict(version="other"), dict(component="other"), dict(latency=-1)):
            with self.assertRaises(Unsupported):
                self.measure([dict(row, **bad)])
