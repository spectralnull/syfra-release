"""The Linux user units and detached jobs owned by this Syfra installation."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import signal
import subprocess

from execution import service_scope
from .account_runtime import PAPER, UNASSIGNED, existing_scopes, held
from .journal import valid_id
from .scoped_control import load_control

PROJECT = Path(__file__).resolve().parents[1]
TIMER = "syfra-bingx-catalog.timer"
CATALOG = "syfra-bingx-catalog.service"
LOCKS = {"control": "control-supervisor.lock", "factory": "factory.lock", "monitor": "monitor/monitor.lock"}


class PowerError(Exception):
    """Only fixed, operator-facing messages may cross the bridge."""


@dataclass(frozen=True)
class Unit:
    role: str
    root: Path
    venue: str | None = None


def systemctl(*args, timeout=5):
    return subprocess.run(["systemctl", "--user", "--no-pager", *args], check=True,
                          timeout=timeout, text=True, capture_output=True, env={**os.environ, "LC_ALL": "C"}).stdout


def service_properties(name, *fields):
    key = name.replace("@", "_40").replace("-", "_2d").replace(".", "_2e")
    proc = subprocess.run(["busctl", "--user", "--json=short", "get-property",
                           "org.freedesktop.systemd1", "/org/freedesktop/systemd1/unit/" + key,
                           "org.freedesktop.systemd1.Service", *fields],
                          check=True, capture_output=True, text=True, timeout=4)
    return [json.loads(line)["data"] for line in proc.stdout.splitlines()]


def detached_job(pid, roots, runtime):
    # Only the two session leaders launched with start_new_session=True by Syfra.
    proc = Path("/proc") / str(pid)
    try:
        if (proc.stat().st_uid != os.geteuid() or os.getsid(pid) != pid or os.getpgid(pid) != pid
                or (proc / "cwd").resolve(strict=True) != PROJECT):
            return None
        args = (proc / "cmdline").read_bytes().decode().rstrip("\0").split("\0")
        if args[1:3] != ["-B", "-m"]:
            return None
        if (len(args) == 11 and args[3:5] == ["research.service", "--state-dir"]
                and Path(args[5]) in roots and args[6:8] == ["--runtime", str(runtime)]
                and args[8] in ("interpret", "start-live") and valid_id(args[9]) and args[10].isdigit()):
            return args[9]
        if len(args) == 6 and args[3] == "research.databank_factory" and args[5].isdigit():
            path = Path(args[4])
            if (path.suffix == ".json" and valid_id(path.stem) and
                    any(path.parent == root / "research/databank-tests" for root in roots)):
                return path.stem
    except (OSError, UnicodeError):
        return None
    return None


class Services:
    def __init__(self, base, live, runtime, paper_only=False):
        self.base, self.live, self.runtime = base, live, runtime
        self.control = load_control(runtime)
        self.roots = [root for owner, root in existing_scopes(base)
                      if not paper_only or owner in (PAPER, UNASSIGNED)]
        self.units = {self.name(root, role): Unit(role, root) for root in self.roots for role in LOCKS}
        if not paper_only:
            for venue in (None, "bybit"):
                self.units[service_scope.unit_name(venue)] = Unit("execution", live, venue)
            self.units[TIMER] = Unit("timer", live)
            self.units[CATALOG] = Unit("catalog", live)
            from execution.observe import DIRECTORY
            for marker in DIRECTORY.glob("*.enabled"):
                key = marker.stem
                if len(key) != 64 or any(c not in "0123456789abcdef" for c in key) or marker.is_symlink():
                    continue
                cfg = json.loads(marker.read_bytes())
                if Path(cfg["live"]) == live and Path(cfg["runtime"]) in self.roots:
                    self.units[f"syfra-observe@{key}.service"] = Unit("observe", marker)

    def name(self, root, role):
        return self.control.unit_name(root, role) + ".service"

    def policies(self):
        return {root: self.control.ControlGate(root).policy() for root in self.roots}

    def targets(self, selected, policies):
        # Let native supervisors reconcile the saved intent. Never send a campaign start/reset.
        wanted = set(selected)
        for root, policy in policies.items():
            supervisor = self.name(root, "control")
            if supervisor not in selected:
                # If a supervisor had failed, let its saved policy govern its remaining children too.
                if not policy.get("intent") or not any(self.name(root, role) in selected for role in ("monitor", "factory")):
                    continue
                wanted.add(supervisor)
            if policy.get("intent"):
                wanted.add(self.name(root, "monitor"))
            factory = self.name(root, "factory")
            if (policy.get("intent") == "start" and
                    not self.control.factory_ended(policy, self.control.read_json(root / "factory.json"))):
                wanted.add(factory)
            else:
                wanted.discard(factory)
        return wanted

    def running(self):
        if not self.units:
            raise PowerError("Nenhum serviço pertence a esta instalação.")
        rows = systemctl("list-units", "--plain", "--full", "--no-legend", "--all", *self.units)
        result = set()
        for line in rows.splitlines():
            if not line.strip():
                continue
            fields = line.split()
            if len(fields) < 4 or fields[0] not in self.units:
                raise PowerError("O gerenciador retornou um serviço inesperado.")
            if fields[2] not in ("inactive", "failed"):
                result.add(fields[0])
        return result

    def jobs(self):
        return {int(p.name): ident for p in Path("/proc").iterdir() if p.name.isdigit()
                and (ident := detached_job(int(p.name), self.roots, self.runtime))}

    def stop_jobs(self, jobs):
        for pid, ident in jobs.items():
            if detached_job(pid, self.roots, self.runtime) == ident:
                try:
                    os.killpg(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass

    def validate(self, names, running):
        for name, unit in self.units.items():
            if unit.role in LOCKS:
                lock = unit.root / LOCKS[unit.role]
            elif unit.role == "observe":
                lock = unit.root.with_suffix(".lock")
            elif unit.role == "execution":
                lock = self.live / ("worker-" + unit.venue + ".lock" if unit.venue else "worker.lock")
            else:
                continue
            if name not in running and held(lock):
                raise PowerError("Há um worker fora do gerenciador desta instalação. Confira os serviços locais.")
        for name in sorted(names):
            unit = self.units[name]
            if unit.role in LOCKS:
                if name not in running:
                    continue
                commands, = service_properties(name, "ExecStart")
                if len(commands) != 1:
                    raise PowerError("Não foi possível verificar a origem dos workers.")
                argv = commands[0][1]
                root = str(unit.root)
                if unit.role == "control":
                    valid = argv[1:] in (
                        ["-B", "-m", "research.scoped_control", "--runtime", str(self.runtime),
                         "--state-dir", root, "supervise"],
                        ["-B", str(self.runtime / "ops/control.py"), "--state-dir", root, "supervise"])
                    if "-m" in argv:
                        working, = service_properties(name, "WorkingDirectory")
                        valid = valid and working == str(PROJECT)
                else:
                    from .scoped_control import worker_command
                    expected = worker_command(self.runtime, unit.role, root)
                    valid = (argv[:3] == [str(self.runtime / "ops/start-worker.sh"), unit.role, root]
                             or argv[:len(expected)] == expected)
                if not valid:
                    raise PowerError("Um worker pertence a outra instalação. Nenhum comando enviado.")
            elif unit.role == "observe":
                systemctl("show", name, "--property=LoadState")
                cwd, commands = service_properties(name, "WorkingDirectory", "ExecStart")
                if (cwd != str(PROJECT) or len(commands) != 1 or commands[0][1] !=
                        ["/usr/bin/python3", "-B", "-m", "execution.observe", "--binding", unit.root.stem, "--service"]):
                    raise PowerError("Observador de outra instalação.")
            elif unit.role == "execution":
                # Inactive installed units must be loaded before checking their effective path variables.
                systemctl("show", name, "--property=LoadState")
                service_scope.check_unit_scope(self.base, self.live, unit.venue)
        if {TIMER, CATALOG} & names:
            systemctl("show", CATALOG, "--property=LoadState")
            cwd, env, env_files, commands = service_properties(
                CATALOG, "WorkingDirectory", "Environment", "EnvironmentFiles", "ExecStart")
            paths = [x.partition("=")[2] for x in env if x.startswith("SYFRA_EXECUTION_DIR=")]
            if (cwd != str(PROJECT) or len(paths) != 1 or env_files or (PROJECT / paths[0]).resolve() != self.live
                    or len(commands) != 1 or commands[0][1][1:] !=
                    ["-B", "-m", "execution.catalog", "--state-dir", "${SYFRA_EXECUTION_DIR}", "sync-due"]):
                raise PowerError("O catálogo não corresponde a esta instalação do Syfra.")

    def stop(self, names):
        if names:
            systemctl("stop", *sorted(names), timeout=100)

    def start(self, name):
        unit = self.units[name]
        if unit.role in LOCKS:
            self.control.ensure_unit(unit.root, unit.role)
        elif unit.role == "execution":
            service_scope.start_scoped_unit(self.base, self.live, unit.venue)
        else:
            systemctl("start", name, timeout=15)

    def ready(self, names):
        for name in names:
            unit = self.units[name]
            if unit.role in LOCKS and not held(unit.root / LOCKS[unit.role]):
                return False
            if unit.role == "observe" and not held(unit.root.with_suffix(".lock")):
                return False
            if unit.role == "execution":
                lock = "worker-" + unit.venue + ".lock" if unit.venue else "worker.lock"
                if not held(self.live / lock):
                    return False
        return True
