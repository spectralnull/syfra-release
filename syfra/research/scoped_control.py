"""Run the installed AlgoMaker controller with the Factory's per-campaign CPU budget."""

import argparse
import json
import os
import sys
from pathlib import Path

from .alg_runtime import quantinsight_root
from . import leverage_worker


def worker_command(runtime, *args):
    return ["/bin/bash", str(Path(__file__).with_name("start_worker.sh")), str(runtime), *args]


def scoped_unit_command(args, runtime, cpus):
    """Adapt only the installed controller's transient unit launch, preserving its unit ID and locks."""
    if not args or args[0] != "systemd-run" or "--" not in args:
        return args
    boundary = args.index("--") + 1
    command = args[boundary:]
    control = str(runtime / "ops" / "control.py")
    worker = str(runtime / "ops" / "start-worker.sh")
    if control in command and command[-1] == "supervise":
        # A transient supervisor must use this same adapter on restarts and resumes.
        options = list(args[:boundary])
        options[options.index("--working-directory") + 1] = str(Path(__file__).resolve().parents[1])
        state = command[command.index("--state-dir") + 1]
        return [*options, sys.executable, "-B", "-m", "research.scoped_control",
                "--runtime", str(runtime), "--state-dir", state, "supervise"]
    if command[:2] == [worker, "factory"]:
        count = int(command[-1])
        # The legacy unit pins both pools to physical_cpus()[:count]. Give the kernel
        # every eligible core and bound each Factory independently by pool size + quota.
        affinity = "--property=CPUAffinity=" + " ".join(map(str, cpus()))
        options = [arg for arg in args[:boundary - 1] if not arg.startswith("--property=CPUAffinity=")]
        return [*options, affinity, f"--property=CPUQuota={100 * count}%", "--",
                *worker_command(runtime, *command[1:])]
    if command[:2] == [worker, "monitor"]:
        return [*args[:boundary], *worker_command(runtime, *command[1:])]
    return args


def protection_destination(root):
    from .account_runtime import RUNTIMES, base_root, isolated_path, live_key

    root = root.resolve()
    base = base_root(root)
    try:
        if root != base:
            target = live_key({"venue": root.parent.parent.name, "environment": root.parent.name,
                               "accountId": root.name})
            return target["venue"] == "bingx" and root == isolated_path(base, target)
        owner = json.loads((base / RUNTIMES / "legacy-owner.json").read_bytes())
        return live_key(owner)["venue"] == "bingx"
    except (OSError, ValueError, AttributeError):
        return False


def install_monitor_protection(control):
    """Keep native revisions and persistence while extending the BingX command contract."""
    from execution.monitor_methods import validate
    from execution.store import ExecutionError

    native_validate, native_dispatch = control.valid_monitor_execution, control.dispatch

    def extended(value):
        return isinstance(value, dict) and ("protection" in value or any(
            isinstance(value.get(k), dict) and value[k].get("mode") == "fok" for k in ("entry", "exit")))

    def valid_monitor_execution(value):
        if not extended(value):
            return native_validate(value)
        try:
            validate(value, venue="bingx")
        except ExecutionError:
            return False
        return True

    def dispatch(root, verb, obj, **kwargs):
        if verb == "command" and isinstance(obj, dict) and obj.get("action") == "configure-monitor":
            methods = obj.get("monitorExecution")
            if extended(methods):
                if "paperWalletId" in obj or not protection_destination(root):
                    return 409, {"error": "Proteção personalizada e FOK exigem uma campanha live BingX."}
        return native_dispatch(root, verb, obj, **kwargs)

    control.valid_monitor_execution = valid_monitor_execution
    control.dispatch = dispatch


def install_distance_inputs(control):
    """Resolve only Syfra's compact research commands before normal validation."""
    native_dispatch = control.dispatch

    def dispatch(root, verb, obj, **kwargs):
        if verb == "research" and isinstance(obj, dict) and "distanceReference" in obj:
            from .destination import expand_distance
            try:
                obj = expand_distance(root, obj)
            except (ValueError, TypeError, KeyError, AttributeError, OSError):
                return 409, {"error": "A captura de alavancagem não corresponde à pesquisa Bybit."}
        return native_dispatch(root, verb, obj, **kwargs)

    control.dispatch = dispatch


def install_stock_inputs(control):
    """Keep the native command size limit. Only local content-addressed selections can expand."""
    from . import stock_universe
    native = control.dispatch

    def dispatch(root, verb, obj, **kwargs):
        if verb == "research" and isinstance(obj, dict) and isinstance(obj.get("profile"), dict):
            if stock_universe.FIELD in obj["profile"]:
                try:
                    obj = stock_universe.expand(root, obj)
                except (OSError, ValueError, TypeError, KeyError, ImportError) as exc:
                    return 409, {"error": "Revalide os perpétuos de ações. " + str(exc)[:220]}
        code, result = native(root, verb, obj, **kwargs)
        if verb == "capabilities" and code == 200:
            stock_universe.publish(result)
        return code, result

    control.dispatch = dispatch


def load_control(runtime):
    """Share the same launch adapter with the terminal's service controls."""
    expected = (runtime / "ops/control.py").resolve()
    if not expected.is_file():
        raise ImportError("O controlador não está instalado no runtime selecionado.")
    # Direct terminal commands and supervisor restarts bypass Controller.
    # Native ensure_unit propagates this variable to Factory and Monitor.
    os.environ["QUANTINSIGHT_ROOT"] = str(quantinsight_root())
    sys.path.insert(0, str(runtime))
    leverage_worker.install_profile()
    from . import stock_worker
    stock_worker.install_profile()
    from ops import control
    if Path(control.__file__).resolve() != expected:
        raise ImportError("A origem do controlador diverge do runtime selecionado.")

    # A console may prepare several studies in one process. A second wrapper would
    # try to expand an already expanded receipt and reject the next campaign.
    if getattr(control, "syfra_scoped", False):
        return control
    # Keep upstream validation, optimistic revisions, process monitoring and unit
    # naming in one implementation. Its run() hook fronts the systemd commands.
    original_run = control.run

    def run(args, timeout=8):
        return original_run(scoped_unit_command(args, runtime, control.physical_cpus), timeout)

    control.run = run
    leverage_worker.install_control(control)
    install_distance_inputs(control)
    install_stock_inputs(control)
    if hasattr(control, "valid_monitor_execution"):
        install_monitor_protection(control)
    control.syfra_scoped = True
    return control


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--runtime", type=Path, required=True)
    options, rest = parser.parse_known_args()
    control = load_control(options.runtime.resolve())
    sys.argv[1:] = rest
    control.main()


if __name__ == "__main__":
    main()
