"""Global service lifecycle. The HTTP terminal remains available for the next confirmation."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from uuid import uuid4

from .account_runtime import held
from .journal import digest
from .power_services import CATALOG, TIMER, PowerError, Services

STATE = "syfra-power.json"
LOCK = "syfra-power.lock"
CHANGED = "Os serviços mudaram. Confira o estado atual e confirme novamente."


def save(base, phase, units, scope):
    receipt = dict(phase=phase, units=sorted(units), scope=scope, generation=uuid4().hex)
    with tempfile.NamedTemporaryFile(dir=base, delete=False, mode="w") as f:
        try:
            json.dump(receipt, f)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, base / STATE)
        finally:
            Path(f.name).unlink(missing_ok=True)


def read(base):
    try:
        return json.loads((base / STATE).read_bytes())
    except FileNotFoundError:
        return {}


def inspect(manager):
    base = manager.base
    receipt = read(base)
    scope = digest([str(base), str(manager.live), str(manager.runtime)])
    running = manager.running()
    if not running:
        # A manual worker holding a native lock must not be reported as powered off.
        manager.validate(set(), running)
    jobs = manager.jobs()
    policies = manager.policies()
    phase = receipt.get("phase")
    saved = set(receipt.get("units", []))
    # An explicitly unregistered observer can remain in the last power receipt.
    # Recognize only the local rollback marker. Never revive it or discard unknown services.
    for name in saved - manager.units.keys():
        if isinstance(name,str) and name.startswith("syfra-observe@") and name.endswith(".service"):
            from execution.observe import DIRECTORY
            token = name[len("syfra-observe@"):-len(".service")]
            if len(token)==64 and all(c in "0123456789abcdef" for c in token):
                if any(DIRECTORY.glob(token + ".enabled.disabled.*")):
                    saved.discard(name)
    if receipt and (scope != receipt.get("scope") or not saved <= manager.units.keys()
                    or phase not in ("off", "starting", "stopping", "on")):
        raise PowerError("O registro de serviços pertence a outra configuração. Verifique a instalação.")
    active = running - {CATALOG} if TIMER in running else running
    plan = active.copy()
    if phase in ("starting", "stopping", "off") or not active:
        plan.update(saved)
    if not plan or plan == {CATALOG}:
        plan.update(manager.name(root, "control") for root, policy in policies.items() if policy["intent"])
        if not plan - {CATALOG} and manager.roots:
            plan.add(manager.name(manager.roots[0], "control"))
    if not plan:
        raise PowerError("Não há controlador compatível nesta instalação.")
    targets = manager.targets(plan, policies)
    revision = digest([scope, receipt, sorted(active), sorted(targets), sorted(jobs.items()),
                       [(str(root), policy["revision"]) for root, policy in policies.items()]])
    on = bool(running or jobs)
    counts = {role: sum(manager.units[name].role == role for name in targets)
              for role in ("control", "factory", "monitor", "execution", "timer", "catalog", "observe")}
    status = dict(on=on, revision=revision, jobs=len(jobs), services=len(running), targets=counts,
                  incomplete=phase in ("starting", "stopping") or (phase == "off" and on))
    return status, scope, running, jobs, targets, policies


def wait_for(check, seconds, message):
    end = time.monotonic() + seconds
    while not check():
        if time.monotonic() >= end:
            raise PowerError(message)
        time.sleep(.4)


def stop(manager, running, jobs):
    manager.stop_jobs(jobs)
    wait_for(lambda: not manager.jobs(), 8, "Ainda há pesquisas em execução. Verifique e tente novamente.")
    # Producers of new processes must be gone before taking the final inventory of consumers.
    parents = {n for n in running if manager.units[n].role in ("control", "timer")}
    manager.stop(parents)
    remaining = manager.running()
    if remaining & parents or manager.jobs():
        raise PowerError("Ainda há serviços produzindo tarefas. Confira o estado antes de repetir.")
    # A supervisor may have launched a child just before it stopped. Never expand the
    # confirmation to a newly started executor or another account's independent unit.
    for name in remaining - running:
        unit = manager.units[name]
        if unit.role == "catalog" and TIMER in parents:
            continue
        if unit.role not in ("factory", "monitor") or manager.name(unit.root, "control") not in parents:
            raise PowerError(CHANGED)
    manager.validate(remaining, remaining)
    manager.stop(remaining)
    if manager.running() or manager.jobs():
        raise PowerError("Desligamento incompleto. Confira os serviços restantes.")
    manager.validate(set(), set())


def start(manager, plan, policies):
    # Recover exit management first. Supervisors then reconcile the native policy, including pauses.
    for role in ("execution", "monitor", "factory", "control", "timer", "catalog", "observe"):
        for name in sorted(plan):
            unit = manager.units[name]
            if unit.role != role:
                continue
            if role in ("monitor", "factory") and manager.name(unit.root, "control") in plan:
                continue
            manager.start(name)

    def ready():
        expected = manager.targets(plan, policies) - {CATALOG}
        return expected <= manager.running() and manager.ready(expected)

    wait_for(ready, 35, "Inicialização incompleta. Confira os workers e use Reiniciar para tentar novamente.")


def perform(manager, command=None):
    base = manager.base
    if command is None:
        if held(base / LOCK):
            return {"busy": True}
        return inspect(manager)[0]
    if (not isinstance(command, dict) or set(command) != {"action", "revision", "confirmed"}
            or command["action"] not in ("start", "stop", "restart") or command["confirmed"] is not True):
        raise PowerError("Confirmação de serviço inválida.")
    action = command["action"]
    base.mkdir(parents=True, exist_ok=True)
    with (base / LOCK).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PowerError("Outro comando geral está em andamento.") from None
        status, scope, running, jobs, plan, policies = inspect(manager)
        if status["revision"] != command["revision"] or status["on"] == (action == "start"):
            raise PowerError(CHANGED)
        manager.validate(running if action == "stop" else running | plan, running)
        if inspect(manager)[0]["revision"] != status["revision"]:
            raise PowerError(CHANGED)
        if action != "start":
            save(base, "stopping", plan, scope)
            stop(manager, running, jobs)
        if action != "stop":
            if manager.policies() != policies:
                raise PowerError(CHANGED)
            save(base, "starting", plan, scope)
            start(manager, plan, policies)
        save(base, "off" if action == "stop" else "on", plan, scope)
        return inspect(manager)[0]


def main():
    parser = argparse.ArgumentParser()
    for name in ("state-dir", "live-dir", "runtime"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        manager = Services(args.state_dir.resolve(), args.live_dir.resolve(), args.runtime.resolve(),
                           paper_only=os.environ.get("SYFRA_CAMPAIGN_SCOPE") == "paper")
        raw = sys.stdin.buffer.read(1025)
        command = json.loads(raw) if raw else None
        response = dict(status=200, body=perform(manager, command))
    except PowerError as exc:
        response = dict(status=409, body={"error": str(exc)})
    except Exception:
        # No raw unit output, paths, environment or account details in HTTP errors.
        response = dict(status=503, body={"error": "Falha ao verificar os serviços locais. Confira o systemd e o runtime."})
    print(json.dumps(response, ensure_ascii=False))


if __name__ == "__main__":
    main()
