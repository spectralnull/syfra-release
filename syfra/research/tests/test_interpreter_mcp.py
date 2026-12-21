"""Exercise the research CLI launch contracts offline, without a login or model call."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research.interpreter import run_agent, run_codex
from research.journal import ResearchError


class InterpreterMcpTests(unittest.TestCase):
    def run_config(self, config, env, fake_process):
        row = {"agent_config": json.dumps(config), "body": "Pedido do operador", "answers": "[]"}
        with patch.dict(os.environ, env, clear=True), \
                patch("research.interpreter.shutil.which", lambda name: "/usr/bin/" + name), \
                patch("research.interpreter.subprocess.run", side_effect=fake_process):
            return run_agent({}, row, "http://127.0.0.1:48123/mcp", "internal-capability")

    def test_claude_custom_mcp_uses_named_tools_and_structured_reply(self):
        endpoint = "https://catalog.example/mcp"
        config = {"provider": "claude", "model": "sonnet", "mcpMode": "custom", "mcpUrl": endpoint,
                  "mcpTools": ["lookup", "search"]}
        host_env = {"SYFRA_RESEARCH_CLAUDE_API_KEY": "test-claude",
                    "SYFRA_RESEARCH_CODEX_API_KEY": "unrelated", "SYFRA_BYBIT_SECRET": "unrelated",
                    "SYFRA_RESEARCH_MCP_URL": endpoint, "SYFRA_RESEARCH_MCP_TOKEN": "catalog-token"}
        reply = {"outcome": "clarification", "message": "Qual intervalo?"}

        def process(args, *, env, input, **_):
            self.assertEqual(env["ANTHROPIC_API_KEY"], "test-claude")
            self.assertNotIn("unrelated", env.values())
            self.assertEqual(env["ENABLE_CLAUDEAI_MCP_SERVERS"], "false")
            self.assertIn("--strict-mcp-config", args)
            self.assertEqual(args[args.index("--permission-mode") + 1], "dontAsk")
            self.assertEqual(args[args.index("--tools") + 1], "")
            self.assertEqual(args[args.index("--model") + 1], "sonnet")
            agent = json.loads(args[args.index("--agents") + 1])["syfra"]
            self.assertEqual(set(agent["tools"]), {"mcp__syfra__iniciar_pesquisa", "mcp__syfra__explorar_mineracao",
                              "mcp__algomaker_motor__capacidades", "mcp__algomaker_motor__chip",
                              "mcp__algomaker_motor__destinos_listar", "mcp__research_custom__lookup",
                              "mcp__research_custom__search", "StructuredOutput"})
            work = Path(args[args.index("/result") - 1])
            catalog = json.loads((work / "mcp.json").read_text())["mcpServers"]
            self.assertEqual(set(catalog), {"algomaker_motor", "syfra", "research_custom"})
            self.assertEqual(catalog["syfra"]["headers"], {"Authorization": "Bearer ${SYFRA_REQUEST_CAPABILITY}"})
            self.assertEqual(catalog["research_custom"], {"type": "http", "url": endpoint,
                             "headers": {"Authorization": "Bearer ${SYFRA_RESEARCH_MCP_TOKEN}"}})
            self.assertEqual(env["SYFRA_RESEARCH_MCP_TOKEN"], "catalog-token")
            self.assertEqual(json.loads(input)["pedido"], "Pedido do operador")
            for private in ("internal-capability", "catalog-token", "test-claude", "Pedido do operador"):
                self.assertNotIn(private, " ".join(args))
            return subprocess.CompletedProcess(args, 0, json.dumps({"structured_output": reply}), "")

        self.assertEqual(self.run_config(config, host_env, process), reply)

    def test_codex_custom_url_cannot_reuse_another_servers_token(self):
        config = {"provider": "codex", "model": "test-model", "mcpMode": "custom",
                  "mcpUrl": "https://other.example/mcp", "mcpTools": ["lookup"]}
        host_env = {"SYFRA_RESEARCH_CODEX_API_KEY": "test", "SYFRA_RESEARCH_MCP_TOKEN": "catalog-secret",
                    "SYFRA_RESEARCH_MCP_URL": "https://catalog.example/mcp"}

        def process(args, *, env, **_):
            self.assertNotIn("SYFRA_RESEARCH_MCP_TOKEN", env)
            self.assertNotIn("mcp_servers.research_custom.bearer_token_env_var", " ".join(args))
            self.assertIn('mcp_servers.research_custom.enabled_tools=["lookup"]', args)
            self.assertEqual(args[args.index("--model") + 1], "test-model")
            path = Path(args[args.index("/result") - 1]) / "reply.json"
            path.write_text(json.dumps({"outcome": "tool_called", "message": "OK"}))
            return subprocess.CompletedProcess(args, 0, "", "")

        self.assertEqual(self.run_config(config, host_env, process)["outcome"], "tool_called")

    def test_claude_with_host_login_and_no_optional_mcp_rejects_free_text(self):
        config = {"provider": "claude", "model": "", "mcpMode": "none", "mcpUrl": "", "mcpTools": []}
        with tempfile.TemporaryDirectory() as home:
            auth = Path(home) / ".credentials.json"
            auth.write_text("{}")

            def process(args, **_):
                self.assertIn(str(auth), args)
                self.assertNotIn(home, args)
                self.assertNotIn("--model", args)
                work = Path(args[args.index("/result") - 1])
                servers = json.loads((work / "mcp.json").read_text())["mcpServers"]
                self.assertEqual(set(servers), {"algomaker_motor", "syfra"})
                return subprocess.CompletedProcess(args, 0, '{"result":"Aceito"}', "")

            with self.assertRaisesRegex(ResearchError, "resposta estruturada"):
                self.run_config(config, {"SYFRA_RESEARCH_CLAUDE_HOME": home}, process)

    def test_url_only_allows_all_tools_of_the_custom_server(self):
        host_env = {"SYFRA_RESEARCH_CLAUDE_OAUTH_TOKEN": "test-oauth", "SYFRA_RESEARCH_CODEX_API_KEY": "test-codex"}
        reply = {"outcome": "tool_called", "message": "OK"}
        for provider in ("codex", "claude"):
            with self.subTest(provider=provider):
                config = {"provider": provider, "model": "", "mcpMode": "custom",
                          "mcpUrl": "https://catalog.example/mcp", "mcpTools": []}

                def process(args, *, env, **_):
                    if provider == "claude":
                        self.assertEqual(env["CLAUDE_CODE_OAUTH_TOKEN"], "test-oauth")
                        tools = json.loads(args[args.index("--agents") + 1])["syfra"]["tools"]
                        self.assertIn("mcp__research_custom__*", args)
                        self.assertEqual([tool for tool in tools if "*" in tool], ["mcp__research_custom__*"])
                    else:
                        self.assertNotIn("mcp_servers.research_custom.enabled_tools", " ".join(args))
                        self.assertIn("mcp_servers.syfra.enabled_tools", " ".join(args))
                        path = Path(args[args.index("/result") - 1]) / "reply.json"
                        path.write_text(json.dumps(reply))
                    return subprocess.CompletedProcess(args, 0, json.dumps({"structured_output": reply}), "")

                self.assertEqual(self.run_config(config, host_env, process), reply)

    def test_official_catalogs_and_one_campaign_destination(self):
        url = "http://127.0.0.1:48123/mcp"
        thesis = "Consulte o período da média móvel no catálogo."
        reply = {"outcome": "tool_called", "message": "Aceito no controlador simulado."}

        def fake_process(args, *, env, input, **_):
            values = (args[i + 1] for i, arg in enumerate(args[:-1]) if arg == "-c")
            config = {key: json.loads(value) for key, value in (item.split("=", 1) for item in values)}
            self.assertEqual(config["mcp_servers.algomaker.url"], "https://algomakers.com/mcp")
            self.assertFalse(config["mcp_servers.algomaker.required"])
            self.assertEqual(config["mcp_servers.algomaker.enabled_tools"], ["algomaker_comecar"])
            self.assertNotIn("mcp_servers.algomaker.bearer_token_env_var", config)
            self.assertEqual(config["mcp_servers.algomaker_motor.url"], "http://127.0.0.1:48123/algomaker-motor")
            self.assertTrue(config["mcp_servers.algomaker_motor.required"])
            self.assertEqual(set(config["mcp_servers.algomaker_motor.enabled_tools"]),
                             {"capacidades", "chip", "destinos_listar"})
            self.assertEqual(config["mcp_servers.syfra.url"], url)
            self.assertEqual(set(config["mcp_servers.syfra.enabled_tools"]),
                             {"iniciar_pesquisa", "explorar_mineracao"})
            for server in ("syfra", "algomaker_motor"):
                key = config[f"mcp_servers.{server}.bearer_token_env_var"]
                self.assertEqual(env[key], "token-local-do-teste")
            self.assertNotIn("token-local-do-teste", " ".join(args))
            self.assertNotIn(thesis, " ".join(args))
            self.assertEqual(json.loads(input)["pedido"], thesis)
            # bubblewrap mounts a private writable directory as /result.
            result_dir = Path(args[args.index("/result") - 1])
            (result_dir / "reply.json").write_text(json.dumps(reply))
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch.dict(os.environ, {"SYFRA_RESEARCH_CODEX_API_KEY": "simulated"}, clear=True), \
                patch("research.interpreter.shutil.which", lambda name: "/usr/bin/" + name), \
                patch("research.interpreter.subprocess.run", side_effect=fake_process):
            self.assertEqual(run_codex({}, {"answers": "[]", "body": thesis}, url, "token-local-do-teste"), reply)

    def test_required_local_motor_startup_failure_is_reported(self):
        with patch.dict(os.environ, {"SYFRA_RESEARCH_CODEX_API_KEY": "simulated"}, clear=True), \
                patch("research.interpreter.shutil.which", lambda name: "/usr/bin/" + name), \
                patch("research.interpreter.subprocess.run", return_value=subprocess.CompletedProcess(
                    [], 1, "", "MCP startup failed for algomaker_motor"
                )):
            with self.assertRaisesRegex(ResearchError, "MCP do motor local"):
                run_codex({}, {"answers": "[]", "body": "dados sintéticos"}, "http://127.0.0.1:1/mcp", "token")
