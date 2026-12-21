"""Exercise Monitor order methods for both venues with fake transports and temporary ledgers."""
import argparse
import json
import os
from pathlib import Path
import sys
import unittest

from prepare_execution import PATCHES, digest


SUITES = (
    "execution.tests.test_monitor_methods", "execution.tests.test_bingx_sweep_flow",
    "execution.tests.test_bingx_sweep_transport", "execution.tests.test_sweep_bracket",
    "execution.tests.test_signal_outcomes",
)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, required=True, help="Diretório criado por prepare_execution.py")
    source = cli.parse_args().source.resolve(strict=True)
    meta = json.loads((PATCHES / "execution.json").read_text(encoding="utf-8"))
    for name, expected in meta["outputsSha256"].items():
        if digest((source / name).read_bytes()) != expected:
            raise ValueError(f"Fonte preparada diverge do manifesto: {name}")
    if os.name == "nt":
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
        import windows_locks
        windows_locks.install()
    sys.path.insert(0, str(source))
    def isolated(event, _args):
        if event in ("socket.connect", "socket.getaddrinfo", "subprocess.Popen"):
            raise PermissionError(f"Operação externa proibida nesta prova: {event}")
    sys.addaudithook(isolated)
    suite = unittest.defaultTestLoader.loadTestsFromNames(SUITES)
    result = unittest.TextTestRunner().run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
