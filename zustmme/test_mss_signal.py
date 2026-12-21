from random import Random
import unittest

from mm_engine.strategy.evaluator import evaluate_strategy

import mss_signal as mss


FIRST = 1735689600000


def rows(count, seed=111):
    sequence, previous = Random(seed), 100.0
    history = []
    for index in range(count):
        close = max(15.0, previous + sequence.gauss(0, 2))
        history.append(list(map(str, (FIRST + index * mss.STEP_MS, previous, max(previous, close) + 0.1,
                                      min(previous, close) - 0.1, close, 10, 1000))))
        previous = close
    return history


class MssSignalTest(unittest.TestCase):
    def test_balanced_flags_are_exactly_the_native_ast_and_ignore_bos(self):
        data = rows(800)
        end = FIRST + len(data) * mss.STEP_MS
        frame = mss.candle_frame(data, FIRST, end, end)
        strategy = mss.native_strategy("BTCUSDT", 8)
        values = mss.evaluate(strategy, frame)
        native = evaluate_strategy(strategy, frame)
        self.assertEqual(values.index[values.direction.eq(1)].tolist(), [98, 221, 274, 341, 365, 461, 553, 646])
        self.assertIn(586, values.index[values.direction.eq(-1)])
        self.assertEqual(native["entry_long"].tolist(), values.direction.eq(1).tolist())
        self.assertEqual(native["entry_short"].tolist(), values.direction.eq(-1).tolist())
        bos = values.bullish_bos.eq(1) | values.bearish_bos.eq(1)
        self.assertTrue(bos.any())
        self.assertTrue(values.loc[bos, "direction"].eq(0).all())
        self.assertEqual(values.loc[647, "structure_dir"], 1)
        self.assertEqual(values.loc[647, "direction"], 0)

        partial = frame.iloc[:647].copy()
        partial.loc[646, "closed"] = False
        value = mss.evaluate(strategy, partial).iloc[-1]
        self.assertEqual((value.valid, value.direction), (0, 0))

    def test_candle_gap_and_open_terminal_bar_raise_instead_of_a_signal(self):
        data = rows(5)
        end = FIRST + len(data) * mss.STEP_MS
        with self.assertRaisesRegex(ValueError, "incomplete_contiguous"):
            mss.candle_frame(data[:2] + data[3:], FIRST, end, end)
        with self.assertRaisesRegex(ValueError, "candle_still_open"):
            mss.candle_frame(data, FIRST, end, end - 1)
