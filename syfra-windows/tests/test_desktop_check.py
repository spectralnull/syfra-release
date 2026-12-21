"""Desktop verification must use the selected destination and return only safe status."""
from email.message import Message
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))
import desktop_check as checks

checks.install_runtime()
runtime = Path(os.environ.get("SYFRA_MONITOR_RUNTIME", ROOT / "runtime")) / "syfra"
sys.path.insert(0, str(runtime))


class Response(BytesIO):
    def __init__(self, payload, media="application/json", session_id=None):
        super().__init__(payload)
        self.headers = Message()
        self.headers["Content-Type"] = media
        if session_id:
            self.headers["Mcp-Session-Id"] = session_id


class DesktopCheckTests(unittest.TestCase):
    def test_signed_reads_use_only_selected_environment(self):
        for venue, env, classname in (("bingx","vst","BingX"), ("bybit","testnet","Bybit")):
            with self.subTest(venue=venue), patch(f"execution.{venue}.{classname}") as adapter:
                client = adapter.return_value
                client.call.return_value = {"userID": "opaque-uid", "uid":"opaque-uid"}
                reply = checks.account_check(dict(venue=venue, environment=env, apiKey="test-key", apiSecret="test-secret"))
                adapter.assert_called_once_with(venue, env, "test-key", "test-secret", False)
                client.identity.assert_called_once_with("opaque-uid")
                if venue == "bybit":
                    client._sync_clock.assert_called_once()
                    client.call.assert_called_once_with("GET", "user/query-api", {})
                else:
                    self.assertEqual([c.args[0] for c in client.call.call_args_list], ["swap/v2/server/time", "account/v1/uid"])
                self.assertNotIn("opaque-uid",reply)
                self.assertNotIn("test-key",reply)

    def test_custom_mcp_checks_catalog_and_authenticates_only_to_selected_endpoint(self):
        requests = []
        def opened(req, *, timeout):
            requests.append(req)
            self.assertEqual(req.full_url, "https://desk.example/mcp")
            self.assertEqual(req.get_header("Authorization"),"Bearer custom-secret")
            if len(requests) > 1:
                self.assertEqual(req.get_header("Mcp-session-id"), "test-id")
            if req.method == "DELETE" or len(requests)==2:
                return Response(b"")
            msg = json.loads(req.data)
            self.assertIn(msg["method"], ("initialize", "tools/list"))
            if len(requests)==1:
                return Response(b'{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-06-18","capabilities":{"tools":{}}}}',session_id="test-id")
            if len(requests)==3:
                data=b'event: message\r\ndata: {"jsonrpc":"2.0","id":2,"result":{"tools":[],"nextCursor":"more"}}\r\n\r\n'
                return Response(data,"text/event-stream")
            self.assertEqual(msg["params"]["cursor"],"more")
            return Response(b'{"jsonrpc":"2.0","id":3,"result":{"tools":[{"name":"read"}]}}')
        with patch.object(checks, "build_opener", return_value=Mock(open=opened)):
            result=checks.mcp_check(dict(mcpMode="custom",mcpUrl="https://desk.example/mcp",mcpTools=["read"],mcpToken="custom-secret"))
        self.assertEqual(len(requests),5)
        self.assertNotIn("custom-secret",result)

    def test_official_mcp_never_receives_custom_token(self):
        def stopped(req, **_):
            self.assertIsNone(req.get_header("Authorization"))
            self.assertEqual(req.full_url,checks.OFFICIAL_MCP)
            raise checks.CheckError("stopped")
        with patch.object(checks,"build_opener",return_value=Mock(open=stopped)),self.assertRaisesRegex(checks.CheckError,"stopped"):
            checks.mcp_check(dict(mcpMode="official",mcpUrl="",mcpTools=[],mcpToken="other-server"))
        with self.assertRaises(checks.CheckError):
            checks.FixedEndpoint().redirect_request(None)

    def test_incompatible_inputs_cannot_contact_account(self):
        with patch("execution.bybit.Bybit") as constructor, self.assertRaises(checks.CheckError):
            checks.account_check(dict(venue="bybit",environment="vst",apiKey="k",apiSecret="s"))
        constructor.assert_not_called()
        with self.assertRaises(checks.CheckError):
            checks.run("submit-order",{})
