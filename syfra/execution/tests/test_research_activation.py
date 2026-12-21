"""Research receipts, controller selection and the execution ledger on one isolated host."""

import fcntl
import json
import os
import sqlite3
import unittest
from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from execution import engine
from execution.store import ExecutionError, account_binding
from execution.tests import test_engine as fixtures
from execution.worker import publish_heartbeat
from research import journal
from research.service import finish
from research.targets import resolve_target


class ResearchActivationTest(unittest.TestCase):
    def setUp(self):
        sim = self.sim = fixtures.EngineTest()
        sim.setUp()
        self.addCleanup(sim.doCleanups)
        self.env = patch.dict(os.environ, {"SYFRA_EXECUTION_DIR": str(sim.root / "live")})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.controller = sqlite3.connect(sim.root / "control.sqlite3")
        self.addCleanup(self.controller.close)
        self.controller.execute("""CREATE TABLE IF NOT EXISTS commands (
            revision INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
            command TEXT NOT NULL, policy TEXT NOT NULL, accepted TEXT NOT NULL)""")
        (sim.root / "control.lock").touch()
        self.config = dict(fixtures.CFG)
        self.research = str(uuid4())
        self.profile = {"initialCapitalUsdt": 1000, "oosDays": 60, "entryWindowSeconds": 15}
        self.original = {
            "action": "research",
            "requestId": self.research,
            "expectedRevision": 0,
            "periodEnd": "2026-11-28",
            "profile": self.profile,
            "paperEntries": False,
        }
        self.policy = {
            "revision": 1,
            "intent": "start",
            "resumeAfterMs": 0,
            "periodEnd": self.original["periodEnd"],
            "researchProfile": self.profile,
            "paperEntries": False,
        }
        self.selection(self.original, self.policy)
        self.reviewed = "0" * 64

    def selection(self, command, policy):
        with self.controller:
            self.controller.execute(
                "INSERT INTO commands VALUES(?,?,?,?,?)",
                (policy["revision"], command["requestId"], json.dumps(command), json.dumps(policy), "{}"),
            )

    def accept(self, *, venue="bingx", observed="first", paper=False, text="Teste os contratos Bybit Linear."):
        env = "testnet" if venue == "bybit" else "vst"
        self.config.update(venue=venue, environment=env)
        self.issue("connect")
        self.sim.configure_split()
        self.issue("save-allocation", manualUsdt="0", monitorUsdt="1000")
        self.reviewed = self.sim.policy_ref()
        publish_heartbeat(self.sim.db, self.sim.t)
        registry = self.sim.root / "live" / "accounts.json"
        registry.write_text(json.dumps([self.config]))
        registry.chmod(0o600)
        destination = (
            {"venue": "paper", "accountId": None}
            if paper
            else {
                "venue": venue,
                "accountId": "desk",
                "environment": env,
            }
        )
        journal.submit(
            self.sim.root,
            {
                "text": text,
                "expectedRevision": 0,
                "requestId": self.research,
                "target": destination,
            },
        )
        with journal.session(self.sim.root) as db:
            target = resolve_target(self.sim.root, journal.get(db, self.research))
            db.execute(
                "UPDATE request_targets SET resolved=? WHERE request_id=?",
                (json.dumps(target), self.research),
            )
        receipt = {"requestId": self.research, "revision": 1, "campaignId": observed}
        finish(self.sim.root, self.research, 1, "accepted", receipt=receipt)

    def issue(self, action, **fields):
        cmd = {
            "requestId": str(uuid4()),
            "action": action,
            "accountId": self.config["id"],
            "expectedRevision": self.sim.db.execute("SELECT revision FROM meta").fetchone()[0],
            **fields,
        }
        self.apply(cmd)
        return cmd

    def apply(self, cmd):
        sim = self.sim
        engine.command(
            sim.db, {self.config["id"]: self.config}, cmd, sim.path, sim.factory, sim.adapter, lambda: sim.t
        )

    def arm(self, **fields):
        return self.issue(
            "arm-research", **{"researchRequestId": self.research, "policyRef": self.reviewed, **fields}
        )

    def account(self):
        return engine.projection(self.sim.db, {"desk": self.config})["accounts"][0]

    def assert_observing(self):
        self.assertEqual(self.account()["mode"], "observe")
        self.assertIsNone(self.account()["researchRequestId"])
        self.assertFalse(self.sim.db.execute("SELECT 1 FROM research_subscriptions").fetchone())
        self.assertEqual(self.sim.v.calls, [])

    def test_factory_reset_revokes_campaign_consent_before_a_pending_signal(self):
        self.accept()
        self.arm()
        self.sim.add_signal(101 * fixtures.BAR)
        self.selection({"requestId": str(uuid4()), "action": "reset"},
                       {"revision": 2, "intent": "pause", "periodEnd": None,
                        "lastResetRevision": 2, "paperEntries": False})
        self.sim.cycle()
        self.assertEqual(self.account()["mode"], "draining")
        self.assertEqual(self.sim.v.calls, [])

    def test_research_starts_the_selected_executor_without_granting_order_consent(self):
        self.check_executor_start("bingx")

    def test_selecting_market_for_bingx_uses_the_reviewed_policy_reference(self):
        self.accept()
        sim = self.sim
        def projection():
            return engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t,
                                     factory=sim.factory)["accounts"][0]

        sim.db.execute("DELETE FROM bingx_sweep_execution_worker")
        waiting = projection()
        self.assertNotIn("marketEntryRef", waiting["campaignPolicy"])
        preview_ref = waiting["campaignPolicyPreview"]["marketEntryRef"]
        publish_heartbeat(sim.db, sim.t)
        offer = projection()["campaignPolicy"]
        market = offer["marketEntryRef"]
        self.assertEqual(market, preview_ref)
        self.assertEqual(len({market, offer["policyRef"], offer["passiveChaseRef"]}), 3)
        sim.db.execute("DELETE FROM bingx_sweep_execution_worker")
        with self.assertRaisesRegex(ExecutionError, "Atualize o executor BingX"):
            self.arm(policyRef=market)
        self.assert_observing()
        publish_heartbeat(sim.db, sim.t)
        self.arm(policyRef=market)
        self.assertEqual(self.account()["policy"]["bingxEntryMode"], "market")
        self.assertEqual(projection()["campaignPolicy"]["policyRef"], market)
        self.assertEqual(sim.v.calls, [])

    def test_bingx_3r_receipt_binds_market_entry_and_take_profit_chase_to_consent(self):
        self.accept(text="Use entrada a mercado na BingX. Stop a mercado no extremo do candle da Bybit. "
                         "Use GTC com Chase contínuo no alvo de 3R.")
        sim = self.sim
        header = json.loads(sim.factory.read_text())
        header["profile"]["execution_policy"]["limits"]["exitMode"] = "sweep_wick_3r"
        header["profile"]["research_profile"] = {**self.profile, "exitMode": "sweep_wick_3r"}
        sim.factory.write_text(json.dumps(header))
        with self.controller:
            self.controller.execute("""UPDATE commands SET command=json_set(command,'$.profile.exitMode','sweep_wick_3r'),
                                       policy=json_set(policy,'$.researchProfile.exitMode','sweep_wick_3r')""")
        def preview():
            return engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t, factory=sim.factory)["accounts"][0]

        sim.db.execute("DELETE FROM bingx_sweep_execution_worker")
        self.assertIsNone(preview()["campaignPolicy"])
        reviewed = preview()["campaignPolicyPreview"]
        self.assertEqual(reviewed["policy"]["bingxEntryMode"], "market")
        self.assertEqual(reviewed["policy"]["bingxExitMode"], "gtc_chase")
        self.assertNotIn("passiveChaseRef", reviewed)
        self.assertNotIn("marketEntryRef", reviewed)
        with self.assertRaisesRegex(ExecutionError, "Atualize o executor"):
            self.arm(policyRef=reviewed["policyRef"])
        self.assert_observing()
        publish_heartbeat(sim.db, sim.t)
        proposal = preview()["campaignPolicy"]
        self.assertEqual(proposal["policyRef"], reviewed["policyRef"])
        self.assertNotIn("passiveChaseRef", proposal)
        self.assertNotIn("marketEntryRef", proposal)
        self.arm(policyRef=reviewed["policyRef"])
        active = self.account()
        self.assertEqual((active["mode"], active["researchRequestId"]), ("live", self.research))
        self.assertEqual(active["policy"]["exitMode"], "sweep_wick_3r")
        self.assertEqual(active["policy"]["bingxExitMode"], "gtc_chase")
        self.assertEqual(sim.v.calls, [])

    def test_bybit_research_starts_only_the_registered_account_service(self):
        self.check_executor_start("bybit")

    def test_research_start_checks_bybit_worker_even_when_shared_worker_is_healthy(self):
        from execution.account_worker import publish_account_heartbeat
        from research.live_start import start_for_research

        self.margin_campaign("bybit", 8)
        sim = self.sim
        registry = sim.root / "live" / "accounts.json"
        registry.rename(registry.with_name("accounts-bybit.json"))
        config = {**self.config, "_dedicatedBybit": True}
        with self.controller:
            self.controller.execute("""UPDATE commands SET policy=json_set(policy,
                '$.researchProfile.exitMode','sweep_wick_3r') WHERE request_id=?""", (self.research,))

        def check():
            with journal.session(sim.root) as db:
                db.execute("INSERT OR REPLACE INTO research_live_starts VALUES(?,'pending')", (self.research,))
            start_for_research(sim.root, self.research, status=lambda *_: "active",
                               start=lambda *_: self.fail("unexpected start"), clock=lambda: sim.t)
            with journal.session(sim.root) as db:
                return db.execute("SELECT status FROM research_live_starts WHERE request_id=?", (self.research,)).fetchone()[0]

        self.assertEqual(check(), "blocked")
        publish_account_heartbeat(sim.db, config, sim.t - 120_000)
        self.assertEqual(check(), "blocked")
        publish_account_heartbeat(sim.db, config, sim.t)
        with sim.db:
            sim.db.execute("UPDATE account_worker_status SET features=? WHERE account=?",
                           (json.dumps(["monitor_margin_worker"]), config["id"]))
        self.assertEqual(check(), "blocked")
        publish_account_heartbeat(sim.db, config, sim.t)
        sim.db.execute("UPDATE meta SET heartbeat=NULL")
        self.assertEqual(check(), "active")
        self.assert_observing()

    def test_shared_start_accepts_another_live_account_only_with_confirmed_separate_ownership(self):
        from research.live_start import start_for_research

        self.accept(venue="bingx")
        sim = self.sim
        dedicated = {**self.config, "id": "other-desk", "venue": "bybit", "environment": "testnet"}
        (sim.root / "live" / "accounts-bybit.json").write_text(json.dumps([dedicated]))
        sim.db.execute("INSERT INTO accounts(id,venue,env,alias,mode) VALUES ('other-desk','bybit','mainnet','Other','live')")
        starts = []
        for expected in ("blocked", "active"):
            with journal.session(sim.root) as db:
                db.execute("INSERT OR REPLACE INTO research_live_starts VALUES(?,'pending')", (self.research,))
            start_for_research(sim.root, self.research, status=lambda *_: "active" if starts else "inactive",
                               start=lambda *args: starts.append(args))
            with journal.session(sim.root) as db:
                state = db.execute("SELECT status FROM research_live_starts WHERE request_id=?", (self.research,)).fetchone()[0]
            self.assertEqual(state, expected)
            if expected == "blocked":
                self.assertFalse(starts)
                sim.db.execute("UPDATE accounts SET env='testnet' WHERE id='other-desk'")
        self.assertEqual(len(starts), 1)
        self.assertEqual(sim.db.execute("SELECT mode FROM accounts WHERE id='other-desk'").fetchone()[0], "live")

    def test_bybit_registry_handoff_during_start_never_starts_previous_shared_service(self):
        from research.live_start import start_for_research

        self.accept(venue="bybit")
        root = self.sim.root
        with journal.session(root) as db:
            db.execute("INSERT INTO research_live_starts VALUES(?,'pending')", (self.research,))

        def move_registration(*_):
            registry = root / "live" / "accounts.json"
            registry.rename(registry.with_name("accounts-bybit.json"))
            return "inactive"

        start_for_research(root, self.research, status=move_registration, start=lambda *_: self.fail("wrong unit"))
        with journal.session(root) as db:
            self.assertIn("registro da conta mudou", journal.get(db, self.research)["message"])

    def test_accepted_bybit_receipt_offers_consent_when_executor_gains_leverage_support(self):
        from research.live_start import start_for_research

        sim = self.sim
        sim.publish_policy(maxLeverage="10")
        self.accept(venue="bybit")
        with journal.session(sim.root) as db:
            db.execute("UPDATE request_targets SET resolved=json_set(resolved, '$.maxLeverage','5') "
                       "WHERE request_id=?", (self.research,))
            db.execute("INSERT INTO research_live_starts VALUES(?,'pending')", (self.research,))
        sim.db.execute("DELETE FROM research_leverage_worker")
        start_for_research(sim.root, self.research, status=lambda *_: "active", start=lambda *_: self.fail())
        with journal.session(sim.root) as db:
            self.assertEqual(db.execute("SELECT status FROM research_live_starts").fetchone()[0], "blocked")
            self.assertEqual(journal.get(db, self.research)["status"], "accepted")

        publish_heartbeat(sim.db, sim.t)
        self.assert_observing()
        proposal = engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t,
                                     factory=sim.factory)["accounts"][0]["campaignPolicy"]
        self.assertEqual(proposal["researchRequestId"], self.research)
        self.assertEqual(proposal["policy"]["maxLeverage"], "5")
        self.arm(policyRef=proposal["policyRef"])
        self.assertEqual(self.account()["researchRequestId"], self.research)

    def check_executor_start(self, venue):
        from research.live_start import start_for_research
        self.accept(venue=venue)
        with journal.session(self.sim.root) as db:
            db.execute("INSERT INTO research_live_starts VALUES(?,'pending')", (self.research,))
        starts = []
        def state(*_):
            return "active" if starts else "inactive"
        for _ in range(2):
            start_for_research(self.sim.root, self.research, status=state, start=lambda *args: starts.append(args))
        self.assertEqual(starts, [(self.sim.root, self.sim.root / "live")])
        self.assert_observing()

    def test_old_live_start_cannot_start_a_service_after_reset(self):
        from research.live_start import start_for_research
        self.accept(venue="bybit")
        with journal.session(self.sim.root) as db:
            db.execute("INSERT INTO research_live_starts VALUES(?,'pending')", (self.research,))
        self.selection({"requestId": str(uuid4()), "action": "reset"}, {"revision": 2, "intent": "pause"})
        start_for_research(self.sim.root, self.research, status=lambda *_: "inactive", start=lambda *_: self.fail())
        with journal.session(self.sim.root) as db:
            self.assertEqual(db.execute("SELECT status FROM research_live_starts").fetchone()[0], "blocked")
        self.assert_observing()

    def test_bingx_starts_at_consent_and_retry_after_disarm_is_idempotent(self):
        self.accept()
        self.sim.add_signal()
        publish_heartbeat(self.sim.db, self.sim.t)
        consent = self.arm()
        self.assertEqual(self.account()["campaignId"], "first")
        self.assertEqual(self.account()["researchRequestId"], self.research)
        self.assertFalse(any(self.sim.v.allowed))
        self.assertEqual(self.sim.cycle()["orders"], [])
        self.apply(consent)
        self.sim.add_signal(101 * fixtures.BAR)
        self.sim.cycle()
        self.assertEqual(len(self.sim.v.calls), 1)
        self.assertEqual(self.sim.v.calls[0][0], "BTC-USDT")
        self.issue("disarm")
        revision = self.sim.db.execute("SELECT revision FROM meta").fetchone()[0]
        self.apply(consent)
        self.assertIsNone(self.account()["researchRequestId"])
        self.assertEqual(self.account()["mode"], "draining")
        self.assertEqual(self.sim.db.execute("SELECT revision FROM meta").fetchone()[0], revision)

    def test_spread_cap_needs_matching_consent_and_capable_worker(self):
        self.accept(text="Use a conta BingX VST com 6bps de spread máximo.")
        sim = self.sim
        def projection():
            return engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t, factory=sim.factory)["accounts"][0]
        proposal = projection()["campaignPolicy"]
        self.assertEqual(proposal["policy"]["bingxEntrySpreadCapBps"], "6")
        self.assertNotEqual(proposal["policyRef"], self.reviewed)
        with self.assertRaisesRegex(ExecutionError, "confirme novamente"):
            self.arm()
        sim.db.execute("DELETE FROM bingx_entry_spread_cap_worker")
        self.assertIsNone(projection()["campaignPolicy"])
        self.assertIn("6 bps", projection()["campaignPolicyError"])
        with self.assertRaisesRegex(ExecutionError, "Atualize o executor"):
            self.arm(policyRef=proposal["policyRef"])
        self.assert_observing()
        publish_heartbeat(sim.db, sim.t)
        self.arm(policyRef=proposal["policyRef"])
        self.assertEqual(self.account()["policy"]["bingxEntrySpreadCapBps"], "6")

    def margin_campaign(self, venue, slots):
        sim = self.sim
        sim.publish_policy(maxPositions=slots, orderCapUsdt="20", maxLeverage="10")
        doc = json.loads(sim.factory.read_text())
        doc["profile"]["research_profile"] = {"maxPositions": slots}
        sim.factory.write_text(json.dumps(doc))
        self.accept(venue=venue, text=f"Divida a margem dedicada ao Monitor entre até {slots} posições "
                                     "e aplique a alavancagem de cada contrato.")

    def margin_preview(self):
        sim = self.sim
        return engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t, factory=sim.factory)["accounts"][0]

    def set_fixed_slot(self, amount):
        with journal.session(self.sim.root) as db:
            db.execute("""UPDATE request_targets SET resolved=json_set(resolved,'$.marginPerSlotUsdt',?)
                          WHERE request_id=?""", (amount, self.research))

    def test_bingx_exact_slot_is_bound_to_review_and_caps_five_working_entries(self):
        self.margin_campaign("bingx", 5)
        sim = self.sim
        base = self.margin_preview()["campaignPolicy"]
        self.set_fixed_slot("20")
        proposal = self.margin_preview()["campaignPolicy"]
        self.assertNotEqual(base["policyRef"], proposal["policyRef"])
        self.assertEqual(
            {key: proposal["policy"][key] for key in ("marginPerSlotUsdt", "budgetUsdt", "orderCapUsdt", "maxPositions")},
            {"marginPerSlotUsdt": "20", "budgetUsdt": "100", "orderCapUsdt": "20", "maxPositions": 5},
        )
        self.set_fixed_slot("25")
        with self.assertRaisesRegex(ExecutionError, "confirme novamente"):
            self.arm(policyRef=proposal["policyRef"])
        self.set_fixed_slot("20")
        sim.db.execute("DELETE FROM fixed_margin_slot_worker")
        waiting = self.margin_preview()
        self.assertIsNone(waiting["campaignPolicy"])
        review = waiting["campaignPolicyPreview"]
        refs = ("policyRef", "marketEntryRef", "passiveChaseRef")
        self.assertEqual({key: review[key] for key in refs}, {key: proposal[key] for key in refs})
        self.assertEqual(len({review[key] for key in refs}), 3)
        for key in refs:
            with (self.subTest(method=key), patch.object(sim, "adapter", wraps=sim.adapter) as venue,
                  self.assertRaisesRegex(ExecutionError, "margem fixa")):
                self.arm(policyRef=review[key])
            venue.assert_not_called()
        self.assert_observing()
        publish_heartbeat(sim.db, sim.t)
        self.arm(policyRef=proposal["policyRef"])
        for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "ADAUSDT", "LINKUSDT", "XRPUSDT"):
            sim.v.listed[symbol] = symbol[:-4] + "-USDT"
            sim.add_signal(symbol=symbol, bar=101 * fixtures.BAR)
        sim.cycle()
        self.assertEqual(len(sim.v.calls), 5, self.account()["activity"])
        self.assertIn("position count", self.account()["activity"][0]["reason"])
        slots = [Decimal(row[0]) for row in sim.db.execute("SELECT reserved FROM orders")]
        self.assertTrue(all(Decimal("19.9") < slot <= 20 for slot in slots))
        self.assertLessEqual(sum(slots), 100)

    def test_bingx_exact_slot_keeps_20_and_waits_when_only_residual_margin_is_free(self):
        self.margin_campaign("bingx", 5)
        sim = self.sim
        self.set_fixed_slot("20")
        self.issue("save-allocation", manualUsdt="0", monitorUsdt="78")
        preview = self.margin_preview()["campaignPolicy"]
        self.assertEqual((preview["policy"]["budgetUsdt"], preview["policy"]["orderCapUsdt"]), ("78", "20"))
        self.arm(policyRef=preview["policyRef"])
        for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "ADAUSDT"):
            sim.v.listed[symbol] = symbol[:-4] + "-USDT"
            sim.add_signal(symbol=symbol, bar=101 * fixtures.BAR)
        sim.cycle()
        self.assertEqual(len(sim.v.calls), 3, self.account()["activity"])
        self.assertIn("não cobre uma nova vaga de 20 USDT", self.account()["activity"][0]["reason"])
        self.assertEqual(self.account()["policy"]["marginPerSlotUsdt"], "20")

    def test_margin_slots_use_dedicated_balance_and_require_worker_and_new_consent(self):
        self.margin_campaign("bingx", 10)
        sim = self.sim
        self.issue("save-allocation", manualUsdt="100", monitorUsdt="900")
        first = self.margin_preview()["campaignPolicy"]
        self.assertEqual(first["policy"]["positionSizing"], "margin_per_slot")
        self.assertEqual((first["policy"]["budgetUsdt"], first["policy"]["orderCapUsdt"]), ("900", "90"))
        with self.assertRaisesRegex(ExecutionError, "confirme novamente"):
            self.arm(policyRef=self.reviewed)
        self.issue("save-allocation", manualUsdt="0", monitorUsdt="1000")
        with self.assertRaisesRegex(ExecutionError, "confirme novamente"):
            self.arm(policyRef=first["policyRef"])
        preview = self.margin_preview()["campaignPolicy"]
        self.assertEqual((preview["policy"]["budgetUsdt"], preview["policy"]["orderCapUsdt"]), ("1000", "100"))
        sim.db.execute("DELETE FROM monitor_margin_worker")
        self.assertIn("por margem", self.margin_preview()["campaignPolicyError"])
        with self.assertRaisesRegex(ExecutionError, "por margem"):
            self.arm(policyRef=preview["passiveChaseRef"])
        publish_heartbeat(sim.db, sim.t)
        sim.v.free = Decimal("800")
        self.arm(policyRef=preview["passiveChaseRef"])
        armed = self.margin_preview()
        self.assertEqual(armed["authorizedPolicyRef"], preview["passiveChaseRef"])
        self.assertEqual(armed["campaignPolicy"]["policyRef"], preview["passiveChaseRef"])
        policy = armed["policy"]
        self.assertEqual((policy["budgetUsdt"], policy["orderCapUsdt"], policy["reviewedMarginUsdt"]), ("800", "80", "1000"))
        self.assertEqual(policy["bingxEntryMode"], "passive_gtc_chase")
        from execution.campaign_policy import bound_selection
        with bound_selection(sim.db, "desk", sim.factory):
            pass

    def test_sweep_equity_binds_venue_leverage_and_window_to_consent(self):
        from execution.campaign_policy import funded_policy
        from execution.store import validate_policy

        self.accept()
        sim = self.sim
        profile = {**self.profile, "preset": "zustmme.bybit.pivot_sweep.v5", "backtestSizing": "available_equity",
                   "entryWindowSeconds": 45, "maxPositions": 5, "initialCapitalUsdt": 100}
        report = json.loads(sim.factory.read_text())
        header = report["profile"]
        header.update(research_profile=profile, backtest_sizing="available_equity")
        header.pop("fixed_quote_usdt")
        native = header["execution_policy"]
        native.update(preset=profile["preset"], sizing="margin_per_slot")
        for field in ("budgetUsdt", "orderCapUsdt"):
            native["limits"].pop(field)
        native["limits"].update(maxPositions=5, maxLeverage="10")
        for invalid in (0, -1, 257, True):
            profile["maxPositions"] = native["limits"]["maxPositions"] = invalid
            sim.factory.write_text(json.dumps(report))
            with self.assertRaises(ExecutionError):
                fixtures.read_proposal(sim.factory, engine.account_for(sim.db, "desk"))
        profile["maxPositions"] = native["limits"]["maxPositions"] = 5
        sim.factory.write_text(json.dumps(report))
        with self.controller:
            self.controller.execute("""UPDATE commands SET command=json_set(command,'$.profile',json(?)),
                                    policy=json_set(policy,'$.researchProfile',json(?)) WHERE revision=1""",
                                    (json.dumps(profile), json.dumps(profile)))
        self.issue("save-allocation", manualUsdt="900", monitorUsdt="100")
        with journal.session(sim.root) as db:
            db.execute("UPDATE request_targets SET resolved=json_set(resolved,'$.positionSizing','margin_per_slot')")
        capped = self.margin_preview()["campaignPolicy"]
        with journal.session(sim.root) as db:
            db.execute("""UPDATE request_targets SET resolved=json_set(resolved,'$.useVenueLeverage',json('true'),
                       '$.maxLeverage','7')""")
        reviewed = self.margin_preview()["campaignPolicy"]
        self.assertNotEqual(capped["policyRef"], reviewed["policyRef"])
        policy = reviewed["policy"]
        self.assertTrue(policy["useVenueLeverage"])
        self.assertEqual((policy["orderCapUsdt"], policy["budgetUsdt"], policy["maxPositions"]), ("20", "100", 5))
        self.assertEqual(funded_policy(policy, Decimal("65"))["orderCapUsdt"], "20")
        with self.assertRaises(ExecutionError):
            validate_policy(dict(policy, orderCapUsdt="21"), venue="bingx")
        with self.assertRaises(ExecutionError):
            self.arm(policyRef=capped["policyRef"])
        sim.db.execute("DELETE FROM position_sizing_worker")
        with self.assertRaisesRegex(ExecutionError, "dimensionamento autorizado"):
            self.arm(policyRef=reviewed["policyRef"])
        publish_heartbeat(sim.db, sim.t)
        sim.v.leverage = {"long": 7, "short": 8}
        self.arm(policyRef=reviewed["policyRef"])
        self.assertEqual(self.account()["policy"], policy)
        for setting in (7, {"short": 6}, {"long": 8}):
            with self.assertRaises(ExecutionError):
                engine.check_leverage({"leverages": {"X": setting}}, "X", "long", policy)
        for i, side, window, delay in ((101, "short", 45, 100), (102, "long", 120, 100),
                                       (103, "long", 45, 45001), (104, "long", 45, 45000)):
            bar = i * fixtures.BAR
            sim.add_signal(bar, side=side)
            with sim.src:
                sim.src.execute("""UPDATE live_signal_events SET payload=json_set(payload,
                    '$.entry_window_seconds',?,'$.valid_until_ms',?) WHERE seq=(SELECT max(seq) FROM live_signal_events)""",
                    (window, bar + window * 1000 + 1))
            sim.t = bar + delay
            sim.beat()
            state = sim.cycle()
            self.assertEqual(len(sim.v.calls), int(i == 104), state["activity"])
        self.assertEqual(sim.v.calls[0][1], "buy")
        _, _, qty, price, *_ = sim.v.calls[0]
        nominal = Decimal(qty) * Decimal(price)
        self.assertLessEqual(nominal, 20 * 7)
        self.assertGreater(nominal, 20 * 6)

    def test_mss_bingx_admission_uses_dedicated_margin_side_leverage_and_inclusive_limits(self):
        from research.mss import MONITOR_TERMS, PRESET

        self.accept()
        sim = self.sim
        profile = {**self.profile, "preset": PRESET, "backtestSizing": "available_equity",
                   "entryWindowSeconds": 120, "maxPositions": 5, "initialCapitalUsdt": 100}
        document = json.loads(sim.factory.read_text())
        published = document["profile"]["execution_policy"]
        published.update(preset=PRESET, sizing="margin_per_slot")
        for field in ("budgetUsdt", "orderCapUsdt", "maxLeverage"):
            published["limits"].pop(field)
        published["limits"]["maxPositions"] = 5
        document["profile"]["research_profile"] = profile
        document["profile"].pop("fixed_quote_usdt")
        sim.factory.write_text(json.dumps(document))
        with self.controller:
            self.controller.execute("""UPDATE commands SET command=json_set(command,'$.profile',json(?)),
                                    policy=json_set(policy,'$.researchProfile',json(?)) WHERE revision=1""",
                                    (json.dumps(profile), json.dumps(profile)))
        with journal.session(sim.root) as db:
            target = json.loads(db.execute("SELECT resolved FROM request_targets WHERE request_id=?",
                                           (self.research,)).fetchone()[0])
            db.execute("UPDATE request_targets SET resolved=? WHERE request_id=?",
                       (json.dumps({**target, **MONITOR_TERMS}), self.research))
        sim.v.leverage = {"long": 20, "short": 30}
        self.issue("save-allocation", manualUsdt="100", monitorUsdt="900")
        reviewed = self.margin_preview()["campaignPolicy"]
        self.assertEqual((reviewed["policy"]["orderCapUsdt"], reviewed["policy"]["maxPositions"]), ("180", 5))
        self.set_fixed_slot("20")
        fixed = self.margin_preview()["campaignPolicy"]
        self.assertTrue(fixed["policy"]["useVenueLeverage"])
        self.assertEqual(fixed["policy"]["bingxEntrySpreadCapBps"], "15")
        self.assertEqual((fixed["policy"]["orderCapUsdt"], fixed["policy"]["budgetUsdt"]), ("20", "100"))
        self.assertNotEqual(fixed["policyRef"], reviewed["policyRef"])
        with journal.session(sim.root) as db:
            db.execute("UPDATE request_targets SET resolved=json_remove(resolved,'$.marginPerSlotUsdt') WHERE request_id=?",
                       (self.research,))
        sim.db.execute("DELETE FROM mss_execution_worker")
        with self.assertRaisesRegex(ExecutionError, "preset MSS"):
            self.arm(policyRef=reviewed["policyRef"])
        publish_heartbeat(sim.db, sim.t)
        self.arm(policyRef=reviewed["policyRef"])

        def check_signal(number, *, ask, delay):
            bar = number * fixtures.BAR
            sim.add_signal(bar, side="short")
            with sim.src:
                sim.src.execute("""UPDATE live_signal_events SET payload=json_set(payload,
                    '$.entry_window_seconds',120,'$.valid_until_ms',?) WHERE seq=(SELECT max(seq) FROM live_signal_events)""",
                    (bar + 120_001,))
            sim.t = bar + delay
            sim.beat()
            with patch.object(sim.v, "book", side_effect=lambda _: {
                "time": sim.t, "receivedAt": sim.t,
                "bids": [(Decimal("199.85"), Decimal(100))], "asks": [(Decimal(ask), Decimal(100))],
            }), patch.object(sim.v, "place", wraps=sim.v.place) as write:
                state = sim.cycle()
            return bar, state, write

        _, wide, write = check_signal(101, ask="200.16", delay=60)
        self.assertIn("spread exceeds", wide["activity"][0]["reason"])
        write.assert_not_called()
        _, expired, write = check_signal(102, ask="200.15", delay=120_001)
        self.assertIn("expired", expired["activity"][0]["reason"])
        write.assert_not_called()
        bar, opened, write = check_signal(103, ask="200.15", delay=120_000)
        self.assertEqual(len(sim.v.calls), 1, opened["activity"])
        self.assertEqual(sim.v.calls[0][1], "sell")
        self.assertEqual(write.call_args.kwargs["entry_expires_at"], bar + 120_001)
        margin = sim.db.execute("""SELECT m.leverage,o.reserved FROM monitor_margin_entries m
                                   JOIN orders o USING(client_id)""").fetchone()
        self.assertEqual(margin["leverage"], "30")
        self.assertLessEqual(Decimal(margin["reserved"]), Decimal(180))
        self.assertGreater(Decimal(margin["reserved"]), Decimal("179.9"))

    def test_bybit_one_way_leverage_uses_the_contract_cap_and_dedicated_share(self):
        from execution.tests.test_bybit_monitor_market import MarketVenue
        self.sim.v = MarketVenue(lambda: self.sim.t)
        self.margin_campaign("bybit", 5)
        with journal.session(self.sim.root) as db:
            db.execute("""UPDATE request_targets SET resolved=json_set(resolved,'$.useVenueLeverage',json('true'))""")
        reviewed = self.margin_preview()["campaignPolicy"]
        self.arm(policyRef=reviewed["policyRef"])
        policy = self.account()["policy"]
        self.assertEqual(policy["orderCapUsdt"], "200")
        self.assertTrue(policy["useVenueLeverage"])
        self.assertEqual(engine.check_leverage({"leverages": {"X": 7}}, "X", "long", policy), 7)
        for setting in (None, 11):
            with self.assertRaises(ExecutionError):
                engine.check_leverage({"leverages": {"X": setting}}, "X", "short", policy)

    def test_single_bybit_margin_slot_is_independent_of_the_backtest_order_and_market_mode(self):
        from execution.tests.test_bybit_monitor_market import MarketVenue
        self.sim.v = MarketVenue(lambda: self.sim.t)
        self.margin_campaign("bybit", 1)
        preview = self.margin_preview()["campaignPolicy"]
        self.assertEqual(preview["policy"]["orderCapUsdt"], "1000")
        self.arm(policyRef=preview["marketEntryRef"])
        policy = self.account()["policy"]
        self.assertEqual(policy["orderCapUsdt"], "1000")
        self.assertEqual(policy["positionSizing"], "margin_per_slot")
        self.assertEqual(policy["bybitEntryMode"], "market")

    def assert_margin_order(self, venue, leverage):
        sim = self.sim
        self.margin_campaign(venue, 10)
        sim.v.leverage = Decimal(leverage)
        self.arm(policyRef=self.margin_preview()["campaignPolicy"]["policyRef"])
        sim.add_signal(101 * fixtures.BAR)
        engine.cycle_account(sim.db, self.config, sim.path, sim.factory, sim.adapter, lambda: sim.t)

        self.assertEqual(len(sim.v.calls), 1, self.account()["activity"])
        _, _, quantity, limit, client, reduce_only = sim.v.calls[0]
        self.assertFalse(reduce_only)
        # This venue fixture charges 0.1% per side and has a 0.001 quantity step.
        rate = 1 / Decimal(leverage) + Decimal("0.002")
        reserved = Decimal(sim.db.execute("SELECT reserved FROM orders WHERE client_id=?", (client,)).fetchone()[0])
        self.assertEqual(reserved, quantity * limit * rate)
        self.assertLessEqual(reserved, 100)
        self.assertGreater((quantity + Decimal("0.001")) * limit * rate, 100)
        self.assertGreater(quantity * limit, Decimal("0.97") * 100 * Decimal(leverage))

    def test_bingx_research_to_dispatch_sizes_using_ten_times_leverage(self):
        self.assert_margin_order("bingx", 10)

    def test_bybit_research_to_dispatch_sizes_using_five_times_under_a_ten_times_cap(self):
        from execution.tests.test_bybit_monitor_market import MarketVenue
        self.sim.v = MarketVenue(lambda: self.sim.t)
        self.assert_margin_order("bybit", 5)

    def test_bybit_research_spread_reaches_entry_admission_after_review(self):
        from execution.tests.test_bybit_monitor_market import MarketVenue

        sim = self.sim
        sim.v = MarketVenue(lambda: sim.t)
        sim.publish_policy(maxSpreadBps="4", maxSlippageBps="2")
        self.accept(venue="bybit", text="Use spread máximo de 20 bps no livro da Bybit nas entradas do Monitor.")

        def preview():
            return engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t, factory=sim.factory)["accounts"][0]

        proposal = preview()["campaignPolicy"]
        self.assertEqual(proposal["policy"]["maxSpreadBps"], "20")
        self.assertEqual(proposal["policy"]["maxSlippageBps"], "2")
        self.assertIn("marketEntryRef", proposal)
        with self.assertRaisesRegex(ExecutionError, "confirme novamente"):
            self.arm(policyRef=self.reviewed)
        sim.db.execute("DELETE FROM bybit_entry_spread_cap_worker")
        self.assertIn("spread máximo", preview()["campaignPolicyError"])
        with self.assertRaisesRegex(ExecutionError, "Atualize o executor"):
            self.arm(policyRef=proposal["marketEntryRef"])
        self.assert_observing()
        publish_heartbeat(sim.db, sim.t)
        self.arm(policyRef=proposal["marketEntryRef"])
        self.assertEqual(self.account()["policy"]["maxSpreadBps"], "20")
        for i, ask in enumerate(("100.21", "100.15")):
            sim.add_signal((101 + i) * fixtures.BAR)
            book = {**sim.v.book("BTCUSDT"), "asks": [(Decimal(ask), Decimal(10))]}
            with (patch.object(sim.v, "book", return_value=book), patch.object(sim.v, "signal_book", return_value=book)):
                engine.cycle_account(sim.db, self.config, sim.path, sim.factory, sim.adapter, lambda: sim.t)
            if i == 0:
                self.assertFalse(sim.v.calls)
                self.assertIn("maximum 20.0000 bps", self.account()["activity"][0]["reason"])
        self.assertEqual([(call[0], call[3]) for call in sim.v.calls], [("BTCUSDT", None)])

    def test_existing_bybit_receipt_keeps_the_reviewed_limit_even_when_text_mentions_a_spread(self):
        from execution.tests.test_bybit_monitor_market import MarketVenue

        sim = self.sim
        sim.v = MarketVenue(lambda: sim.t)
        sim.publish_policy(maxSpreadBps="4")
        self.accept(venue="bybit", text="Use spread máximo de 20 bps no livro da Bybit nas entradas do Monitor.")
        with journal.session(sim.root) as db:
            db.execute("UPDATE request_targets SET resolved=json_remove(resolved,'$.bybitEntrySpreadCapBps') WHERE request_id=?",
                       (self.research,))

        def preview():
            return engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t, factory=sim.factory)["accounts"][0]

        original_ref = preview()["campaignPolicy"]["marketEntryRef"]
        self.arm(policyRef=original_ref)
        current = preview()
        proposal = current["campaignPolicy"]
        self.assertEqual(current["authorizedPolicyRef"], original_ref)
        self.assertEqual(current["policy"]["maxSpreadBps"], "4")
        self.assertEqual((proposal["policy"]["maxSpreadBps"], proposal["policy"]["bybitEntryMode"]), ("4", "market"))
        self.assertEqual(proposal["policyRef"], original_ref)
        sim.add_signal(101 * fixtures.BAR)
        engine.cycle_account(sim.db, self.config, sim.path, sim.factory, sim.adapter, lambda: sim.t)
        active = self.account()
        self.assertEqual(active["mode"], "live")
        self.assertIn("maximum 4.0000 bps", active["activity"][0]["reason"])
        self.assertFalse(sim.v.calls)

    def test_monitor_pause_and_resume_fence_only_new_entries_for_the_bound_research(self):
        from execution.research_binding import ResearchPaused, require_selection
        self.accept()
        methods = {"entry": {"mode": "ioc"}, "exit": {"mode": "market"}}
        def append(action, revision, **updates):
            self.policy.update(revision=revision, **updates)
            self.selection({"requestId": str(uuid4()), "action": action}, self.policy)
        def check(bar, **options):
            return require_selection(self.sim.factory, self.research, "first", 1, bar_end=bar, **options)
        append("pause-monitor", 2, monitorPaused=True)
        with self.assertRaises(ResearchPaused):
            check(60)
        self.assertIsNone(check(60, already_admitted=True))
        append("configure-monitor", 3, monitorExecution=methods)
        with self.assertRaises(ResearchPaused):
            check(70)
        append("resume-monitor", 4, monitorPaused=False, monitorResumeAfterMs=110)
        with self.assertRaisesRegex(ExecutionError, "before research admission"):
            check(110)
        self.assertEqual(check(111), methods)

    def test_bingx_review_and_first_order_use_protection_configured_before_authorization(self):
        from execution.tests.test_bingx_sweep_flow import SweepExchange

        sim = self.sim
        sim.v = SweepExchange(lambda: sim.t)
        self.accept()
        methods = {
            "entry": {"mode": "market"},
            "exit": {"mode": "limit_gtc"},
            "protection": {"stop": {"mode": "roi", "multiple": 5}, "target": {"mode": "rr", "multiple": 2}},
        }

        def preview():
            return engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t, factory=sim.factory)["accounts"][0]

        def append(action, revision, **updates):
            self.policy.update(revision=revision, **updates)
            self.selection({"requestId": str(uuid4()), "action": action}, self.policy)

        append("pause-monitor", 2, monitorPaused=True)
        append("configure-monitor", 3, monitorExecution=methods)
        review = preview()["campaignPolicyPreview"]
        self.assertEqual(review["monitorExecution"], methods)
        self.assertNotIn("marketEntryRef", review)
        self.assertNotIn("passiveChaseRef", review)
        with self.assertRaises(engine.ResearchPaused):
            self.arm(policyRef=review["policyRef"])
        append("resume-monitor", 4, monitorPaused=False, monitorResumeAfterMs=sim.t)
        sim.db.execute("DELETE FROM bingx_protection_worker")
        self.assertIsNone(preview()["campaignPolicy"])
        with self.assertRaisesRegex(ExecutionError, "proteção salva"):
            self.arm(policyRef=review["policyRef"])
        self.assert_observing()
        publish_heartbeat(sim.db, sim.t)
        proposal = preview()["campaignPolicy"]
        self.assertEqual(proposal["monitorExecution"], methods)
        self.assertNotIn("passiveChaseRef", proposal)
        self.arm(policyRef=proposal["policyRef"])
        self.assertEqual(sim.v.calls, [])

        sim.add_signal(101 * fixtures.BAR)
        engine.cycle_account(sim.db, self.config, sim.path, sim.factory, sim.adapter, lambda: sim.t)
        state = self.account()
        self.assertEqual(len(sim.v.calls), 1, state["activity"])
        entry = sim.v.calls[0]
        self.assertIsNone(entry[3])
        self.assertLess(sim.v.stop["stopPrice"], Decimal(100))
        self.assertEqual(json.loads(sim.db.execute("SELECT methods FROM monitor_order_methods").fetchone()[0]), methods)
        sim.v.fill(entry[4], entry[2], "filled")
        engine.cycle_account(sim.db, self.config, sim.path, sim.factory, sim.adapter, lambda: sim.t)
        self.assertEqual(len(sim.v.calls), 2, self.account()["error"])
        target = sim.v.calls[1]
        self.assertEqual((target[3], target[-1]), (100 + 2 * (100 - sim.v.stop["stopPrice"]), True))

    def test_stale_native_bingx_alternative_cannot_arm_new_saved_monitor_methods(self):
        self.accept()
        sim = self.sim
        old = self.margin_preview()["campaignPolicy"]
        pause = {**self.policy, "revision": 2, "monitorPaused": True}
        self.selection({"requestId": str(uuid4()), "action": "pause-monitor"}, pause)
        methods = {"entry": {"mode": "limit_gtc"}, "exit": {"mode": "market"}}
        saved = {**pause, "revision": 3, "monitorExecution": methods}
        self.selection({"requestId": str(uuid4()), "action": "configure-monitor"}, saved)
        self.selection({"requestId": str(uuid4()), "action": "resume-monitor"},
                       {**saved, "revision": 4, "monitorPaused": False})
        ready = self.margin_preview()["campaignPolicy"]
        self.assertEqual(ready["monitorExecution"], methods)
        self.assertNotIn("marketEntryRef", ready)
        self.assertNotIn("passiveChaseRef", ready)
        for key in ("marketEntryRef", "passiveChaseRef"):
            with (self.subTest(mode=key), patch.object(sim, "adapter", wraps=sim.adapter) as venue,
                  self.assertRaisesRegex(ExecutionError, "confirme novamente")):
                self.arm(policyRef=old[key])
            venue.assert_not_called()
        self.assert_observing()

    def test_passive_chase_can_be_authorized_on_the_same_accepted_research_without_changing_the_receipt(self):
        from execution.campaign_policy import bound_selection
        sim = self.sim
        self.accept(text="Use spread máximo de 6 bps na BingX.")
        def preview():
            return engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t, factory=sim.factory)["accounts"][0]
        original = preview()["campaignPolicy"]
        alternate = original["passiveChaseRef"]
        self.assertNotEqual(original["policyRef"], alternate)
        self.arm(policyRef=original["policyRef"])
        self.assertNotIn("bingxEntryMode", self.account()["policy"])
        self.issue("disarm")
        sim.db.execute("DELETE FROM monitor_passive_chase_worker")
        self.assertNotIn("passiveChaseRef", preview()["campaignPolicy"])
        with self.assertRaisesRegex(ExecutionError, "Atualize o executor para usar GTC"):
            self.arm(policyRef=alternate)
        publish_heartbeat(sim.db, sim.t)
        self.arm(policyRef=alternate)
        self.assertNotIn("bingxEntryMode", journal.execution_binding(sim.root, self.research)["target"])
        state = preview()
        self.assertEqual(state["campaignPolicy"]["policyRef"], alternate)
        self.assertEqual(state["authorizedPolicyRef"], alternate)
        self.assertEqual(state["policy"]["bingxEntryMode"], "passive_gtc_chase")
        self.assertEqual(state["policy"]["bingxEntrySpreadCapBps"], "6")
        with bound_selection(sim.db, "desk", sim.factory):
            self.assertEqual(state["researchRequestId"], self.research)
        self.issue("disarm")
        self.assertEqual(preview()["campaignPolicy"]["policyRef"], original["policyRef"])
        self.assertEqual(sim.v.calls, [])

    def test_explicit_chase_consent_never_falls_back_to_ioc(self):
        sim = self.sim
        self.accept(text="Use GTC passiva com Chase nas entradas do Monitor na BingX.")
        def preview():
            return engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t, factory=sim.factory)["accounts"][0]
        consent = preview()["campaignPolicy"]
        self.assertEqual(consent["policy"]["bingxEntryMode"], "passive_gtc_chase")
        self.assertNotIn("passiveChaseRef", consent)
        with self.assertRaisesRegex(ExecutionError, "confirme novamente"):
            self.arm()
        sim.db.execute("DELETE FROM monitor_passive_chase_worker")
        self.assertIsNone(preview()["campaignPolicy"])
        with self.assertRaisesRegex(ExecutionError, "Atualize o executor para usar GTC"):
            self.arm(policyRef=consent["policyRef"])
        publish_heartbeat(sim.db, sim.t)
        self.arm(policyRef=consent["policyRef"])
        self.assertEqual(self.account()["policy"]["bingxEntryMode"], "passive_gtc_chase")

    def test_bybit_market_requires_its_own_consent_and_capable_worker(self):
        from execution.campaign_policy import bound_selection
        sim = self.sim
        self.accept(venue="bybit")

        def preview():
            return engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t, factory=sim.factory)["accounts"][0]

        original = preview()["campaignPolicy"]
        alternate = original["marketEntryRef"]
        self.assertNotEqual(original["policyRef"], alternate)
        self.assertNotIn("passiveChaseRef", original)
        self.arm(policyRef=original["policyRef"])
        self.assertNotIn("bybitEntryMode", self.account()["policy"])
        self.issue("disarm")
        sim.db.execute("DELETE FROM bybit_market_entry_worker")
        self.assertNotIn("marketEntryRef", preview()["campaignPolicy"])
        with self.assertRaisesRegex(ExecutionError, "Atualize o executor"):
            self.arm(policyRef=alternate)
        self.assert_observing()
        publish_heartbeat(sim.db, sim.t)
        self.arm(policyRef=alternate)
        self.assertNotIn("bybitEntryMode", journal.execution_binding(sim.root, self.research)["target"])
        with bound_selection(sim.db, "desk", sim.factory):
            state = preview()
        self.assertEqual(state["authorizedPolicyRef"], alternate)
        self.assertEqual(state["campaignPolicy"]["policyRef"], alternate)
        self.assertEqual(state["policy"]["bybitEntryMode"], "market")
        self.issue("disarm")
        self.assertEqual(preview()["campaignPolicy"]["policyRef"], original["policyRef"])

    def test_bybit_market_selection_from_settings_without_a_research_receipt(self):
        from execution.campaign_policy import bound_selection
        sim = self.sim
        self.accept(venue="bybit")
        self.controller.execute("DELETE FROM commands")
        self.controller.commit()
        offer = engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t, factory=sim.factory)["accounts"][0]
        self.issue("arm", policyRef=offer["campaignPolicy"]["marketEntryRef"])
        with bound_selection(sim.db, "desk", sim.factory):
            self.assertEqual(self.account()["policy"]["bybitEntryMode"], "market")
        self.assertFalse(sim.v.calls)

    def test_bybit_zero_slippage_preserves_the_ioc_offer_and_explains_market_unavailability(self):
        self.sim.publish_policy(maxSlippageBps="0")
        self.accept(venue="bybit")
        sim = self.sim
        offer = engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t, factory=sim.factory)["accounts"][0]
        proposal = offer["campaignPolicy"]
        self.assertNotIn("marketEntryRef", proposal)
        self.assertIn("slippage", proposal["marketEntryUnavailableReason"])
        self.arm(policyRef=proposal["policyRef"])
        self.assertNotIn("bybitEntryMode", self.account()["policy"])

    def test_bybit_requested_market_cannot_silently_arm_as_ioc(self):
        self.accept(venue="bybit")
        sim = self.sim
        # Exercise the execution side of a persisted research receipt.
        with journal.session(sim.root) as db:
            db.execute("""UPDATE request_targets SET resolved=json_set(resolved, '$.bybitEntryMode','market')
                          WHERE request_id=?""", (self.research,))
        def preview():
            return engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t, factory=sim.factory)["accounts"][0]

        consent = preview()["campaignPolicy"]
        self.assertEqual(consent["policy"]["bybitEntryMode"], "market")
        self.assertNotIn("marketEntryRef", consent)
        with self.assertRaisesRegex(ExecutionError, "confirme novamente"):
            self.arm()
        sim.db.execute("DELETE FROM bybit_market_entry_worker")
        self.assertIsNone(preview()["campaignPolicy"])
        with self.assertRaisesRegex(ExecutionError, "Atualize o executor"):
            self.arm(policyRef=consent["policyRef"])
        self.assert_observing()

    def test_requested_leverage_is_reviewed_and_verified_for_each_bybit_signal(self):
        sim = self.sim
        sim.publish_policy(maxLeverage="10")
        self.accept(venue="bybit")
        with journal.session(sim.root) as db:
            db.execute("""UPDATE request_targets SET resolved=json_set(resolved, '$.maxLeverage','5',
                          '$.exactLeverage',json('true')) WHERE request_id=?""", (self.research,))
        sim.v.listed["BTCUSDT"] = "BTCUSDT"
        def preview():
            return engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t, factory=sim.factory)["accounts"][0]
        proposal = preview()["campaignPolicy"]
        self.assertEqual((proposal["policy"]["maxLeverage"], proposal["policy"]["exactLeverage"]), ("5", True))
        self.assertIn("marketEntryRef", proposal)
        with self.assertRaisesRegex(ExecutionError, "Revise e confirme"):
            self.arm(policyRef=self.reviewed)
        sim.db.execute("DELETE FROM research_leverage_worker")
        with self.assertRaisesRegex(ExecutionError, "Atualize o executor"):
            self.arm(policyRef=proposal["policyRef"])
        self.assertIsNone(preview()["campaignPolicy"])
        publish_heartbeat(sim.db, sim.t)
        self.arm(policyRef=proposal["policyRef"])
        for index, setting in enumerate((10, 2, None, 5)):
            sim.v.leverage = setting
            sim.add_signal((101 + index) * fixtures.BAR, side="short")
            engine.cycle_account(sim.db, self.config, sim.path, sim.factory, sim.adapter, lambda: sim.t)
            if setting == 5:
                self.assertEqual([c[0:2] for c in sim.v.calls], [("BTCUSDT", "sell")], preview()["activity"])
            else:
                self.assertFalse(sim.v.calls)
                self.assertIn("5x", self.account()["activity"][0]["reason"])
        self.assertEqual(self.account()["policy"]["maxLeverage"], "5")

    def test_research_leverage_ceiling_cannot_relax_the_preset_or_become_exact(self):
        from execution.campaign_policy import read_proposal, with_execution_terms
        sim = self.sim
        sim.publish_policy(maxLeverage="10")
        self.accept()
        base, _ = read_proposal(sim.factory, engine.account_for(sim.db, "desk"))
        requested = {"maxLeverage": "5", "bingxEntryMode": "passive_gtc_chase", "bingxEntrySpreadCapBps": "6"}
        cap = with_execution_terms(base, requested, environment="vst")
        self.assertEqual((cap["policy"]["maxLeverage"], cap["policy"]["bingxEntryMode"],
                          cap["policy"]["bingxEntrySpreadCapBps"]), ("5", "passive_gtc_chase", "6"))
        self.assertNotIn("exactLeverage", cap["policy"])
        engine.check_leverage({"leverages": {"BTC-USDT": {"long": 2}}}, "BTC-USDT", "long", cap["policy"])
        exact = with_execution_terms(base, {**requested, "exactLeverage": True}, environment="vst")
        self.assertNotEqual(cap["policyRef"], exact["policyRef"])
        for unsupported in ({"maxLeverage": "11"}, {"exactLeverage": True}, {"maxLeverage": True},
                            {"maxLeverage": "0.5"}, {"maxLeverage": "5", "exactLeverage": "true"}):
            with self.subTest(unsupported=unsupported), self.assertRaises(ExecutionError):
                with_execution_terms(base, unsupported, environment="vst")
        old_exact = {**base, "policy": {**base["policy"], "requireLeverage10x": True}}
        with self.assertRaisesRegex(ExecutionError, "exata de 10"):
            with_execution_terms(old_exact, requested, environment="vst")

    def test_live_campaign_trades_another_contract_while_a_manual_gtc_position_is_open(self):
        sim = self.sim
        sim.publish_policy(maxPositions=1, maxSpreadBps="6", maxLeverage="10")
        self.accept(text="Use dados da Bybit Linear. Use spread máximo de 6 bps na BingX.")
        self.issue("save-allocation", manualUsdt="20", monitorUsdt="100")
        sim.v.listed["ETHUSDT"] = "ETH-USDT"
        sim.v.manual_instrument = sim.v.instrument
        sim.v.leverage = Decimal(10)
        self.issue("manual-open", symbol="BTCUSDT", side="long", marginUsdt="10",
                   expectedLeverage="10", limitPrice="100", timeInForce="GTC")
        manual = sim.cycle()["orders"][0]
        self.assertEqual((manual["origin"], manual["timeInForce"]), ("manual", "GTC"))
        sim.v.fill(manual["clientId"], Decimal(manual["quantity"]), "filled")
        sim.v.positions[0].update(leverage=10, positionId="manual-btc")
        sim.cycle()

        def preview():
            return engine.projection(sim.db, {"desk": self.config}, clock=lambda: sim.t, factory=sim.factory)["accounts"][0]

        position = preview()["positionField"]["records"][0]
        self.issue("manual-close", positionRef=position["closeRef"], orderType="limit",
                   quantity=manual["quantity"], limitPrice="105.1")
        manual_exit = sim.cycle()["orders"][0]
        manual_exit_id = manual_exit["clientId"]
        self.assertEqual((manual_exit["origin"], manual_exit["purpose"], manual_exit["timeInForce"]),
                         ("manual", "exit", "GTC"))
        self.arm(policyRef=preview()["campaignPolicy"]["policyRef"])
        self.assertEqual(self.account()["policy"]["bingxEntrySpreadCapBps"], "6")

        # The one-way BTC contract is already used, but the manual BTC lot
        # consumes neither the campaign slot nor the ETH order's budget.
        sim.add_signal(symbol="BTCUSDT")
        collision = sim.cycle()
        self.assertIn("posição ou ordem manual", collision["activity"][0]["reason"])
        self.assertEqual(len(sim.v.calls), 2)
        sim.add_signal(101 * fixtures.BAR, symbol="ETHUSDT")
        wide = {**sim.v.book("ETH-USDT"), "asks": [(Decimal("100.07"), Decimal(10))]}
        with patch.object(sim.v, "book", return_value=wide):
            refused = sim.cycle()
        self.assertIn("spread exceeds limit", refused["activity"][0]["reason"])
        self.assertEqual(len(sim.v.calls), 2)
        sim.add_signal(102 * fixtures.BAR, symbol="ETHUSDT")
        admitted = sim.cycle()
        self.assertIsNone(admitted["error"])
        entry = admitted["orders"][0]
        self.assertEqual((entry["symbol"], entry["origin"], entry["timeInForce"]), ("ETH-USDT", "monitor", "IOC"))
        sim.v.fill(entry["clientId"], Decimal(entry["quantity"]), "filled")
        positions = sim.cycle()
        self.assertEqual({(p["symbol"], p["origin"]) for p in positions["positions"]},
                         {("ETH-USDT", "monitor"), ("BTC-USDT", "manual")})
        self.assertGreater(Decimal(positions["allocation"]["manualUsedUsdt"]), 0)
        self.assertLessEqual(Decimal(positions["allocation"]["monitorUsedUsdt"]), Decimal(100))

        sim.t = entry["exitDueMs"]
        sim.beat()
        with patch.object(sim.v, "book", side_effect=AssertionError("The timed exit must not need an entry spread quote")):
            exit_order = sim.cycle()["orders"][0]
        self.assertEqual((exit_order["symbol"], exit_order["origin"], exit_order["purpose"]),
                         ("ETH-USDT", "monitor", "exit"))
        self.assertEqual(sim.v.calls[-1], ("ETH-USDT", "sell", Decimal(entry["quantity"]), None,
                                        exit_order["clientId"], True))
        sim.v.fill(exit_order["clientId"], Decimal(exit_order["quantity"]), "filled")
        closed = sim.cycle()
        self.assertIsNone(closed["error"])
        self.assertEqual([(p["symbol"], p["side"], p["origin"], p["quantity"]) for p in closed["positions"]],
                         [("BTC-USDT", "long", "manual", manual["quantity"])])
        self.assertEqual(Decimal(closed["allocation"]["monitorUsedUsdt"]), 0)
        self.issue("disarm")
        self.assertEqual(sim.cycle()["mode"], "observe")
        self.assertEqual(sim.v.orders[manual_exit_id]["status"], "open")
        self.assertEqual(sim.v.cancellations, [])
        self.assertEqual(len(sim.v.calls), 4)

    def test_bybit_testnet_uses_connected_identity_and_budget(self):
        self.accept(venue="bybit")
        self.sim.v.free = fixtures.D("0")
        with self.assertRaisesRegex(ExecutionError, "margem disponível"):
            self.arm()
        self.assert_observing()
        self.sim.v.free = fixtures.D("49.81")
        self.sim.v.can_trade = False
        with self.assertRaisesRegex(ExecutionError, "trading permission"):
            self.arm()
        self.sim.v.can_trade = True
        self.arm()
        self.assertEqual(self.account()["researchRequestId"], self.research)
        self.assertEqual(self.account()["mode"], "live")
        self.assertEqual(self.account()["policy"]["budgetUsdt"], "49.81")
        self.assertEqual(self.account()["policy"]["orderCapUsdt"], "49.81")
        self.assertEqual(self.sim.v.calls, [])

    def test_research_never_implicitly_connects_or_changes_accounts(self):
        with self.assertRaisesRegex(ExecutionError, "Connect the selected"):
            self.arm()
        self.assertFalse(self.sim.db.execute("SELECT 1 FROM accounts").fetchone())
        self.accept()
        target = journal.execution_binding(self.sim.root, self.research)["target"]
        self.assertEqual(target["identity"], account_binding(engine.account_for(self.sim.db, "desk")))
        reads = list(self.sim.v.allowed)
        self.config["environment"] = "mainnet"
        with self.assertRaisesRegex(ExecutionError, "Connect the selected"):
            self.arm()
        self.config["environment"] = "vst"
        self.sim.db.execute("UPDATE accounts SET uid='substitute'")
        with self.assertRaisesRegex(ExecutionError, "not bound to this connected venue account"):
            self.arm()
        self.assertEqual(self.sim.v.allowed, reads)
        self.assert_observing()

    def test_paper_destination_rejects_live_consent(self):
        self.accept(paper=True)
        with self.assertRaisesRegex(ExecutionError, "not bound"):
            self.arm()
        self.assert_observing()

    def test_paper_admission_cannot_be_combined_with_research_consent(self):
        self.accept()
        for column, original in [("command", self.original), ("policy", self.policy)]:
            with self.subTest(column=column):
                self.controller.execute(
                    f"UPDATE commands SET {column}=? WHERE revision=1",
                    (json.dumps({**original, "paperEntries": True}),),
                )
                self.controller.commit()
                with self.assertRaises(ExecutionError):
                    self.arm()
                self.assert_observing()
                self.controller.execute(
                    f"UPDATE commands SET {column}=? WHERE revision=1", (json.dumps(original),)
                )
                self.controller.commit()

    def test_paused_campaign_has_account_bound_preview_and_cannot_be_armed_until_resumed(self):
        self.margin_campaign("bybit", 8)
        proposal = self.margin_preview()["campaignPolicy"]
        self.selection({"requestId": str(uuid4()), "action": "pause"}, {**self.policy, "revision": 2, "intent": "pause"})
        state = self.margin_preview()
        self.assertIsNone(state["campaignPolicy"])
        review = state["campaignPolicyPreview"]
        self.assertEqual((review["researchRequestId"], review["policyRef"]), (self.research, proposal["policyRef"]))
        with self.assertRaises(engine.ResearchPaused):
            self.arm(policyRef=review["policyRef"])
        self.assert_observing()
        self.selection({"requestId": str(uuid4()), "action": "start"}, {**self.policy, "revision": 3})
        self.assertEqual(self.margin_preview()["campaignPolicy"]["policyRef"], proposal["policyRef"])
        self.assert_observing()

    def test_paused_bingx_campaign_keeps_the_same_order_choices_without_loading_the_venue(self):
        self.accept()
        sim = self.sim
        self.selection({"requestId": str(uuid4()), "action": "pause-monitor"},
                       {**self.policy, "revision": 2, "monitorPaused": True})
        state = self.margin_preview()
        self.assertIsNone(state["campaignPolicy"])
        review = state["campaignPolicyPreview"]
        self.assertEqual(review["researchRequestId"], self.research)
        with patch.object(sim, "adapter", wraps=sim.adapter) as venue:
            with self.assertRaises(engine.ResearchPaused):
                self.arm(policyRef=review["marketEntryRef"])
            venue.assert_not_called()
        self.selection({"requestId": str(uuid4()), "action": "resume-monitor"},
                       {**self.policy, "revision": 3, "monitorPaused": False})
        ready = self.margin_preview()["campaignPolicy"]
        refs = ("policyRef", "marketEntryRef", "passiveChaseRef")
        self.assertEqual({key: review[key] for key in refs}, {key: ready[key] for key in refs})
        self.assert_observing()

    def test_bybit_authorization_uses_its_dedicated_worker_with_other_venue_quiet_or_busy(self):
        from execution.account_worker import publish_account_heartbeat
        self.margin_campaign("bybit", 8)
        self.config["_dedicatedBybit"] = True
        sim = self.sim
        # The shared worker is fresh and supports this sizing mode, but cannot service this Bybit account.
        preview = self.margin_preview()
        self.assertIsNone(preview["workerHeartbeatMs"])
        self.assertIsNone(preview["campaignPolicy"])
        reviewed = preview["campaignPolicyPreview"]["policyRef"]
        with self.assertRaises(ExecutionError):
            self.arm(policyRef=reviewed)
        # The converse must work as well, including when the shared worker is stopped.
        sim.db.execute("UPDATE meta SET heartbeat=NULL")
        publish_account_heartbeat(sim.db, self.config, sim.t)
        ready = self.margin_preview()
        self.assertEqual(ready["workerHeartbeatMs"], sim.t)
        self.assertEqual(ready["campaignPolicy"]["policyRef"], reviewed)
        self.arm(policyRef=reviewed)
        self.assertEqual(self.account()["mode"], "live")
        self.assertIsNone(sim.db.execute("SELECT heartbeat FROM meta").fetchone()[0])
        self.assertEqual(sim.v.calls, [])

    def test_resume_requires_a_new_bar_and_preserves_live_consent(self):
        self.accept()
        self.arm()
        self.selection(
            {"requestId": str(uuid4()), "action": "pause"}, {**self.policy, "revision": 2, "intent": "pause"}
        )
        self.sim.add_signal()
        paused = self.sim.cycle()
        self.assertEqual(paused["orders"], [])
        self.assertIsNone(paused["error"])
        self.assertEqual(paused["lastReconciledMs"], self.sim.t)
        self.assertEqual(paused["mode"], "live")
        with patch.object(self.sim.v, "account", side_effect=engine.VenueError("Exchange clock out of tolerance")):
            self.assertEqual(self.sim.cycle()["error"], "Exchange clock out of tolerance")
        self.assertIsNone(self.sim.cycle()["error"])
        self.selection(
            {"requestId": str(uuid4()), "action": "start"},
            {**self.policy, "revision": 3, "resumeAfterMs": self.sim.t},
        )
        self.sim.cycle()
        self.assertEqual(self.sim.v.calls, [])
        self.sim.add_signal(101 * fixtures.BAR)
        self.sim.cycle()
        self.assertEqual(len(self.sim.v.calls), 1)

    def test_unknown_controller_intent_blocks_admission_and_reports_error(self):
        self.accept()
        self.arm()
        self.selection(
            {"requestId": str(uuid4()), "action": "pause"}, {**self.policy, "revision": 2, "intent": None}
        )
        self.sim.add_signal()
        state = self.sim.cycle()
        self.assertEqual(state["orders"], [])
        self.assertEqual(state["error"], "Research controller receipt or current selection unavailable.")

    def test_campaign_must_be_observed_and_worker_must_support_binding(self):
        self.accept(observed=None)
        with self.assertRaisesRegex(ExecutionError, "Waiting for"):
            self.arm()
        finish(
            self.sim.root,
            self.research,
            1,
            "accepted",
            receipt={"requestId": self.research, "campaignId": "first", "revision": 1},
        )
        data = json.loads(self.sim.factory.read_text())
        data["campaign_id"] = data["profile"]["campaign_id"] = data["profile"]["execution_policy"][
            "campaignId"
        ] = "second"
        self.sim.factory.write_text(json.dumps(data))
        with self.assertRaisesRegex(ExecutionError, "differs"):
            self.arm()
        self.sim.publish_policy()
        self.sim.db.execute("DELETE FROM research_worker")
        with self.assertRaisesRegex(ExecutionError, "Reload the live executor"):
            self.arm()
        self.assert_observing()

    def test_changed_selection_during_account_read_is_not_committed(self):
        self.accept()
        original = self.sim.v.account

        def replace(symbols):
            account = original(symbols)
            self.selection(
                {**self.original, "requestId": str(uuid4()), "expectedRevision": 1},
                {**self.policy, "revision": 2},
            )
            return account

        with (
            patch.object(self.sim.v, "account", replace),
            self.assertRaisesRegex(ExecutionError, "superseded"),
        ):
            self.arm()
        self.assert_observing()

    def test_concurrent_controller_changes_block_initial_check(self):
        self.accept()
        with (self.sim.root / "control.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ExecutionError, "in progress"):
                self.arm()
        self.assert_observing()

    @contextmanager
    def brief_supervisor_poll(self, before_release=None):
        with (self.sim.root / "control.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

            def release(_seconds):
                if before_release:
                    before_release()
                fcntl.flock(lock, fcntl.LOCK_UN)

            with patch("execution.research_binding.sleep", side_effect=release) as wait:
                yield
            wait.assert_called_once()

    def test_brief_supervisor_poll_allows_current_selection_and_signal(self):
        self.accept()
        self.arm()
        self.sim.add_signal()
        with self.brief_supervisor_poll():
            state = self.sim.cycle()
        self.assertIsNone(state["error"])
        self.assertEqual(len(self.sim.v.calls), 1)

    def test_pause_written_while_waiting_blocks_entry(self):
        self.accept()
        self.arm()
        self.sim.add_signal()

        def pause():
            self.selection(
                {"requestId": str(uuid4()), "action": "pause"},
                {**self.policy, "revision": 2, "intent": "pause"},
            )

        with self.brief_supervisor_poll(pause):
            state = self.sim.cycle()
        self.assertIsNone(state["error"])
        self.assertEqual(state["orders"], [])
        self.assertEqual(self.sim.v.calls, [])

    def test_pre_dispatch_wait_observes_entry_deadline(self):
        self.accept()
        self.arm()
        self.sim.add_signal()
        bar = 100 * fixtures.BAR
        with self.sim.src:
            self.sim.src.execute(
                "UPDATE live_signal_events SET payload=json_set(payload, '$.entry_window_seconds', 15)"
            )

        def expire():
            self.sim.t = bar + 15_001

        real_lock = engine.dispatch_lock

        @contextmanager
        def delayed(db, account):
            with real_lock(db, account), self.brief_supervisor_poll(expire):
                yield

        with patch.object(engine, "dispatch_lock", delayed):
            state = self.sim.cycle()
        self.assertEqual(state["orders"][0]["status"], "rejected")
        self.assertIn("expired", state["activity"][0]["reason"])
        self.assertEqual(self.sim.v.calls, [])

    def test_new_selection_after_order_reservation_cannot_send_old_entry(self):
        self.accept()
        self.arm()
        self.sim.add_signal()
        real_lock = engine.dispatch_lock

        @contextmanager
        def replace(db, account):
            with real_lock(db, account):
                self.selection(
                    {**self.original, "requestId": str(uuid4()), "expectedRevision": 1, "paperEntries": True},
                    {**self.policy, "revision": 2, "paperEntries": True},
                )
                yield

        with patch.object(engine, "dispatch_lock", replace):
            self.sim.cycle()
        self.assertEqual(self.sim.v.calls, [])
        (status,) = self.sim.db.execute("SELECT status FROM orders").fetchone()
        self.assertEqual(status, "rejected")
        self.assertEqual(self.sim.cycle()["mode"], "draining")
        self.assertIsNone(self.account()["researchRequestId"])
