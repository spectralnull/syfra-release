"""Exercise only disposable state with the supervisor and packaged controller."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

SERVICE = Path(__file__).resolve().parent
ROOT = SERVICE.parents[1]
RUNTIME = ROOT/"runtime"
LIBS = [SERVICE, ROOT/"engine", RUNTIME/"syfra", RUNTIME/"zustmme", RUNTIME/"quantinsight/src"]
sys.path[:0] = list(map(str, LIBS))
import windows_locks
windows_locks.install()
from lifecycle import power, snapshot, PowerError
from ops.control_state import read_json
from research.controller import Controller
from jobs import run_job
from research.interpreter import interpret_with
from research.journal import ResearchError


def wait(root, on, proc):
    for _ in range(120):
        if proc.poll() is not None:
            raise RuntimeError("Supervisor failed")
        try:
            status = snapshot(root)
            if (status["on"] == on and not status["incomplete"] and
                    read_json(root/"windows-status.json")["pid"] != proc.previous):
                return status
        except PowerError:
            pass
        time.sleep(.1)
    raise RuntimeError("No heartbeat")


def check_login(home):
    from codex_session import save_login, workspace, dpapi
    mode = "chatgpt-"+uuid4().hex
    folder = home/"codex-sessions"/mode
    folder.mkdir(parents=True)
    (home/"config").mkdir()
    (home/"config/codex.configured").write_text(mode)
    initial = b'{"auth_mode":"chatgpt","tokens":{"access_token":"fixture","refresh_token":"rotation"}}'
    renewed = initial.replace(b'fixture',b'updated')
    save_login(folder,initial)
    with workspace(home, "codex") as (cwd,env):
        auth = Path(env["CODEX_HOME"])/"auth.json"
        if auth.read_bytes()!=initial or "CODEX_API_KEY" in env:
            raise RuntimeError("Session isolation failed")
        auth.write_bytes(renewed)
    encrypted = (folder/"session.dpapi").read_bytes()
    if (folder/"active").exists() or b'updated' in encrypted or dpapi(encrypted)!=renewed:
        raise RuntimeError("Session cleanup or re-encryption failed")
    print("PASS: synthetic ChatGPT session, Windows DPAPI, token rotation and cleanup")


def check_private_files(home):
    from unittest.mock import patch
    from windows_private import open_lock, private_acl
    from execution.health_capture import private_dir
    directory = home/"private"
    private_dir(directory)
    with patch("windows_private._identities",return_value=set()):
        if private_acl(directory):
            raise RuntimeError("Untrusted ACL accepted")
    lock = directory/"test.lock"
    os.close(open_lock(lock))
    target = directory/"second.lock"
    os.link(lock, target)
    try:
        fd = open_lock(target)
    except PermissionError:
        pass
    else:
        os.close(fd)
        raise RuntimeError("Hard link accepted")
    print("PASS: private NTFS directory, untrusted owner denial and linked lock rejection")


def check_native_imports(root):
    # Import real workers with the parent's pipe still open. A blocking read
    # from this pipe used to stall both processes in numpy._core.multiarray.
    body = """
import os, sys, threading, time
from worker import watch_supervisor
def offline(event, args):
    if event in ('socket.connect','socket.getaddrinfo','socket.sendto'):
        raise PermissionError('Offline import test')
sys.addaudithook(offline)
threading.Thread(target=watch_supervisor,daemon=True).start()
time.sleep(.3)
sys.path.insert(0,os.path.join(os.environ['SYFRA_RUNTIME'],sys.argv[1]))
if sys.argv[1]=='monitor':
    import paper
    from research import leverage_worker, backtest_leverage
    leverage_worker.install_monitor(paper)
    if paper.monitor_protocols().get("backtest_leverage_source") != backtest_leverage.SOURCE:
        raise RuntimeError("Missing Monitor leverage protocol")
else:
    from factory_pool import initialize_pool
    from research import backtest_leverage, sweep_factory
    from research_profile import DEFAULT_PROFILE
    from pathlib import Path
    profile = dict(DEFAULT_PROFILE, backtestSizing="available_equity")
    profile.pop("fixedQuoteUsdt")
    backtest_leverage.ground(profile, dict(mode="unleveraged"))
    initialize_pool(Path(os.environ["SYFRA_STATE"]), profile, False)
    import campaign, ledger, roi_replay, paper_replay
    if (campaign.syfra_sweep_source != sweep_factory.SOURCE or
            any(fn.__module__ != "research.leverage_worker"
                for fn in (ledger.simulate, roi_replay.replay, paper_replay.simulate_paper))):
        raise RuntimeError("Missing Factory child adapters")
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
"""
    for role in ('monitor','factory'):
        proc = subprocess.Popen([sys.executable, "-B", "-c", body, role], cwd=root, stdin=subprocess.PIPE)
        try:
            if proc.wait(20):
                raise RuntimeError("Failed worker import: "+role)
        finally:
            proc.stdin.close()
            proc.wait(10)
    print("PASS: native Factory and Monitor imports with an open supervisor pipe")


def run(home):
    # The service invokes this file with -I, without the caller's module search path.
    with tempfile.TemporaryDirectory(dir=home) as probe:
        base = Path(probe)
        (base/"installation.json").write_text('{"backend":"different"}')
        result = subprocess.run([sys.executable, "-I", "-B", str(SERVICE/"guard.py"),
                                 str(base/"state"), str(ROOT), "preflight", "prior"],
                                capture_output=True, timeout=30)
        if not result.returncode or b"Wrong backend or maintenance state" not in result.stderr:
            raise RuntimeError("Isolated observation handoff did not enforce release identity")
    if os.name=="nt":
        check_private_files(home)
        check_login(home)
    root = home/"state"
    root.mkdir()
    (home/"logs").mkdir()
    worker = RUNTIME/"zustmme"
    os.environ.update(QUANTINSIGHT_ROOT=str(RUNTIME/"quantinsight"), SYFRA_STATE=str(root), SYFRA_HOME=str(home), SYFRA_RUNTIME=str(worker),
        SYFRA_CAMPAIGN_SCOPE="paper", SYFRA_FACTORY_WORKERS="1", MM_DATA_HOME=str(home/"proof"),
        ALGOMAKER_PYTHON=sys.executable, PYTHONPATH=os.pathsep.join(map(str,LIBS)), PYTHONUTF8="1",
        PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1")
    if os.name == "nt":
        check_native_imports(root)
    command = [sys.executable, "-B", str(SERVICE/"supervisor.py"), "--probe"]
    previous = None
    for start, action in [(True,"stop"),(False,"start")]:
        proc = subprocess.Popen(command, cwd=RUNTIME/"syfra", stdin=subprocess.PIPE)
        proc.previous = previous
        try:
            old = wait(root, start, proc)
            previous = read_json(root/"windows-status.json")["pid"]
            duplicate = subprocess.run(command, cwd=RUNTIME/"syfra", timeout=8, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if not duplicate.returncode:
                raise RuntimeError("Duplicate supervisor")
            if start:
                code, state = Controller(root,worker)("status")
                if code != 200 or not state.get("available"):
                    raise RuntimeError("Control unavailable")
                from research import backtest_leverage as leverage
                controller = Controller(root, worker)
                code, manifest = controller("capabilities")
                stamp = read_json(root/"control-runtime.json").get("backtest_leverage_source")
                if (code != 200 or stamp != leverage.SOURCE or manifest.get(leverage.FIELD) != leverage.CAPABILITY
                        or manifest.get("backtestLeverageIssues") != []):
                    raise RuntimeError("Missing supervisor leverage protocol: " + str(manifest.get("backtestLeverageIssues")))
                if os.name == "nt":
                    from research_profile import DEFAULT_PROFILE
                    params = dict(DEFAULT_PROFILE, backtestSizing="available_equity")
                    params.pop("fixedQuoteUsdt")
                    leverage.ground(params, dict(mode="fixed_leverage", multiplier=2))
                    code, result = controller("prepare", dict(profile=params))
                    if (code != 200 or result.get(leverage.FIELD) != leverage.CAPABILITY
                            or result["profile"].get(leverage.FIELD) != params[leverage.FIELD]):
                        raise RuntimeError("Native leverage preparation failed: " + str(code))
                    params[leverage.FIELD]["source"] = "stale"
                    if controller("prepare", dict(profile=params))[0] != 422:
                        raise RuntimeError("Stale leverage source accepted")
                print("PASS: supervisor leverage protocol and controller capabilities")
                ident = str(uuid4())
                job = root/"research/databank-tests"/(ident+".json")
                job.parent.mkdir(parents=True,exist_ok=True)
                job.write_text(json.dumps(dict(requestId=ident, status="completed", period={})))
                run_job(root,worker,"databank:"+ident)
                if json.loads(job.read_bytes())["status"] != "completed":
                    raise RuntimeError("Replayed a completed request")
                if os.name == "nt":
                    from research.databank_factory import _save
                    _save(job, dict(requestId=ident, status="running", period={}, processed=3))
                    for _ in range(140):
                        receipt = json.loads(job.read_bytes())
                        current = read_json(root/"windows-status.json")
                        if receipt["status"] == "failed" and not current["workers"] and not current["errors"]:
                            break
                        time.sleep(.1)
                    else:
                        raise RuntimeError("Interrupted job did not recover")
                    if receipt["processed"] != 3:
                        raise RuntimeError("Lost job checkpoint")
                    old = snapshot(root)
                    print("PASS: native Job Object, interrupted worker and preserved progress")
                try:
                    interpret_with({"provider":"invalid"}, {}, {}, "", "")
                except ResearchError:
                    pass
                else:
                    raise RuntimeError("Unknown provider accepted")
            change = dict(action=action, confirmed=True, revision=old["revision"])
            actual = power(root,change)
            if actual["on"] == start or actual["incomplete"]:
                raise RuntimeError("Incorrect power state")
            try:
                power(root,change)
            except PowerError:
                pass
            else:
                raise RuntimeError("Duplicate command accepted")
        finally:
            proc.stdin.close()
            proc.wait(10)
    print("PASS: isolated supervisor, duplicate, controller, job receipt, power, restart and stale revision")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="syfra-proof-") as tmp:
        run(Path(tmp).resolve())
