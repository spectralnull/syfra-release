"""Paper campaign admission through the same durable journal as the operators and workers."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "engine"))
import paper_campaign as desktop
RUNTIME = Path(os.environ.get("SYFRA_MONITOR_RUNTIME", BASE / "runtime")).resolve()


@unittest.skipUnless((RUNTIME / "zustmme/ops/control.py").is_file(), "Prepare the shared runtime")
class DesktopCampaignTest(unittest.TestCase):
    def setUp(self):
        desktop.load_runtime(RUNTIME)
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(tmp).resolve()
        self.root = desktop.paper_root(self.base, initialize=True)
        from research_profile import DEFAULT_PROFILE
        self.profile = dict(DEFAULT_PROFILE, runId=str(uuid4()), factoryCpuCores=1)

    def test_admission_resume_and_wallet_persistence(self):
        from ops.control import reconcile
        from ops.control_state import ControlGate
        from monitor.wallets import status
        self.assertEqual(self.root, self.base)
        policy = desktop.begin(self.root,self.profile,"711.23")
        self.assertEqual(desktop.require_selected(self.root), policy)
        self.assertEqual(policy["researchProfile"], self.profile)
        self.assertEqual(policy["paperWalletId"], "desktop-paper")
        self.assertTrue(policy["paperEntries"])
        self.assertEqual(status(self.root / "monitor")["wallets"][0]["cashUsdt"], "711.23")
        launched = []
        reconcile(self.root, policy, lambda _root, role: launched.append(role))
        self.assertEqual(launched, ["monitor", "factory"])
        with self.assertRaisesRegex(ValueError, "Retomar"):
            desktop.begin(self.root,dict(self.profile, runId=str(uuid4())), "1")
        self.assertEqual(ControlGate(self.root).policy(), policy)
        self.assertEqual(desktop.selected_wallet(self.root, "5"), "desktop-paper")
        self.assertEqual(status(self.root / "monitor")["wallets"][0]["cashUsdt"], "711.23")

    def test_completed_campaign_replaced_by_independent_run_in_same_wallet(self):
        from ops.control_state import atomic_json
        from research_profile import campaign_id
        initial = desktop.begin(self.root,self.profile,"700")
        catalog = "c" * 64
        atomic_json(self.root / "factory.json", dict(status="completed",campaign_id=campaign_id(catalog,self.profile),
                    profile=dict(oos_end_exclusive=initial["periodEnd"], catalog_id=catalog,research_profile=self.profile)))
        updated = desktop.begin(self.root,dict(self.profile,runId=str(uuid4())),"900")
        self.assertEqual(updated["revision"],initial["revision"] + 1)
        self.assertEqual(updated["paperWalletId"],initial["paperWalletId"])

    def test_existing_live_owner_is_not_used(self):
        owner = self.base / "account-runtimes/legacy-owner.json"
        live = dict(venue="bybit", environment="mainnet", accountId="independent")
        owner.write_text(json.dumps(live))
        other = desktop.paper_root(self.base, initialize=True)
        self.assertEqual(other, self.root / "account-runtimes/paper")
        desktop.begin(other,self.profile,"89")
        self.assertEqual(json.loads(owner.read_bytes()),live)
        self.assertFalse((self.base / "control.sqlite3").exists())
        with self.assertRaises(ValueError):
            desktop.require_selected(self.root)

    def test_resume_pins_the_original_engine_version(self):
        policy = desktop.begin(self.root,self.profile,"150",engine_version="0.0.223")
        desktop.verify_campaign_version(self.root,policy,"0.0.223")
        with self.assertRaisesRegex(ValueError,"versão"):
            desktop.verify_campaign_version(self.root,policy,"0.0.219")

    def test_wallet_binding(self):
        self.assertEqual(desktop.selected_wallet(self.root,"75","requested-wallet"),"requested-wallet")
        with self.assertRaisesRegex(ValueError, "selecionada"):
            desktop.begin(self.root,self.profile,"1","another-wallet")
        policy = desktop.begin(self.root,self.profile,"200","requested-wallet")
        self.assertEqual(policy["paperWalletId"],"requested-wallet")

    def test_no_ownership_of_unmarked_nonempty_or_symlink_state(self):
        path = self.base / "unscoped"
        path.mkdir()
        (path / "control.sqlite3").write_bytes(b"untouched")
        with self.assertRaisesRegex(ValueError, "identificado"):
            desktop.paper_root(path,initialize=True)
        self.assertFalse((path / "account-runtimes").exists())
        self.assertEqual((path / "control.sqlite3").read_bytes(),b"untouched")

    def test_paper_preset_selects_two_hour_signal_bars(self):
        from research_profile import normalize_profile
        def compile_local(profile):
            return {"profile": normalize_profile(profile), "model": {}}
        selected, wallet = desktop.campaign_profile(None, compile_local, "2h")
        self.assertEqual(selected["timeframe"], "2h")
        self.assertIsNone(wallet)
        default, _ = desktop.campaign_profile(None, compile_local)
        self.assertEqual(default.get("timeframe", "15m"), "15m")

    def test_model_binding_and_target_checks(self):
        from research_profile import normalize_profile
        doc = dict(kind="syfra.campaign",schemaVersion=1,target={"venue":"paper"},profile=self.profile,model={"version":"1"})
        path = self.base / "campaign.json"
        def compile_local(p):
            return {"profile":normalize_profile(p),"model":{"version":"1"}}
        path.write_text(json.dumps(doc))
        admitted, requested = desktop.campaign_profile(path,compile_local)
        self.assertIsNone(requested)
        self.assertNotEqual(admitted["runId"], self.profile["runId"])
        self.assertEqual(admitted["factoryCpuCores"], 1)
        previous = {"version":"previous"}
        def compatible(p):
            return {**compile_local(p), "compatibleModels":[previous]}
        doc["model"] = previous
        path.write_text(json.dumps(doc))
        self.assertEqual(desktop.campaign_profile(path, compatible)[0].get("timeframe", "15m"), "15m")
        doc["profile"] = dict(self.profile, timeframe="2h")
        path.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError,"diverge"):
            desktop.campaign_profile(path, compatible)
        doc["profile"] = self.profile
        doc["model"] = {"version":"different"}
        path.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError,"diverge"):
            desktop.campaign_profile(path,compile_local)
        doc["target"] = {"venue":"bingx"}
        path.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError,"Paper"):
            desktop.campaign_profile(path,compile_local)

    def test_license_is_required(self):
        from types import SimpleNamespace
        class NoLicense:
            def info_tela(self):
                return {"ok":False}
        with patch.dict(sys.modules,{"mm_engine.painel.entrada":SimpleNamespace(_licenca_do_disco=lambda:None),
                                     "mm_engine.painel.licenca":SimpleNamespace(Licenca=NoLicense)}):
            with self.assertRaisesRegex(ValueError,"Ative"):
                desktop.require_license()

    def test_real_workers_share_one_offline_campaign(self):
        if os.environ.get("SYFRA_TEST_NATIVE_IMPORTS") != "1":
            self.skipTest("Use the installed AlgoMaker and QuantInsight for worker imports.")
        from datetime import datetime, timezone
        from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
        from sweep_bracket import EXIT_MODE
        import gzip
        p = dict(self.profile,exitMode=EXIT_MODE, riskRewardMultiple=6,
                 paperExecution={"entryMode":"market","exitMode":"market"})
        policy = desktop.begin(self.root,p,"804.25")
        end = int(datetime.fromisoformat(policy["periodEnd"]).replace(tzinfo=timezone.utc).timestamp()*1000)
        now = end + 3600000
        # A recently listed instrument is ineligible for a complete 30-day OOS. Its
        # real Factory callback records that result before any public network request.
        contract = dict(symbol="DEMOUSDT", baseCoin="DEMO", quoteCoin="USDT", settleCoin="USDT",
                        contractType="LinearPerpetual", symbolType="", status="Trading", launchTime=str(end-60000),
                        deliveryTime="0", isPreListing=False, priceFilter={"tickSize":"0.1"},
                        lotSizeFilter={"qtyStep":"1","minOrderQty":"1","minNotionalValue":"5"})
        page = dict(request_cursor="",received_at_ms=now,response=dict(retCode=0,time=now,
                    result=dict(category="linear", nextPageCursor="", list=[contract])))
        snap = BybitUniverseSnapshot(now,now,100,(json.dumps(page),))
        path = self.root / "catalogs" / (policy["periodEnd"]+".json.gz")
        path.parent.mkdir()
        path.write_bytes(gzip.compress(json.dumps(snap.to_dict()).encode()))
        runner = self.base / "offline_worker.py"
        runner.write_text("""
import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import paper_campaign
rt = Path(sys.argv[2])
state = Path(sys.argv[3])
paper_campaign.load_runtime(rt)
role = sys.argv[4]
sys.path.insert(0,str(rt/'zustmme'/role))
def offline(event, args):
    if event in ('socket.connect','socket.getaddrinfo'):
        raise AssertionError('offline campaign test')
sys.addaudithook(offline)
if __name__ == '__main__':
    if role == 'factory':
        import multiprocessing
        multiprocessing.set_start_method('spawn')
        from campaign import start_campaign
        start_campaign(state,1)
    else:
        from paper import main
        sys.argv[1:] = ['--state-dir',str(state),'--once']
        main()
""")
        for role in ("factory","monitor"):
            result = subprocess.run([sys.executable,"-B",str(runner),str(BASE/"engine"),str(RUNTIME),str(self.root),role],
                                    capture_output=True, text=True, timeout=50)
            self.assertEqual(result.returncode,0,result.stderr[-3000:])
        factory = json.loads((self.root/"factory.json").read_bytes())
        status = json.loads((self.root/"monitor/status.json").read_bytes())
        self.assertEqual((factory["status"],factory["completed"],factory["unavailable"]),("completed",1,1))
        self.assertEqual(status["campaign_id"],factory["campaign_id"])
        self.assertEqual(status["wallet_id"],policy["paperWalletId"])
        self.assertEqual(status["errors"],[])
        from monitor_control import paper_portfolio
        code, portfolio = paper_portfolio(self.root)
        self.assertEqual(code,200)
        self.assertEqual(portfolio["mode"],"paper")

    def test_factory_and_monitor_import_and_compile_with_spawn(self):
        if os.environ.get("SYFRA_TEST_NATIVE_IMPORTS") != "1":
            self.skipTest("Use the installed AlgoMaker and QuantInsight for worker imports.")
        # Spawn, rather than fork, reimports the module and unpickles the real Factory callback.
        script = self.base / "spawn_fixture.py"
        script.write_text("""
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
import paper_campaign
paper_campaign.load_runtime(Path(sys.argv[2]))
def compile_model():
    sys.path.insert(0, str(Path(sys.argv[2]) / 'zustmme/factory'))
    from campaign import sweep_strategy
    from prepare_research import prepare
    from research_profile import DEFAULT_PROFILE
    return prepare(DEFAULT_PROFILE)['model']['engine']
if __name__ == '__main__':
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context('spawn')) as pool:
        assert pool.submit(compile_model).result(timeout=45) == 'AlgoMaker'
    sys.path.insert(0, str(Path(sys.argv[2]) / 'zustmme/monitor'))
    from paper import main
    assert callable(main)
""")
        run = subprocess.run([sys.executable, "-B", str(script),str(BASE / "engine"),str(RUNTIME)],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode,0,run.stderr[-3000:])


if __name__ == "__main__":
    unittest.main()
