"""Callback and WAL microbenchmark. All destinations and input data are synthetic."""

import json
from pathlib import Path
import tempfile
from time import perf_counter_ns, process_time_ns, sleep
import tracemalloc

from execution import health_capture as capture, observe
from execution.tests.test_health_study import opportunity, settings
from execution.tests.test_replay import T, receipt


def trial(mode, count=500, memory=False):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        account = dict(
            venue="bingx",
            env="vst",
            id="a",
            uid="fiction",
            boundary=0,
            campaign="sample",
            policy=json.dumps(settings()),
        )
        dest = opportunity()["book"]
        dest.update(
            asks=[[str(100 + i / 100), "1.25"] for i in range(50)],
            bids=[[str(99 - i / 100), "1.25"] for i in range(50)],
        )
        key = observe.binding(root, account)
        sink = capture.Capture(root, key, directory=root, capacity=1024)

        def before(db, account, seq, event):
            return seq

        @capture.traced
        def callback(db, account, seq, event):
            capture.stage("winner", strategy="BTCUSDT:t8", hold=8)
            capture.stage("conditions", **conditions)
            capture.stage("attempt", attempt=1, symbol="BTC-USDT")
            capture.books(1, None, dest)
            capture.stage("check", atDecision=T + 100)
            capture.stage("terms", limit="100.10", requested="1", depth="2", executable="1")
            capture.stage("refusal", reason="depth")
            return seq

        conditions = opportunity()["conditions"]
        signal = receipt(T, "long", 8)
        call = before if mode == "baseline" else callback
        if memory:
            tracemalloc.start()
        if mode in ("capture", "burst"):
            sink.thread.start()
            capture.STREAM = sink
        elapsed = []
        start = process_time_ns()
        try:
            for i in range(count):
                if mode == "capture" and i % 25 == 0:
                    deadline = perf_counter_ns() + 5_000_000_000
                    while sink.queue.qsize() > 128 and perf_counter_ns() < deadline:
                        sleep(0.002)
                signal["entry_receipt_id"] = str(i)
                tick = perf_counter_ns()
                call(None, account, i, signal)
                elapsed.append((perf_counter_ns() - tick) / 1000)
        finally:
            if capture.STREAM:
                capture.STREAM = None
                sink.close()
        cpu = (process_time_ns() - start) / 1e6
        peak = tracemalloc.get_traced_memory()[1] if memory else None
        if memory:
            tracemalloc.stop()
        elapsed.sort()
        return dict(
            mode=mode,
            receipts=count,
            p50us=elapsed[count // 2],
            p95us=elapsed[int(0.95 * count)],
            cpuMs=round(cpu, 2),
            tracedPeak=peak,
            stored=sink.stored,
            lost=sink.dropped,
            disk=sum(p.stat().st_size for p in root.iterdir()),
            errors=sink.errors,
        )


if __name__ == "__main__":
    for mode in ("baseline", "disabled", "capture", "burst"):
        print(json.dumps(trial(mode)))
    print(json.dumps(trial("capture", 250, True)))
