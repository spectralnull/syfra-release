"""One-shot local calls to the executor. No extra listener or broker credentials in argv."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from uuid import uuid4

from bingx_host import enabled, register, registry, service_status
import codex_session
from execution.store import ExecutionError
from ops.control_state import atomic_json, read_json

OPERATIONS = {"register","command","manual-quote","chase-quote"}
UNAVAILABLE = {"status":503,"error":"Executor BingX indisponível. Confira o estado antes de repetir."}


def paths(base):
    return ["--state-dir",str(base/"live"),"--signals-db",str(base/"monitor/signals.sqlite3"),
            "--factory",str(base/"factory.json")]


def publish(path, payload):
    temp = path.with_suffix(".part"+path.suffix)
    try:
        with temp.open("xb") as stream:
            stream.write(codex_session.dpapi(json.dumps(payload,allow_nan=False).encode(),protect=True))
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def consume(path):
    try:
        return json.loads(codex_session.dpapi(path.read_bytes()))
    finally:
        path.unlink(missing_ok=True)


def request(home, operation, data):
    base = home/"state"
    if operation not in OPERATIONS or service_status(base,base/"live")!="active":
        return UNAVAILABLE
    channel = home/"exchange"
    boot = read_json(channel/"ready.json")["instance"]
    ident = uuid4().hex
    submit, answer = channel/(ident+".req"), channel/(ident+".res")
    end = time.monotonic() + (40 if operation.endswith("quote") else 84)
    try:
        publish(submit,dict(instance=boot,deadline=time.monotonic()+4,operation=operation,data=data,ident=ident))
        while time.monotonic() < end:
            if answer.is_file():
                result = consume(answer)
                if result["instance"] == boot and result["ident"] == ident:
                    return result["body"]
                break
            time.sleep(.06)
    finally:
        submit.unlink(missing_ok=True)
    return UNAVAILABLE


def dispatch(home, message, instance, ident):
    base = home/"state"
    operation, data = message["operation"], message["data"]
    if (message["instance"]!=instance or message["ident"]!=ident or
            not 0 <= message["deadline"]-time.monotonic() <= 4 or operation not in OPERATIONS
            or not enabled(base) or read_json(base/"syfra-power.json").get("phase")!="on"
            or read_json(home/"installation.json").get("maintenance") or not isinstance(data,dict)):
        return UNAVAILABLE
    if operation=="register":
        return register(home,data)
    if operation!="command" or data.get("action")!="refresh-catalog":
        if data.get("accountId") not in registry(base):
            raise ExecutionError("Conta BingX desconhecida.",409)
    # Reuse the CLI and its optimistic revision, ledger idempotency, policy
    # checks and error redaction. Never retry an ambiguous result.
    child = subprocess.run([sys.executable,"-B","-m","execution.worker",*paths(base),operation],
        input=json.dumps(data).encode(),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
        timeout=35 if operation.endswith("quote") else 75)
    result = json.loads(child.stdout)
    if not isinstance(result,dict) or (child.returncode and not isinstance(result.get("error"),str)):
        return UNAVAILABLE
    return result


def handle(home, claim, instance):
    ident = claim.stem
    try:
        body = dispatch(home,consume(claim),instance,ident)
    except ExecutionError as exc:
        body = {"error":str(exc),"status":exc.status}
    except Exception:
        body = UNAVAILABLE
    publish(claim.with_suffix(".res"),dict(instance=instance,ident=ident,body=body))


def serve(home, stop):
    channel = home/"exchange"
    instance = uuid4().hex
    atomic_json(channel/"ready.json",{"instance":instance})
    cleanup = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        active = set()
        while not stop.wait(.1):
            active = {job for job in active if not job.done()}
            for item in channel.glob("*.req"):
                if len(active)>=4:
                    break
                if len(item.stem)!=32 or not item.stem.isalnum():
                    continue
                claim = item.with_suffix(".run")
                try:
                    item.rename(claim)
                except OSError:
                    continue
                active.add(pool.submit(handle,home,claim,instance))
            if time.monotonic()>=cleanup:
                cleanup = time.monotonic()+60
                for item in channel.iterdir():
                    try:
                        if item.suffix in {".res",".run",".req"} and item.stat().st_mtime < time.time()-180:
                            item.unlink()
                    except OSError:
                        pass


def run(base):
    from execution.worker import main
    if not enabled(base):
        raise ValueError("BingX disabled")
    registry(base)
    stop = threading.Event()
    def responder():
        try:
            serve(base.parent,stop)
        finally:
            if not stop.is_set():
                os._exit(1)
    threading.Thread(target=responder,daemon=True).start()
    sys.argv[1:] = [*paths(base),"run"]
    try:
        return main()
    finally:
        stop.set()


if __name__ == "__main__":
    try:
        output = request(Path(os.environ["SYFRA_HOME"]),sys.argv[1],json.loads(sys.stdin.buffer.read(16385)))
    except Exception:
        output = UNAVAILABLE
    print(json.dumps(output))
