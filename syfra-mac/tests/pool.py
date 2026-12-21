"""Run with the release's Python. No data retrieval, accounts or worker services."""
from pathlib import Path
import os
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parents[1]
sys.path.append(str(HERE))
from tools.install import unpack


def child():
    import campaign
    import paper_replay
    import quantinsight
    import research_profile
    import roi_replay
    from research import sweep_factory
    from importlib.metadata import version
    return (campaign.syfra_sweep_source == sweep_factory.SOURCE, research_profile.syfra_stocks,
            campaign.syfra_stocks, paper_replay.simulate_paper.__qualname__, roi_replay.replay.__qualname__,
            quantinsight.__edition__, version("mm-engine"))


class Adapters(unittest.TestCase):
    def test_spawn(self):
        from syfra_mac.pool import pool
        for variant, handler in [
            (dict(research_profile={}), "simulate_paper"),
            (dict(default_backtest_leverage=1), "install_nominal_replay"),
            (dict(research_profile={"backtestLeverage":{"mode":"fixed_leverage","multiplier":2}}), "install_factory"),
        ]:
            with self.subTest(handler=handler), tempfile.TemporaryDirectory() as tmp, pool(2,Path(tmp),variant) as workers:
                result = workers.submit(child).result(60)
                self.assertEqual(result[:3], (True,True,True))
                self.assertIn(handler,result[3])
                self.assertEqual(result[-2:], ("lite","0.0.223"))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="test syfra ") as tmp:
        root = Path(tmp).resolve()/"runtime"
        os.environ["HOME"] = tmp
        unpack(root)
        sys.path[:0] = [str(root/p) for p in ("quantinsight-lite/src","zustmme/factory","syfra","zustmme",".")]
        os.environ["QUANTINSIGHT_ROOT"] = str(root/"quantinsight-lite")
        os.environ["SYFRA_STRATEGY_RUNTIME_DIR"] = str(root/"zustmme")
        unittest.main(verbosity=2)
