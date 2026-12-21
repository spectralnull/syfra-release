from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"deployment/service"), str(ROOT.parent/"syfra")]
import agent
import codex_session as session
from research.journal import ResearchError
from research.agent_settings import defaults


def login(value):
    return json.dumps({"auth_mode":"chatgpt","tokens":{"access_token":value,"refresh_token":"rotation-fixture"}}).encode()


class Login(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        for sub in ("config", "agents", "Syfra/tools"):
            (self.home/sub).mkdir(parents=True)
        (self.home/"Syfra/tools/codex.exe").touch()
        (self.home/"Syfra/tools/codex-code-mode-host.exe").touch()
        self.marker = self.home/"config/codex.configured"
        self.mode = "chatgpt-"+"a"*32
        self.private = self.home/"codex-sessions"/self.mode
        self.private.mkdir(parents=True)
        self.marker.write_text(self.mode)
        crypt = patch.object(session, "dpapi", lambda data, *, protect=False: data[::-1])
        crypt.start()
        self.addCleanup(crypt.stop)
        session.save_login(self.private,login("fixture"))

    def test_request_is_private_and_rotates_on_failure(self):
        with self.assertRaises(TimeoutError):
            with session.workspace(self.home,"codex") as (work, env):
                self.assertEqual(set(env), {"CODEX_HOME"})
                self.assertNotEqual(Path(env["CODEX_HOME"]), work)
                auth = Path(env["CODEX_HOME"])/"auth.json"
                self.assertEqual(auth.read_bytes(), login("fixture"))
                with self.assertRaises(ResearchError):
                    with session.workspace(self.home,"codex"):
                        self.fail("concurrent access")
                auth.write_bytes(login("rotated"))
                raise TimeoutError()
        self.assertFalse(auth.exists())
        self.assertEqual((self.private/"session.dpapi").read_bytes(),login("rotated")[::-1])

    def test_abandoned_profile_cleanup(self):
        path=self.private/"active/codex"
        path.mkdir(parents=True)
        (path/"auth.json").write_bytes(login("renewal"))
        session.recover_session(self.home)
        self.assertFalse(path.exists())
        self.assertEqual((self.private/"session.dpapi").read_bytes(),login("renewal")[::-1])

    def test_invalid_mode_and_credentials_fail_closed(self):
        for data in (b'{}',b'not-json',b'{"auth_mode":"apikey"}',b'{"tokens":{"access_token":"x"}}'):
            with self.assertRaises(ResearchError):
                session.save_login(self.private,data)
        (self.home/"agents/codex.dpapi").write_bytes(b"fixture")
        self.marker.write_text("../malformed")
        with self.assertRaises(ResearchError):
            with session.workspace(self.home, "codex"):
                self.fail("invalid mode used an API key")

    def test_existing_api_key_and_claude(self):
        self.marker.write_text("1")
        for name,key in (("codex","CODEX_API_KEY"), ("claude","ANTHROPIC_API_KEY")):
            (self.home/"agents"/(name+".dpapi")).write_bytes(b"fixture"[::-1])
            with session.workspace(self.home,name) as (_,env):
                self.assertEqual(env,{key:"fixture"})

    def test_incomplete_installation_stops_before_opening_credentials(self):
        tools = self.home/"Syfra/tools"
        with patch.dict(os.environ, PROGRAMFILES=str(self.home)), patch.object(agent, "workspace") as open_session:
            (tools/"claude.exe").touch()
            for name in ("codex-code-mode-host.exe", "codex.exe"):
                (tools/name).unlink()
                self.assertEqual(agent.missing_component("codex"), name)
                self.assertIsNone(agent.missing_component("claude"))
                with self.assertRaisesRegex(ResearchError, name):
                    agent.interpret_with(defaults(), {}, {}, "", "")
                open_session.assert_not_called()
                (tools/name).touch()
                self.assertIsNone(agent.missing_component("codex"))

    def test_exec_has_only_scoped_tools_and_no_inherited_credentials(self):
        def respond(args,**opts):
            env=opts["env"]
            for var in ("CODEX_API_KEY","OPENAI_API_KEY","OPENAI_BASE_URL"):
                self.assertNotIn(var,env)
            self.assertTrue((Path(env["CODEX_HOME"])/"auth.json").is_file())
            self.assertIn("read-only",args)
            self.assertIn("never",args)
            self.assertIn('forced_login_method="chatgpt"',args)
            self.assertIn("--ignore-user-config",args)
            self.assertIn("--ephemeral",args)
            self.assertNotIn("fixture-bearer",str(args))
            self.assertIn("mcp_servers.syfra.enabled_tools",str(args))
            self.assertNotIn("fixture-personal",str(env))
            (opts["cwd"]/"reply.json").write_text('{"outcome":"clarification","message":"ok"}')
        with patch.dict(os.environ,PROGRAMFILES=str(self.home),SYFRA_HOME=str(self.home),
                        CODEX_HOME="fixture-personal",OPENAI_API_KEY="fixture-personal"), \
                patch("agent.subprocess.run", side_effect=respond), \
                patch("research.interpreter.agent_prompt", return_value="test"):
            result = agent.interpret_with(defaults(), {}, {}, "http://127.0.0.1:8123/mcp", "fixture-bearer")
            self.assertEqual(result["message"],"ok")
        self.assertFalse((self.private/"active").exists())
