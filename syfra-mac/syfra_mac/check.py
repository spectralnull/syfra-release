"""Read-only installation checks. Never open the operator's state or initialize the exchange."""
from importlib.metadata import version
import json
from pathlib import Path
import os
import sys
import tempfile

from . import launch


def main():
    root = launch.ROOT
    paths = [root/"quantinsight-lite/src", launch.SYFRA, launch.WORKER, launch.WORKER/"factory"]
    sys.path[:0] = list(map(str, paths))
    os.environ.update(launch.environment("factory", launch.settings()["node"]))
    import quantinsight
    import quantinsight.structure_flow.bybit_factory
    from mm_engine.strategy.evaluator import compute_indicators
    from research.scoped_control import load_control
    from research import worker, stock_worker, sweep_factory
    from execution import worker as execution
    from execution import venue_worker
    import campaign
    if (quantinsight.__edition__ != "lite" or not Path(quantinsight.__file__).resolve().is_relative_to(paths[0])
            or not callable(compute_indicators) or not (launch.PYTHON.parent/"mm-engine").is_file()
            or version("mm-engine") != json.loads((root/"manifest.json").read_bytes())["engine"]["version"]):
        raise SystemExit("Motor ou QuantInsight Lite incompatível.")
    control = load_control(launch.WORKER)
    with tempfile.TemporaryDirectory() as temp:
        code, manifest = control.dispatch(Path(temp),"capabilities",None)
        if code != 200 or not manifest.get("registeredStrategies"):
            raise SystemExit("O controlador não publicou o catálogo.")
    print("Catálogo disponível. QuantInsight Lite e AlgoMaker",version("mm-engine"))


if __name__ == "__main__":
    main()
