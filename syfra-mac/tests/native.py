"""In an isolated macOS CI account, run the actual LaunchAgent and quit only that agent."""
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys

if sys.platform != "darwin" or os.environ.get("GITHUB_ACTIONS") != "true":
    raise SystemExit("Use o workflow macOS com um usuário descartável.")
release = Path(sys.prefix)
root = release / "runtime"
sys.path.insert(0,str(root))
from syfra_mac import launch

assert not (launch.LIVE/"accounts.json").exists()
assert not (launch.LIVE/"accounts-bybit.json").exists()
assert launch.inspect("terminal") is None
try:
    startup = subprocess.run([sys.executable,"-E","-s","-B","-m","syfra_mac.launch"],cwd=root,
                             check=True,stdout=subprocess.PIPE, timeout=45)
    session = json.loads(startup.stdout)
    assert launch.inspect("terminal")["pid"] == str(session["pid"])
    conn = http.client.HTTPConnection("127.0.0.1",session["port"],timeout=20)
    conn.request("GET","/api/syfra/power",headers={"Cookie":"syfra_mac="+session["secret"]})
    reply = conn.getresponse()
    assert reply.status == 200 and not json.load(reply)["on"]
    conn.close()
    print("Painel do launchd verificado. Serviços financeiros inativos.")
finally:
    launch.stop("terminal")
