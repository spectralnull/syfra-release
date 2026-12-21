"""Frozen acceptance text, disposable accounts and synthetic books only."""
from contextlib import closing, contextmanager
from decimal import Decimal as D
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
import gzip
import json
import unittest

from execution.store import ExecutionError, open_ledger
from research import destination, journal, mcp, replay_history, service
from research.tests.test_roi_policy import api, terms, fixture, MIX

contract = destination.runtime()
from factory.execution_replay import BAR, simulate


class Venue:
    def __init__(self):
        self.pairs = {f"TEST{i}USDT": f"TEST{i}-USDT" for i in range(510)}
        self.short = 10
        self.identity = "fixture-parity"

    def reference_identity(self):
        return self.identity

    def clock(self):
        return 1800000000123

    def catalog_status(self):
        return dict(status="ready", environment="mainnet", symbols=list(self.pairs),
                    pairs=self.pairs, updatedAtMs=self.clock()-100, excluded={})

    def lookup_pair(self, symbol):
        return dict(symbol=self.pairs[symbol], version="v1-"+symbol, sourceListing=[1, 1])

    def current_leverage(self, symbol):
        return dict(long=5, short=self.short)


@unittest.skipUnless(find_spec("mm_engine"), "Requires offline Factory runtime")
class Acceptance(unittest.TestCase):
    def setUp(self):
        from research.tests.test_targets import ResearchRoutingTests
        from research_profile import capabilities
        account = ResearchRoutingTests()
        self.addCleanup(account.doCleanups)
        account.setUp()
        self.root = account.root
        self.target = account.account("parity", "bingx", "mainnet", "Fixture")
        with closing(open_ledger(account.live)) as db:
            db.execute("UPDATE balance_allocations SET monitor='200' WHERE account='parity'")
        self.request = dict(requestId=str(uuid4()), expectedRevision=0,
                            text=Path(__file__).with_name("paridade_bingx.txt").read_text())
        first = journal.submit(self.root, dict(self.request, target=self.target))
        self.period = first["periodEnd"]
        self.manifest = capabilities()
        self.venue = Venue()
        self.build = self.enterContext(patch.object(destination, "build_venue", return_value=self.venue))
        self.enterContext(patch.object(destination.time, "sleep"))
        self.calls = []
        self.replies = []

    def history(self):
        with journal.session(self.root) as db:
            selected = json.loads(journal.get(db, self.request["requestId"])["selected_target"])
        info = dict(period=self.period, environment="mainnet", days=180)
        start, end = contract.interval(info)
        folder = contract.market_dir(self.root, info)
        folder.mkdir(parents=True)
        symbols = {}
        for symbol in self.venue.pairs:
            path = folder/(symbol+".jsonl.gz")
            path.write_bytes(gzip.compress(b"{}\n", mtime=0))
            symbols[symbol] = dict(**self.venue.lookup_pair(symbol), sha256=contract.file_hash(path),
                                   lastComplete=True, markComplete=True, fundingComplete=True, bookComplete=True,
                                   maxGapMs=60_000, fundingTimes=[start])
        (folder/"manifest.json").write_text(json.dumps(dict(version="bingx-execution@1", environment="mainnet",
            venue="bingx", marginMode="isolated", startMs=start, endMs=end, complete=True, binding=selected["identity"],
            symbols=symbols, source="fixture")))
        return folder

    def controller(self, verb, payload=None):
        from prepare_research import prepare
        self.calls.append(verb)
        if verb == "capabilities":
            return 200, self.manifest
        if verb == "prepare":
            if "backtestLeverage" in payload["profile"]:
                from research.leverage_worker import prepare as compile_leveraged
                return 200, compile_leveraged(payload["profile"], self.root)
            return 200, prepare(payload["profile"])
        if verb == "receipt":
            return 404, {}
        self.assertEqual(verb, "research")
        wire = destination.compact(payload)
        self.assertLess(len(json.dumps(wire)), 8192)
        self.wire = json.loads(json.dumps(wire))
        expanded = contract.expand(self.root, wire)
        if "distanceReference" in expanded:
            expanded = destination.expand_distance(self.root, expanded)
        self.assertEqual(expanded, payload)
        self.profile = payload["profile"]
        return 202, dict(lastCommand=dict(action="research", requestId=self.request["requestId"],
                         revision=1, periodEnd=self.period), revision=1, periodEnd=self.period,
                         paperEntries=False, researchProfile=self.profile, campaignId="fixture", whatIf=self.manifest["whatIf"])

    def run_request(self, version=1, *, explore_first=False, answer="confirmo"):
        @contextmanager
        def endpoint(schema, send, explore, require_motor):
            yield lambda packet: mcp.invoke(packet, schema, send, explore), None

        def model(manifest, row, call, token):
            profile = fixture()
            del profile["paperExecution"], profile["exitPolicy"]
            profile.update(livePolicyVersion=2, entryWindowSeconds=120, maxPositions=10, factoryCpuCores=4)
            if explore_first:
                reply = call(dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(
                    name=mcp.EXPLORE, arguments=dict(profile=profile))))["result"]
                self.replies.append(reply["content"][0]["text"])
                self.assertFalse(reply["isError"], self.replies[-1][:180])
            reply = call(dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(
                name=mcp.NAME, arguments=dict(profile=profile, explicitFields=list(profile)))))["result"]
            self.replies.append(reply["content"][0]["text"])
            return {"outcome":"tool_called"}

        if version > 1:
            journal.submit(self.root, dict(self.request, version=version-1, **({"answer":answer} if answer else {})))
        with patch.object(service, "endpoint", endpoint):
            return service.interpret(self.root, self.request["requestId"], version, self.controller, model)

    def preview(self):
        self.history()
        result = self.run_request()
        self.assertEqual(result["status"], "clarification", (result.get("message"), self.replies))
        self.assertEqual(result["marginPerSlotUsdt"], "20")
        self.assertTrue(result["useVenueLeverage"])
        n = len(self.venue.pairs)
        self.assertIn(f"LONG {n}/{n} · SHORT {n}/{n}", result["message"])
        self.assertNotIn("references", result["profile"]["exitPolicy"]["history"])
        self.assertNotIn("TEST0USDT", str(self.replies))
        self.assertFalse(self.build.call_args.kwargs["allow_writes"])
        return result

    def test_one_x_by_default_with_venue_leverage_only_on_monitor(self):
        from research import backtest_leverage as policy
        policy.publish(self.manifest)
        for directive in ("", "backtestLeverage=unleveraged"):
            with self.subTest(directive=directive):
                self.request.update(requestId=str(uuid4()), text=(
                    "Sweep V6-A. Backtest com capital inicial de 200 USDT e backtestSizing=available_equity. "
                    + directive + "\nPara T8 utilize take profit de 15% de ROI ou encerramento após oito candles. "
                    "Para T16 preserve exclusivamente a saída temporal. No histórico use simulated_margin. "
                    "WhatIf removeCount=1, mode=eliminatory, minProfitFactor=1.15 e comparison=gt. "
                    "removeCount=2 e mode=informative. removeCount=3 e mode=informative. "
                    "No Monitor Live BingX use a alavancagem vigente por contrato e lado. "
                    "useVenueLeverage=true. Margem de 20 USDT por posição e até 10 posições simultâneas."))
                journal.submit(self.root, dict(self.request, target=self.target))
                preview = self.run_request()
                self.assertEqual(preview["status"], "clarification", (preview.get("message"), self.replies[-1]))
                self.assertIn("1×", preview["message"])
                result = self.run_request(2)
                self.assertEqual(result["status"], "accepted", result.get("message"))
                self.assertTrue(result["useVenueLeverage"])
                self.assertEqual(result["marginPerSlotUsdt"], "20")
                self.assertEqual(self.profile["maxPositions"], 10)
                self.assertEqual(self.profile["initialCapitalUsdt"], 200)
                self.assertEqual(self.profile["exitPolicy"]["history"]["mode"], "simulated_margin")
                if directive:
                    self.assertEqual(result["receipt"][policy.FIELD]["mode"], "unleveraged")
                else:
                    self.assertEqual(result["receipt"]["defaultBacktestLeverage"], 1)
                    self.assertNotIn(policy.FIELD, self.profile)
                self.build.assert_not_called()

    def test_leveraged_request_frozen_both_sides_and_timer(self):
        from research import backtest_leverage as policy
        from research.leverage_worker import install_factory
        from research.tests.test_roi_policy import SPEC, STEP
        from types import SimpleNamespace
        import ledger, paper_replay, roi_replay
        self.venue.pairs = {"TEST0USDT":"TEST0-USDT"}
        self.request.update(requestId=str(uuid4()), text=self.request["text"].replace(
            "sem alavancagem no backtest", "backtestLeverage=venue_snapshot"))
        journal.submit(self.root, dict(self.request, target=self.target))
        policy.publish(self.manifest)
        preview = self.run_request(explore_first=True)
        self.assertEqual(preview["status"], "clarification", (preview.get("message"), self.replies[-1][:220]))
        self.assertIn("margem isolada", preview["message"])
        self.assertNotIn("1× · patrimônio", preview["message"])
        self.assertNotIn("TEST0USDT", str(self.replies))
        self.assertNotIn("research", self.calls)
        confirmed = self.run_request(2)
        self.assertEqual(confirmed["status"], "accepted", confirmed.get("message"))
        self.assertEqual(confirmed["receipt"][policy.FIELD]["snapshot"], preview["destinationReference"])
        self.assertEqual(confirmed["marginPerSlotUsdt"], "20")
        self.assertEqual(self.profile["maxPositions"], 10)
        self.assertIn("manifest.json ausente", confirmed["destinationReplayGap"])
        self.assertEqual(self.calls.count("research"), 1)
        with journal.session(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM research_live_starts").fetchone()[0], 0)
        for module,name in ((ledger,"simulate"), (paper_replay,"simulate_paper"), (roi_replay,"replay")):
            self.enterContext(patch.object(module,name,getattr(module,name)))
        install_factory(self.root)
        spec = SimpleNamespace(**vars(SPEC), symbol="TEST0USDT")
        last = {i*STEP:(D(100),)*4 for i in range(40)}
        last[STEP] = tuple(map(D, (100,104,100,100)))
        marks = {t: (b[0],b[-1]) for t,b in last.items()}
        markets = marks,marks,{},100*STEP
        raw = dict(last=[dict(received_at_ms=100*STEP,response=dict(retCode=0,result=dict(symbol=spec.symbol,
                    category="linear",list=[[t,*map(str,b)] for t,b in last.items()])))])
        signals = {0:1, 18*STEP:-1}
        self.venue.short = 3
        t8 = roi_replay.replay(markets,signals,spec,spec.symbol,terms(),({"last":last},STEP,{}),
                               0,40*STEP,self.profile)
        t16 = ledger.simulate(raw,markets,signals,spec,16,0,40*STEP,profile=self.profile,use_available_equity=True)
        for result in (t8,t16):
            self.assertEqual(result["data_issues"], [])
            self.assertEqual([t["leverage"] for t in result["trade_ledger"]], [5,10])
        self.assertEqual(t8["trade_ledger"][0]["exit_reason"],"take_profit")
        self.assertEqual(t16["trade_ledger"][0]["exit_reason"],"time")
        self.assertEqual(t8["trade_ledger"][0]["roi"]["simulatedLeverage"],"5")
        self.assertNotEqual(t8["final_equity"], t16["final_equity"])
        with self.assertRaises(ValueError):
            destination.frozen(self.root, dict(self.profile, maxPositions=1))

    def test_full_request_and_confirmation(self):
        preview = self.preview()
        result = self.run_request(2)
        self.assertEqual(result["status"], "accepted", result.get("message"))
        self.assertEqual(result["receipt"]["destinationReference"], preview["destinationReference"])
        self.assertEqual(self.profile["maxPositions"], 10)
        self.assertEqual(self.profile["initialCapitalUsdt"], 200)
        self.assertEqual(self.profile["backtestSizing"], "available_equity")
        self.assertEqual(self.profile["whatIf"], fixture()["whatIf"])
        self.assertEqual(self.profile["minClosedTrades"], 20)
        self.assertEqual(self.profile["oosDays"], 180)
        self.assertEqual(self.profile["sweepExits"], "timed")
        policy = self.profile["exitPolicy"]
        self.assertEqual(api.select(policy, 8), terms())
        self.assertIsNone(api.select(policy, 16))
        self.assertEqual(len(policy["history"]["references"]), 1020)
        self.assertEqual(result["receipt"]["whatIf"]["executor"], "Factory.closed_net")
        with journal.session(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM research_live_starts").fetchone()[0], 0)

    def test_monitor_requires_matching_replay_and_frozen_allocation(self):
        from types import SimpleNamespace
        from campaign import campaign_profile
        from execution import campaign_policy
        from execution.research_binding import research_target
        self.preview()
        record = self.run_request(2)
        path = self.root/"factory.json"
        account = dict(id="parity", venue="bingx", env="mainnet", uid=self.venue.identity, mode="observe")
        frozen = contract.frozen(self.root, self.profile)
        _, end = contract.interval(frozen)
        profile = campaign_profile(SimpleNamespace(snapshot_id="d"*64, available_at_ms=end), self.profile)
        campaign = profile["campaign_id"]
        report = dict(profile=profile, campaign_id=campaign, status="completed", approved=[candidate("TEST0USDT")])
        request = self.request["requestId"]
        with patch.object(campaign_policy, "selected_request", return_value=(request,True)):
            path.write_text(json.dumps(report))
            with self.assertRaisesRegex(ExecutionError, "replay"):
                campaign_policy.read_proposal(path, account)
            from market import save
            replay = dict(status="verified", portfolio=dict(trades=1,openPositions=0))
            archive = self.root/"campaigns"/campaign/"execution-replay.json.gz"
            save(archive, dict(replay, campaign=campaign))
            report["destinationReplay"] = dict(status="verified", reference=record["destinationReference"],
                engine=contract.CAPABILITY, profileHash=api.revision(profile["research_profile"]),
                approvedHash=api.revision(["TEST0USDT-t8"]), evidenceHash=api.revision(replay),
                portfolio=dict(trades=1,openPositions=0))
            path.write_text(json.dumps(report))
            with self.assertRaisesRegex(ExecutionError, "replay"):
                campaign_policy.read_proposal(path, dict(account,uid="other"))
            binding = research_target(path, request, account)
            with closing(open_ledger(self.root/"live")) as db, patch.object(
                    campaign_policy, "research_target", return_value=dict(binding,campaignId=campaign)), patch.object(
                    campaign_policy, "require_selection", return_value=None):
                proposal,_ = campaign_policy.proposal_for_account(db,path,account,monitor_room=D(200))
                policy = proposal["policy"]
                self.assertEqual((policy["maxPositions"],policy["marginPerSlotUsdt"],policy["budgetUsdt"]), (10,"20","200"))
                self.assertEqual(policy["authorizedEntryWindowSeconds"],120)
                self.assertEqual(policy["bingxEntrySpreadCapBps"],"15")
                self.assertTrue(policy["useVenueLeverage"])
            save(archive, dict(replay, campaign="another"))
            with self.assertRaisesRegex(ExecutionError, "replay"):
                campaign_policy.read_proposal(path, account)

    def test_changed(self):
        self.preview()
        self.venue.short = 9
        result = self.run_request(2)
        self.assertEqual(result["status"], "blocked")
        self.assertNotIn("research", self.calls)

    def test_changed_account(self):
        self.preview()
        self.venue.identity = "another"
        self.assertEqual(self.run_request(2)["status"], "blocked")
        self.assertNotIn("research", self.calls)

    def test_missing_book(self):
        preview = self.run_request()
        self.assertEqual(preview["status"], "clarification", preview.get("message"))
        self.assertIn("manifest.json ausente", preview["message"])
        self.assertIn("Bybit", preview["message"])
        self.assertIn("LONG 510/510 · SHORT 510/510", preview["message"])
        self.assertNotIn(str(self.root), preview["message"])
        self.assertNotIn("research", self.calls)
        self.assertNotIn("TEST0USDT", str(self.replies))
        result = self.run_request(2)
        self.assertEqual(result["status"], "accepted", result.get("message"))
        self.assertEqual(result["destinationReplayGap"], preview["destinationReplayGap"])
        self.assertEqual(result["periodEnd"], self.period)
        self.assertEqual(result["requestId"], self.request["requestId"])
        self.assertEqual(self.calls.count("research"), 1)
        self.assertEqual(self.profile["oosDays"], 180)
        self.assertEqual(self.profile["whatIf"], fixture()["whatIf"])
        self.assertEqual(self.profile["backtestSizing"], "available_equity")
        self.assertEqual(self.profile["maxPositions"], 10)
        self.assertEqual(self.profile["initialCapitalUsdt"], 200)
        policy = self.profile["exitPolicy"]
        self.assertIsNone(contract.pointer(policy))
        self.assertEqual(policy["history"]["mode"], "destination_distance")
        self.assertEqual(len(policy["history"]["references"]), 1020)
        for side, price in [("long", "103"), ("short", "98.5")]:
            value = api.historical(api.select(policy,8),policy["history"],"TEST0USDT",side,100,1,1,".01")
            self.assertEqual(D(value["theoreticalPrice"]), D(price))
        self.assertIsNone(api.select(policy,16))
        with journal.session(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM research_live_starts").fetchone()[0], 0)
        self.assertNotIn("references", result["profile"]["exitPolicy"]["history"])
        self.assertNotIn("references", result["receipt"]["exitPolicy"]["history"])

    def test_bybit_controller_and_factory_without_bingx_history(self):
        from types import SimpleNamespace
        from research.scoped_control import install_distance_inputs
        from execution import campaign_policy
        from execution.research_binding import research_target
        from ops import control
        from ops.control_state import ControlGate
        from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
        import campaign
        self.venue.pairs = {"TEST0USDT":"TEST0-USDT"}
        self.assertEqual(self.run_request()["status"], "clarification")
        result = self.run_request(2)
        self.assertEqual(result["status"], "accepted")
        # The command is already compacted when the controller process starts.
        self.enterContext(patch.object(contract, "CAPABILITY", dict(contract.CAPABILITY, source="c"*64)))
        shim = SimpleNamespace(dispatch=control.dispatch, valid_monitor_execution=control.valid_monitor_execution)
        install_distance_inputs(shim)
        with patch.object(control, "select_cpus", return_value=[0,1,2,3]):
            def submit(wire):
                return shim.dispatch(self.root, "research", wire, manager=lambda:None, ensure=lambda *_:None)
            self.assertEqual(submit(dict(self.wire,paperEntries=True))[0],409)
            self.assertEqual(submit(dict(self.wire,periodEnd="2000-01-01"))[0],409)
            changed = dict(self.wire,profile=dict(self.wire["profile"],runId=str(uuid4())))
            self.assertEqual(submit(changed)[0],409)
            code, receipt = submit(self.wire)
            self.assertEqual(code,202,str(receipt.get("error")))
            self.assertEqual(receipt["researchProfile"],self.profile)
            self.assertFalse(receipt["paperEntries"])
            self.assertEqual(submit(self.wire)[1]["revision"],receipt["revision"])
        ref = result["destinationReference"]
        self.assertEqual(result["receipt"]["distanceReference"], ref)
        snapshot = contract.load_snapshot(self.root,ref)
        _, end = contract.interval(snapshot)
        fake = SimpleNamespace(snapshot_id="f"*64,available_at_ms=end,
                               members=[SimpleNamespace(symbol="TEST0USDT")])
        gate = ControlGate(self.root)
        with patch.object(campaign, "capture_catalog", return_value={}), patch.object(
                BybitUniverseSnapshot,"from_dict",return_value=fake), patch.object(campaign,"schedule") as schedule:
            campaign.research(self.root,4,gate,self.period,self.root/"error.json")
            args = schedule.call_args.args
            self.assertEqual(args[6],["TEST0USDT"])
            self.assertEqual(args[3]["research_profile"]["exitPolicy"],self.profile["exitPolicy"])
            args[-1]([], "completed", 1)
        file = self.root/"factory.json"
        report = json.loads(file.read_text())
        self.assertNotIn("destinationReplay",report)
        account = dict(id="parity",venue="bingx",env="mainnet",uid=self.venue.identity,mode="observe")
        with self.assertRaisesRegex(ExecutionError,"Replay BingX pendente"):
            campaign_policy.read_proposal(file,account)
        with self.assertRaisesRegex(ExecutionError,"Replay pendente"):
            research_target(file,self.request["requestId"],account)

    def test_partial_history_during_exploration(self):
        folder = self.history()
        (folder/"TEST1USDT.jsonl.gz").unlink()
        result = self.run_request(explore_first=True)
        self.assertEqual(result["status"], "clarification", result.get("message"))
        self.assertIn("509/510", result["message"])
        self.assertIn("TEST1USDT", result["message"])
        self.assertIn("SHORT 510/510", result["message"])
        self.assertNotIn("TEST1USDT", str(self.replies))
        self.assertNotIn("research", self.calls)

    def test_invalid_market_header(self):
        path = self.history()/"manifest.json"
        doc = json.loads(path.read_text())
        info = dict(environment="mainnet",binding=doc["binding"],period=self.period,days=180,contracts={})
        for change, reason in [
            (dict(binding="other-private-account"), "conta"),
            (dict(environment="vst"), "ambiente"),
            (dict(startMs=doc["startMs"]+86400000), "período"),
            (dict(complete=False), "incompleto"),
            (None, "JSON inválido"),
        ]:
            with self.subTest(reason=reason):
                path.write_text(json.dumps(dict(doc, **change)) if change else "{")
                with self.assertRaisesRegex(destination.ReplayBlocked, reason):
                    destination.check_history(self.root, info)
        path.write_text(json.dumps(dict(doc,binding="other-private-account")))
        preview = self.run_request()
        self.assertEqual(preview["status"], "clarification")
        self.assertIn("outra conta", preview["destinationReplayGap"])
        self.assertNotIn("other-private-account", preview["message"])
        self.assertNotIn("research", self.calls)

    def test_manifest_coverage_is_independent_from_leverage(self):
        self.venue.pairs = {"TEST0USDT":"TEST0-USDT", "TEST1USDT":"TEST1-USDT"}
        path = self.history()/"manifest.json"
        doc = json.loads(path.read_text())
        item = doc["symbols"].pop("TEST1USDT")
        path.write_text(json.dumps(doc))
        preview = self.run_request()
        self.assertEqual(preview["status"], "clarification")
        self.assertIn("1/2 contratos no manifesto", preview["message"])
        self.assertIn("SHORT 2/2", preview["message"])
        doc["symbols"]["TEST1USDT"] = dict(item, bookComplete=False, lastComplete=False)
        path.write_text(json.dumps(doc))
        snap = contract.load_snapshot(self.root,preview["destinationReference"])
        with self.assertRaisesRegex(destination.ReplayBlocked, "TEST1USDT sem cobertura completa de LAST, livro"):
            destination.check_history(self.root, snap)
        result = self.run_request(2)
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["destinationReplayGap"], preview["destinationReplayGap"])

    def test_history_change_before_confirmation(self):
        preview = self.preview()
        snapshot = contract.load_snapshot(self.root, preview["destinationReference"])
        path = contract.market_dir(self.root, snapshot)/"TEST1USDT.jsonl.gz"
        path.write_bytes(b"modified")
        reads = self.build.call_count
        result = self.run_request(2)
        self.assertEqual(result["status"], "blocked", result.get("message"))
        self.assertIn("SHA-256", result["message"])
        self.assertIn("TEST1USDT", result["message"])
        self.assertEqual(self.build.call_count, reads)
        self.assertNotIn("research", self.calls)

    def test_offline_history_check(self):
        self.venue.pairs = {"TEST0USDT":"TEST0-USDT"}
        preview = self.preview()
        path = contract.directory(self.root)/(preview["destinationReference"]["sha256"]+".json")
        self.build.reset_mock()
        self.assertIn("Contratos conferidos · 1", replay_history.inspect_capture(path))
        # A matching digest alone cannot certify even one observation.
        with self.assertRaisesRegex(destination.ReplayBlocked, "TEST0USDT"):
            replay_history.inspect_capture(path, scan=True)
        body = json.loads(path.read_bytes())
        body["days"] -= 1
        path.write_text(json.dumps(body))
        with self.assertRaisesRegex(destination.ReplayBlocked, "Captura inválida"):
            replay_history.inspect_capture(path)
        self.assertFalse(self.build.called)

    def test_missing_side(self):
        self.history()
        self.venue.short = None
        result = self.run_request()
        self.assertEqual(result["status"], "blocked")
        self.assertIn("SHORT 0/510", result["message"])
        self.assertEqual(self.calls, ["capabilities"])

    def test_api_error(self):
        self.history()
        self.venue.current_leverage = lambda s: 1/0
        self.assertEqual(self.run_request()["status"], "blocked")
        self.assertEqual(self.calls, ["capabilities"])

    def test_outdated(self):
        self.manifest.pop("campaignRunVersion")
        self.assertEqual(self.run_request()["status"], "blocked")
        self.assertFalse(self.build.called)

    def test_retry_preserves_bybit_without_replay_worker(self):
        self.manifest.pop("destinationReplay")
        with journal.session(self.root) as db:
            db.execute("UPDATE requests SET status='blocked',message='Replay BingX inconclusivo'")
        preview = self.run_request(2,answer=None)
        self.assertEqual(preview["status"], "clarification",preview.get("message"))
        self.assertIn("versão indisponível",preview["destinationReplayGap"])
        self.assertEqual(preview["periodEnd"],self.period)
        self.assertEqual(self.run_request(3)["status"],"accepted")
        self.assertEqual(self.calls.count("research"),1)

    def test_bybit_without_portfolio_tape_metadata(self):
        self.venue.pairs = {"TEST0USDT": "TEST0-USDT"}
        self.manifest["registeredStrategies"][fixture()["preset"]].pop("executionTape")
        preview = self.run_request()
        self.assertEqual(preview["status"], "clarification", preview.get("message"))
        self.assertIn("saídas compatíveis", preview["destinationReplayGap"])
        self.assertNotIn("0 candidatos", preview["message"])
        self.assertEqual(self.run_request(2)["status"], "accepted")
        self.assertEqual(self.profile["sweepExits"], "timed")
        self.assertTrue(destination.distance_only(self.profile["exitPolicy"]))

    def test_replay_source_change_preserves_distance_retry(self):
        self.venue.pairs = {"TEST0USDT": "TEST0-USDT"}
        preview = self.run_request()
        ref = preview["destinationReference"]
        path = contract.directory(self.root) / (ref["sha256"] + ".json")
        original = path.read_bytes()
        # The controller can load a new portfolio build while the preview is open.
        with patch.object(contract, "CAPABILITY", dict(contract.CAPABILITY, source="a"*64)):
            result = self.run_request(2)
            self.assertEqual(result["status"], "accepted", result.get("message"))
            self.assertEqual(self.calls.count("research"), 1)
            self.assertEqual(result["receipt"]["distanceReference"], ref)
            self.assertEqual(self.wire["distanceReference"], ref)
            self.assertNotIn("destinationReference", self.wire)
            self.assertFalse(self.wire["paperEntries"])
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(result["destinationReplayGap"], preview["destinationReplayGap"])
            with self.assertRaisesRegex(replay_history.ReplayBlocked, "manifest.json ausente"):
                replay_history.inspect_capture(path)
            with journal.session(self.root) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM research_live_starts").fetchone()[0], 0)

    def test_distance_retry_rejects_tampering_and_incompatible_contracts(self):
        self.venue.pairs = {"TEST0USDT": "TEST0-USDT"}
        ref = self.run_request()["destinationReference"]
        self.assertEqual(self.run_request(2)["status"], "accepted")
        snapshot = contract.load_snapshot(self.root, ref)
        with patch.object(contract, "CAPABILITY", dict(contract.CAPABILITY, source="d"*64)):
            for changed in (dict(snapshot, marketHash="a"*64), dict(snapshot, expected=2),
                            dict(snapshot, engine=dict(snapshot["engine"], version="unknown")),
                            dict(snapshot, engine=dict(snapshot["engine"], source="invalid"))):
                other = destination.save(self.root, changed)
                with self.assertRaises(ValueError):
                    destination.expand_distance(self.root, dict(self.wire, distanceReference=other))
            for key, value in (("maxPositions", 9), ("entryWindowSeconds", 60), ("oosDays", 90),
                               ("sweepExits", "T16"), ("backtestSizing", "fixed_quote")):
                with self.subTest(field=key), self.assertRaises(ValueError):
                    destination.expand_distance(self.root, dict(self.wire, profile={**self.wire["profile"], key: value}))
            altered = json.loads(json.dumps(self.profile))
            altered["exitPolicy"]["history"]["references"]["TEST0USDT:short"]["leverage"] += 1
            with self.assertRaises(ValueError):
                destination.frozen(self.root, altered, self.period)
            path = contract.directory(self.root) / (ref["sha256"] + ".json")
            snapshot["contracts"]["TEST0USDT"]["leverage"]["short"] += 1
            path.write_text(json.dumps(snapshot))
            with self.assertRaises(ValueError):
                destination.expand_distance(self.root, self.wire)

    def test_replay_source_change_keeps_bound_replay_strict(self):
        self.venue.pairs = {"TEST0USDT": "TEST0-USDT"}
        preview = self.preview()
        self.assertNotIn("destinationReplayGap", preview)
        with patch.object(contract, "CAPABILITY", dict(contract.CAPABILITY, source="b"*64)):
            self.manifest["destinationReplay"] = contract.CAPABILITY
            self.assertEqual(self.run_request(2)["status"], "blocked")
            self.assertNotIn("research", self.calls)

    def test_gap_does_not_relax_frozen_leverage(self):
        self.venue.pairs = {"TEST0USDT":"TEST0-USDT"}
        preview = self.run_request()
        self.assertEqual(preview["status"], "clarification")
        self.venue.short = 20
        result = self.run_request(2)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("divergiu da captura", result["message"])
        self.assertNotIn("research", self.calls)


class Distance(unittest.TestCase):
    def test_targets(self):
        for side in ("long","short"):
            for lev, delta in ((5,"3"),(10,"1.5"),(20,"0.75")):
                history = dict(mode="destination_distance", references={"BTCUSDT:"+side:
                    dict(source="manual", leverage=lev, version="1", observedMs=1)})
                factory = api.historical(terms(), history, "BTCUSDT", side, 100, 2, 1, ".20")
                live = api.target(terms(), side, 200, 1, lev, ".20", margin=200/lev)
                for entry, data in [(100, factory),(200, live)]:
                    self.assertEqual(abs(D(data["theoreticalPrice"])-entry)*100/entry, D(delta))
                    self.assertLess(abs(D(data["targetPrice"])-D(data["theoreticalPrice"])), D(".20"))
                self.assertEqual(factory["simulatedLeverage"], "1")

    def test_unchanged_side_and_cap(self):
        from execution.engine import check_leverage
        policy = dict(useVenueLeverage=True, maxLeverage="10", exitPolicy=dict(history=dict(mode="destination_distance",
                      references={"BTCUSDT:long":dict(leverage=5), "BTCUSDT:short":dict(leverage=10)})))
        snap = dict(leverages={"BTC-USDT":dict(long=5,short=9)})
        self.assertEqual(check_leverage(snap,"BTC-USDT","long",policy),5)
        with self.assertRaises(ExecutionError):
            check_leverage(snap,"BTC-USDT","short",policy)
        snap["leverages"]["BTC-USDT"]["short"] = 10
        self.assertEqual(check_leverage(snap,"BTC-USDT","short",policy),10)

    def test_max_not_current(self):
        from execution.bingx import BingX
        @contextmanager
        def payload(route, params):
            yield dict(maxLongLeverage=125, maxShortLeverage=75, shortLeverage=10)
        adapter = type("Fake", (), {"_account_payload":staticmethod(payload)})()
        self.assertEqual(BingX.current_leverage(adapter, "BTC-USDT"), {"short":10})



def tick(now, last=100, **kwargs):
    return dict(dict(ms=now, bookMs=now, last=last, mark=last, bid=str(D(str(last))-D(".01")),
                     ask=last, bidQty=100, askQty=100, tick=".01", step=".001", minQty=".001", maxQty=100,
                     minNotional=5, fee=".0005", maintenance=".005", liquidationFee=".003", slippageBps=0), **kwargs)


def candidate(symbol, hold=8, gain=2):
    return dict(symbol=symbol, strategy_id=symbol+"-t"+str(hold), hold_bars=hold,
                net_gains_usdt=str(gain), net_losses_usdt="1", trades=6)


def inputs(symbols):
    snapshot = dict(budget="200", slots=10, perSlot="20", window=120, spread="15",
                    contracts={s:dict(leverage=dict(long=5,short=10)) for s in symbols})
    profile = fixture()
    refs = {s+":"+side:dict(source="manual",version="fixture",observedMs=1,leverage=n)
            for s,c in snapshot["contracts"].items() for side,n in c["leverage"].items()}
    profile["exitPolicy"] = api.validate(dict(MIX, history=dict(mode="destination_distance",references=refs)))
    return snapshot, profile, dict(maxSlippageBps="2", maxLeverage="10")


class Portfolio(unittest.TestCase):
    def test_rank_slots_duplicates_funding_and_tie(self):
        symbols = ["PAIR%02dUSDT" % i for i in range(11)]
        configs = inputs(symbols)
        strategies = [candidate(s) for s in symbols] + [candidate(symbols[0],16,1)]
        signals = {s:[dict(closeMs=0, side="long")]*2 for s in symbols}
        ticks = [(t, s, tick(t, **params)) for t, params in (
            (0, {}), (BAR, dict(funding="0.001")), (8*BAR, dict(last=103))) for s in symbols]
        result = simulate(*configs, strategies, signals, ticks)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["portfolio"]["peakSlots"], 10)
        self.assertEqual(result["portfolio"]["trades"], 10)
        rows = result["members"]
        self.assertEqual(rows[symbols[-1]+"-t8"]["refusals"], {"slots":1,"duplicate":1})
        self.assertEqual(rows[symbols[0]+"-t16"]["trades"], 0)
        self.assertEqual(rows[symbols[0]+"-t16"]["refusals"]["lower_rank"], 1)
        member = rows[symbols[0]+"-t8"]
        self.assertEqual(member["trades"], 1)
        trade, = member["fills"]
        self.assertEqual(trade["exitReason"], "time")
        self.assertEqual(trade["target"]["targetPrice"], "103")
        self.assertLess(D(trade["funding"]), 0)
        self.assertEqual(D(member["net"])*10+200, D(result["portfolio"]["cash"]))
        self.assertEqual(len(member["whatIf"]["tests"]), 3)

    def test_expiry_depth_partial_and_temporal(self):
        symbol = "BTCUSDT"
        def run(rows,hold=8):
            return simulate(*inputs([symbol]), [candidate(symbol,hold)],
                {symbol:[dict(closeMs=0,side="short")]}, [(r["ms"],symbol,r) for r in rows])
        a = run([tick(0,bidQty=0), tick(120_000,filledQty=1), tick(BAR,98)])
        short, = a["members"][symbol+"-t8"]["fills"]
        self.assertEqual(short["exitReason"], "take_profit")
        self.assertEqual(short["signedQuantity"], "-1")
        self.assertEqual(short["entryMs"],120_000)
        self.assertEqual(short["target"]["leverage"], "10")
        b = run([tick(0,bid=95),tick(120_001)])
        self.assertEqual(b["members"][symbol+"-t8"]["decisions"][0]["reason"],"expired")
        self.assertEqual(b["status"],"inconclusive")
        c = run([tick(0), tick(BAR,98), tick(16*BAR,101)],16)
        trade, = c["members"][symbol+"-t16"]["fills"]
        self.assertIsNone(trade["target"])
        self.assertEqual(trade["exitMs"],16*BAR)
        self.assertEqual(c["portfolio"]["profitFactor"],"0")
        d = run([tick(0),tick(BAR,111)])
        self.assertEqual(d["members"][symbol+"-t8"]["fills"][0]["exitReason"], "liquidation")
        partial = run([tick(0),tick(BAR,98,askQty=".01"),tick(2*BAR)])
        self.assertEqual(partial["status"], "inconclusive")
        self.assertEqual(partial["portfolio"]["trades"], 1)
        self.assertEqual(len(partial["members"][symbol+"-t8"]["fills"][0]["legs"]),2)
        divergent = run([tick(1,leverage=dict(short=7), leverageMs=1)])
        self.assertIn("historical_leverage_divergence", divergent["gaps"])

    def test_replay_gate_end_to_end(self):
        from tempfile import TemporaryDirectory
        from factory.execution_replay import publish
        from market import save
        symbol = "BTCUSDT"
        with TemporaryDirectory() as raw:
            root = Path(raw)
            snapshot, profile, limits = inputs([symbol])
            snapshot.update(period="2026-12-16", days=1, environment="mainnet", binding="simulated",
                            id=uuid4().hex, engine=contract.CAPABILITY, errors={}, expected=1, request="fixture",
                            preset=profile["preset"], timers=[8,16], exitField="sweepExits", exitChoice="timed", predicate="v6a")
            snapshot["contracts"][symbol].update(symbol="BTC-USDT", version="v1", observedMs=1)
            start, end = contract.interval(snapshot)
            folder = contract.market_dir(root,snapshot)
            folder.mkdir(parents=True)
            path = folder/(symbol+".jsonl.gz")
            with gzip.open(path, "wt") as out:
                for t in range(start,end,60_000):
                    point = tick(t,103 if t >= start + 2*BAR else 100)
                    if t == start+BAR+60_000:
                        point["funding"] = "0.0001"
                    out.write(json.dumps(point)+"\n")
            doc = dict(version="bingx-execution@1",venue="bingx",environment="mainnet", source="fixture",
                       binding="simulated", marginMode="isolated", startMs=start, endMs=end, complete=True,
                       symbols={symbol:dict(version="v1",symbol="BTC-USDT",sha256=contract.file_hash(path),
                          lastComplete=True,markComplete=True,bookComplete=True,fundingComplete=True,
                          maxGapMs=60_000,fundingTimes=[start+BAR+60_000])})
            save(folder/"manifest.json",doc)
            snapshot["marketHash"] = api.revision(doc)
            ref = destination.save(root,snapshot)
            capture = contract.directory(root)/(ref["sha256"]+".json")
            self.assertIn("1440 observações", replay_history.inspect_capture(capture, scan=True))
            profile.update(oosDays=1,maxPositions=10,entryWindowSeconds=120)
            profile["exitPolicy"]["history"]["references"]=contract.references(snapshot)
            campaign = root/"campaigns"/"test"
            save(campaign/"evidence"/(symbol+".json.gz"), dict(campaign_id="test",oos_first_bar_ms=start,end_exclusive_ms=end,
                decisions=[dict(v6a=True,side="long",open_ms=start,available_at_ms=start+BAR,valid_until_ms=start+BAR+120001)]))
            def run(status):
                report = dict(status=status,campaign_id="test",unavailable=0,failed=0,approved=[candidate(symbol)],
                              profile=dict(research_profile=profile,execution_policy=dict(limits=limits)))
                publish(root,campaign,report,contract.frozen(root,profile))
                return report
            self.assertFalse(run("running")["approved"])
            ok = run("completed")
            self.assertTrue(contract.certified(ok["destinationReplay"],profile,ok["approved"]),ok["destinationReplay"])
            self.assertEqual(ok["destinationReplay"]["members"][0]["trades"],1)
            self.assertFalse(contract.certified(ok["destinationReplay"],profile,[candidate("OTHERUSDT")]))
            path.write_bytes(b"changed after preview")
            rejected = run("completed")
            self.assertFalse(rejected["approved"])
            self.assertEqual(rejected["destinationReplay"]["status"],"inconclusive")
