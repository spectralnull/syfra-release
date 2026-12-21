"""Entry point importable by multiprocessing spawn on Windows."""
import os
from pathlib import Path
import sys
import threading
from paper_campaign import require_license
from research import leverage_worker

# Native control_state and campaign bind normalize_profile by value.
leverage_worker.install_profile()
from ops.control_state import ControlGate


def watch_supervisor():
    # A synchronous read can block native DLL initialization on the same
    # Windows stdin pipe (NumPy). Poll without consuming or locking the pipe.
    if os.name == "nt":
        import ctypes
        import msvcrt
        import time
        from ctypes import wintypes
        peek = ctypes.WinDLL("kernel32", use_last_error=True).PeekNamedPipe
        peek.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                         ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        peek.restype = wintypes.BOOL
        handle = msvcrt.get_osfhandle(sys.stdin.fileno())
        count = wintypes.DWORD()
        while peek(handle, None, 0, None, ctypes.byref(count), None) and not count.value:
            time.sleep(.2)
    else:
        os.read(sys.stdin.fileno(), 1)


def main():
    from windows_job import own_process_tree, set_factory_affinity
    from ops.cpu_list import select_cpus
    own_process_tree()
    # The Python venv launcher may be a separate process. Closing the supervisor's
    # pipe stops the owner of the nested Job, including its spawned children.
    def stop_on_disconnect():
        try:
            watch_supervisor()
        finally:
            os._exit(0)
    threading.Thread(target=stop_on_disconnect, daemon=True).start()
    role = sys.argv[1]
    state = Path(os.environ["SYFRA_STATE"]).resolve()
    runtime = Path(os.environ["SYFRA_RUNTIME"]).resolve()
    if role == "execution":
        from windows_exchange import run
        raise SystemExit(run(state))
    from bingx_host import target_for, scope_key
    from research.account_runtime import base_root
    directory = Path(os.environ["SYFRA_WORKER_ROOT"]).resolve()
    scope = scope_key(target_for(directory))
    if base_root(directory) != state or scope != os.environ["SYFRA_CAMPAIGN_SCOPE"]:
        raise ValueError("Destination mismatch")
    state = directory
    if ":" in role:
        from jobs import run_job
        run_job(state,runtime,role)
        return
    policy = ControlGate(state).policy()
    if (policy.get("paperEntries", True) is not (scope=="paper") and (policy["lastCommand"] or {}).get("action") != "reset") or role not in {"factory","monitor"}:
        raise ValueError("Invalid destination or worker")
    require_license()
    sys.path.insert(0, str(runtime/role))
    if role == "factory":
        count = (policy.get("researchProfile") or {}).get("factoryCpuCores", 1)
        set_factory_affinity(select_cpus(count))
        from factory_pool import configure_factory
        from research import backtest_leverage
        profile = policy.get("researchProfile") or {}
        if backtest_leverage.snapshot(profile):
            from research.destination import frozen
            frozen(state, profile, policy["periodEnd"])
        campaign = configure_factory(state, profile)
        campaign.start_campaign(state, count)
    else:
        import paper
        leverage_worker.install_monitor(paper, state)
        sys.argv[1:] = ["--state-dir", str(state)]
        paper.main()


if __name__ == "__mp_main__" and sys.argv[1:2] == ["factory"]:
    require_license()
if __name__ == "__main__":
    main()
