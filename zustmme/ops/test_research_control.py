import concurrent.futures
from datetime import datetime, timezone
import fcntl
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from ops.control import dispatch, ensure_unit, projection, reconcile
from ops.control_state import ControlGate, allows_entries, atomic_json
from research_profile import DEFAULT_PROFILE, MSS_DEFAULTS, MSS_PRESET, campaign_id

CATALOG = "a" * 64


class ResearchControllerTests(unittest.TestCase):
    def mss_profile(self):
        profile = {**self.profile, **MSS_DEFAULTS}
        profile.pop("fixedQuoteUsdt")
        return profile

    def test_mss_paper_research_acceptance_proves_bound_opt_in(self):
        wallet = "paper-mss"
        profile = self.mss_profile()
        code, capabilities = self.request("capabilities", None)
        self.assertEqual(code, 200)
        self.assertEqual(capabilities["registeredStrategies"][MSS_PRESET]["paperExecutionVersion"], 1)
        command = self.selection(profile=profile, paperWalletId=wallet)
        with patch("monitor.wallets.selection", return_value=(1, wallet, [wallet])):
            self.assertEqual(self.request("research", {**command, "paperEntries": False})[0], 400)
            code, receipt = self.request("research", command)
        self.assertEqual(code, 202, receipt)
        self.assertTrue(receipt["mssPaperExecution"])
        self.assertEqual(receipt["paperWalletId"], wallet)
        self.assertTrue(ControlGate(self.root).policy()["mssPaperExecution"])
        self.assertEqual(self.request("receipt", {"requestId": command["requestId"]}), (200, receipt))

    def test_existing_reference_mss_needs_explicit_configuration_to_enable_paper_orders(self):
        wallet = "paper-mss"
        profile = self.mss_profile()
        code, receipt = self.request("research", self.selection(profile=profile))
        self.assertEqual(code, 202, receipt)
        self.assertFalse(receipt["mssPaperExecution"])
        factory = self.status("completed", profile)
        atomic_json(self.root / "factory.json", factory)
        monitor = self.root / "monitor"
        monitor.mkdir()
        heartbeat = {"wallet_id": wallet}
        atomic_json(monitor / "status.json", heartbeat)

        def command(action, revision, **settings):
            return self.request("command", dict(action=action, expectedRevision=revision, requestId=str(uuid4()),
                                                campaignId=factory["campaign_id"], paperWalletId=wallet, **settings))

        with (patch("ops.control.active_wallet", return_value=wallet),
              patch("ops.control.monitor_control_supported", return_value=True)):
            for action, revision in (("pause-monitor", 1), ("resume-monitor", 2), ("pause-monitor", 3)):
                code, receipt = command(action, revision)
                self.assertEqual(code, 202, receipt)
                self.assertFalse(receipt["mssPaperExecution"])
            methods = {"entry": {"mode": "market"}, "exit": {"mode": "market"}}
            code, receipt = command("configure-monitor", 4, monitorExecution=methods)
            self.assertEqual(code, 409)
            self.assertIn("must load Market Structure Shift Paper", receipt["error"])
            atomic_json(monitor / "status.json", {**heartbeat, "market_structure_shift_paper_protocol": 1})
            code, receipt = command("configure-monitor", 4, monitorExecution=methods)
            self.assertEqual(code, 202, receipt)
            self.assertTrue(receipt["mssPaperExecution"])
            self.assertTrue(receipt["monitorPaused"])
            code, receipt = command("resume-monitor", 5)
            self.assertEqual(code, 202, receipt)
            self.assertFalse(receipt["monitorPaused"])
            self.assertTrue(receipt["mssPaperExecution"])
            self.assertEqual(receipt["campaignId"], factory["campaign_id"])
            policy = ControlGate(self.root).policy()
            cutoff = policy["monitorResumeAfterMs"]
            self.assertFalse(allows_entries(policy, cutoff, self.today, profile))
            self.assertTrue(allows_entries(policy, cutoff + 1, self.today, profile))
        code, receipt = self.request("research", self.selection(6, profile=self.profile))
        self.assertEqual(code, 202, receipt)
        self.assertFalse(receipt["mssPaperExecution"])
        self.assertNotIn("mssPaperExecution", ControlGate(self.root).policy())

    def test_new_run_uses_separate_checkpoints_and_restore_reuses_the_original_run(self):
        previous = dict(self.profile, runId=str(uuid4()))
        fresh = dict(self.profile, runId=str(uuid4()))
        original = self.status("completed", previous)
        atomic_json(self.root / "factory.json", original)
        self.assertEqual(self.request("research", self.selection(profile=fresh))[1]["factory"]["state"], "starting")
        self.assertNotEqual(original["campaign_id"], campaign_id(CATALOG, fresh))
        self.request("command", {"action": "reset", "expectedRevision": 1, "requestId": str(uuid4())})
        restored = self.request("research", self.selection(2, profile=previous))
        self.assertEqual((restored[0], restored[1]["factory"]["state"], restored[1]["campaignId"]),
                         (202, "completed", original["campaign_id"]))


    def test_two_hour_sweep_requires_a_paper_wallet_and_updated_monitor(self):
        request = self.selection(profile=dict(self.profile, timeframe="2h"))
        self.assertEqual(self.request("research", dict(request, paperEntries=False))[0], 400)
        self.assertEqual(self.request("research", request)[0], 400)
        request["paperWalletId"] = "00-paper-wallet"
        with patch("monitor.wallets.selection", return_value=(1, "00-paper-wallet", ["00-paper-wallet"])):
            self.assertEqual(self.request("research", dict(request, paperEntries=False))[0], 400)
            (self.root / "monitor").mkdir(exist_ok=True)
            with (self.root / "monitor" / "monitor.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertIn("2h Paper", self.request("research", request)[1]["error"])
            self.assertEqual(self.request("research", request)[0], 202)

    def test_paper_execution_pins_wallet_in_receipt_and_refuses_live(self):
        profile = dict(self.profile, exitMode="sweep_wick_3r", riskRewardMultiple=6,
                       paperExecution={"entryMode":"market","exitMode":"chase_once"})
        selection = self.selection(profile=profile)
        selection["paperWalletId"] = "00-paper-wallet"
        self.assertEqual(self.request("research", dict(selection, paperEntries=False))[0], 400)
        self.assertEqual(self.request("research", selection)[0], 409)
        with patch("monitor.wallets.selection", return_value=(1, "other", ["00-paper-wallet","other"])):
            code, receipt = self.request("research", selection)
            self.assertEqual(code, 202, receipt)
            self.assertEqual(receipt["paperWalletId"], "00-paper-wallet")
            self.assertEqual(ControlGate(self.root).policy()["paperWalletId"], "00-paper-wallet")
            self.assertEqual(self.request("research", dict(selection, paperWalletId="other"))[0], 409)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.today = datetime.now(timezone.utc).date().isoformat()
        self.units = set()
        self.profile = {**DEFAULT_PROFILE, "initialCapitalUsdt": 2500, "factoryCpuCores": 1}

    def request(self, verb, body):
        return dispatch(self.root, verb, body, manager=lambda: None,
                        ensure=lambda root, role: self.units.add(role))

    def selection(self, rev=0, **changes):
        return {"requestId": str(uuid4()), "expectedRevision": rev, "periodEnd": self.today,
                "profile": self.profile, **changes}

    def status(self, name, profile, **fields):
        return {"status": name, "campaign_id": campaign_id(CATALOG, profile), **fields,
                "profile": {"oos_end_exclusive": self.today, "catalog_id": CATALOG, "research_profile": profile}}

    def test_concurrent_duplicate_and_observable_receipt(self):
        command = self.selection()
        self.assertEqual(self.request("receipt", {"requestId": command["requestId"]})[0], 404)
        self.assertFalse((self.root / "control.sqlite3").exists())
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda _: self.request("research", command), range(2)))
        self.assertEqual(replies[0], replies[1])
        code, accepted = replies[0]
        self.assertEqual((code, accepted["researchProfile"], accepted["campaignId"]), (202, self.profile, None))
        self.assertEqual(self.request("receipt", {"requestId": command["requestId"]}), (200, accepted))
        self.assertEqual(self.request("research", {**command, "profile": DEFAULT_PROFILE})[0], 409)
        self.assertEqual(self.request("research", self.selection(0))[0], 409)
        self.assertEqual(self.units, {"control"})
        self.assertFalse((self.root / "monitor").exists())

    def test_prevents_replacing_a_pending_or_running_selection(self):
        command = self.selection()
        self.assertEqual(self.request("research", command)[0], 202)
        # The Factory is launching and has not yet acquired its worker lock.
        self.assertEqual(self.request("research", self.selection(1, profile=DEFAULT_PROFILE))[0], 409)
        with (self.root / "factory.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.request("research", self.selection(1, profile=DEFAULT_PROFILE))[0], 409)
            atomic_json(self.root / "factory.json", self.status("running", self.profile,
                        applied_revision=1, updated_at=datetime.now(timezone.utc).isoformat()))
            gate = ControlGate(self.root)
            boundary = gate.policy()["resumeAfterMs"]
            same = self.request("research", self.selection(1))
            self.assertEqual((same[0], same[1]["factory"]["state"]), (202, "running"))
            self.assertEqual(gate.policy()["resumeAfterMs"], boundary)
        self.assertEqual(self.request("command", {"action": "pause", "requestId": str(uuid4()),
                                                 "expectedRevision": 2})[0], 202)
        atomic_json(self.root / "factory.json", self.status("paused", self.profile))
        self.assertEqual(self.request("research", self.selection(3))[0], 202)
        self.assertEqual(gate.policy()["intent"], "start")

    def test_reset_releases_selection_preserves_receipts_and_stops_only_factory(self):
        gate = ControlGate(self.root)
        first = self.selection(paperEntries=False)
        self.assertEqual(self.request("research", first)[0], 202)
        snapshot = self.status("running", self.profile)
        atomic_json(self.root / "factory.json", snapshot)
        stop = {"requestId": str(uuid4()), "action": "reset", "expectedRevision": 1}
        second = self.selection(2, profile={**self.profile, "oosDays": 60})
        with (self.root / "factory.lock").open("a") as worker:
            fcntl.flock(worker, fcntl.LOCK_EX)
            code, result = self.request("command", stop)
            self.assertEqual(code, 202)
            self.assertEqual(result["factory"]["state"], "resetting")
            self.assertEqual(result["admission"]["state"], "blocked")
            self.assertFalse(allows_entries(gate.policy(), 2**53, self.today, self.profile))
            self.assertIsNone(result["periodEnd"])
            self.assertIsNone(result["campaignId"])
            self.assertIsNone(result["researchProfile"])
            self.assertEqual(self.request("research", second)[0], 409)
            with patch("ops.control.unit_active", return_value=True), patch("ops.control.run") as manager:
                reconcile(self.root, gate.policy(), lambda root, role: self.units.add(role))
                from ops.control import unit_name
                manager.assert_called_once_with(["systemctl", "--user", "stop", "--no-block",
                                                 unit_name(self.root, "factory") + ".service"])
        self.assertEqual(self.request("status", None)[1]["factory"]["state"], "idle")
        for action in ("start", "pause"):
            cmd = {"requestId": str(uuid4()), "action": action, "expectedRevision": 2}
            self.assertEqual(self.request("command", cmd)[0], 409)
        self.assertEqual(self.request("research", self.selection(1))[0], 409)
        self.assertEqual(self.request("receipt", {"requestId": first["requestId"]})[1]["campaignId"], snapshot["campaign_id"])
        self.assertEqual(json.loads((self.root / "factory.json").read_text()), snapshot)
        self.assertEqual(self.request("research", second)[0], 202)
        self.assertEqual(self.request("command", stop), (code, result))
        self.assertEqual(gate.policy()["researchProfile"]["oosDays"], 60)
        self.assertEqual(gate.policy()["lastResetRevision"], 2)
        self.assertEqual(gate.policy()["revision"], 3)

    def test_legacy_completion_same_day_new_profile_and_partial_workers(self):
        legacy = {"status": "completed", "campaign_id": campaign_id(CATALOG, DEFAULT_PROFILE),
                  "profile": {"oos_end_exclusive": self.today, "catalog_id": CATALOG}}
        atomic_json(self.root / "factory.json", legacy)
        first = self.request("research", self.selection(profile=DEFAULT_PROFILE))
        self.assertEqual((first[0], first[1]["campaignId"], first[1]["factory"]["state"]),
                         (202, legacy["campaign_id"], "completed"))
        gate = ControlGate(self.root)
        launched = []
        reconcile(self.root, gate.policy(), lambda root, role: launched.append(role))
        self.assertEqual(launched, ["monitor"])
        second = self.request("research", self.selection(1))
        self.assertEqual((second[0], second[1]["campaignId"], second[1]["factory"]["state"]),
                         (202, None, "starting"))
        launched.clear()
        def partial(root, role):
            launched.append(role)
            if role == "monitor":
                raise OSError("paper unavailable")
        reconcile(self.root, gate.policy(), partial)
        self.assertEqual(launched, ["monitor", "factory"])
        self.assertEqual(projection(self.root, gate.policy())["executor"]["reason"], "paper unavailable")
        atomic_json(self.root / "factory.json", self.status("completed", self.profile))
        launched.clear()
        reconcile(self.root, gate.policy(), lambda root, role: launched.append(role))
        self.assertEqual(launched, ["monitor"])
        policy = gate.policy()
        later = policy["resumeAfterMs"] + 1
        self.assertFalse(allows_entries(policy, later, self.today, DEFAULT_PROFILE))
        self.assertTrue(allows_entries(policy, later, self.today, self.profile))

    def test_capacity_affinity_and_pool_use_the_admitted_count(self):
        with patch("ops.cpu_list.physical_cpus", return_value=[2, 7]):
            invalid = self.selection(profile={**self.profile, "factoryCpuCores": 3})
            self.assertEqual(self.request("research", invalid)[0], 400)
            self.assertEqual(self.units, set())
            self.profile["factoryCpuCores"] = 2
            self.assertEqual(self.request("research", self.selection())[0], 202)
            with patch("ops.control.unit_active", return_value=False), patch("ops.control.run") as run:
                ensure_unit(self.root, "factory")
                args = run.call_args[0][0]
                self.assertIn("--property=CPUAffinity=2 7", args)
                self.assertEqual(args[-3:], ["factory", str(self.root), "2"])

    def test_capabilities_and_dates_are_independent_of_the_service_manager(self):
        def never():
            self.fail("Read-only receipt and capabilities must work without systemd.")
        c, manifest = dispatch(self.root, "capabilities", None, manager=never)
        self.assertEqual((c, manifest["version"], manifest["defaults"]), (200, 1, {**DEFAULT_PROFILE, "livePolicyVersion": 2}))
        self.assertFalse((self.root / "control.sqlite3").exists())
        command = self.selection(periodEnd="2026-02-30")
        self.assertEqual(self.request("research", command)[0], 400)
        command["periodEnd"] = "2020-01-01"
        self.assertEqual(self.request("research", command)[0], 409)
        self.assertEqual(self.units, set())
        (self.root / "catalogs").mkdir()
        (self.root / "catalogs/2020-01-01.json.gz").touch()
        self.assertEqual(self.request("research", command)[0], 202)
        self.assertEqual(dispatch(self.root, "receipt", {"requestId": command["requestId"]}, manager=never)[0], 200)

    def test_signal_only_research_reuses_factory_and_paper_reentry_waits_for_next_bar(self):
        gate = ControlGate(self.root)
        for bad in (0, 1, "false", None):
            self.assertEqual(self.request("research", self.selection(paperEntries=bad))[0], 400)
        with patch("ops.control_state.time.time_ns", return_value=100_000_000):
            command = self.selection(paperEntries=False)
            code, first = self.request("research", command)
        self.assertEqual((code, first["paperEntries"]), (202, False))
        self.assertEqual(self.request("receipt", {"requestId": command["requestId"]})[1], first)
        self.assertFalse(allows_entries(gate.policy(), 200, self.today, self.profile))
        with patch("ops.control_state.time.time_ns", return_value=300_000_000):
            self.assertTrue(self.request("research", self.selection(1))[1]["paperEntries"])
        policy = gate.policy()
        self.assertFalse(allows_entries(policy, 300, self.today, self.profile))
        self.assertTrue(allows_entries(policy, 301, self.today, self.profile))
        self.assertEqual(self.request("research", self.selection(2, paperEntries=False))[0], 202)
        period = self.selection(3)
        del period["profile"]
        self.assertTrue(self.request("period", period)[1]["paperEntries"])
        self.assertNotIn("researchProfile", gate.policy())

    def test_incompatible_active_worker_rejects_extended_policy_and_window(self):
        monitor = self.root / "monitor"
        monitor.mkdir()
        with (monitor / "monitor.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            atomic_json(monitor / "status.json", {"research_protocol":1})
            for change in ({"paperEntries": False}, {"profile": dict(self.profile, oosDays=60)}):
                self.assertEqual(self.request("research", self.selection(**change))[0], 409)
            atomic_json(monitor / "status.json", {"research_protocol":1, "research_window_protocol":1})
            self.assertEqual(self.request("research", self.selection(paperEntries=False))[0], 409)
            atomic_json(monitor / "status.json", {"research_protocol":1, "research_window_protocol":1, "execution_policy_protocol":1})
            self.assertEqual(self.request("research", self.selection(paperEntries=False))[0], 202)

    def test_refuses_unupgraded_paper_before_changing_policy(self):
        monitor = self.root / "monitor"
        monitor.mkdir()
        with (monitor / "monitor.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.request("research", self.selection())[0], 409)
            self.assertEqual(ControlGate(self.root).policy()["revision"], 0)
            atomic_json(monitor / "status.json", {"research_protocol": 1})
            self.assertEqual(self.request("research", self.selection())[0], 409)
            atomic_json(monitor / "status.json", {"research_protocol": 1, "execution_policy_protocol": 1})
            self.assertEqual(self.request("research", self.selection())[0], 202)

    def test_long_window_reaches_upgraded_monitor_and_old_worker_reports_rejection(self):
        monitor = self.root / "monitor"
        monitor.mkdir()
        command = self.selection(profile=dict(self.profile, entryWindowSeconds=3600))
        protocols = {"research_protocol": 1, "execution_policy_protocol": 1, "technical_search_protocol": 1}
        with (monitor / "monitor.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            atomic_json(monitor / "status.json", {**protocols, "research_window_protocol": 1})
            code, rejection = self.request("research", command)
            self.assertEqual(code, 409)
            self.assertIn("requested entry window", str(rejection))
            self.assertEqual(ControlGate(self.root).policy()["revision"], 0)
            atomic_json(monitor / "status.json", {**protocols, "research_window_protocol": 2})
            code, accepted = self.request("research", command)
        self.assertEqual((code, accepted["researchProfile"]["entryWindowSeconds"]), (202, 3600))

    def test_position_slots_require_a_compatible_running_monitor(self):
        monitor = self.root / "monitor"
        monitor.mkdir()
        command = self.selection(profile=dict(self.profile, maxPositions=3))
        protocols = {"research_protocol": 1, "execution_policy_protocol": 1}
        with (monitor / "monitor.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            atomic_json(monitor / "status.json", protocols)
            self.assertEqual(self.request("research", command)[0], 409)
            self.assertEqual(ControlGate(self.root).policy()["revision"], 0)
            atomic_json(monitor / "status.json", {**protocols, "position_slots_protocol": 1})
            code, accepted = self.request("research", command)
        self.assertEqual((code, accepted["researchProfile"]["maxPositions"]), (202, 3))

    def test_original_receipt_finds_its_campaign_after_a_profile_switch(self):
        command = self.selection()
        accepted = self.request("research", command)[1]
        self.assertIsNone(accepted["campaignId"])
        lookup = {"requestId": command["requestId"]}
        atomic_json(self.root / "factory.json", self.status("running", self.profile))
        expected = campaign_id(CATALOG, self.profile)
        self.assertEqual(self.request("receipt", lookup)[1]["campaignId"], expected)
        atomic_json(self.root / "factory.json", self.status("completed", DEFAULT_PROFILE))
        self.assertIsNone(self.request("receipt", lookup)[1]["campaignId"])
        target = self.root / "catalogs" / (self.today + ".json.gz")
        target.parent.mkdir()
        with gzip.open(target, "wt") as stream:
            json.dump({"available_at_ms": int(datetime.now(timezone.utc).timestamp() * 1000),
                       "snapshot_id": CATALOG}, stream)
        self.assertIsNone(self.request("receipt", lookup)[1]["campaignId"])
        dest = self.root / "campaigns" / expected / "catalog.json.gz"
        dest.parent.mkdir(parents=True)
        dest.write_bytes(target.read_bytes())
        recovered = self.request("receipt", lookup)[1]
        self.assertEqual((recovered["revision"], recovered["campaignId"]), (accepted["revision"], expected))

    def test_new_preset_receipt_does_not_reuse_the_old_campaign_with_identical_research_inputs(self):
        original = self.selection()
        self.assertEqual(self.request("research", original)[0], 202)
        old = self.status("completed", self.profile)
        atomic_json(self.root / "factory.json", old)
        _, manifest = self.request("capabilities", {})
        new_profile = {**manifest["defaults"], **self.profile}
        self.assertEqual(new_profile, {**self.profile, "livePolicyVersion": 2})
        command = self.selection(1, profile=new_profile)
        monitor = self.root / "monitor"
        monitor.mkdir()
        protocols = {"research_protocol": 1, "research_window_protocol": 1, "execution_policy_protocol": 1}
        with (monitor / "monitor.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            atomic_json(monitor / "status.json", protocols)
            self.assertEqual(self.request("research", command)[0], 409)
            atomic_json(monitor / "status.json", {**protocols, "live_policy_version": 2})
            code, accepted = self.request("research", command)
        self.assertEqual((code, accepted["campaignId"]), (202, None))
        active = self.status("running", new_profile)
        atomic_json(self.root / "factory.json", active)
        self.assertNotEqual(active["campaign_id"], old["campaign_id"])
        self.assertEqual(self.request("receipt", {"requestId": command["requestId"]})[1]["campaignId"], active["campaign_id"])
        self.assertEqual(self.request("research", original)[0], 202)
