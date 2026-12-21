"""User jobs. A loaded job from another build is never stopped or reused."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT.parent
HOME = Path.home() / "Library/Application Support/Syfra"
STATE = HOME / "state"
LIVE = STATE / "live"
WORKER = ROOT / "zustmme"
SYFRA = ROOT / "syfra"
PYTHON = RELEASE / "venv/bin/python3"
DOMAIN = f"gui/{os.getuid()}"
PREFIX = "com.spectralnull.syfra."
CTL = "/bin/launchctl"


def settings():
    return json.loads((RELEASE / "install.json").read_bytes())


def environment(role, node):
    paths = [ROOT / "quantinsight-lite/src"]
    if role in ("factory", "monitor"):
        paths.append(WORKER / role)
    paths.extend([SYFRA, WORKER, ROOT])
    return dict(
        HOME=str(Path.home()), LANG="en_US.UTF-8",
        PATH=os.pathsep.join(map(str, [PYTHON.parent, Path(node).parent, HOME / "bin",
                                        "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"])),
        PYTHONPATH=os.pathsep.join(map(str, paths)), PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1",
        SYFRA_STRATEGY_STATE_DIR=str(STATE), SYFRA_EXECUTION_DIR=str(LIVE),
        SYFRA_STRATEGY_RUNTIME_DIR=str(WORKER), SYFRA_EXECUTION_PYTHON=str(PYTHON),
        ALGOMAKER_PYTHON=str(PYTHON), QUANTINSIGHT_ROOT=str(ROOT / "quantinsight-lite"),
        QI_EXTRA_PACKAGES=str(RELEASE / "venv/lib/python3.11/site-packages"),
        XDG_CONFIG_HOME=str(HOME / "config"), XDG_STATE_HOME=str(HOME / "state"),
        SYFRA_RESEARCH_CODEX_HOME=str(HOME / "agents/codex"),
        SYFRA_RESEARCH_CLAUDE_HOME=str(HOME / "agents/claude"),
        OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", VECLIB_MAXIMUM_THREADS="1",
    )


def private(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or path.stat().st_uid != os.geteuid() or path.stat().st_mode & 0o077:
        raise RuntimeError(f"Diretório privado necessário em {path}.")
    return path


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def label(name):
    if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,130}", name):
        raise ValueError("Nome de serviço inválido.")
    return PREFIX + name.replace("@", ".")


def plist(name):
    return RELEASE / "jobs" / (label(name) + ".plist")


def specification(name, role, args):
    node = settings()["node"]
    argv = [node, ROOT / "server.mjs"] if role == "terminal" else [PYTHON, "-B", "-m", *args]
    spec = dict(Label=label(name), ProgramArguments=list(map(str, argv)), RunAtLoad=True,
                WorkingDirectory=str(SYFRA), EnvironmentVariables=environment(role, node),
                StandardErrorPath=str(HOME / "logs" / (name + ".log")),
                StandardOutPath="/dev/null", Umask=0o077, ExitTimeOut=35, ThrottleInterval=10)
    if role == "timer":
        spec["StartInterval"] = 60
    elif role != "catalog":
        spec["KeepAlive"] = {"SuccessfulExit": False}
    if role == "factory":
        spec["Nice"] = 5
    return spec


def run(*args, timeout=12):
    return subprocess.run([CTL, *args], capture_output=True, text=True, timeout=timeout, check=False,
                          env={"PATH":"/usr/bin:/bin", "LC_ALL":"C", "HOME":str(Path.home())})


def inspect(name):
    result = run("print", DOMAIN + "/" + label(name))
    if result.returncode:
        if "Could not find service" in result.stderr or result.returncode == 113:
            return None
        raise RuntimeError("O launchd não confirmou a sessão gráfica do usuário.")
    fields = {}
    for line in result.stdout.splitlines():
        key, _, value = line.strip().partition(" = ")
        fields.setdefault(key, value)
    expected = plist(name)
    if (fields.get("path") != str(expected) or not expected.is_file() or expected.is_symlink()
            or expected.stat().st_uid != os.getuid() or expected.stat().st_mode & 0o077):
        raise RuntimeError("Serviço de outra instalação. Confira a versão ativa do Syfra.")
    loaded = plistlib.loads(expected.read_bytes())
    if loaded.get("Label") != label(name) or loaded.get("WorkingDirectory") != str(SYFRA):
        raise RuntimeError("O serviço não corresponde a esta instalação.")
    return fields


def active(info):
    return bool(info and (info.get("pid", "").isdigit() or info.get("state") in
                          {"running", "spawn scheduled", "waiting for initial demand", "starting", "xpcproxy"}))


@contextmanager
def synchronized():
    with (private(HOME) / "launch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def unload(name):
    if inspect(name) is None:
        return
    result = run("bootout", DOMAIN + "/" + label(name), timeout=50)
    deadline = time.monotonic() + 40
    while inspect(name) is not None:
        if result.returncode or time.monotonic() > deadline:
            raise RuntimeError("O launchd não confirmou o término do serviço.")
        time.sleep(.15)


def stop(name):
    with synchronized():
        unload(name)


def start(name, role, args):
    with synchronized():
        private(RELEASE / "jobs")
        private(HOME / "logs")
        expected = specification(name, role, args)
        path = plist(name)
        info = inspect(name)
        if info is not None:
            if plistlib.loads(path.read_bytes()) != expected:
                if active(info):
                    raise RuntimeError("Há um serviço ativo com outra configuração.")
                unload(name)
            else:
                if active(info) or role == "timer":
                    return
                if run("kickstart", DOMAIN + "/" + label(name)).returncode:
                    raise RuntimeError("Falha ao retomar o serviço local.")
                return
        atomic(path, plistlib.dumps(expected))
        if run("bootstrap", DOMAIN, str(path)).returncode:
            raise RuntimeError("O launchd recusou o serviço. Verifique a sessão e os logs.")


def controller(root, role):
    from ops.control import unit_name, ControlGate, DEFAULT_PROFILE
    from ops.cpu_list import select_cpus
    from research.account_runtime import base_root
    root = Path(root).resolve()
    if base_root(root) != STATE or role not in ("control", "monitor", "factory"):
        raise RuntimeError("Diretório de campanha fora desta instalação.")
    args = ["research.scoped_control", "--runtime", WORKER, "--state-dir", root, "supervise"]
    if role != "control":
        args = ["research.worker", role, root]
        if role == "factory":
            count = (ControlGate(root).policy().get("researchProfile") or DEFAULT_PROFILE)["factoryCpuCores"]
            select_cpus(count)
            args.append(str(count))
    start(unit_name(root, role) + ".service", role, args)


def health(name):
    info = inspect(name)
    if info and not active(info) and info.get("last exit code", "0") not in ("0", "(never exited)"):
        return ["Falha no launchd. Consulte o log local."]
    return []


def physical_cpus():
    result = subprocess.run(["/usr/sbin/sysctl", "-n", "hw.physicalcpu"], capture_output=True,
                            text=True, timeout=3, check=True)
    count = int(result.stdout.strip())
    if count < 1:
        raise RuntimeError("Quantidade de núcleos físicos inválida.")
    return list(range(count))


def execution_spec(root, live, venue):
    from execution.service_scope import unit_name
    from execution.store import ExecutionError
    if Path(root).resolve() != STATE or Path(live).resolve() != LIVE:
        raise ExecutionError("Conta ou diretório de execução de outra instalação.", 409)
    args = ["execution.venue_worker" if venue else "execution.worker", "--state-dir", LIVE,
            "--signals-db", STATE / "monitor/signals.sqlite3", "--factory", STATE / "factory.json"]
    return unit_name(venue), "execution", args + (["--venue", "bybit"] if venue else ["run"])


def check_execution(root, live, venue=None):
    from execution.store import ExecutionError
    name, role, args = execution_spec(root, live, venue)
    try:
        if inspect(name) is not None and plistlib.loads(plist(name).read_bytes()) != specification(name, role, args):
            raise RuntimeError()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        raise ExecutionError("Não foi possível confirmar a instalação do executor.", 409) from None


def execution_status(root, live, venue):
    from execution.store import ExecutionError
    try:
        check_execution(root, live, venue)
        name = execution_spec(root, live, venue)[0]
        info = inspect(name)
        if active(info):
            return "active" if info.get("pid", "").isdigit() else "activating"
        return "inactive"
    except (OSError, ValueError, TypeError, ExecutionError, RuntimeError, subprocess.SubprocessError):
        return "unknown"


def start_execution(root, live, venue=None):
    from execution.store import ExecutionError
    check_execution(root, live, venue)
    try:
        start(*execution_spec(root, live, venue))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        raise ExecutionError("Falha ao iniciar o executor no launchd.", 503) from None


def panel():
    import http.client
    from contextlib import closing
    os.umask(0o077)
    for path in (HOME, STATE, LIVE):
        private(path)
    start("terminal", "terminal", [])
    for _ in range(100):
        try:
            with closing(http.client.HTTPConnection("127.0.0.1", 18474, timeout=.6)) as connection:
                connection.request("GET", "/_syfra/ready")
                with connection.getresponse() as response:
                    receipt = json.loads((STATE / "mac-session.json").read_bytes())
                    if (response.status == 200 and response.read(128).decode() == receipt["proof"]
                            and (inspect("terminal") or {}).get("pid") == str(receipt["pid"])):
                        print(json.dumps(receipt))
                        return
        except (OSError, KeyError, ValueError, http.client.HTTPException):
            pass
        time.sleep(.15)
    raise RuntimeError("O painel não respondeu. Confira a porta 18474 e logs/terminal.log.")


if __name__ == "__main__":
    panel()
