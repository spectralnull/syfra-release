"""Exercise the native MCP wire protocol with a private, local stdio fixture."""
import concurrent.futures
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
RUNTIME = Path(os.environ.get("SYFRA_MONITOR_RUNTIME", BASE / "runtime"))
sys.path[:0] = [str(BASE / "engine"), str(RUNTIME / "syfra")]
try:
    from desktop_motor import DesktopMotor, child_env
except ModuleNotFoundError as exc:
    if exc.name not in ("research", "research.official_motor"):
        raise
    raise unittest.SkipTest("Prepare the shared runtime for AlgoMaker MCP research") from None

PEER = """
import json, sys, time
for line in sys.stdin:
    p = json.loads(line)
    if "id" not in p:
        continue
    if p["method"] == "tools/list":
        result = {"tools": [{"name":"capacidades"}, {"name":"write_account"}]}
    elif p["method"] == "tools/call":
        if p["params"]["arguments"].get("wait"):
            time.sleep(4)
        result = {"content": [{"type":"text", "text":json.dumps({"ok":p["params"]["arguments"].get("ok")})}]}
    elif p["method"] == "ping":
        result = {"payload": "a"*8192}
    else:
        result = {"capabilities":{"tools":{}}}
    print(json.dumps({"jsonrpc":"2.0","id":p["id"],"result":result}), flush=True)
"""


class DesktopMotorTest(unittest.TestCase):
    def setUp(self):
        self.motor = DesktopMotor()
        self.motor.command = [sys.executable, "-I", "-B", "-c", PEER]
        self.addCleanup(self.motor.close)

    def rpc(self, method, ident=1, **params):
        packet = {"jsonrpc": "2.0", "method": method, "params": params}
        if ident is not None:
            packet["id"] = ident
        return self.motor.invoke(packet)

    def test_allowlist_and_actual_attestation_across_request_threads(self):
        self.assertIn("error", self.rpc("tools/list"))
        self.assertIn("error", self.rpc("tools/call", name="write_account"))
        with concurrent.futures.ThreadPoolExecutor() as thread:
            self.assertIn("result", thread.submit(self.rpc, "initialize").result())
        self.assertIsNone(self.rpc("notifications/initialized", None))
        self.assertEqual(self.rpc("tools/list")["result"]["tools"], [{"name": "capacidades"}])
        self.assertFalse(self.motor.capabilities_read)
        self.rpc("tools/call", name="capacidades", arguments={"ok": False})
        self.assertFalse(self.motor.capabilities_read)
        self.rpc("tools/call", name="capacidades", arguments={"ok": True})
        self.assertTrue(self.motor.capabilities_read)
        self.motor.close()
        self.assertFalse(self.motor.capabilities_read)
        self.assertIn("error", self.rpc("tools/list"))

    def test_excessive_reply_ends_session(self):
        self.motor.MAX_REPLY = 4096
        self.rpc("initialize")
        with self.assertRaises(ValueError):
            self.rpc("ping")
        self.assertIsNone(self.motor.proc)

    def test_timeout_ends_session(self):
        self.rpc("initialize")
        self.motor.TIMEOUT = .05
        with self.assertRaises(TimeoutError):
            self.rpc("tools/call", name="capacidades", arguments={"wait": True})
        self.assertIsNone(self.motor.proc)
        self.assertIsNone(self.motor.loop)

    def test_env_excludes_auth_for_agents_and_venues(self):
        with patch.dict(os.environ, {"CODEX_API_KEY": "test", "SYFRA_BYBIT_KEY":"test", "SYFRA_MCP_TOKEN":"test"}):
            self.assertTrue({"CODEX_API_KEY", "SYFRA_BYBIT_KEY", "SYFRA_MCP_TOKEN"}.isdisjoint(child_env()))


if __name__ == "__main__":
    unittest.main()
