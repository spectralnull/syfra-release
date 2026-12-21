"""Exercise native research through stdin, the actual MCP listener and the draft export contract."""
import json
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"engine"))
import desktop_research as research

RUNTIME = Path(os.environ.get("SYFRA_MONITOR_RUNTIME", ROOT/"runtime")).resolve()
CONFIG = dict(provider="codex", model="", mcpMode="none", mcpUrl="", mcpTools=[])
TEXT = "Use candles fechados da Bybit. Admita a entrada até 120 segundos após o fechamento. Use 2 núcleos no Factory."

# Stand-in CLIs speak the same output and ToolServer protocols as codex exec/claude -p.
# No vendor calls or provider credentials are required.
CLI = '''
import json, os, sys
from pathlib import Path
from urllib.request import Request, urlopen
args=sys.argv[1:]
prompt=json.loads(sys.stdin.buffer.read())
assert "120 segundos" in prompt["pedido"] and prompt["destinoSelecionado"] == "paper"
assert "SYFRA_BINGX_SECRET" not in os.environ
assert "example-key" not in str(args)
if "--mcp-config" in args:
    assert os.environ.get("ANTHROPIC_API_KEY")=="example-key" and "CODEX_API_KEY" not in os.environ
    servers=json.loads(Path(args[args.index("--mcp-config")+1]).read_bytes())["mcpServers"]
    url=servers["syfra"]["url"]
    assert servers["research_custom"]["headers"]["Authorization"]=="Bearer ${SYFRA_RESEARCH_MCP_TOKEN}"
    assert "--strict-mcp-config" in args and "--disable-slash-commands" in args
else:
    assert os.environ.get("CODEX_API_KEY")=="example-key" and "ANTHROPIC_API_KEY" not in os.environ
    url=json.loads(next(x.split("=",1)[1] for x in args if x.startswith("mcp_servers.syfra.url=")))
    assert "--ignore-user-config" in args and "read-only" in args
auth=os.environ["SYFRA_REQUEST_CAPABILITY"]
def rpc(method,params):
    body=json.dumps({"jsonrpc":"2.0","id":1,"method":method,"params":params}).encode()
    req=Request(url,data=body,headers={"Content-Type":"application/json","Authorization":"Bearer "+auth})
    return json.loads(urlopen(req,timeout=5).read())["result"]
assert "tools" in rpc("tools/list",{})
assert not rpc("tools/call",{"name":"explorar_mineracao","arguments":{}})["isError"]
assert not rpc("tools/call",{"name":"iniciar_pesquisa","arguments":{"profile":{"entryWindowSeconds":120,"factoryCpuCores":2},"explicitFields":["entryWindowSeconds","factoryCpuCores"]}})["isError"]
reply={"outcome":"tool_called","message":"ok"}
if "--mcp-config" in args:
    print(json.dumps({"structured_output":reply}))
else:
    Path(args[args.index("--output-last-message")+1]).write_text(json.dumps(reply))
'''


class CodexWindowsNodeTests(unittest.TestCase):
    def test_npm_uses_pinned_bundled_runtime_even_without_system_node(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            release = Path(directory)
            node = release / "runtime/node/node.exe"
            node.parent.mkdir(parents=True)
            node.write_bytes(b"private runtime test")
            digest = hashlib.sha256(node.read_bytes()).hexdigest()
            (release / "release.json").write_text(json.dumps({"windowsNodeExecutableSha256":digest}))
            self.assertEqual(research.codex_node(release), str(node))
            node.write_bytes(b"changed")
            with self.assertRaises(research.ResearchIssue):
                research.codex_node(release)


@unittest.skipUnless((RUNTIME/"syfra").is_dir(), "prepare release runtime first")
class DesktopResearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        research.load_runtime(RUNTIME)

    def payload(self, **kwargs):
        return dict(text=TEXT, agentConfig=CONFIG.copy(), apiKey="example-key", mcpToken="", target=research.PAPER) | kwargs

    def test_both_agents_roundtrip_through_tools_and_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake=Path(tmp)/"cli.py"
            fake.write_text(CLI)
            with patch.object(research, "agent_executable", return_value=[sys.executable, str(fake)]), patch.dict(os.environ, {"SYFRA_BINGX_SECRET":"must-stay-in-parent"}):
                for provider in ("codex", "claude"):
                    with self.subTest(provider=provider):
                        config=CONFIG | dict(provider=provider, mcpMode="custom", mcpUrl="https://example.invalid/mcp", mcpTools=["lookup"])
                        result=research.interpret(self.payload(agentConfig=config, mcpToken="test-token"), RUNTIME)
                        profile=result["campaign_export"]["profile"]
                        self.assertEqual((profile["entryWindowSeconds"], profile["factoryCpuCores"]), (120, 2))
                        self.assertEqual(result["campaign_export"]["target"], research.PAPER)
                        self.assertNotIn("example-key", json.dumps(result))

    def test_two_hour_paper_sweep_preserves_bar_and_entry_window(self):
        from research_profile import capabilities
        text = "Avalie o Liquidity Sweep em candles fechados de 2 horas. Admita a entrada até 120 segundos após o fechamento."
        profile = {"timeframe": "2h", "entryWindowSeconds": 120}
        accepted = research.validate_profile(text, profile, list(profile), capabilities())
        self.assertEqual((accepted["timeframe"], accepted["entryWindowSeconds"]), ("2h", 120))
        with self.assertRaisesRegex(ValueError, "2h"):
            research.validate_profile(text, dict(profile, timeframe="15m"), list(profile), capabilities())

    def test_fabricated_success_and_clarification_do_not_start_anything(self):
        with self.assertRaisesRegex(research.ResearchIssue, "proposta"):
            research.interpret(self.payload(), RUNTIME, lambda *args:dict(outcome="tool_called", message="Iniciei"))
        with self.assertRaisesRegex(research.ResearchIssue, "núcleos"):
            research.interpret(self.payload(), RUNTIME, lambda *args:dict(outcome="clarification", message="Quantos núcleos?"))

    def test_misrouting_and_changed_parameters_are_rejected(self):
        from research_profile import capabilities
        with self.assertRaisesRegex(research.ResearchIssue, "live"):
            research.interpret(self.payload(text="Execute na conta BingX Mainnet."), RUNTIME,
                               lambda *args:self.fail("must refuse before contacting an agent"))
        self.assertEqual(research.destination("Use a conta 00-paper-wallet como destino.")["accountId"], "00-paper-wallet")
        with self.assertRaisesRegex(ValueError, "120"):
            research.validate_profile(TEXT, {"entryWindowSeconds":12, "factoryCpuCores":2},
                                      ["entryWindowSeconds", "factoryCpuCores"], capabilities())
        with self.assertRaisesRegex(ValueError, "risco|6R"):
            research.validate_profile("Stop no pavio com alvo de 6R.", {"exitMode":"sweep_wick_3r"}, ["exitMode"], capabilities())
        self.assertIsNone(research.destination("Use as velas da Bybit Linear e execute no Monitor local (paper).")["accountId"])
        self.assertEqual(research.destination("Use a conta minha-carteira simulada como destino.")["accountId"], "minha-carteira")
        for live in ("Abra ordens reais na corretora.", "Envie as ordens à Binance Futures."):
            with self.assertRaises(research.ResearchIssue):
                research.destination(live)
        self.assertIsNone(research.destination("Analise dados Bybit Linear de 15m.")["accountId"])

    def test_command_rejects_injected_secret_fields(self):
        with self.assertRaisesRegex(research.ResearchIssue, "inválido"):
            research.interpret(self.payload(apiSecret="should-never-be-here"), RUNTIME)
