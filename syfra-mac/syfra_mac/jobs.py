"""Track only Syfra's own research subprocesses without scanning a global process table."""
import fcntl
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import threading
import uuid

from research.account_runtime import held
from .launch import STATE, private


def registry():
    return private(STATE / "jobs")


def spawn(argv, **options):
    if argv[1:3] != ["-B", "-m"] or argv[3] not in ("research.service", "research.databank_factory"):
        raise ValueError("Tarefa desconhecida.")
    name = uuid.uuid4().hex
    marker = registry() / name
    read_fd, write_fd = os.pipe()
    try:
        with marker.open("x") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            options["pass_fds"] = (*options.get("pass_fds", ()), lock.fileno(), write_fd)
            proc = subprocess.Popen([*argv[:3], "syfra_mac.jobs", name, str(lock.fileno()),
                                     str(write_fd), *argv[3:]], **options)
            os.close(write_fd)
            write_fd = -1
            import select
            if not select.select([read_fd], [], [], 10)[0] or os.read(read_fd, 1) != b"1":
                if proc.poll() is None:
                    proc.terminate()
                raise OSError("A pesquisa não confirmou a inicialização.")
            return proc
    finally:
        os.close(read_fd)
        if write_fd != -1:
            os.close(write_fd)


def running():
    return {p.name: p.name for p in registry().glob("?" * 32) if p.is_file() and held(p)}


def stop(pending):
    for ident in pending.keys() & running().keys():
        (registry() / (ident + ".stop")).touch(mode=0o600)


def main():
    name, fd, ready, module, *rest = sys.argv[1:]
    marker = registry() / name
    if (module not in ("research.service", "research.databank_factory") or
            uuid.UUID(name).hex != name or os.getpgrp() != os.getpid() or
            not os.path.samestat(os.fstat(int(fd)), marker.stat())):
        raise RuntimeError("Tarefa de pesquisa inválida.")
    stop_file = marker.with_suffix(".stop")
    os.set_inheritable(int(fd), False)
    def watch():
        while not finished.wait(.15):
            if stop_file.exists():
                os.killpg(os.getpid(), signal.SIGTERM)
                return
    finished = threading.Event()
    threading.Thread(target=watch, daemon=True).start()
    try:
        try:
            power = json.loads((STATE / "syfra-power.json").read_bytes())
        except FileNotFoundError:
            power = {"phase":"on"}
        if power.get("phase") != "on":
            raise RuntimeError("Serviços desligados ou em transição.")
        os.write(int(ready), b"1")
        os.close(int(ready))
        sys.argv = [module, *rest]
        runpy.run_module(module, run_name="__main__", alter_sys=True)
    finally:
        finished.set()
        marker.unlink(missing_ok=True)
        stop_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
