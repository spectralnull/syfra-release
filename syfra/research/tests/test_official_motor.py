import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from research.official_motor import OfficialMotor


class OfficialMotorTest(unittest.TestCase):
    def test_only_successful_native_capabilities_can_attest_the_session(self):
        peer = """#!/usr/bin/env python3
import json, sys
calls = 0
for line in sys.stdin:
    packet = json.loads(line)
    if "id" not in packet:
        continue
    if packet["method"] == "tools/list":
        result = {"tools": [{"name":"capacidades"}, {"name":"exec_kill"}]}
    elif packet["method"] == "tools/call":
        calls += 1
        result = {"content": [{"type":"text", "text":json.dumps({"ok": calls > 1})}]}
    else:
        result = {"serverInfo":{"name":"algomaker"}}
    print(json.dumps({"jsonrpc":"2.0", "id":packet["id"], "result":result}), flush=True)
"""
        with TemporaryDirectory() as temp:
            binary = Path(temp) / "stdio-peer"
            binary.write_text(peer)
            binary.chmod(0o700)
            m = OfficialMotor(binary)
            self.addCleanup(m.close)
            def packet(i, method, **params):
                return m.invoke({"jsonrpc":"2.0", "id":i, "method":method, "params":params})
            self.assertIn("serverInfo", packet(1, "initialize")["result"])
            self.assertEqual(packet(2, "tools/list")["result"]["tools"], [{"name":"capacidades"}])
            self.assertIn("error", packet(3, "tools/call", name="exec_kill"))
            packet(4, "tools/call", name="capacidades", arguments={"grupo":"generator"})
            self.assertFalse(m.capabilities_read)
            packet(5, "tools/call", name="capacidades", arguments={"grupo":"generator"})
            self.assertTrue(m.capabilities_read)
            m.close()
            self.assertFalse(m.capabilities_read)
