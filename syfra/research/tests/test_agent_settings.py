import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from research import journal
from research.agent_settings import defaults, request_config, validate_config
from research.service import interpret, research_settings
from research.tests.test_service import DEFAULT, EXAMPLE, PaperController, call_tool


class ResearchAgentSettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.custom = {**defaults(), "provider": "claude", "model": "sonnet",
                       "mcpMode": "custom", "mcpUrl": "https://mcp.example/tools?project_ref=test"}

    def save(self, config):
        with patch("research.service.read_json_command", return_value=config):
            return research_settings(self.root, update=True)

    def command(self):
        return {"requestId": str(uuid4()), "expectedRevision": 0, "text": "Pesquise esta estratégia."}

    def test_settings_are_pinned_when_submitting_and_reusing_request_id(self):
        first = self.command()
        self.assertEqual(research_settings(self.root)["config"], defaults())
        self.assertEqual(journal.submit(self.root, first)["agent"]["provider"], "codex")
        self.assertEqual(self.save(self.custom)["config"], self.custom)
        self.assertEqual(research_settings(self.root)["config"], self.custom)
        self.assertEqual(journal.submit(self.root, first)["agent"]["provider"], "codex")
        second = self.command()
        received = journal.submit(self.root, second)
        self.assertEqual(received["agent"], {"provider": "claude", "model": "sonnet", "mcpMode": "custom"})
        self.assertNotIn("mcp.example", json.dumps(received))
        self.save(defaults())
        with journal.session(self.root) as db:
            row = journal.get(db, second["requestId"])
            self.assertEqual(request_config(row), self.custom)
            db.execute("UPDATE requests SET status='clarification', message='Qual período?' WHERE id=?", (row["id"],))
        answer = journal.submit(self.root, {**second, "version": 1, "answer": "60 dias"})
        self.assertEqual(answer["agent"], received["agent"])

    def test_invalid_setting_preserves_last_saved_config(self):
        self.save(self.custom)
        for updates in (
            {"mcpUrl": "https://agent:secret@example.com/mcp"},
            {"mcpUrl": "https://example.com/mcp?access_token=secret"},
            {"mcpUrl": "https://example.com/${SYFRA_REQUEST_CAPABILITY}"},
            {"mcpUrl": "http://remote.example/mcp"}, {"mcpUrl": "file:///bin/false"},
            {"mcpTools": ["*"]}, {"mcpTools": ["tool", "tool"]}, {"mcpMode": "other"},
            {"provider": "unknown"}, {"model": "--option"}, {"apiKey": "ignored"},
        ):
            with self.subTest(updates=updates), self.assertRaises(journal.ResearchError):
                self.save({**self.custom, **updates})
        self.assertEqual(research_settings(self.root)["config"], self.custom)
        local = {**self.custom, "mcpUrl": "http://[::1]:8071/mcp", "mcpTools": ["lookup", "ts.daily"]}
        self.assertEqual(validate_config(local), local)

    def test_old_request_keeps_its_original_default_after_migration(self):
        cmd = self.command()
        journal.submit(self.root, cmd)
        with closing(sqlite3.connect(self.root / "research" / "requests.sqlite3")) as db, db:
            db.execute("ALTER TABLE requests DROP COLUMN agent_config")
            db.execute("DROP TABLE research_settings")
        self.save(self.custom)
        self.assertEqual(journal.submit(self.root, cmd)["agent"]["provider"], "codex")
        self.assertEqual(journal.submit(self.root, self.command())["agent"]["provider"], "claude")

    def test_both_agents_reach_the_same_guarded_campaign_dispatch(self):
        controller = PaperController()
        for config in (defaults(), self.custom):
            with self.subTest(provider=config["provider"]), patch("research.mcp.OfficialMotor") as motor:
                self.save(config)
                cmd = {**self.command(), "text": EXAMPLE, "expectedRevision": controller.revision}
                journal.submit(self.root, cmd)
                motor.return_value.capabilities_read = False

                def simulated_cli(selected, manifest, row, url, bearer):
                    self.assertEqual(selected, config)
                    self.assertTrue(call_tool(url, bearer, DEFAULT)["isError"])
                    motor.return_value.capabilities_read = True
                    self.assertFalse(call_tool(url, bearer, DEFAULT)["isError"])
                    return {"outcome": "tool_called", "message": ""}

                with patch("research.interpreter.interpret_with", side_effect=simulated_cli):
                    result = interpret(self.root, cmd["requestId"], 1, controller)
                self.assertEqual(result["status"], "accepted", result)
                self.assertEqual(result["agent"]["provider"], config["provider"])
                self.assertEqual(result["receipt"]["requestId"], cmd["requestId"])
