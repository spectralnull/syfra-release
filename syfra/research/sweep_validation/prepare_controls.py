"""Optional concurrent cache preparation, independent of training and admission."""

import os
import time

from research.sweep_validation.control import (
    HERE,
    OUT,
    digest,
    fingerprint,
    instruments,
    process,
)

if __name__ == "__main__":
    os.nice(14)
    remaining = set(instruments())
    tag = fingerprint() + digest(HERE / "control.py")
    while remaining:
        ready = [s for s in sorted(remaining) if (OUT / "signals" / (s + ".json.gz")).exists()]
        if not ready:
            if (OUT / "signals-ended").exists():
                break
            time.sleep(5)
            continue
        for sym in ready:
            for n in (1, 2):
                process((sym, n, 100, tag + digest(OUT / "signals" / (sym + ".json.gz"))))
            remaining.remove(sym)
            if len(remaining) % 10 == 0:
                print("remaining", len(remaining), flush=True)
