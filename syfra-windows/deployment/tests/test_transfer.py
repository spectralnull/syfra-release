"""Isolated maintenance handoff, no transport or operator state."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

repo = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(repo/"deployment/service"), str(repo/"engine"), str(repo.parent/"syfra"), str(repo.parent/"zustmme")]
import guard
import observed_transfer as transfer
from execution.store import open_ledger
from ops.control_state import atomic_json


class Handoff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.root = home/"state"
        (home/"exchange").mkdir()
        self.uid = "f"*64
        self.ident = "bx"+"1"*24
        self.config = dict(id=self.ident,alias="fixture",venue="bingx",environment="vst",
                           expected_uid_sha256=self.uid,api_key_ref="SYFRA_BX_KEY",secret_key_ref="SYFRA_BX_SECRET")
        self.area = self.root/"account-runtimes"/"bingx"/"vst"/self.ident
        self.area.mkdir(parents=True)
        atomic_json(self.root/"account-runtimes/legacy-owner.json", transfer.PAPER)
        atomic_json(self.root/"syfra-power.json",dict(phase="on",generation="a"))
        atomic_json(self.root/"windows-status.json",dict(phase="on",generation="a",errors=[],workers=dict(execution=10),at=time.time()))
        self.clock = int(time.time()*1000)
        self.snap = dict(accountId=self.uid, positions=[], openOrders=[], positionSnapshotMs=self.clock)
        self.modify = dict(mode="observe",uid=self.uid,reconciled=self.clock)
        self.connection = open_ledger(self.root/"live")
        self.addCleanup(self.connection.close)
        atomic_json(self.root/"live/accounts.json",[self.config])
        self.connection.execute("INSERT INTO accounts(id,venue,env,alias) VALUES(?,'bingx','vst','fixture')",(self.ident,))
        self.update()
        self.stopped = False
        def held(path):
            return not self.stopped and path.name in ("worker.lock", "control-supervisor.lock")
        for p in (patch.dict(os.environ),patch.object(transfer,"active_lock",held),patch.object(transfer,"build_venue")):
            self.transport = p.start()
            self.addCleanup(p.stop)
        self.transport.return_value.account.return_value = self.snap
        self.pointer(False)

    def pointer(self, maintenance):
        atomic_json(self.root.parent/"installation.json",dict(backend="prior",bingx=True,maintenance=maintenance))

    def update(self, **changes):
        data = dict(self.modify, snapshot=json.dumps(self.snap))
        data.update(changes)
        self.connection.execute("UPDATE accounts SET uid=:uid, mode=:mode, snapshot=:snapshot, reconciled=:reconciled",data)

    def check(self, phase="preflight"):
        return guard.check(self.root, None, phase != "stopped", "prior", phase)

    def test_explicit_only(self):
        with self.assertRaisesRegex(ValueError,"reconciliation"):
            guard.check(self.root)
        token = self.check()
        self.transport.assert_called_once_with(self.config,allow_writes=False)
        self.pointer(True)
        self.assertEqual(self.check("fenced"),token)
        with self.assertRaises(ValueError):
            self.check("stopped")
        self.stopped = True
        self.assertEqual(self.check("stopped"),token)
        self.connection.execute("UPDATE meta SET revision=revision+1")
        self.assertNotEqual(self.check("stopped"),token)
        self.transport.return_value.account.return_value = dict(self.snap, positions=[{}])
        with self.assertRaises(ValueError):
            self.check("stopped")

    def test_local_refusal(self):
        for change in (dict(mode="live"),dict(uid="x"),dict(reconciled=self.clock-65000),
                       dict(snapshot=json.dumps(dict(self.snap,openOrders=[{}]))),
                       dict(snapshot=json.dumps(dict(self.snap,positionFillHistoryPending=True)))):
            self.update(**change)
            with self.assertRaises(ValueError):
                self.check()
        self.transport.assert_not_called()

    def test_external_refusal(self):
        for change in (dict(accountId="y"),dict(positions=None),dict(openOrders=[{}]),dict(positions=[{}])):
            self.transport.return_value.account.return_value = dict(self.snap,**change)
            with self.assertRaises(ValueError):
                self.check()
        self.transport.return_value.account.side_effect = TimeoutError("private")
        with self.assertRaisesRegex(ValueError,"read-only"):
            self.check()

    def test_request_and_campaign(self):
        with patch.object(transfer.ControlGate,"policy",return_value=dict(intent="start")):
            with self.assertRaises(ValueError):
                self.check()
        (self.root.parent/"exchange/test.req").touch()
        with self.assertRaises(ValueError):
            self.check()
        self.transport.assert_not_called()

    def test_completed_selection_requires_compatible_runtime_and_acknowledged_pause(self):
        policy = dict(intent="start", paperEntries=False, monitorPaused=True, revision=18,
                      lastCommand=dict(action="pause-monitor"))
        atomic_json(self.area/"factory.json",dict(campaign_id="current",status="completed"))
        (self.area/"monitor").mkdir()
        monitor = dict(admission_state="blocked",campaign_id="current",paperEntries=False,applied_revision=18)
        atomic_json(self.area/"monitor/status.json",monitor)
        self.assertEqual(transfer.paused_selection(self.area,policy,lambda: True)[0],"current")
        with self.assertRaises(ValueError):
            transfer.paused_selection(self.area,policy,lambda: False)
        for change in (dict(monitorPaused=False),dict(revision=19),dict(paperEntries=True),dict(intent="pause")):
            with self.assertRaises(ValueError):
                transfer.paused_selection(self.area,dict(policy,**change),lambda: True)
        for change in (dict(admission_state="enabled"),dict(campaign_id="other"),dict(errors=["stale"])):
            atomic_json(self.area/"monitor/status.json",dict(monitor,**change))
            with self.assertRaises(ValueError):
                transfer.paused_selection(self.area,policy,lambda: True)

    def test_joint_pause_requires_both_receipts_same_campaign_and_flat_account(self):
        from sqlite3 import connect
        from contextlib import closing
        monitor = dict(campaign_id="current", admission_state="blocked", applied_revision=21, paperEntries=False)
        self.area.joinpath("monitor").mkdir()
        atomic_json(self.area/"factory.json",dict(campaign_id="current",status="completed"))
        atomic_json(self.area/"monitor/status.json",monitor)
        self.connection.execute("UPDATE accounts SET campaign='current'")
        command = dict(action="pause-monitor",campaignId="current",expectedRevision=20)
        policy = dict(intent="pause",paperEntries=False,monitorPaused=True,revision=21,factoryRevision=20,
                      lastCommand=dict(action="pause-monitor",revision=21))
        previous = dict(intent="pause",paperEntries=False,revision=20,lastCommand=dict(action="pause",revision=20))
        with closing(connect(self.area/"control.sqlite3",isolation_level=None)) as ctl:
            ctl.execute("CREATE TABLE commands(revision INTEGER PRIMARY KEY, command TEXT, policy TEXT)")
            ctl.execute("INSERT INTO commands VALUES(20,?,?)",(json.dumps(dict(action="pause")),json.dumps(previous)))
            ctl.execute("INSERT INTO commands VALUES(21,?,?)",(json.dumps(command),json.dumps(policy)))
            self.assertEqual(transfer.paused_selection(self.area,policy,lambda: True)[0],"current")
            for change in (dict(monitorPaused=False),dict(factoryRevision=19),dict(paperEntries=True),dict(revision=22)):
                with self.assertRaises(ValueError):
                    transfer.paused_selection(self.area,dict(policy,**change),lambda: True)
            for change in (dict(action="resume-monitor"),dict(campaignId="old"),dict(expectedRevision=19)):
                ctl.execute("UPDATE commands SET command=? WHERE revision=21",(json.dumps(dict(command,**change)),))
                with self.assertRaises(ValueError):
                    transfer.paused_selection(self.area,policy,lambda: True)
            ctl.execute("UPDATE commands SET command=? WHERE revision=21",(json.dumps(command),))
            ctl.execute("UPDATE commands SET command=? WHERE revision=20",(json.dumps(dict(action="start")),))
            with self.assertRaises(ValueError):
                transfer.paused_selection(self.area,policy,lambda: True)
            ctl.execute("UPDATE commands SET command=? WHERE revision=20",(json.dumps(dict(action="pause")),))
        label = "monitor:"+transfer.scope_key(transfer.config_target(self.config))
        workers = {"execution":10, label:11}
        atomic_json(self.root/"windows-status.json",dict(phase="on",generation="a",errors=[],workers=workers,at=time.time()))
        with patch.object(guard,"compatible_paper",return_value=True), patch.object(transfer,"active_lock",
                side_effect=lambda p: not self.stopped and p.name in ("control-supervisor.lock","worker.lock","monitor.lock")):
            def verify(phase):
                return guard.check(self.root, self.root, phase!="stopped","prior",phase)
            before = verify("preflight")
            self.pointer(True)
            self.assertEqual(verify("fenced"),before)
            self.stopped = True
            self.assertEqual(verify("stopped"),before)
            self.transport.return_value.account.return_value = dict(self.snap,openOrders=[{}])
            with self.assertRaises(ValueError):
                verify("stopped")
