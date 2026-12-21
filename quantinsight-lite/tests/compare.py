"""Compare the same deterministic worker inputs in independent Python processes."""
import argparse
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve()
LITE = HERE.parents[1]


def decisions(result):
    # The report creation time varies. Keep every observation, availability and execution clock.
    payload = result.to_dict()
    del payload["generated_at"]
    return payload


def snapshot(source, worker):
    def offline(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.bind", "subprocess.Popen", "os.system"}:
            raise PermissionError("offline comparison")

    sys.addaudithook(offline)
    sys.path[:0] = [str(source / "src"), str(worker), str(worker / "factory")]
    sys.path.extend(filter(None, os.environ.get("QI_EXTRA_PACKAGES", "").split(os.pathsep)))
    import quantinsight
    if Path(quantinsight.__file__).resolve().parents[2] != source:
        raise RuntimeError("QuantInsight origin mismatch")

    import numpy as np
    from mm_engine.strategy.evaluator import evaluate_strategy
    import mss_signal as mss
    import occ_signal as occ
    import prepare_research
    import sma_crossover as sma
    import strategy_rules
    from test_mss_signal import FIRST, rows
    from test_sma_crossover import fixture as sma_bars
    from test_strategy_rules import TestPolicy
    from quantinsight.structure_flow.common import wire
    from quantinsight.structure_flow.bybit_factory import screen_oos
    from quantinsight.strategies import build_builtin_strategy_registry

    example = runpy.run_path(str(source / "scripts/occ_ema_example.py"))
    request, bars = example["fixture"]()
    signals = build_builtin_strategy_registry().run(request, bars)
    _, events = occ.evaluate("BTCUSDT", 3, bars, 0)
    start = FIRST + 1000 * sma.STEP_MS
    frame = sma.candle_frame(sma_bars(np.r_[np.linspace(200, 100, 1150), np.linspace(100.2, 200, 150)]),
                             now_ms=FIRST + 1300 * sma.STEP_MS)
    mss_end = FIRST + 800 * mss.STEP_MS
    candles = mss.candle_frame(rows(800, seed=111), FIRST, mss_end, mss_end)
    values = mss.evaluate(mss.native_strategy("BTCUSDT", 8), candles)
    # Explicitly compose the OCC declaration and the worker's directional sweep gates.
    combined = strategy_rules.bind_entries(occ.native_strategy("BTCUSDT", 3))
    for side in strategy_rules.SIDES:
        column = strategy_rules.column(side)
        bars[column] = [int(i % 3 != 1) for i in range(len(bars))]
        bars[column + "_valid"] = [int(i >= 15) for i in range(len(bars))]
    flags = evaluate_strategy(combined, bars)
    sweeps = {}
    for minutes in (15, 120):
        end = 19 * minutes * 60000
        for side in ("long", "short", "both"):
            tape = TestPolicy().native_sweep("BTCUSDT", side, minutes)
            for delay in (120000, 120001):
                pair = strategy_rules.evaluate_pair(tape, end_ms=end, decision_ms=end+delay, close=100,
                                                    perspective="as_known", entry_window_seconds=120)
                sweeps[f"{minutes}.{side}.{delay}"] = wire(pair)
    return {
        "versions": {name: version(name) for name in ("mm-engine", "pandas", "numpy")},
        "rules": [sma.rule_hash(), mss.rule_hash(), occ.rule_hash(), prepare_research.replay_dependency_digest()],
        "occ": decisions(signals), "occ_native": events,
        "occ_sweep": {key: flags[key].tolist() for key in ("entry_long", "entry_short")},
        "sma": sma.evaluate("BTCUSDT", frame, start),
        "sma_ledger": decisions(sma.backtest("BTCUSDT", frame, start, {"force_close_last": False})),
        "mss": values.astype(object).where(values.notna(), None).to_dict("records"),
        "sweeps": sweeps,
        "oos": [screen_oos([gain, -10], [1000, low], complete=complete)
                for gain, low, complete in [(13, 800, True), (14, 800, True), (14, 799, True), (14, 800, False)]],
    }


def measure(source, worker):
    with TemporaryDirectory() as temp:
        env = dict(PATH=os.defpath, HOME=temp, TMPDIR=temp, MM_DATA_HOME=temp, QUANTINSIGHT_ROOT=str(source),
                   QI_EXTRA_PACKAGES=os.environ.get("QI_EXTRA_PACKAGES", ""), OPENBLAS_NUM_THREADS="1",
                   OMP_NUM_THREADS="1", LANG="C.UTF-8")
        return json.loads(subprocess.check_output(
            [sys.executable, "-I", "-B", HERE, source, worker, "--snapshot"], cwd=temp, env=env, timeout=90))


def compare(left, right, path=""):
    if type(left) is not type(right):
        raise SystemExit(f"Type mismatch at {path}")
    if isinstance(left, dict):
        if left.keys() != right.keys():
            raise SystemExit(f"Fields differ at {path} {left.keys() ^ right.keys()}")
        for key in left:
            compare(left[key], right[key], f"{path}.{key}")
    elif isinstance(left, list):
        if len(left) != len(right):
            raise SystemExit(f"Length mismatch at {path}")
        for index, (a, b) in enumerate(zip(left, right)):
            compare(a, b, f"{path}[{index}]")
    elif left != right:
        raise SystemExit(f"First difference at {path} {left!r} != {right!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("worker", type=Path)
    parser.add_argument("--snapshot", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    reference, worker = args.reference.resolve(), args.worker.resolve()
    if args.snapshot:
        print(json.dumps(snapshot(reference, worker), allow_nan=False))
        return
    if reference == LITE:
        parser.error("Use a distinct reference checkout")
    for script in ("occ_ema_example.py", "bybit_algomaker_history.py"):
        if (reference / "scripts" / script).read_bytes() != (LITE / "scripts" / script).read_bytes():
            raise SystemExit(f"Review changed script {script}")
    baseline, candidate = measure(reference, worker), measure(LITE, worker)
    compare(baseline, candidate)
    for key, value in candidate.items():
        data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        print(key, sha256(data).hexdigest())


if __name__ == "__main__":
    main()
