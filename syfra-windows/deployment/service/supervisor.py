"""SCM supervisor for shared execution and account-scoped campaigns."""
from datetime import datetime, timezone
import fcntl
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import threading
from uuid import uuid4

from research import leverage_worker

# Native control_state and campaign bind normalize_profile by value.
leverage_worker.install_profile()

from lifecycle import POWER, STATUS
from jobs import pending
from codex_session import recover_session
from research.journal import ResearchError
from ops import control
leverage_worker.install_control(control)
from ops.control_state import active_lock, atomic_json, read_json, ControlGate
from research.account_runtime import PAPER, legacy_owner, isolated_path
from bingx_host import enabled, registry, config_target, scope_key

HERE = Path(__file__).resolve().parent


class Workers:
    def __init__(self, root):
        self.root = root
        self.children = {}
        self.retry = {}
        self.locks = {}

    def stop(self, role):
        child = self.children.pop(role, None)
        if child and child.poll() is None:
            child.stdin.close()
            child.wait(12)
        self.retry.pop(role, None)

    def launch(self, root, role, scope="paper"):
        if (role not in ("factory","monitor","execution") and not role.startswith(("research:", "databank:", "start-live:"))):
            raise ValueError("Unknown worker")
        label = role if scope == "paper" else role+":"+scope
        if label in self.children and self.children[label].poll() is None:
            return
        if self.retry.get(label,0) > time.monotonic():
            raise RuntimeError("Worker em recuperação.")
        if role not in ("monitor","execution") and shutil.disk_usage(root).free < int(os.environ.get("SYFRA_FREE_GIB","12")) * 2**30:
            raise RuntimeError("Espaço insuficiente para iniciar o Factory.")
        self.retry[label] = time.monotonic()+20
        self.children[label] = subprocess.Popen([sys.executable,"-B",str(HERE/"worker.py"),role],
             env={**os.environ,"SYFRA_WORKER_ROOT":str(root),"SYFRA_CAMPAIGN_SCOPE":scope,"SYFRA_CAMPAIGN_BASE":str(self.root)},
             stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
             creationflags=subprocess.CREATE_NO_WINDOW | (subprocess.BELOW_NORMAL_PRIORITY_CLASS if role not in ("monitor","execution") else 0))
        logging.info(json.dumps(dict(at=time.time_ns()//1_000_000,event="start",role=label,pid=self.children[label].pid)))

    def reconcile(self, gate, root, scope, faults):
        live = scope != "paper"
        if live and scope not in self.locks:
            root.mkdir(exist_ok=True,parents=True)
            if root.resolve()!=root:
                raise ValueError("Linked account runtime")
            handle = (root/"control-supervisor.lock").open("a+b")
            try:
                fcntl.flock(handle, fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BaseException:
                handle.close()
                raise
            self.locks[scope] = handle
        with gate.lock():
            policy = gate.policy()
            reset = (policy["lastCommand"] or {}).get("action") == "reset"
            if policy.get("intent") and not reset and policy.get("paperEntries",True) is not (not live):
                raise ValueError("Wrong campaign destination")
            if reset:
                self.stop("factory:"+scope if live else "factory")
            control.reconcile(root,policy,lambda directory,role:self.launch(directory,role,scope))
            faults.extend(read_json(root/"control-runtime.json").get("errors",{}))
        for role in pending(root):
            kind = role.split(":")[0]
            if not any(k.startswith(kind+":") for k in self.children):
                self.launch(root,role,scope)

    def tick(self, gate):
        request = read_json(self.root/POWER)
        phase = request.get("phase")
        if phase not in {"off","on"}:
            raise ValueError("Invalid power record")
        failed = []
        for role, child in list(self.children.items()):
            if child.poll() is not None:
                logging.info(json.dumps(dict(at=time.time_ns()//1_000_000,event="exit",role=role,code=child.returncode)))
                child.stdin.close()
                del self.children[role]
                if child.returncode == 0:
                    self.retry.pop(role, None)
                elif ":" in role:
                    failed.append(role.split(":")[0])
        faults = failed
        # A worker can exit abruptly when its Job Object is stopped. Remove any
        # unsealed profile before accepting another request, including on boot.
        if not any(k.startswith("research:") for k in self.children):
            try:
                recover_session(self.root.parent)
            except (OSError, ValueError, ResearchError):
                faults.append("codex")
        if phase == "off":
            for role in list(self.children):
                self.stop(role)
            for handle in self.locks.values():
                handle.close()
            self.locks.clear()
            if any(active_lock(self.root/p) for p in ("factory.lock","monitor/monitor.lock")):
                raise RuntimeError("Worker still active")
        else:
            if enabled(self.root):
                try:
                    self.launch(self.root,"execution")
                except (RuntimeError,OSError,ValueError):
                    faults.append("execution")
            try:
                self.reconcile(gate,self.root,"paper",faults)
            except (RuntimeError,OSError,ValueError,sqlite3.Error):
                faults.append("paper")
            if enabled(self.root):
                try:
                    accounts = registry(self.root)
                except (ValueError,OSError):
                    accounts = {}
                    faults.append("registry")
                for config in accounts.values():
                    target = config_target(config)
                    directory = isolated_path(self.root,target)
                    try:
                        self.reconcile(ControlGate(directory),directory,scope_key(target),faults)
                    except (RuntimeError,OSError,ValueError,sqlite3.Error):
                        faults.append("campaign")
        atomic_json(self.root/STATUS, dict(phase=phase, generation=request["generation"], pid=os.getpid(),
                    workers={k:v.pid for k,v in self.children.items()}, errors=faults, at=time.time(),
                    utc=datetime.now(timezone.utc).isoformat()))


def main():
    root = Path(os.environ["SYFRA_STATE"]).resolve()
    logging.basicConfig(handlers=[RotatingFileHandler(root.parent/"logs/supervisor.jsonl",
        maxBytes=2**20,backupCount=4)], level=logging.INFO, format="%(message)s")
    with (root/"control-supervisor.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if legacy_owner(root) != PAPER:
            raise ValueError("Unexpected state owner")
        if not (root/POWER).exists():
            if (root/"control.sqlite3").exists():
                raise ValueError("Power intent missing")
            atomic_json(root/POWER,dict(phase="on",generation=uuid4().hex))
        workers, gate = Workers(root), ControlGate(root)
        try:
            stop = threading.Event()
            if sys.argv[1:] == ["--probe"]:
                def disconnected():
                    sys.stdin.buffer.read(1)
                    stop.set()
                threading.Thread(target=disconnected, daemon=True).start()
            while not stop.is_set():
                workers.tick(gate)
                stop.wait(.25 if sys.argv[1:] == ["--probe"] else 2)
        finally:
            for role in list(workers.children):
                workers.stop(role)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        logging.error(json.dumps(dict(at=time.time_ns()//1_000_000,event="supervisor_failure",error=type(exc).__name__)))
        raise
