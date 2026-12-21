"""Narrow, fail-closed Windows bindings, applied only to the copied sources."""
import json
from pathlib import Path


def change(path, old, new):
    body = path.read_text()
    if body.count(old) != 1:
        raise ValueError(f"Review Windows adapter for {path.name}: {old[:55]}")
    path.write_text(body.replace(old, new))


def adapt(stage, host):
    runtime = stage / "runtime"
    worker = runtime / "zustmme"
    syfra = runtime / "syfra"
    # Shared evidence must survive a release swap. Program Files is read-only.
    for module in ("health_capture", "observe"):
        change(syfra/f"execution/{module}.py", 'DIRECTORY = Path(__file__).resolve().parents[1] / ".state" / "strategy-observe"',
               ('import os\n' if module == "observe" else '') +
               'DIRECTORY = Path(os.environ.get("SYFRA_STATE", Path(__file__).resolve().parents[1] / ".state")) / "strategy-observe"')
    for module, lock, mode in (("health_service", 'path(key, "lock")', "w"),
                               ("system_context", 'folder / "sync.lock"', "a")):
        change(syfra/f"execution/{module}.py",
               f'    with os.fdopen(os.open({lock}, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "{mode}") as lock:',
               f'    from windows_private import open_lock\n    with os.fdopen(open_lock({lock}), "{mode}") as lock:')
    change(syfra/"execution/health_capture.py", "    if folder.resolve() != folder or folder.stat().st_mode & 0o077:",
           '''    from windows_private import private_acl
    private = private_acl(folder) if os.name == "nt" else not (folder.stat().st_mode & 0o077)
    if folder.resolve() != folder or not private:''')
    change(syfra/"execution/bingx_permissions.py", "    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)",
           '''    from windows_private import open_lock
    fd = open_lock(path)''')
    change(syfra/"execution/catalog.py","        os.replace(tmp, path)",
           '        from ops.state_io import replace_snapshot\n        replace_snapshot(tmp,path)\n        if os.name=="nt":\n            return')
    change(syfra/"execution/health_capture.py",'''    os.replace(tmp, dest)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)''','''    from ops.state_io import replace_snapshot
    replace_snapshot(tmp,dest)
    if os.name != "nt":
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)''')
    change(syfra/"execution/health_capture.py",'with tmp.open("rb") as file:', 'with tmp.open("r+b") as file:')
    change(syfra/"execution/venues.py",'''    key, secret = resolve_credentials(
        config.get("api_key_ref") or config.get("apiKeyRef"),
        config.get("secret_key_ref") or config.get("secretKeyRef"),
    )''','''    if venue == "bingx" and str(config.get("api_key_ref","")).startswith("SYFRA_BX"):
        from bingx_host import credentials
        key, secret = credentials(config)
    else:
        key, secret = resolve_credentials(
            config.get("api_key_ref") or config.get("apiKeyRef"),
            config.get("secret_key_ref") or config.get("secretKeyRef"),
        )''')
    change(syfra/"execution/factory_start.py", "def service_status(root=None, live=None, venue=None):",
           '''def service_status(root=None, live=None, venue=None):
    if os.name == "nt":
        from bingx_host import service_status as windows_status
        return windows_status(root,live,venue)''')
    for method in ("check_unit_scope", "start_scoped_unit"):
        definition = f"def {method}(root, live, venue=None):"
        change(syfra/"execution/service_scope.py",definition,definition+'''
    if sys.platform=="win32":
        from bingx_host import check_unit_scope as windows_check
        return windows_check(root,live,venue)''')
    change(syfra/"research/legacy_campaigns.py", '    with tempfile.NamedTemporaryFile(dir=dest.parent) as temp, source.open("rb") as src:',
           '    with tempfile.TemporaryDirectory(dir=dest.parent) as staging, open(Path(staging)/"copy","xb") as temp, source.open("rb") as src:')
    change(syfra/"research/legacy_campaigns.py", '            os.link(temp.name, dest)', '            temp.close()\n            os.link(temp.name, dest)')
    # Reuse the reviewed physical-core enumerator without importing old business logic.
    patch = (host/"tools/patches/factory-native.patch").read_text().split("--- a/factory/market.py")[0]
    cores = "\n".join(line[1:] for line in patch.splitlines() if line.startswith("+") and not line.startswith("+++"))
    code, _ = cores.split('    if os.name == "nt":')
    change(worker/"ops/cpu_list.py", "def physical_cpus():", code + '''
def physical_cpus():
    if os.name == "nt":
        return windows_cores()[:int(os.environ.get("SYFRA_FACTORY_WORKERS", "1"))]''')
    for name, count in (("ops/control_state.py", 1), ("factory/market.py", 1), ("monitor/paper.py", 2)):
        path = worker / name
        body = path.read_text()
        if body.count("os.replace(") != count:
            raise ValueError("Review atomic I/O: " + name)
        path.write_text("from ops.state_io import replace_snapshot\n" + body.replace("os.replace(", "replace_snapshot("))
    io = (host / "tools/patches/monitor-native-io.patch").read_text().split("+++ b/ops/state_io.py")[1]
    (worker / "ops/state_io.py").write_text("\n".join(line[1:] for line in io.splitlines() if line.startswith("+"))+"\n")
    change(worker/"factory/campaign.py", 'source="QuantInsight / AlgoMaker 0.0.219"',
           'source="QuantInsight / AlgoMaker " + __import__("importlib.metadata", fromlist=["version"]).version("mm-engine")')
    # Default dispatch hooks are captured at definition time. The Windows supervisor reconciles the same journal.
    change(worker/"ops/control.py", "def dispatch(root, verb, obj, *, manager=check_manager, ensure=ensure_unit):",
           '''def dispatch(root, verb, obj, *, manager=None, ensure=None):
    if manager is None or ensure is None:
        from lifecycle import manager_status, ensure_controller
        manager = lambda: manager_status(root)
        ensure = ensure_controller
        if verb in ("research", "period") or (verb == "command" and isinstance(obj, dict) and obj.get("action") == "start"):
            from paper_campaign import require_license
            try:
                require_license()
            except ValueError as error:
                return 409, {"error": str(error)}
        from bingx_host import campaign_allowed
        if isinstance(obj, dict) and not campaign_allowed(root,verb,obj):
            return 409, {"error":"Destino incompatível com a conta de campanha."}''')
    change(syfra/"research/controller.py", 'argv = [str(self.runtime / "ops/start-worker.sh"), command, str(self.root)]',
           '''script = "factory/prepare_research.py" if action == "prepare" else "native_entries.py"
            argv = [sys.executable, "-B", str(self.runtime / script)]''')
    # Compile in the same pinned venv as the SCM workers. Never launch the Linux shell on Windows.
    version = json.loads((host/"release.json").read_bytes())["engineVersion"]
    change(syfra/"research/backtest_leverage.py", 'engine="AlgoMaker 0.0.219"', f'engine="AlgoMaker {version}"')
    change(syfra/"research/leverage_worker.py", 'version("mm-engine") != "0.0.219"',
           f'version("mm-engine") != "{version}"')
    change(syfra/"research/controller.py",
           'from .scoped_control import worker_command\n                argv = worker_command(self.runtime, command, str(self.root))',
           'argv = [sys.executable, "-B", "-m", "research.worker", command, str(self.root)]')
    change(syfra/"research/controller.py", 'env=dict(os.environ, QUANTINSIGHT_ROOT=str(quantinsight_root())),',
           'env=dict(os.environ, QUANTINSIGHT_ROOT=str(quantinsight_root()), **(dict(\n'
           '                    PYTHONPATH=os.pathsep.join([str(self.runtime / "factory"), os.environ["PYTHONPATH"]])\n'
           '                ) if action == "prepare" else {})),')
    change(syfra/"research/account_runtime.py", '            try:\n                os.link(output.name, path)',
           '            output.close()\n            try:\n                os.link(output.name, path)')
    change(syfra/"research/account_runtime.py", '            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)',
           '            if os.name == "nt":\n                return\n            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)')
    change(syfra/"research/power.py", '        manager = Services(args.state_dir.resolve(), args.live_dir.resolve(), args.runtime.resolve(),\n                           paper_only=os.environ.get("SYFRA_CAMPAIGN_SCOPE") == "paper")',
           "        from lifecycle import power")
    change(syfra/"research/power.py", "body=perform(manager, command)", "body=power(args.state_dir.resolve(), command)")
    change(syfra/"research/power.py", "Confira o systemd e o runtime.", "Confira o SyfraSupervisor.")
    change(syfra/"research/official_motor.py", 'python.with_name("mm-engine")', 'python.with_name("mm-engine.exe")')
    change(syfra/"research/official_motor.py", 'os.killpg(proc.pid, signal.SIGKILL)', 'proc.kill()')
    change(syfra/"research/official_motor.py", 'with selectors.DefaultSelector() as poll:',
           'from pipe_poll import Reader\n        with Reader() as poll:')
    change(syfra/"research/official_motor.py", 'piece = os.read(self.process.stdout.fileno(), 65536)', 'piece = poll.piece')
    for name in ("research/official_motor.py", "research/service.py"):
        change(syfra/name, 'start_new_session=True,', 'creationflags=subprocess.CREATE_NO_WINDOW,')
    change(syfra/"research/interpreter.py", 'def interpret_with(settings, manifest, row, url, bearer):',
           'from agent import interpret_with\n\ndef linux_interpret_with(settings, manifest, row, url, bearer):')
    change(syfra/"research/agent_settings.py", 'def host_availability():',
           'def host_availability():\n    from agent import missing_component')
    change(syfra/"research/agent_settings.py", 'shutil.which(provider) is not None',
           'missing_component(provider) is None')
    change(syfra/"research/agent_settings.py", 'has_key or has_oauth or auth_file(provider).is_file()',
           '(Path(os.environ["SYFRA_HOME"])/"config"/(provider+".configured")).is_file()')
    # The SCM process reads the same committed requests. No detached terminal children or inherited Unix fds.
    change(syfra/"research/service.py", 'if record["status"] == "received" or (live_start and live_start[0] == "pending"):',
           'if os.name != "nt" and (record["status"] == "received" or (live_start and live_start[0] == "pending")):')
    change(syfra/"research/databank_factory.py", 'if state["status"] in ("queued", "running"):\n        with path',
           'if os.name != "nt" and state["status"] in ("queued", "running"):\n        with path')
    change(syfra/"research/databank_factory.py", '            _save(path, state)\n            try:\n                subprocess.Popen(',
           '            _save(path, state)\n            if os.name == "nt":\n                return state\n            try:\n                subprocess.Popen(')
    change(syfra/"research/databank_factory.py", '    pending.replace(path)',
           '    from ops.state_io import replace_snapshot\n    replace_snapshot(pending, path)')
    change(syfra/"research/alg_contract.py", '    with tempfile.NamedTemporaryFile(dir=path.parent) as temp:',
           '    with tempfile.TemporaryDirectory(dir=path.parent) as staging, open(Path(staging)/"publish", "xb") as temp:')
    change(syfra/"research/alg_contract.py", '        os.fsync(temp.fileno())', '        os.fsync(temp.fileno())\n        temp.close()')
    change(syfra/"research/alg_factory.py", '    with ProcessPoolExecutor(max_workers=policy["workers"]) as workers:',
           '''    if policy["workers"] > int(os.environ["SYFRA_FACTORY_WORKERS"]):
        raise ValueError("A revisão pede mais workers do que a instalação permite.")
    with ProcessPoolExecutor(max_workers=policy["workers"]) as workers:''')
    change(syfra/"diagnostics/collect.py", 'from diagnostics.system_journal import system_journal',
           'from windows_journal import system_journal')
