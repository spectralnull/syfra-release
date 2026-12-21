"""Check which campaign and ledger the installed user service will open before starting it."""

import json
import subprocess
import sys
from pathlib import Path

from .store import ExecutionError, matches_registration


PROJECT = Path(__file__).resolve().parents[1]
UNIT = "syfra-execution.service"
PATH_KEYS = {"SYFRA_STRATEGY_STATE_DIR", "ZUSTMME_STATE_DIR", "SYFRA_EXECUTION_DIR"}
MISMATCH = "The installed syfra-execution.service uses a different checkout or state directory."

# Evaluated inside the user manager with the same path variables and EnvironmentFiles as
# run-worker.sh. The probe opens no ledger and returns only an exit code.
PATH_PROBE = """
import os, sys
from pathlib import Path
root = Path(os.getenv("SYFRA_STRATEGY_STATE_DIR") or os.getenv("ZUSTMME_STATE_DIR") or "../zustmme/.state")
live = Path(os.getenv("SYFRA_EXECUTION_DIR") or root / "live")
sys.exit(0 if (root.resolve(), live.resolve()) == tuple(map(Path, sys.argv[1:])) else 42)
"""


def service_venue(live, target):
    if target and target.get("venue") == "bybit":
        from .store import dedicated_account
        if dedicated_account(Path(live) / "accounts.json", target.get("accountId")):
            return "bybit"
    return None


def other_shared_account_active(db, configs, ident):
    for account in db.execute("SELECT id,venue,env FROM accounts WHERE id<>? AND mode IN ('live','draining')", (ident,)):
        config = configs.get(account["id"])
        if config is None:
            continue  # The worker cannot resume an account removed from its registry.
        if not (matches_registration(account, config) and config.get("_dedicatedBybit") and config["venue"] == "bybit"):
            return True
    return False


def unit_name(venue):
    if venue is None:
        return UNIT
    if venue == "bybit":
        return "syfra-execution-bybit.service"
    raise ExecutionError("Unknown execution worker.", 409)


def properties(venue=None):
    result = subprocess.run([
        "busctl", "--user", "--json=short", "get-property", "org.freedesktop.systemd1",
        "/org/freedesktop/systemd1/unit/" + unit_name(venue).replace("-", "_2d").replace(".", "_2e"), "org.freedesktop.systemd1.Service",
        "ExecStart", "Environment", "EnvironmentFiles", "UnsetEnvironment", "MainPID",
    ], check=True, capture_output=True, text=True, timeout=4)
    return [json.loads(line)["data"] for line in result.stdout.splitlines()]


def running_worker_scope(pid, root, live, venue=None):
    """True for this worker, False for another scope, None before exec or if unreadable."""
    proc = Path("/proc") / str(pid)
    try:
        argv = (proc / "cmdline").read_bytes().decode().rstrip("\0").split("\0")
        module = "execution.venue_worker" if venue else "execution.worker"
        if argv[2:4] != ["-m", module]:
            return None
        if (venue and argv[-2:] != ["--venue", venue]) or (not venue and argv[-1] != "run"):
            return None
        cwd = (proc / "cwd").resolve(strict=True)
        if cwd != PROJECT:
            return False
        paths = {"--state-dir": live, "--factory": root / "factory.json",
                 "--signals-db": root / "monitor" / "signals.sqlite3"}
        return all((cwd / argv[argv.index(flag) + 1]).resolve() == path.resolve()
                   for flag, path in paths.items())
    except (OSError, ValueError, IndexError):
        return None


def check_unit_scope(root, live, venue=None):
    root, live = root.resolve(), live.resolve()
    wrapper = str(PROJECT / "execution" / "run-worker.sh")
    try:
        commands, environment, files, unset, pid = properties(venue) if venue else properties()
        expected = [wrapper, venue] if venue else [wrapper]
        if len(commands) != 1 or commands[0][:2] != [wrapper, expected]:
            raise ExecutionError(MISMATCH, 409)
        if pid:
            match = running_worker_scope(pid, root, live, venue) if venue else running_worker_scope(pid, root, live)
            if match is None:
                raise ExecutionError("Waiting for the live execution worker process. Refresh and retry.", 503)
            if not match:
                raise ExecutionError(MISMATCH, 409)
            return
        # Let systemd itself apply its environment-file quoting, ordering and optional-file
        # semantics. Credentials are neither copied into command arguments nor printed.
        args = ["systemd-run", "--user", "--quiet", "--wait", "--collect", "--service-type=oneshot",
                "--working-directory=" + str(PROJECT)]
        args.extend("--setenv=" + item for item in environment if item.partition("=")[0] in PATH_KEYS)
        for path, optional in files:
            args.append("--property=EnvironmentFile=" + ("-" if optional else "") + path.replace("%", "%%"))
        args.extend("--property=UnsetEnvironment=" + item for item in unset if item.partition("=")[0] in PATH_KEYS)
        probe = subprocess.run([*args, sys.executable, "-I", "-B", "-c", PATH_PROBE, str(root), str(live)],
                               timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if probe.returncode == 42:
            raise ExecutionError(MISMATCH, 409)
        if probe.returncode:
            raise ValueError("scope check failed")
    except ExecutionError:
        raise
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError):
        raise ExecutionError("Could not verify the scope of the installed syfra-execution.service.", 503) from None


def start_scoped_unit(root, live, venue=None):
    check_unit_scope(root, live, venue)
    try:
        subprocess.run(["systemctl", "--user", "start", unit_name(venue)], check=True, timeout=8,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        raise ExecutionError("The user service manager did not confirm the live executor start.", 503) from None
