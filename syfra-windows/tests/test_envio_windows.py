"""Offline SSH handoff with synthetic public keys, fake transport, and a disposable home."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


def fixture(label):
    public = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + hashlib.sha256(label).digest()
    fingerprint = "SHA256:" + base64.b64encode(hashlib.sha256(public).digest()).decode().rstrip("=")
    return base64.b64encode(public).decode(), fingerprint


class FirstTransfer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        for name in (".ssh", "scripts", "deployment"):
            (self.home/name).mkdir()
        self.host, server_id = fixture(b"server")
        self.client, client_id = fixture(b"client")
        self.pub = self.home/".ssh/test_deploy.pub"
        self.pub.write_text(f"ssh-ed25519 {self.client} ignore-comment\n")
        self.pub.with_suffix("").touch()
        self.known = self.home/".ssh/known_hosts"
        self.known.write_text(f"192.0.2.10 ssh-ed25519 {self.host}\n")
        root=Path(__file__).resolve().parents[1]
        self.script = self.home/"scripts/enviar-windows.sh"
        shutil.copyfile(root/"scripts/enviar-windows.sh",self.script)
        shutil.copyfile(root/"deployment/target.py",self.home/"deployment/target.py")
        (self.home/".state").mkdir()
        self.config=self.home/".state/targets.json"
        self.config.write_text(json.dumps({"targets":{"test":{
            "host":"192.0.2.10", "user":"operator", "mode":"standalone", "key":"~/.ssh/test_deploy",
            "clientFingerprint":client_id,"hostFingerprint":server_id}}}))
        self.config.chmod(0o600)
        (self.home/"deployment/release.py").write_text("import os; raise SystemExit(int(os.getenv('VERIFY','0')))")
        for path, script in [
            ("ssh", 'echo "$*" > "$HOME/options"\nprintf "%s" "${!#}" | base64 -d | iconv -f UTF-16LE -t UTF-8 > "$HOME/remote.ps1"\nexit "${FAIL:-0}"'),
            ("deployment/deploy-lightsail.sh", 'echo "$SYFRA_WINDOWS_TARGET $SYFRA_SSH_USER $*" > "$HOME/staged"'),
        ]:
            target=self.home/path
            target.write_text("#!/bin/bash\n"+script+"\n")
            target.chmod(0o700)

    def invoke(self,*args,**options):
        env=dict(HOME=str(self.home),PATH=str(self.home)+os.pathsep+os.environ["PATH"],SYFRA_WINDOWS_TARGET="test",**options)
        return subprocess.run(["bash",self.script,*args],env=env,timeout=12,capture_output=True,text=True)

    def test_fail_closed(self):
        self.assertNotEqual(self.invoke(SYFRA_SSH_USER="other").returncode,0)
        self.assertNotEqual(self.invoke("invalid").returncode,0)
        self.assertNotEqual(self.invoke(VERIFY="1").returncode,0)
        self.known.write_text(f"192.0.2.10 ssh-ed25519 {self.client}\n")
        self.assertNotEqual(self.invoke().returncode,0)
        self.known.write_text(f"192.0.2.10 ssh-ed25519 {self.host}\n")
        self.pub.write_text(f"ssh-ed25519 {self.host}\n")
        self.assertNotEqual(self.invoke().returncode,0)
        self.assertFalse((self.home/"options").exists())

    def test_ssh_denied(self):
        self.assertNotEqual(self.invoke(FAIL="255").returncode,0)
        self.assertTrue((self.home/"options").exists())
        self.assertFalse((self.home/"staged").exists())

    def test_single_prompt_stage(self):
        result = self.invoke()
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual((self.home/"staged").read_text().strip(),"test operator --stage-bingx")
        args=(self.home/"options").read_text()
        for flag in ("StrictHostKeyChecking=yes","NumberOfPasswordPrompts=1","IdentitiesOnly=yes","operator@192.0.2.10"):
            self.assertIn(flag,args)
        script=(self.home/"remote.ps1").read_text()
        self.assertIn(self.client,script)
        self.assertNotIn("ignore-comment",script)
        self.assertNotIn("administrators_authorized_keys",script)
        self.assertNotIn("password",script.lower())
        if shutil.which("pwsh"):
            self.simulate(script)

    def simulate(self,script):
        # Test file handling only. Windows token checks are verified on the actual host.
        code = script[:script.index("    $identity =")] + script[script.index("    $directory ="):]
        code = code.replace('"$env:windir\\System32\\OpenSSH\\ssh-keygen.exe"','ssh-keygen')
        path=self.home/"remote-fixture.ps1"
        path.write_text(code)
        dest=self.home/".ssh/authorized_keys"
        dest.write_text("# retained")
        def run(user):
            return subprocess.run(["pwsh","-NonInteractive","-NoProfile","-File",path],timeout=12,capture_output=True,
                text=True,env={**os.environ,"USERPROFILE":str(self.home),"USERNAME":user})
        self.assertNotEqual(run("other").returncode,0)
        self.assertEqual(dest.read_text(),"# retained")
        for _ in range(2):
            r=run("operator")
            self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(dest.read_text().splitlines(),["# retained",f"ssh-ed25519 {self.client} syfra-deploy"])
        dest.write_bytes(b"\xff\xfeN\x00")
        self.assertNotEqual(run("operator").returncode,0)
        self.assertEqual(dest.read_bytes(),b"\xff\xfeN\x00")
