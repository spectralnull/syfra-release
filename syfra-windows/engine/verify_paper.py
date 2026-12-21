"""Run shared admission and simulated Paper order regressions without external services."""
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from monitor_control import load_runtime


def main():
    runtime = HERE.parent / "runtime"
    load_runtime(runtime)
    sys.path.insert(0, str(runtime / "zustmme" / "monitor"))

    def local_only(event, _):
        if event in ("socket.connect", "socket.getaddrinfo", "subprocess.Popen"):
            raise PermissionError("A prova do Paper usa somente fixtures locais.")
    sys.addaudithook(local_only)
    suite = unittest.defaultTestLoader.loadTestsFromNames(("test_paper_orders", "test_live_signals"))
    return int(not unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful())


if __name__ == "__main__":
    raise SystemExit(main())
