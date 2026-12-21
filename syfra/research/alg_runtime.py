"""Resolve the same verified worker tree that is delivered with Syfra."""

import os
from pathlib import Path
import sys

WORKER = Path(
    os.getenv("SYFRA_STRATEGY_RUNTIME_DIR") or Path(__file__).resolve().parents[2] / "zustmme"
).resolve()


def quantinsight_root():
    return Path(os.getenv("QUANTINSIGHT_ROOT") or Path(__file__).resolve().parents[2] / "quantinsight-lite").resolve()


def link_quantinsight():
    source = str(quantinsight_root() / "src")
    if not sys.path or sys.path[0] != source:
        if source in sys.path:
            sys.path.remove(source)
        sys.path.insert(0, source)


def link():
    link_quantinsight()
    for sub in ("", "factory", "monitor"):
        path = str(WORKER / sub)
        if path not in sys.path:
            sys.path.append(path)
