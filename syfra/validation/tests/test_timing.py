import json
import unittest

from validation.tests.test_core import example
from validation.timing import as_known, consume, summarize, Unsupported


class Timing(unittest.TestCase):
    def test_checkpoint_matches_incremental_and_excludes_future(self):
        rows = example("clock")["candidate"]["clock"]["data"]
        rows.append(dict(rows[0], available=30, revision=2, value=99))
        batch = as_known(rows, 21, 10, 1)
        state = None
        for row in rows:
            state = json.loads(json.dumps(consume([row], 21, 10, 1, state)))
        self.assertEqual(batch, summarize(state, 21, 10))
        self.assertEqual(batch, as_known(rows[:2], 21, 10, 1))
        with self.assertRaises(Unsupported):
            consume([], 30, 10, 1, state)

    def test_missing_is_not_zero_and_revision_is_causal(self):
        rows = example("clock")["candidate"]["clock"]["data"]
        rows[0]["value"] = None
        missing = as_known(rows, 21, 10, 1, warmup=3)
        self.assertEqual(missing["issues"], ["missing", "warmup"])
        rows[0]["value"] = 0
        known = as_known(rows, 21, 10, 1)
        self.assertNotEqual(known["vintage"], missing["vintage"])
        rows.append(dict(rows[0], revision=2, available=23, value=3))
        self.assertEqual(as_known(rows, 21, 10, 1), known)
        self.assertNotEqual(as_known(rows, 23, 10, 1)["vintage"], known["vintage"])
