"""Read warnings and errors from the current deployment's user units, with a durable cursor."""

import hashlib
import json
import subprocess
from pathlib import Path

from diagnostics.messages import public_reason


def unit_sources(root, live, runtime):
    default = root.resolve() == (runtime / ".state").resolve()
    if default and runtime.resolve() != (Path(__file__).resolve().parents[2] / "zustmme").resolve():
        # The controller uses the same unqualified names for other installations'
        # defaults. They cannot safely be attributed to this deployment.
        return {}
    suffix = "" if default else "-" + hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:12]
    units = {
        "zustmme-" + role + suffix + ".service": name
        for role, name in (("monitor", "Monitor"), ("factory", "Factory"), ("control", "Supervisor"))
    }
    if default and live.resolve() == (root / "live").resolve():
        units.update({"syfra-execution.service": "Execution", "syfra-bingx-catalog.service": "Catalog"})
    return units


def system_journal(j, root, live, runtime, run=subprocess.run):
    units = unit_sources(root, live, runtime)
    if not units:
        return
    cursor = j.get("systemd/cursor")
    args = [
        "journalctl",
        "--user",
        "--no-pager",
        "--quiet",
        "--output=json",
        "--priority=warning",
        "--output-fields=PRIORITY,MESSAGE,USER_UNIT,_SYSTEMD_USER_UNIT",
    ]
    args.extend("--user-unit=" + unit for unit in units)

    def query(after):
        # '+' reads forwards from the cursor, so a burst larger than the batch is picked up next cycle.
        tail = ["--after-cursor=" + after, "--lines=+100"] if after else ["--lines=100"]
        return run([*args, *tail], capture_output=True, timeout=3, check=False)

    try:
        result = query(cursor)
        if result.returncode and cursor:
            # A host journal can be vacuumed between launches.
            result = query(None)
        if result.returncode:
            j.unavailable.add("System journal")
            return
        for line in result.stdout.splitlines():
            entry = json.loads(line)
            timestamp = int(entry["__REALTIME_TIMESTAMP"]) // 1000
            ident = entry["__CURSOR"]
            source = units.get(entry.get("_SYSTEMD_USER_UNIT")) or units.get(entry.get("USER_UNIT"))
            if source and entry.get("PRIORITY") in ("0", "1", "2", "3", "4"):
                level = "warning" if entry["PRIORITY"] == "4" else "error"
                message = public_reason(
                    entry.get("MESSAGE"), "The worker emitted a " + level + " in the system journal."
                )
                j.event(ident, timestamp, source, level, "service_journal", message)
            j.set("systemd/cursor", ident)
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        j.unavailable.add("System journal")
