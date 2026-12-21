"""Offline routing proof. Never use an operator's SSH config, key or network."""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class Destination(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        deploy = self.root / "deployment"
        (deploy/"windows").mkdir(parents=True)
        self.command = deploy/"deploy-lightsail.sh"
        shutil.copyfile(ROOT/self.command.name, self.command)
        shutil.copyfile(ROOT/"target.py",deploy/"target.py")
        for name in ("preflight", "deploy", "smoke", "status"):
            shutil.copyfile(ROOT/"windows"/(name+".ps1"),deploy/"windows"/(name+".ps1"))
        (deploy/"release.py").write_text(
            "print('fixture.zip')\nprint('20261216000000-aaaaaaaaaaaa')\nprint('1'*64)\nprint('2'*64)\n")
        for command in ("ssh","scp"):
            shim = self.root/command
            shim.write_text('#!/bin/bash\nprintf "%s %s\\n" "$0" "$*" >> "$HOME/requests"\nexit "${FAIL:-0}"\n')
            shim.chmod(0o700)
        self.key = self.root/"fixture"
        self.key.touch()
        (self.root/".state").mkdir()
        self.local = self.root/".state/targets.json"
        self.targets = {"default":"test", "targets":{
            "test":dict(host="192.0.2.10", user="operator", mode="standalone", key=str(self.key)),
            "second":dict(host="192.0.2.11",user="legacy",mode="shared",pools=["AppA","AppB"],key=str(self.key))}}
        self.local.write_text(json.dumps(self.targets))
        self.local.chmod(0o600)
        self.env = dict(HOME=str(self.root),PATH=str(self.root)+os.pathsep+os.environ["PATH"],
                        SYFRA_SSH_KEY=str(self.key))

    def invoke(self, *args, code=0, **options):
        log = self.root/"requests"
        log.write_text("")
        result = subprocess.run(["bash",str(self.command),*args],env={**self.env,**options},
                                capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,code,result.stderr)
        calls = log.read_text().splitlines()
        for call in calls:
            self.assertIn("StrictHostKeyChecking=yes",call)
            self.assertIn("BatchMode=yes",call)
            self.assertIn("IdentitiesOnly=yes",call)
        return [base64.b64decode(c.split()[-1]).decode("utf-16le") if "-EncodedCommand" in c else c for c in calls], calls

    def test_dedicated_host(self):
        commands, calls = self.invoke("--bingx")
        self.assertEqual(len(calls),6)
        self.assertTrue(all("operator@192.0.2.10" in c for c in calls))
        self.assertTrue(commands[0].endswith("} -Standalone"))
        self.assertIn("-Action full",commands[-2])
        self.assertIn("-EnableBingX -Standalone",commands[-2])
        self.assertIn("Transfer SHA-256 mismatch",(ROOT/"windows/deploy.ps1").read_text())
        checks, _ = self.invoke("--rollback")
        self.assertIn("-Action rollback",checks[-2])
        self.assertIn("-Standalone",checks[-2])
        self.assertNotIn("-EnableBingX",checks[-2])

    def test_transfer_without_elevation(self):
        commands,calls = self.invoke("--stage-bingx")
        self.assertEqual(len(calls),3)
        self.assertIn("USERPROFILE",commands[0])
        self.assertIn("scp ",calls[1])
        self.assertIn("operator@192.0.2.10:Syfra-",calls[1])
        self.assertIn("Get-FileHash",commands[2])
        for command in commands:
            for forbidden in ("deploy.ps1","EnableBingX","Start-Service","preflight.ps1","C:/Deploy"):
                self.assertNotIn(forbidden,command)
        self.assertFalse(self.invoke("--stage-bingx",SYFRA_WINDOWS_TARGET="second",code=2)[1])
        self.assertEqual(len(self.invoke("--stage-bingx",FAIL="17",code=17)[1]),1)

    def test_shared_host_keeps_iis_protection(self):
        commands, calls = self.invoke("--frontend",SYFRA_WINDOWS_TARGET="second")
        self.assertTrue(all("legacy@192.0.2.11" in c for c in calls))
        self.assertNotIn("} -Standalone",commands[0])
        for c in (commands[0],commands[-2]):
            self.assertIn("-RequiredPools 'AppA,AppB'",c)
        self.assertIn("-Action frontend",commands[-2])
        self.assertNotIn("-Standalone",commands[-2])

    def test_refuse_invalid_destinations_and_failed_preflight(self):
        for options in (dict(SYFRA_WINDOWS_TARGET="other"),dict(SYFRA_SSH_USER="-option"),
                        dict(SYFRA_SSH_USER="user@other")):
            self.assertFalse(self.invoke("--preflight",code=2,**options)[1])
        self.assertEqual(len(self.invoke("--bingx",FAIL="17",code=17)[1]),1)
        self.assertEqual(len(self.invoke("--status")[1]),1)

    def test_private_target_and_required_pools(self):
        self.local.unlink()
        self.assertFalse(self.invoke("--status", code=2)[1])
        self.local.write_text('{"default":"x", "default":"test", "targets":' + json.dumps(self.targets["targets"]) + '}')
        self.assertFalse(self.invoke("--status", code=2)[1])
        self.targets.pop("default")
        self.local.write_text(json.dumps(self.targets))
        self.assertFalse(self.invoke("--status", code=2)[1])
        for field, invalid in (("host","-option"), ("host","else@example"), ("key","/bad\nkey"),
                               ("pools", []), ("pools", ["A", "X'; whoami"]), ("mode","unknown")):
            second=dict(self.targets["targets"]["second"])
            second[field]=invalid
            self.local.write_text(json.dumps({"targets":{"second":second}}))
            self.local.chmod(0o600)
            self.assertFalse(self.invoke("--status", SYFRA_WINDOWS_TARGET="second",
                                         SYFRA_SSH_KEY=second["key"], code=2)[1])
        self.local.write_text(json.dumps(self.targets))
        self.local.chmod(0o666)
        self.assertFalse(self.invoke("--preflight", SYFRA_WINDOWS_TARGET="second", code=2)[1])
