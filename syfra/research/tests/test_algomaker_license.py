import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from research import algomaker_license as licensing
from research.journal import ResearchError


class AlgoMakerLicenseTests(unittest.TestCase):
    def setUp(self):
        self.panel = Mock()
        self.permits = Mock(return_value=False)
        self.token = "test-input-sentinel"

    def test_status_is_local_minimal_and_export_right_is_independent(self):
        self.panel.info_tela.return_value = {
            "ok": True, "machine": "private-machine", "info": {
                "id": "private-id", "name": "Private name", "plan": "free", "expires": 1830297600,
            },
        }
        self.assertEqual(licensing._panel_request("status", None, self.panel, self.permits),
                         {"active": True, "plan": "free", "expiresAt": "2028-01-01T00:00:00Z", "canExportAlg": False})
        self.panel.ativar.assert_not_called()
        self.permits.assert_called_once_with("databank.export_alg")

    def test_activation_delegates_and_projects_the_panels_confirmed_status(self):
        self.panel.ativar.return_value = {"ativada": True, "maquina": "private-machine"}
        self.panel.info_tela.return_value = {"ok": True, "info": {"plan": "pro", "expires": "2031-01-01"}}
        self.permits.return_value = True
        licensing._panel_request("activate", self.token, self.panel, self.permits)
        self.panel.ativar.assert_called_once_with(self.token)
        self.panel.info_tela.assert_not_called()
        result = licensing._panel_request("status", None, self.panel, self.permits)
        self.assertEqual(result, {"active": True, "plan": "pro", "expiresAt": "2031-01-01T00:00:00Z",
                                  "canExportAlg": True})

    def test_refused_activation_never_echoes_vendor_or_machine_details(self):
        for cause, status in (("Licença já em outra máquina", 409), ("Licença expirada", 422),
                              ("Não há conexão", 503), ("Chave inválida", 422)):
            with self.subTest(cause=cause):
                self.panel.ativar.return_value = {"ativada": False, "erro": self.token, "motivo": cause}
                with self.assertRaises(ResearchError) as err:
                    licensing._panel_request("activate", self.token, self.panel, self.permits)
                self.assertNotIn(self.token, str(err.exception))
                self.assertEqual(err.exception.status, status)
                self.panel.info_tela.assert_not_called()

    def test_only_child_stdin_transports_the_key(self):
        with patch.object(licensing.subprocess, "run") as run:
            run.return_value.stdout = json.dumps({"status": 200, "body": {"active": True}})
            licensing.license_request("activate", {"licenseKey": " " + self.token + " "})
            activate, refresh = run.call_args_list
            argv, = activate.args
            opts = activate.kwargs
            self.assertNotIn(self.token, " ".join(argv))
            self.assertEqual(opts["input"], self.token)
            self.assertNotIn("env", opts)
            self.assertEqual(opts["stderr"], subprocess.DEVNULL)
            self.assertEqual(refresh.args[0][-1], "status")
            self.assertEqual(refresh.kwargs["input"], "")
            run.reset_mock()
            for command in ({}, {"licenseKey": "  "}, {"licenseKey": "bad\x00key"},
                            {"licenseKey": "X" * (licensing.MAX_KEY_BYTES + 1)}, {"licenseKey": "x", "url": "other"}):
                with self.assertRaises(ResearchError):
                    licensing.license_request("activate", command)
            run.assert_not_called()

    def test_accepted_key_must_persist_across_native_processes(self):
        with patch.object(licensing, "_call_motor", side_effect=[None, {"active": False}]):
            with self.assertRaisesRegex(ResearchError, "não confirmou a ativação local"):
                licensing.license_request("activate", {"licenseKey": self.token})

    @unittest.skipUnless(Path(licensing.motor_python()).is_file(), "AlgoMaker local indisponível")
    def test_real_panel_in_empty_native_home(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, MM_DATA_HOME=folder,
                                                               MM_LICENSE_KEY="", MM_LICENSE_TOKEN=""):
            self.assertEqual(licensing.license_request("status"),
                             {"active": False, "plan": None, "expiresAt": None, "canExportAlg": False})
            self.assertFalse((Path(folder) / "license.json").exists())
