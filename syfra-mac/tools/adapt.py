"""Adapt only disposable, allow-listed build inputs. Upstream changes must match explicit anchors."""
import ast
from pathlib import Path


def replace(path, old, new):
    text = path.read_text()
    if text.count(old) != 1:
        raise ValueError(f"Contrato alterado em {path.name}: {old[:54]}")
    path.write_text(text.replace(old, new))


def body(path, name, code):
    text = path.read_text()
    fn, = [n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef) and n.name == name]
    lines = text.splitlines(keepends=True)
    start = fn.body[0].lineno - 1
    original = "".join(lines[start:fn.end_lineno])
    replace(path, original, "".join("    " + line + "\n" for line in code.splitlines()))


def adapt(root, version):
    syfra, worker = root / "syfra", root / "zustmme"
    research = syfra / "research"
    execution = syfra / "execution"
    for file in (worker/"factory/occ_research.py", worker/"factory/campaign.py", research/"occ.py",
                 research/"leverage_worker.py", research/"backtest_leverage.py",
                 research/"official_motor.py", research/"databank.py"):
        replace(file, "0.0.219", version)
    replace(worker/"ops/start-worker.sh", '!= "0.0.219"', f'!= "{version}"')
    replace(worker/"ops/start-worker.sh", "Expected mm-engine 0.0.219", "Expected mm-engine " + version)
    for file in (worker/"ops/start-worker.sh", research/"start_worker.sh"):
        replace(file, '0.0.219/tools/mm-engine', version + '/tools/mm-engine')
        replace(file, 'engine=${ALGOMAKER_PYTHON:-"$HOME/.local/share/algomaker/motor/' + version + '/tools/mm-engine/bin/python"}',
                'engine=${ALGOMAKER_PYTHON:?Use o Python do Syfra para Mac}')
    replace(worker/"factory/campaign.py", "    with pool_type(max_workers=workers) as pool:",
            "    from syfra_mac.pool import pool as spawned\n"
            "    with (spawned(workers, state, profile) if pool_type is ProcessPoolExecutor else pool_type(max_workers=workers)) as pool:")
    # The same Ctrl/Monitor gates, schemas, snapshots and reconciliation code remain authoritative.
    control = worker/"ops/control.py"
    body(worker/"ops/cpu_list.py", "physical_cpus", "from syfra_mac.launch import physical_cpus as physical\nreturn physical()")
    body(control, "check_manager", 'return None if os.access("/bin/launchctl", os.X_OK) else "launchd indisponível."')
    body(control, "unit_active", 'from syfra_mac import launch\nreturn launch.active(launch.inspect(unit + ".service"))')
    body(control, "ensure_unit", 'from syfra_mac.launch import controller\ncontroller(root, role)')
    replace(control, 'run(["systemctl", "--user", "stop", "--no-block", unit + ".service"])',
            'from syfra_mac.launch import stop\n                            stop(unit + ".service")')
    replace(control, 'health = run(["systemctl", "--user", "show", unit + ".service", "--property=Result",\n'
            '                                  "--property=ExecMainStatus", "--value"]).splitlines()',
            'from syfra_mac.launch import health as job_health\n                    health = job_health(unit + ".service")')
    replace(research/"power.py", "from .power_services import CATALOG, TIMER, PowerError, Services",
            "from .power_services import CATALOG, TIMER, PowerError\nfrom syfra_mac.power import Services")
    replace(research/"power.py", "Confira o systemd e o runtime.", "Confira os serviços do macOS e o runtime.")
    # Release folders rotate. The data owner, launchd domain and per-user installation do not.
    replace(research/"power.py", "scope = digest([str(base), str(manager.live), str(manager.runtime)])",
            'scope = digest([str(base), str(manager.live), str(base.parent), "syfra-mac/v1"])')
    for name in ("service.py", "databank_factory.py"):
        replace(research/name, "import subprocess\n", "import subprocess\nfrom syfra_mac import jobs as mac_jobs\n")
        replace(research/name, "subprocess.Popen(", "mac_jobs.spawn(")
    body(execution/"factory_start.py", "service_status",
         "from syfra_mac.launch import execution_status\nreturn execution_status(root, live, venue)")
    for name, native in (("check_unit_scope", "check_execution"), ("start_scoped_unit", "start_execution")):
        body(execution/"service_scope.py", name, f"from syfra_mac.launch import {native}\nreturn {native}(root, live, venue)")
    for file in ("observe.py", "health_capture.py"):
        replace(execution/file, 'DIRECTORY = Path(__file__).resolve().parents[1] / ".state" / "strategy-observe"',
                'from syfra_mac.launch import STATE\nDIRECTORY = STATE / "strategy-observe"')
    body(syfra/"diagnostics/system_journal.py", "system_journal",
         "from syfra_mac.journal import collect\nreturn collect(j, root, live, runtime)")
    source = research/"interpreter.py"
    body(source, "sandbox", "from syfra_mac.agent import sandbox as isolated\nreturn isolated(provider, temp, env)")
    for name in ("reply.json", "response.schema.json", "mcp.json"):
        replace(source, '"/result/' + name + '"', 'str(work.resolve() / "' + name + '")')
    replace(source, "args, env=env, input=agent_prompt", "args, cwd=work, env=env, input=agent_prompt")
    replace(source, 'if provider == "claude" and "bwrap: execvp /bin/claude" in detail:',
            'if "bad cpu type" in detail:')
    replace(source, 'O host não conseguiu iniciar o Claude Code isolado. Instale o executável nativo do Claude Code para Linux.',
            'Verifique a arquitetura do agente instalado no Mac.')
    replace(source, 'elif "bwrap:" in detail:', 'elif "sandbox-exec:" in detail:')
    replace(source, 'O host não conseguiu isolar o intérprete com bubblewrap.', 'O macOS não conseguiu isolar o intérprete.')
    replace(research/"agent_settings.py", '    result = {}\n    for provider in ("codex", "claude"):',
            '    from syfra_mac.agent import executable, SEATBELT\n    result = {}\n    for provider in ("codex", "claude"):')
    replace(research/"agent_settings.py", 'shutil.which(provider) is not None', 'SEATBELT.is_file() and executable(provider) is not None')
    for path in root.rglob("*.py"):
        compile(path.read_bytes(), str(path), "exec")
