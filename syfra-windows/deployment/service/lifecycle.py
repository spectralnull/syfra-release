"""Persistent power intent. SCM always owns the supervisor even when its workers are off."""
import hashlib
import os
from pathlib import Path
import time
from uuid import uuid4

import fcntl
from ops.control_state import active_lock, atomic_json, read_json, ControlGate
from research.power_services import PowerError
from research.account_runtime import base_root
from bingx_host import target_for, enabled

POWER = "syfra-power.json"
STATUS = "windows-status.json"


def manager_status(root):
    try:
        target_for(root)
    except (ValueError, OSError):
        return "Destino de campanha não cadastrado no Windows."
    root = base_root(root)
    status = read_json(root/STATUS)
    if not active_lock(root/"control-supervisor.lock") or abs(time.time()-status.get("at",0)) > 30:
        return "SyfraSupervisor sem heartbeat."
    if status.get("phase") != "on" or read_json(root/POWER).get("phase") != "on":
        return "Serviços desligados ou em transição."
    return None


def ensure_controller(root, role):
    if role != "control" or manager_status(root):
        raise RuntimeError("SyfraSupervisor indisponível.")
    if Path(os.environ["SYFRA_STATE"]).resolve() != base_root(root):
        raise RuntimeError("Destino não pertence ao Supervisor.")


def snapshot(root):
    status = read_json(root/STATUS)
    request = read_json(root/POWER)
    active = status.get("phase") == "on"
    generation = request.get("generation")
    running = status.get("workers", {})
    fresh = active_lock(root/"control-supervisor.lock") and abs(time.time()-status.get("at",0)) < 30
    if not fresh:
        raise PowerError("Sem heartbeat do SyfraSupervisor. Verifique os serviços Windows.")
    policy = ControlGate(root).policy()
    revision = hashlib.sha256(repr((generation, status.get("generation"), status.get("pid"),
                                    sorted(running.items()), policy["revision"])).encode()).hexdigest()
    roles = {role:sum(k.split(":")[0] == role for k in running) for role in ("monitor","factory","execution","timer","catalog","observe")}
    roles["control"] = int(active)
    return dict(revision=revision, on=active, jobs=sum(k.startswith(("research:", "databank:", "start-live:")) for k in running), services=sum(roles.values()), targets=roles,
                incomplete=status.get("generation") != generation or bool(status.get("errors")) or
                (active and enabled(root) and not roles["execution"]))


def power(root, command):
    if command is None:
        return snapshot(root)
    if (not isinstance(command, dict) or set(command) != {"confirmed","action","revision"}
            or command["confirmed"] is not True or command["action"] not in ("stop","restart","start")):
        raise PowerError("Confirmação inválida.")
    with (root/"syfra-power.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PowerError("Outro comando está em andamento.") from None
        old = snapshot(root)
        action = command["action"]
        if old["revision"] != command["revision"] or old["on"] == (action == "start"):
            raise PowerError("Os serviços mudaram. Confira e confirme novamente.")
        for phase in (["off","on"] if action == "restart" else ["off" if action == "stop" else "on"]):
            generation = uuid4().hex
            atomic_json(root/POWER, dict(phase=phase, generation=generation))
            end = time.monotonic() + 40
            while read_json(root/STATUS).get("generation") != generation:
                if time.monotonic() >= end:
                    raise PowerError("Comando persistido. Aguardando o supervisor.")
                time.sleep(.2)
        return snapshot(root)
