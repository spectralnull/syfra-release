"""Report changes to launchd error logs without exporting unfiltered stderr."""
from .launch import HOME
import hashlib


def collect(j, root, live, runtime):
    from diagnostics.system_journal import unit_sources
    units = unit_sources(root, live, runtime)
    units.update({"syfra-execution.service":"Execution", "syfra-execution-bybit.service":"Execution",
                  "syfra-bingx-catalog.timer":"Catalog"})
    for name, source in units.items():
        path = HOME / "logs" / (name + ".log")
        try:
            stat = path.stat()
            if stat.st_size == 0:
                continue
            stamp = stat.st_mtime_ns // 1000000
            ident = hashlib.sha256(f"{name}:{stamp}:{stat.st_size}".encode()).hexdigest()
            if j.get("launchd/" + name) == ident:
                continue
            j.event(ident, stamp, source, "warning", "service_journal",
                    "O serviço gravou um diagnóstico local. Consulte logs/" + name + ".log.")
            j.set("launchd/" + name, ident)
        except FileNotFoundError:
            continue
        except OSError:
            j.unavailable.add("launchd")
