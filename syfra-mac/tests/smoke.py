"""Use the built web server, a temporary home, no live accounts and a Paper wallet."""
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from uuid import uuid4

HERE = Path(__file__).resolve().parents[1]
sys.path.append(str(HERE))
from tools.install import unpack


class Panel(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="Syfra Mac ")
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        root = home/"release/runtime"
        doc = unpack(root)
        self.assertEqual(doc["engine"]["version"], "0.0.223")
        for name in doc["files"]:
            self.assertNotIn(Path(name).name, ("accounts.json", "control.token", "auth.json", ".env.local", "execution.env"))
        self.assertNotIn("/proc/self/net/tcp", (root/"server.mjs").read_text())
        state = home/"Library/Application Support/Syfra/state"
        state.mkdir(mode=0o700, parents=True)
        self.state = state
        bin_dir = home/"bin"
        bin_dir.mkdir()
        (bin_dir/"python3").symlink_to(sys.executable)
        env = dict(HOME=str(home), PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
                   PYTHONPATH=os.pathsep.join(str(root/p) for p in ("quantinsight-lite/src","syfra","zustmme",".")),
                   QUANTINSIGHT_ROOT=str(root/"quantinsight-lite"), PYTHONNOUSERSITE="1",
                   PYTHONDONTWRITEBYTECODE="1", SYFRA_STRATEGY_RUNTIME_DIR=str(root/"zustmme"),
                   SYFRA_STRATEGY_STATE_DIR=str(state), SYFRA_EXECUTION_DIR=str(state/"live"),
                   SYFRA_EXECUTION_PYTHON=sys.executable, ALGOMAKER_PYTHON=sys.executable)
        proc = subprocess.Popen([shutil.which("node"),root/"server.mjs"], cwd=root/"syfra", env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        def close():
            proc.terminate()
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stderr.close()
        self.addCleanup(close)
        receipt = state / "mac-session.json"
        for _ in range(100):
            if proc.poll() is not None:
                self.fail(proc.stderr.read().decode()[:1000])
            if receipt.is_file():
                break
            time.sleep(.1)
        self.assertTrue(receipt.is_file())
        self.assertEqual(receipt.stat().st_mode & 0o777, 0o600)
        self.receipt = json.loads(receipt.read_bytes())
        self.headers = {"Cookie":"syfra_mac=" + self.receipt["secret"], "Sec-Fetch-Site":"same-origin",
                        "Origin":"http://127.0.0.1:18474", "Content-Type":"application/json"}

    def request(self, path, status=200, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1",18474,timeout=25)
        try:
            conn.request("POST" if body else "GET", path, json.dumps(body) if body else None,
                         headers={**self.headers, **headers})
            with conn.getresponse() as resp:
                raw = resp.read()
                self.assertEqual(resp.status, status, (path, resp.status, raw[:280]))
                return json.loads(raw) if status == 200 and path.startswith("/api/") else raw
        finally:
            conn.close()

    def test_terminal(self):
        self.assertEqual(self.request("/_syfra/ready",Cookie="").decode(),self.receipt["proof"])
        self.assertIn(b"<title>syfra",self.request("/"))
        if os.environ.get("PLAYWRIGHT_MODULE"):
            subprocess.run(["node",HERE/"tests/browser.mjs"],text=True,check=True,
                           input=self.receipt["secret"],timeout=50)
        self.request("/",403,Cookie="")
        self.request("/api/execution",403,Cookie="syfra_mac="+"0"*64)
        self.request("/api/execution",403,Origin="https://other.invalid")
        self.request("/api/execution",403,**{"X-Forwarded-For":"127.0.0.1"})
        self.request("/api/execution",403,Host="localhost:18474")
        self.request("/../syfra/execution/store.py",404)
        self.request("/../server.mjs",404)
        self.request("/%2E%2E/server.js",404)
        self.assertIn("available",self.request("/api/strategies/control"))
        self.assertEqual(self.request("/api/execution")["paper"]["wallets"],[])
        data = dict(action="paper-create", walletId="desk", initialCapitalUsdt="1500", expectedRevision=0,
                    requestId=str(uuid4()))
        self.request("/api/execution",403,data,**{"Sec-Fetch-Site":"cross-site"})
        self.request("/api/execution?scope=live",400,data)
        self.request("/api/execution",403,dict(action="disarm",accountId="desk",expectedRevision=0,requestId=str(uuid4())))
        result = self.request("/api/execution",200,data)
        self.assertEqual(result["paper"]["revision"],1)
        self.assertEqual(self.request("/api/execution",200,data)["paper"]["revision"],1)
        self.assertEqual(len(self.request("/api/execution")["paper"]["wallets"]),1)
        self.assertFalse((self.state/"live/accounts.json").exists())
        self.request("/api/syfra/power",400,dict(action="stop",confirmed=False,revision="a"*64))


if __name__ == "__main__":
    unittest.main(verbosity=2)
