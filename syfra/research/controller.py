"""Bridge to the local Factory and Monitor research controller."""

import json
import os
import subprocess
import sys
from pathlib import Path

from .alg_runtime import quantinsight_root


class Controller:
    def __init__(self, root, runtime):
        self.root, self.runtime = Path(root).resolve(), Path(runtime).resolve()

    def __call__(self, action, payload=None):
        if action in ("prepare", "grammar"):
            # Use precisely the Python/AlgoMaker/QuantInsight installation that mines this profile.
            command = "prepare-research" if action == "prepare" else "research-grammar"
            argv = [str(self.runtime / "ops/start-worker.sh"), command, str(self.root)]
            if action == "prepare" and any(field in (payload or {}).get("profile", {})
                                           for field in ("backtestLeverage", "stockUniverse")):
                from .scoped_control import worker_command
                argv = worker_command(self.runtime, command, str(self.root))
        elif action in ("research", "receipt", "capabilities", "status", "command"):
            argv = [
                sys.executable,
                "-B",
                "-m", "research.scoped_control", "--runtime", str(self.runtime),
                "--state-dir",
                str(self.root),
                action,
            ]
        else:
            raise ValueError("Operação fora do alcance de pesquisa.")
        if action == "research" and (payload or {}).get("profile", {}).get("exitPolicy"):
            from .destination import compact
            payload = compact(payload)
        if action == "research" and "stockUniverse" in (payload or {}).get("profile", {}):
            from . import stock_universe
            payload = stock_universe.compact(self.root, payload)
        try:
            child = subprocess.run(
                argv,
                env=dict(os.environ, QUANTINSIGHT_ROOT=str(quantinsight_root())),
                input=json.dumps(payload) if payload else "",
                text=True,
                capture_output=True,
                timeout=18,
                cwd=Path(__file__).resolve().parents[1],
                check=True,
            )
            reply = json.loads(child.stdout)
            if type(reply.get("status")) is int and isinstance(reply.get("body"), dict):
                if action == "capabilities" and reply["status"] == 200 and reply["body"].get("version") == 1:
                    from .omex_study import study_manifest
                    from .validation import V6_PRESET

                    manifest = study_manifest(reply["body"])
                    sweep = manifest.get("registeredStrategies", {}).get(V6_PRESET)
                    if sweep is not None:
                        sweep["signal"] = "Sweep V6-A · veto direcional em ticks · Bybit LAST 15m."
                    # The worker publishes its physical ceiling separately from the
                    # portable defaults. Keep explicit requests subject to validation.
                    rule = manifest["profileSchema"]["properties"].get("factoryCpuCores", {})
                    limit = rule.get("maximum")
                    if type(limit) is int and limit > 0:
                        for defaults in (manifest["defaults"], *manifest["presetDefaults"].values()):
                            count = defaults.get("factoryCpuCores")
                            if type(count) is int and count > limit:
                                defaults["factoryCpuCores"] = limit
                    return 200, manifest
                return reply["status"], reply["body"]
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        if action in ("prepare", "grammar"):
            return 503, {
                "error": "O runtime do Factory não conseguiu preparar a estratégia com AlgoMaker e QuantInsight."
            }
        return 503, {"error": "Controlador do Factory e Monitor indisponível ou incompatível com /pesquisa."}
