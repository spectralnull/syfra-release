"""Run the same deterministic Syfra fixtures against staged sources on both platforms."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"deployment/service"), str(ROOT/"engine"), str(ROOT/"runtime/syfra"), str(ROOT/"runtime/zustmme"),
                str(ROOT/"runtime/quantinsight/src")]
from windows_locks import install
install()

SUITES = ("strategy_health", "shadow_portfolio", "replay", "net_paper", "entry_window",
          "bybit_manual_chase", "bingx_sweep_transport", "observe", "capital", "venues", "allocation", "account_monitors",
          "bingx_monitor_protection","bingx_sweep_flow","bingx_recovery","monitor_methods", "notifications",
          "engine.EngineTest.test_income_quota_keeps_live_fills_and_external_target_then_recovers_once",
          "engine.EngineTest.test_income_quota_does_not_expire_another_contract_or_replay_late_signals",
          "engine.EngineTest.test_income_quota_allows_timed_reduction_but_missing_fills_still_block",
          # Factory/Paper parity also needs the Linux Factory venv and its test fixtures.
          # Run it separately on Linux with the configured motor_python().
          "roi_protection.Live", "roi_protection.Transport.test_reductions")


def offline(event, args):
    if event in ("socket.connect","socket.getaddrinfo","socket.sendto","subprocess.Popen","os.system"):
        raise PermissionError("Offline test only")


def check_shared_state():
    import quantinsight
    from execution import health_service, health_capture, observe, system_context
    from unittest.mock import patch
    from windows_private import open_lock

    source = ROOT / "runtime/quantinsight/src"
    if quantinsight.__edition__ != "lite" or not Path(quantinsight.__file__).is_relative_to(source):
        raise RuntimeError("Expected bundled QuantInsight Lite")
    state = Path(os.environ["SYFRA_STATE"])
    expected = state / "strategy-observe"
    if observe.DIRECTORY != expected or health_capture.DIRECTORY != expected:
        raise RuntimeError("Evidence must use the configured state directory")
    with patch("windows_private.open_lock", wraps=open_lock) as opened:
        for create in (lambda: health_service.exclusive("a"*64),
                       lambda: system_context.writer(state, "fixture")):
            with create():
                try:
                    with create():
                        raise RuntimeError("Duplicate writer")
                except BlockingIOError:
                    pass
            with create():
                pass
        if opened.call_count != 6:
            raise RuntimeError("Lock adapter was bypassed")
    print("PASS: bundled Lite, shared observation directory, lock contention and recovery")


def main():
    sys.addaudithook(offline)
    with tempfile.TemporaryDirectory(prefix="syfra-contracts-") as tmp:
        previous = Path.cwd()
        os.chdir(tmp)
        try:
            os.environ.update(HOME=tmp, USERPROFILE=tmp, SYFRA_HOME=tmp, MM_DATA_HOME=tmp, SYFRA_STATE=tmp)
            os.environ.pop("SYFRA_TEST_PAPER_RUNTIME",None)
            os.environ["QUANTINSIGHT_ROOT"] = str(ROOT/"runtime/quantinsight")
            check_shared_state()
            names = ["execution.tests.test_"+name for name in SUITES]
            suite = unittest.defaultTestLoader.loadTestsFromNames(names)
            result = unittest.TextTestRunner().run(suite)
            if not result.wasSuccessful() or result.skipped or result.testsRun < len(names):
                raise RuntimeError("Shared simulated contract checks failed or incomplete")
            print("PASS:", result.testsRun, "offline contracts", *SUITES)
        finally:
            os.chdir(previous)


if __name__ == "__main__":
    main()
