"""Offline Syfra Windows check. Use installed runtime paths, temporary ledger, loopback only."""
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlsplit
from uuid import uuid4
from unittest.mock import patch

def probe(home, cli_mode=None):
    home = Path(home)
    state, live = home/"state", home/"state/live"
    state.mkdir()
    os.environ.update(SYFRA_HOME=str(home), SYFRA_STATE=str(state), SYFRA_EXECUTION_DIR=str(live),
                      SYFRA_CAMPAIGN_SCOPE="bingx/vst/fixture")
    from execution.store import account_binding, open_ledger
    from research import mcp, service, journal
    from research.controller import Controller
    from research.validation import V6_PRESET, check_profile
    from ops.cpu_list import select_cpus
    from windows_job import set_factory_affinity

    with closing(open_ledger(live)) as db:
        db.execute("INSERT INTO accounts(id,venue,env,alias,uid) VALUES('fixture','bingx','vst','Fixture','fixture')")
        binding = account_binding(db.execute("SELECT * FROM accounts").fetchone())
        db.execute("INSERT INTO balance_allocations VALUES(?,?,?,?)", ("fixture", binding, "100", "100"))
    (live/"accounts.json").write_text(json.dumps([dict(id="fixture",venue="bingx",environment="vst",
        alias="Fixture",api_key_ref="TEST_KEY",secret_key_ref="TEST_SECRET")]))
    controller = Controller(state,os.environ["SYFRA_RUNTIME"])
    def safe_controller(action, payload=None):
        if action not in ("capabilities", "prepare", "grammar"):
            raise AssertionError("Unexpected controller action "+action)
        return controller(action,payload)
    code, manifest=controller("capabilities")
    assert code==200
    maximum = manifest["profileSchema"]["properties"]["factoryCpuCores"]["maximum"]
    print("limit", maximum, "default",manifest["defaults"]["factoryCpuCores"],flush=True)
    assert maximum==2
    for n in (1,2):
        assert len(select_cpus(n))==n
        p=dict(manifest["defaults"],factoryCpuCores=n)
        check_profile(p,list(p),manifest)
    for n in (0,3):
        try: select_cpus(n)
        except ValueError: pass
        else: raise AssertionError("pool accepted invalid budget")
        p=dict(manifest["defaults"],factoryCpuCores=n)
        try: check_profile(p,list(p),manifest)
        except journal.ResearchError: pass
        else: raise AssertionError("profile accepted invalid budget")
    set_factory_affinity(select_cpus(2))
    print("affinity",select_cpus(2),flush=True)
    tests=[dict(removeCount=1,mode="eliminatory",minProfitFactor=1.2,comparison="gt"),
           dict(removeCount=2,mode="informative"),dict(removeCount=3,mode="informative")]
    profile=dict(preset=V6_PRESET,livePolicyVersion=2,sweepExits="timed",maxPositions=10,
        backtestSizing="available_equity",initialCapitalUsdt=100,entryWindowSeconds=120,
        factoryCpuCores=2,oosDays=180,drawdownComparison="lt",maxDrawdownPctInclusive=10,
        minClosedTrades=20,whatIf=dict(tests=tests))
    text="""Sweep V6-A T8 e T16. 180 dias fora da amostra. PF líquido > 1,20.
Drawdown máximo < 10%. Pelo menos 20 operações encerradas. Use 2 núcleos de CPU no Factory.
Divida a margem dedicada ao Monitor em 10 parcelas iguais (maxPositions=10).
Permita até 10 posições simultâneas e somente uma posição por contrato.
Use a alavancagem vigente por contrato e lado na BingX.
Provas de resistência WhatIf
Remova exatamente a operação mais lucrativa.
Utilize removeCount=1, mode=eliminatory, minProfitFactor=1.20, comparison=gt.
Remova exatamente as duas operações mais lucrativas.
Utilize removeCount=2 e mode=informative.
Remova exatamente as três operações mais lucrativas.
Utilize removeCount=3 e mode=informative."""
    ident=str(uuid4())
    journal.submit(state,dict(requestId=ident, expectedRevision=0,text=text,
                              target=dict(accountId="fixture",venue="bingx",environment="vst")))
    def synthetic_agent(manifest,row,url,token):
        host=urlsplit(url)
        assert host.hostname=="127.0.0.1"
        if cli_mode:
            from probe_codex_host import run_cli
            return run_cli(cli_mode, manifest, row, url, token, profile)
        def call(route,method,**params):
            client=http.client.HTTPConnection(host.hostname,host.port,timeout=29)
            try:
                body=json.dumps(dict(jsonrpc="2.0",id=1,method=method,params=params))
                client.request("POST",route,body,{"Content-Type":"application/json","Authorization":"Bearer "+token})
                response=client.getresponse()
                assert response.status==200, (route,method,response.status)
                return json.loads(response.read())["result"]
            finally: client.close()
        for route in ("/algomaker-motor","/mcp"):
            call(route,"initialize",protocolVersion="2025-06-18",capabilities={},clientInfo=dict(name="syfra-test",version="1"))
            print(route, [t["name"] for t in call(route,"tools/list")["tools"]],flush=True)
        r=call("/algomaker-motor","tools/call",name="capacidades",arguments={"grupo":"generator"})
        assert not r.get("isError")
        for name,args in ((mcp.EXPLORE,{"profile":profile}),(mcp.NAME,{"profile":profile,"explicitFields":list(profile)})):
            r=call("/mcp","tools/call",name=name,arguments=args)
            if r.get("isError"):
                print(name,ascii(r["content"][0]["text"][:260]),flush=True)
                raise AssertionError("MCP rejected test")
            result=json.loads(r["content"][0]["text"])
            if name==mcp.EXPLORE:
                assert result["profile"]["factoryCpuCores"]==2
                print("compiled",result["model"]["engine"],result["model"]["version"],flush=True)
            else: assert result.get("awaitingResearchConfirmation")
        return dict(outcome="tool_called",message="")
    with patch.object(service,"run_agent",synthetic_agent):
        result=service.interpret(state,ident,1,safe_controller)
    print("preview",result["status"],flush=True)
    if result["status"]!="clarification": print(ascii(str(result.get("message"))[:200]))
    assert result["status"]=="clarification" and result["profile"]["factoryCpuCores"]==2
    assert result["profile"]["whatIf"]==profile["whatIf"] and "receipt" not in result
    print("PASS: temporary V6 T8/T16 WhatIf preview only; no campaign dispatched")

if __name__=="__main__":
    if not __debug__: raise RuntimeError("Assertions required")
    with tempfile.TemporaryDirectory(prefix="syfra-mcp-test-") as work:
        probe(work, sys.argv[1] if len(sys.argv) > 1 else None)
