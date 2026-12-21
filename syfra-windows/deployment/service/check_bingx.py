"""Disposable Windows broker, encrypted mailbox, destination and admission proofs."""
from contextlib import closing, nullcontext
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"deployment/service"),str(ROOT/"engine"),str(ROOT/"runtime/syfra"),str(ROOT/"runtime/zustmme")]
from windows_locks import install
install()
from execution.store import ExecutionError, open_ledger
from execution.venues import build_venue
from execution.worker import publish_heartbeat
from ops.control_state import ControlGate, atomic_json
from research.account_runtime import isolated_path, legacy_owner, PAPER
from supervisor import Workers
import codex_session
import bingx_host as host
import windows_exchange as exchange
import fcntl


def blocked(event,args):
    if event in ("socket.connect","socket.getaddrinfo","socket.sendto","subprocess.Popen","os.system"):
        raise PermissionError("Offline fixture")


def check_maintenance(home):
    import guard
    root = home/"state"
    root.mkdir()
    target = home/"candidate"
    target.mkdir()
    atomic_json(home/"installation.json",dict(backend="prior",backendSha256="abc"))
    prior = home/"prior"
    prior.mkdir()
    manifest = dict(stateSchema=1,backendSha256="abc",runtime={"engine":"fixture"},
                    sources={k:dict(contentSha256="1") for k in ("zustmme","quantinsight")},
                    files={"runtime/zustmme/monitor/paper.py":"a"})
    for path in (prior,target):
        atomic_json(path/"manifest.json",manifest)
    state = dict(phase="on",at=time.time(),errors=[],workers=dict(factory=1))
    atomic_json(root/"windows-status.json",state)
    def rejected(phase):
        try:
            guard.check(root,target,phase)
        except ValueError:
            return
        raise AssertionError("Unsafe maintenance allowed")
    policy = dict(intent="pause",paperEntries=True,lastCommand=dict(action="pause"),revision=2)
    with patch.object(ControlGate,"policy",return_value=policy):
        baseline = guard.check(root,target,False)
        with (root/"control-supervisor.lock").open("a+b") as a, (root/"factory.lock").open("a+b") as b:
            for file in (a,b):
                fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
            assert guard.check(root,target,True)==baseline
            rejected(False)
            with patch.dict(policy,intent="start"):
                rejected(True)
            with patch.dict(policy,paperEntries=False):
                rejected(True)
            with patch.object(guard,"status",return_value={"wallets":[dict(positions=0,pendingEntries=1)]}):
                rejected(True)
            atomic_json(root/"factory.json",{"status":"pausing"})
            rejected(True)
        assert guard.check(root,target,False)==baseline
        with patch.dict(policy,revision=3):
            assert guard.check(root,target,False)!=baseline
        atomic_json(target/"manifest.json",dict(manifest,runtime={"engine":"other"}))
        rejected(True)
    print("PASS: paused Paper maintenance, locks, exposure, incompatible runtime and policy revision")


def proof(home):
    root = home/"state"
    live = root/"live"
    for directory in (live,home/"broker",home/"exchange"):
        directory.mkdir(parents=True)
    os.environ.update(SYFRA_HOME=str(home),SYFRA_STATE=str(root),SYFRA_EXECUTION_DIR=str(live))
    assert legacy_owner(root)==PAPER
    atomic_json(home/"installation.json",{"bingx":True})
    atomic_json(root/"syfra-power.json",{"phase":"on","generation":"fixture"})
    atomic_json(root/"windows-status.json",{"phase":"on","at":time.time(),"workers":{"execution":1}})
    with closing(open_ledger(live)) as db:
        publish_heartbeat(db,int(time.time()*1000))
    assert host.service_status(root,live)!="active"
    assert host.service_status(root,home/"other")=="missing"

    class Probe:
        def __init__(self,venue,env,key,secret,allow_writes):
            assert venue=="bingx" and env in ("mainnet","vst") and allow_writes is False
        def account(self,symbols):
            assert symbols==[]
            return {"accountId":"a"*64}

    original = host.register
    def fake(home,body):
        return original(home,body,Probe)
    body = dict(apiKey="fixture-api-key",apiSecret="fixture-api-secret",alias="Test",environment="vst")
    # Before the executor takes both locks, the transport must refuse commands.
    assert exchange.request(home,"register",body)["status"]==503
    with (root/"control-supervisor.lock").open("a+b") as a, (live/"worker.lock").open("a+b") as b, \
         patch.object(exchange,"register",fake):
        for h in (a,b):
            fcntl.flock(h,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assert host.service_status(root,live)=="active"
        stop = threading.Event()
        server = threading.Thread(target=exchange.serve,args=(home,stop),daemon=True)
        server.start()
        try:
            for _ in range(50):
                if (home/"exchange/ready.json").exists():
                    break
                time.sleep(.05)
            receipt = exchange.request(home,"register",body)
            ident = receipt["accountId"]
            assert set(receipt)=={"accountId"}
            assert exchange.request(home,"register",body)["status"]==409
            assert exchange.request(home,"register",{**body,"environment":"testnet"})["status"]==400
            assert exchange.request(home,"command",{"accountId":"other","action":"arm"})["status"]==409
            second = exchange.request(home,"register",{**body,"environment":"mainnet","alias":"Other"})
            assert second["accountId"]!=ident
        finally:
            stop.set()
            server.join(5)
    for file in [live/"accounts.json",home/"broker"/(ident+".dpapi")]:
        assert b"fixture-api-" not in file.read_bytes()
    assert not any(f.suffix in (".req",".run",".res") for f in (home/"exchange").iterdir())
    config = host.registry(root)[ident]
    venue = build_venue(config,catalog_root=live)
    assert not venue.allow_writes and (venue.key,venue.secret)==(body["apiKey"],body["apiSecret"])
    from execution.venue_http import VenueError
    try:
        build_venue({**config,"environment":"mainnet"},catalog_root=live)
    except VenueError:
        pass
    else:
        raise AssertionError("Credential crossed environments")
    with closing(open_ledger(live,read_only=True)) as db:
        for table in ("commands","orders","manual_tickets","accounts"):
            assert db.execute("SELECT count(*) FROM "+table).fetchone()[0]==0
    expired=dict(operation="register",ident="a",instance="a",deadline=time.monotonic()-1,data=body)
    assert exchange.dispatch(home,expired,"a","a")==exchange.UNAVAILABLE
    assert exchange.dispatch(home,dict(expired,deadline=time.monotonic()+1),"old","a")==exchange.UNAVAILABLE

    workers = Workers(root)
    campaign = isolated_path(root,host.config_target(config))
    scope = host.scope_key(host.target_for(campaign))
    with patch.dict(os.environ,SYFRA_CAMPAIGN_SCOPE=scope):
        assert host.campaign_allowed(campaign,"research",{"paperEntries":False})
        assert not host.campaign_allowed(campaign,"research",{})
        assert not host.campaign_allowed(root,"research",{"paperEntries":False})
    with patch.dict(os.environ,SYFRA_CAMPAIGN_SCOPE="paper"):
        assert not host.campaign_allowed(campaign,"research",{"paperEntries":False})
    with patch.object(workers,"launch") as launch:
        workers.tick(ControlGate(root))
        launch.assert_called_once_with(root,"execution")
        assert len(workers.locks)==2 and scope in workers.locks
        gate = ControlGate(campaign)
        with patch.object(gate,"policy",return_value=dict(intent="start",paperEntries=False,lastCommand={},revision=1,periodEnd=None)):
            workers.reconcile(gate,campaign,scope,[])
        assert [(call.args[0],call.args[1],call.args[2]) for call in launch.call_args_list[1:]]==[
            (campaign,"monitor",scope),(campaign,"factory",scope)]
        launch.reset_mock()
        atomic_json(root/"syfra-power.json",{"phase":"off","generation":"fixture-2"})
        workers.tick(ControlGate(root))
        launch.assert_not_called()
        assert not workers.locks
    print("PASS: BingX encrypted credential registration, stale requests, two isolated environments, Factory and Monitor dispatch, global stop")


if __name__=="__main__":
    sys.addaudithook(blocked)
    with tempfile.TemporaryDirectory(prefix="syfra-bingx-") as tmp:
        # Real DPAPI is exercised on the target host.
        with (nullcontext() if os.name=="nt" else patch.object(codex_session,"dpapi",lambda raw,**kw:raw[::-1])):
            proof(Path(tmp).resolve())
    with tempfile.TemporaryDirectory(prefix="syfra-maintenance-") as tmp:
        check_maintenance(Path(tmp).resolve())
