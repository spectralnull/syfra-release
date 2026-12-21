"""Loopback Syfra controller adapter and persistent systemd worker supervisor."""
import argparse
from contextlib import nullcontext
from datetime import date, datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import re
import subprocess
import sys
import time
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ops.control_state import ControlGate, MONITOR_ACTIONS, active_lock, atomic_json, mss_paper_execution, read_json, valid_monitor_execution
from monitor.wallets import NAME as WALLET_NAME, selection as wallet_selection, selection_lock as wallet_selection_lock
from ops.cpu_list import physical_cpus, select_cpus
import position_producers as producers
import whatif
import exit_policy
import destination_replay
from position_policy import PROTOCOL, VERSION
from research_profile import OCC_PRESET, available_equity, v6_bingx, V6_PRESET, MSS_PRESET, SMA_PRESET, DEFAULT_PROFILE, LIVE_POLICY_VERSION, campaign_id, capabilities, normalize_profile, same_profile

PROJECT = Path(__file__).resolve().parents[1]


def run(args, timeout=8):
    completed = subprocess.run(args, cwd=PROJECT, capture_output=True, text=True, timeout=timeout)
    if completed.returncode:
        raise RuntimeError((completed.stderr or completed.stdout or "User service manager unavailable.").strip()[:320])
    return completed.stdout.strip()


def check_manager():
    try:
        run(["systemctl", "--user", "show", "--property=Version", "--value"], timeout=3)
        return None
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        return str(error)


def unit_name(root, role):
    if root == (PROJECT / ".state").resolve():
        return "zustmme-" + role
    suffix = hashlib.sha256(str(root).encode()).hexdigest()[:12]
    return f"zustmme-{role}-{suffix}"


def unit_active(unit):
    return subprocess.run(["systemctl", "--user", "is-active", "--quiet", unit + ".service"],
                          timeout=3).returncode == 0


def ensure_unit(root, role):
    unit = unit_name(root, role)
    if unit_active(unit):
        return
    args = ["systemd-run", "--user", "--collect", "--unit", unit, "--working-directory", str(PROJECT),
            "--property=Restart=on-failure", "--property=RestartSec=8s"]
    for name in ("ALGOMAKER_PYTHON", "QUANTINSIGHT_ROOT", "QI_EXTRA_PACKAGES", "ZUSTMME_PROJECTS_DIR"):
        if name in os.environ:
            args.append("--setenv=" + name)
    if role == "control":
        args += ["--", "/usr/bin/python3", "-B", str(PROJECT / "ops/control.py"),
                 "--state-dir", str(root), "supervise"]
    else:
        if role == "factory":
            profile = ControlGate(root).policy().get("researchProfile") or DEFAULT_PROFILE
            count = profile["factoryCpuCores"]
            cpus = select_cpus(count)
        else:
            cpus = physical_cpus()[:3]
        args.append("--property=CPUAffinity=" + " ".join(map(str, cpus)))
        if role == "factory":
            args.append("--property=Nice=5")
        args += ["--", str(PROJECT / "ops/start-worker.sh"), role, str(root)]
        if role == "factory":
            args.append(str(count))
    try:
        run(args)
    except RuntimeError:
        # Concurrent starts use the same transient unit, and workers also take filesystem locks.
        if not unit_active(unit):
            raise


def component(state, reason=None, revision=None):
    return dict(state=state, reason=reason, appliedRevision=revision)


def young(stamp):
    if not stamp:
        return False
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(stamp)).total_seconds()
        return -2 <= age <= 120
    except (ValueError, TypeError):
        return False


def period_of(factory):
    return (factory.get("profile", {}).get("oos_end_exclusive") or "")[:10]


def snapshot_matches(policy, factory):
    if policy["periodEnd"] and policy["periodEnd"] != period_of(factory):
        return False
    profile = factory.get("profile", {})
    selected = policy.get("researchProfile")
    if not same_profile(profile.get("research_profile"), selected):
        return False
    if selected:
        try:
            return factory.get("campaign_id") == campaign_id(profile.get("catalog_id"), selected)
        except ValueError:
            return False
    return True


def current_factory_revision(policy, revision):
    return type(revision) is int and policy.get("factoryRevision", policy["revision"]) <= revision <= policy["revision"]


def factory_ended(policy, data):
    return (snapshot_matches(policy, data) and
            (data.get("status") == "completed" or
             (data.get("status") == "completed_with_errors" and
              current_factory_revision(policy, data.get("applied_revision")))))


def observed_campaign(root, accepted):
    # The controller can accept before the Factory has pinned a catalog. Recover the
    # resulting identity from the same dated catalog even after another campaign starts.
    try:
        selected = accepted["researchProfile"]
        period = accepted["periodEnd"]
        if date.fromisoformat(period).isoformat() != period:
            return None
        current = read_json(root / "factory.json")
        if snapshot_matches(accepted, current):
            return current["campaign_id"]
        dated = root / "catalogs" / (period + ".json.gz")
        pinned = dated if dated.is_file() else root / "catalog.json.gz"
        with gzip.open(pinned, "rt") as stream:
            catalog = json.load(stream)
        captured = datetime.fromtimestamp(catalog["available_at_ms"] / 1000, timezone.utc).date()
        if captured.isoformat() != period:
            return None
        ident = campaign_id(catalog["snapshot_id"], selected)
        # A dated capture alone does not prove that this profile has started.
        if (root / "campaigns" / ident / "catalog.json.gz").is_file():
            return ident
    except (OSError, EOFError, ValueError, TypeError, KeyError, OverflowError):
        pass
    return None


def active_wallet(root):
    try:
        return wallet_selection(root / "monitor")[1]
    except (ValueError, OSError, sqlite3.Error):
        return None


def monitor_control_supported(root, policy, campaign_id, paper, supervisor):
    if policy.get("paperEntries", True):
        wallet = paper.get("wallet_id")
        if (not wallet or paper.get("monitor_methods_protocol") != 1 or
                policy.get("paperWalletId", wallet) != wallet or active_wallet(root) != wallet):
            return False
    return bool(policy["intent"] and campaign_id and paper.get("campaign_id") == campaign_id and
                paper.get("monitor_control_protocol") == 1 and young(paper.get("heartbeat_at")) and
                supervisor.get("monitor_control_protocol") == 1 and young(supervisor.get("heartbeat")) and
                active_lock(root / "monitor/monitor.lock") and active_lock(root / "control-supervisor.lock"))


def projection(root, policy, unavailable=None):
    factory = read_json(root / "factory.json")
    paper = read_json(root / "monitor/status.json")
    supervisor = read_json(root / "control-runtime.json")
    errors = supervisor.get("errors", {}) if supervisor.get("revision") == policy["revision"] else {}
    failure = read_json(root / "control-factory-error.json")
    if current_factory_revision(policy, failure.get("revision")) and failure.get("reason"):
        errors = dict(errors, factory=failure["reason"])
    if supervisor and not active_lock(root / "control-supervisor.lock") and policy["intent"] and not unavailable:
        # The controller endpoint still accepts retries when the supervisor is down.
        if not young(supervisor.get("heartbeat")):
            errors = dict(errors, supervisor="Supervisor heartbeat unavailable.")
    factory_live = active_lock(root / "factory.lock")
    executor_live = active_lock(root / "monitor/monitor.lock")
    state = factory.get("status")
    intent = policy["intent"]
    rev = policy["revision"]
    target = policy["periodEnd"]
    correct_period = snapshot_matches(policy, factory)
    reset = (policy["lastCommand"] or {}).get("action") == "reset"
    if reset:
        f = component("resetting" if factory_live else "idle", errors.get("factory") if factory_live else None, rev)
    elif errors.get("factory"):
        if intent == "pause" and not factory_live:
            f = component("paused", errors["factory"], rev)
        else:
            f = component("error", errors["factory"])
    elif state in ("completed", "completed_with_errors") and correct_period:
        f = component("completed" if state == "completed" else "error",
                      None if state == "completed" else "Research completed with symbol errors.", rev)
    elif factory_live:
        current = factory.get("applied_revision")
        if intent == "pause":
            f = component("paused" if state == "paused" and current_factory_revision(policy, current) else "pausing",
                          revision=current)
        else:
            f = component("running" if correct_period and state == "running" and young(factory.get("updated_at"))
                          else "starting", revision=current)
    elif intent == "pause":
        f = component("paused", revision=rev)
    else:
        f = component("starting" if intent else "idle")
    heartbeat = paper.get("heartbeat_at")
    paper_rev = paper.get("applied_revision")
    if errors.get("monitor"):
        p = component("error", errors["monitor"], paper_rev)
    elif (executor_live and young(heartbeat) and intent == "start" and policy.get("researchProfile") and
          (rev != paper_rev or not correct_period or paper.get("campaign_id") != factory.get("campaign_id"))):
        p = component("warming", "Awaiting paper heartbeat for the selected campaign.", paper_rev)
    elif executor_live and young(heartbeat):
        observed = paper.get("status", "unknown")
        p = component(observed, "; ".join(paper.get("errors", [])[:2]) or None, paper_rev)
    elif heartbeat:
        p = component("stale", "Last published paper heartbeat: " + heartbeat, paper_rev)
    else:
        p = component("starting" if intent else "offline")
    if reset:
        admission = component("blocked", revision=rev)
    elif executor_live and young(heartbeat) and rev == paper_rev:
        admission = component(paper.get("admission_state", "unknown"), revision=rev)
    elif intent == "pause" or policy.get("monitorPaused"):
        admission = component("pausing", revision=paper_rev)
    else:
        admission = component("warming" if intent else "unknown", revision=paper_rev)
    campaign_id = factory.get("campaign_id") if correct_period or not policy.get("researchProfile") else None
    if reset or (policy.get("lastResetRevision") and not correct_period):
        campaign_id = None
    wallet = policy.get("paperWalletId") or (paper.get("wallet_id") if policy.get("paperEntries", True) else None)
    return dict(available=not unavailable, revision=rev, intent=intent, campaignId=campaign_id,
                monitorPaused=policy.get("monitorPaused", False), monitorExecution=policy.get("monitorExecution"),
                monitorControlSupported=monitor_control_supported(root, policy, campaign_id, paper, supervisor),
                lastResetRevision=policy.get("lastResetRevision", 0),
                **({"whatIf":dict(whatif.CAPABILITY,sourceHash=policy["whatIfSource"])}
                   if policy.get("whatIfSource") else {}),
                researchProfile=policy.get("researchProfile"), paperEntries=policy.get("paperEntries", True),
                mssPaperExecution=mss_paper_execution(policy, policy.get("paperWalletId")),
                **({"paperWalletId":wallet} if wallet else {}),
                lastCommand=policy["lastCommand"], periodEnd=None if reset else target or period_of(factory) or None,
                factory=f, executor=p, admission=admission, error=unavailable or errors.get("supervisor"))


def reconcile(root, policy, launch=ensure_unit):
    errors = {}
    if policy["intent"]:
        for role in ("monitor", "factory"):
            try:
                if role == "monitor":
                    needed = not active_lock(root / "monitor/monitor.lock")
                else:
                    if (policy["lastCommand"] or {}).get("action") == "reset":
                        # A long-running symbol must not hold up a new selection. The
                        # supervisor holds control.lock across this scoped stop request.
                        unit = unit_name(root, "factory")
                        if active_lock(root / "factory.lock") and unit_active(unit):
                            run(["systemctl", "--user", "stop", "--no-block", unit + ".service"])
                        continue
                    data = read_json(root / "factory.json")
                    needed = (policy["intent"] == "start" and not active_lock(root / "factory.lock") and
                              not factory_ended(policy, data))
                if needed:
                    launch(root, role)
                unit = unit_name(root, role)
                if launch is ensure_unit and (role == "monitor" or needed):
                    # systemd retains the exit status while a failed worker awaits its automatic retry.
                    health = run(["systemctl", "--user", "show", unit + ".service", "--property=Result",
                                  "--property=ExecMainStatus", "--value"]).splitlines()
                    if any(result not in ("0", "success", "") for result in health):
                        errors[role] = "Worker service: " + ", ".join(health)
            except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
                errors[role] = str(exc)[:320]
    atomic_json(root / "control-runtime.json", dict(destination_replay=destination_replay.CAPABILITY, exit_source=exit_policy.SOURCE, whatif_source=whatif.SOURCE, composition_protocol=1, parametric_protocol=1, position_sizing_protocol=1, sweep_v6_bingx_protocol=1, sweep_v6_protocol=1, monitor_control_protocol=1, stop_and_reverse_protocol=PROTOCOL, stop_and_reverse_version=VERSION, market_structure_shift_protocol=1, sma_crossover_protocol=1, sweep_timeframe_protocol=1, revision=policy["revision"], research_protocol=1, campaign_run_protocol=1, sweep_bracket_protocol=1, paper_execution_protocol=1, position_slots_protocol=1, technical_search_protocol=1, research_window_protocol=2, execution_policy_protocol=1, live_policy_version=LIVE_POLICY_VERSION, errors=errors,
                heartbeat=datetime.now(timezone.utc).isoformat()))


def supervisor(root):
    import fcntl
    root.mkdir(parents=True, exist_ok=True)
    with (root / "control-supervisor.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        gate = ControlGate(root)
        while True:
            # Serialize admission decisions and systemd dispatch with operator changes.
            with gate.lock():
                reconcile(root, gate.policy())
            time.sleep(3)


def policy_issue(info, role):
    if info.get("stop_and_reverse_protocol") != PROTOCOL or info.get("stop_and_reverse_version") != VERSION:
        return (f"O {role} ativo precisa carregar {VERSION}. Confira stop_and_reverse_protocol={PROTOCOL} "
                "no estado do processo após a atualização e retome o pedido.")


def dispatch(root, verb, obj, *, manager=check_manager, ensure=ensure_unit):
    gate = ControlGate(root)
    if verb == "capabilities":
        manifest = capabilities()
        manifest["destinationReplayIssues"] = [role for lock, stamp, role in (
            ("control-supervisor.lock","control-runtime.json","controlador"),
            ("monitor/monitor.lock","monitor/status.json","Monitor"))
            if active_lock(root / lock) and read_json(root / stamp).get("destination_replay") != destination_replay.CAPABILITY]
        manifest["exitPolicyIssues"] = [f"Atualize {role} para saídas por ROI."
            for lock, stamp, role in (("control-supervisor.lock","control-runtime.json","controlador"),
                                      ("monitor/monitor.lock","monitor/status.json","Monitor"))
            if active_lock(root / lock) and read_json(root / stamp).get("exit_source") != exit_policy.SOURCE]
        manifest["whatIfIssues"] = [f"O {role} ativo precisa carregar a versão atual de WhatIf."
            for lock, stamp, role in (("control-supervisor.lock","control-runtime.json","controlador"),
                                      ("monitor/monitor.lock","monitor/status.json","Monitor"))
            if active_lock(root / lock) and read_json(root / stamp).get("whatif_source") != whatif.SOURCE]
        manifest["compositionIssues"] = [f"O {role} ativo precisa carregar o protocolo de composição v1."
            for lock, stamp, role in (("control-supervisor.lock","control-runtime.json","controlador"),
                                      ("monitor/monitor.lock","monitor/status.json","Monitor Paper"))
            if active_lock(root / lock) and read_json(root / stamp).get("composition_protocol") != 1]
        manifest["miningIssues"] = [f"O {role} ativo precisa carregar o protocolo de mineração v1."
            for lock, stamp, role in (("control-supervisor.lock","control-runtime.json","controlador"),
                                      ("monitor/monitor.lock","monitor/status.json","Monitor Paper"))
            if active_lock(root / lock) and read_json(root / stamp).get("parametric_protocol") != 1]
        manifest["positionPolicyIssues"] = [issue for lock, stamp, role in (
            ("control-supervisor.lock", "control-runtime.json", "controlador"),
            ("monitor/monitor.lock", "monitor/status.json", "Monitor Paper"))
            if active_lock(root / lock) and (issue := policy_issue(read_json(root / stamp), role))]
        manifest["profileSchema"]["properties"]["factoryCpuCores"]["maximum"] = min(8, len(physical_cpus()))
        return 200, manifest
    if verb == "status":
        return 200, projection(root, gate.policy(), manager())
    if not isinstance(obj, dict):
        return 400, {"error": "Invalid command fields."}
    try:
        UUID(obj.get("requestId"))
    except (ValueError, TypeError, AttributeError):
        return 400, {"error": "A UUID requestId is required."}
    if verb == "receipt":
        if set(obj) != {"requestId"}:
            return 400, {"error": "Expected a requestId."}
        code, body = gate.research_receipt(obj["requestId"])
        if code == 200 and body.get("campaignId") is None:
            body["campaignId"] = observed_campaign(root, body)
        return code, body
    fields = {"requestId", "expectedRevision", "periodEnd" if verb == "period" else "action"}
    if verb == "research":
        fields = {"requestId", "expectedRevision", "periodEnd", "profile"}
        if isinstance(obj.get("profile"), dict) and "whatIf" in obj["profile"]:
            fields.add("whatIfSource")
            if obj.get("whatIfSource") != whatif.SOURCE:
                return 409, {"error":"Recompile the WhatIf contract with the current Factory."}
        if isinstance(obj.get("profile"), dict) and producers.supports(obj["profile"].get("preset")):
            if not producers.selected(obj["profile"]):
                return 400, {"error": "Confirme a política de posição no perfil antes do envio."}
            fields.add("modelHash")
            if not isinstance(obj.get("modelHash"), str) or not re.fullmatch("[0-9a-f]{64}", obj["modelHash"]):
                return 400, {"error": "Missing compiled position policy model hash."}
        if "paperWalletId" in obj:
            from monitor.wallets import db_path
            try:
                db_path(root / "monitor", obj["paperWalletId"])
            except ValueError as exc:
                return 400, {"error": str(exc)}
            fields.add("paperWalletId")
        if "paperEntries" in obj:
            if type(obj["paperEntries"]) is not bool:
                return 400, {"error": "paperEntries must be a boolean."}
            fields.add("paperEntries")
    monitor_command = verb == "command" and obj.get("action") in MONITOR_ACTIONS
    if monitor_command:
        fields.add("campaignId")
        if "paperWalletId" in obj:
            fields.add("paperWalletId")
            if not isinstance(obj["paperWalletId"], str) or not WALLET_NAME.fullmatch(obj["paperWalletId"]):
                return 400, {"error": "Invalid Paper wallet ID."}
        if not isinstance(obj.get("campaignId"), str) or not obj["campaignId"]:
            return 400, {"error": "Select a campaign."}
        if obj["action"] == "configure-monitor":
            fields.add("monitorExecution")
            if not valid_monitor_execution(obj.get("monitorExecution")):
                return 400, {"error": "Invalid Monitor execution methods or Chase parameters."}
    if set(obj) != fields or type(obj["expectedRevision"]) is not int or obj["expectedRevision"] < 0:
        return 400, {"error": "Invalid command fields."}
    command = dict(obj)
    if verb == "research":
        command["action"] = "research"
        if command.get("paperEntries") is True:
            command.pop("paperEntries")
        try:
            command["profile"] = normalize_profile(obj["profile"])
            end = date.fromisoformat(obj["periodEnd"])
            if end.isoformat() != obj["periodEnd"]:
                raise ValueError("Use YYYY-MM-DD for the UTC exclusive end.")
        except (ValueError, TypeError) as exc:
            return 400, {"error": str(exc)}
    elif verb == "period":
        command["action"] = "period"
    elif obj["action"] not in ("start", "pause", "reset") and not monitor_command:
        return 400, {"error": "Unknown action."}
    unavailable = manager()

    def same_research(old):
        period = old["periodEnd"] or period_of(read_json(root / "factory.json"))
        return (command["periodEnd"] == period and command.get("paperWalletId") == old.get("paperWalletId") and
                same_profile(command["profile"], old.get("researchProfile")))

    def validate(old):
        if monitor_command:
            if producers.selected(old.get("researchProfile")):
                if command["action"] == "configure-monitor" or command.get("paperWalletId") != old.get("paperWalletId"):
                    return 409, "Stop and Reverse requires the original Paper wallet and market orders."
            if (command["action"] == "configure-monitor" and
                    (old.get("researchProfile") or {}).get("preset") == SMA_PRESET):
                return 409, "A política de saída da SMA Crossover pertence à versão aprovada."
            factory = read_json(root / "factory.json")
            if (old["intent"] is None or (old["lastCommand"] or {}).get("action") == "reset" or
                    obj["campaignId"] != factory.get("campaign_id") or not snapshot_matches(old, factory)):
                return 409, "The selected campaign changed. Refresh worker status."
            paper = read_json(root / "monitor/status.json")
            if old.get("paperEntries", True):
                if not command.get("paperWalletId") or command["paperWalletId"] != paper.get("wallet_id"):
                    return 409, "Select the campaign's Paper wallet."
            elif "paperWalletId" in command:
                return 409, "The selected campaign belongs to a live account."
            if not monitor_control_supported(root, old, obj["campaignId"], paper,
                                             read_json(root / "control-runtime.json")):
                return 409, "The running controller and Monitor must load Monitor admission controls."
            if obj["action"] == "pause-monitor" and old.get("monitorPaused"):
                return 409, "Monitor already paused."
            if obj["action"] != "pause-monitor" and not old.get("monitorPaused"):
                return 409, "Pause the Monitor first."
            if (obj["action"] == "configure-monitor" and command.get("paperWalletId")
                    and (old.get("researchProfile") or {}).get("preset") == MSS_PRESET
                    and paper.get("market_structure_shift_paper_protocol") != 1):
                return 409, "The running Monitor must load Market Structure Shift Paper execution."
        if (old["lastCommand"] or {}).get("action") == "reset":
            if verb == "command" and command["action"] != "reset":
                return 409, "Select a new research campaign after resetting the Factory."
            if verb in ("research", "period") and active_lock(root / "factory.lock"):
                return 409, "Factory reset in progress. Wait for the previous worker to stop."
        if verb == "research":
            factory = read_json(root / "factory.json")
            period = command["periodEnd"]
            try:
                captured = destination_replay.frozen(root, command["profile"], period)
                if captured:
                    if command.get("paperEntries", True):
                        return 409, "BingX replay requires a separately authorized live destination."
                    destination_replay.check_market(root, captured, verify_files=False)
            except (OSError, KeyError, ValueError, TypeError):
                return 409, "Destination replay snapshot or historical coverage changed."
            same = same_research(old)
            bracket = command["profile"].get("exitMode") == "sweep_wick_3r"
            paper = command["profile"].get("paperExecution")
            wallet = command.get("paperWalletId")
            v6 = command["profile"]["preset"] == V6_PRESET
            live_v6 = v6 and command.get("paperEntries") is False
            if live_v6 and not v6_bingx(command["profile"]):
                return 400, "V6-A BingX requires an independent live run with timed exits or separate 3R."
            if v6 and not live_v6 and (not paper or not wallet):
                return 400, "V6-A requires Paper orders and a selected Paper wallet."
            two_hour_sweep = command["profile"].get("timeframe") == "2h"
            sma = command["profile"]["preset"] == SMA_PRESET
            mss = command["profile"]["preset"] == MSS_PRESET
            if two_hour_sweep and (not command.get("paperEntries", True) or not wallet):
                return 400, "Select a Paper wallet for 2h research."
            if producers.selected(command["profile"]) and not (
                    paper and wallet and command.get("paperEntries", True)):
                return 400, "Stop and Reverse requires an explicit Paper wallet."
            if (paper or wallet) and not command.get("paperEntries", True):
                return 400, "Paper execution requires a Paper destination."
            if paper and not wallet:
                return 400, "Select the destination Paper wallet."
            if wallet:
                from monitor.wallets import selection
                if wallet not in selection(root / "monitor")[2]:
                    return 409, "Selected Paper wallet is unavailable."
            if bracket and command.get("paperEntries", True) and not paper:
                return 400, "Sweep wick 3R requires a live Bybit destination."
            today = datetime.now(timezone.utc).date().isoformat()
            if period > today:
                return 400, "The exclusive UTC end must not be in the future."
            if period != today:
                recorded = (root / "catalogs" / (period + ".json.gz")).is_file()
                legacy = period_of(factory) == period and (root / "catalog.json.gz").is_file()
                if not recorded and not legacy:
                    return 409, "No pinned Bybit catalog for the requested UTC date."
            if not same and (active_lock(root / "factory.lock") or
                             (old["intent"] == "start" and not factory_ended(old, factory))):
                return 409, "Factory is busy with another research selection."
            try:
                select_cpus(command["profile"]["factoryCpuCores"])
            except ValueError as exc:
                return 400, str(exc)
            for lockfile, heartbeat, name in (
                ("control-supervisor.lock", "control-runtime.json", "controller"),
                ("monitor/monitor.lock", "monitor/status.json", "paper Monitor"),
            ):
                if not active_lock(root / lockfile):
                    continue
                info = read_json(root / heartbeat)
                if (destination_replay.pointer(command["profile"].get("exitPolicy"))
                        and info.get("destination_replay") != destination_replay.CAPABILITY):
                    return 409, f"The running {name} needs destination replay."
                if "exitPolicy" in command["profile"] and info.get("exit_source") != exit_policy.SOURCE:
                    return 409, f"The running {name} needs the updated exit policy."
                if "whatIf" in command["profile"] and info.get("whatif_source") != whatif.SOURCE:
                    return 409, f"The running {name} needs the updated WhatIf worker."
                if "nativeStrategy" in command["profile"] and info.get("composition_protocol") != 1:
                    return 409, f"The running {name} needs native composition protocol 1."
                if "mining" in command["profile"] and info.get("parametric_protocol") != 1:
                    return 409, f"The running {name} needs parametric protocol 1."
                if sma and info.get("sma_crossover_protocol") != 1:
                    return 409, f"The running {name} must load the SMA Crossover Paper preset."
                if producers.selected(command["profile"]):
                    issue = policy_issue(info, "controlador" if name == "controller" else "Monitor Paper")
                    if issue:
                        return 409, issue
                if mss and info.get("market_structure_shift_protocol") != 1:
                    return 409, f"The running {name} must load the Market Structure Shift preset."
                if (mss and wallet and name == "paper Monitor"
                        and info.get("market_structure_shift_paper_protocol") != 1):
                    return 409, "The running Monitor must load Market Structure Shift Paper execution."
                if not mss and available_equity(command["profile"]) and info.get("position_sizing_protocol") != 1:
                    return 409, f"The running {name} must load available_equity sizing."
                if live_v6 and info.get("sweep_v6_bingx_protocol") != 1:
                    return 409, f"The running {name} must load Sweep V6-A for BingX."
                if v6 and info.get("sweep_v6_protocol") != 1:
                    return 409, f"The running {name} must load Sweep V6-A."
                if two_hour_sweep and info.get("sweep_timeframe_protocol") != 1:
                    return 409, f"The running {name} must load support for 2h Paper sweeps."
                if (paper or wallet) and info.get("paper_execution_protocol") != 1:
                    return 409, f"The running {name} must load Paper execution policies before starting."
                if bracket and info.get("sweep_bracket_protocol") != 1:
                    return 409, f"The running {name} must load support for sweep wick 3R exits."
                if "runId" in command["profile"] and info.get("campaign_run_protocol") != 1:
                    return 409, f"The running {name} must load support for independent research runs."
                live_version = command["profile"].get("livePolicyVersion")
                if live_version is not None and info.get("live_policy_version") != live_version:
                    return 409, f"The running {name} needs an update for this live policy version."
                if "maxPositions" in command["profile"] and info.get("position_slots_protocol") != 1:
                    return 409, f"The running {name} needs to load configurable live position slots."
                needs_plan = (any(k in command["profile"] for k in ("technicalSearch", "drawdownComparison", "requireLeverage10x"))
                              or command["profile"]["entryWindowSeconds"] > 30)
                if needs_plan and info.get("technical_search_protocol") != 1:
                    return 409, f"The running {name} needs to load the updated research interpreter."
                extended = (command.get("paperEntries", True) is False or
                            any(command["profile"][k] != DEFAULT_PROFILE[k] for k in ("oosDays", "entryWindowSeconds")))
                window_protocol = info.get("research_window_protocol")
                if command["profile"]["entryWindowSeconds"] > 40 and window_protocol != 2:
                    return 409, f"The running {name} must load support for the requested entry window."
                if (info.get("research_protocol") != 1 or info.get("execution_policy_protocol") != 1 or
                        (extended and window_protocol not in (1, 2))):
                    return 409, f"The running {name} has not published research profile support. Check its heartbeat or restart the updated service."
        elif verb == "period":
            if obj["periodEnd"] != datetime.now(timezone.utc).date().isoformat():
                return 400, "Select today's UTC date for a contemporaneous catalog."
            factory = read_json(root / "factory.json")
            if active_lock(root / "factory.lock"):
                return 409, "Wait for the Factory to finish or pause."
            if old.get("paperEntries", True) and (old["periodEnd"] or period_of(factory)) == command["periodEnd"]:
                return 409, "This period is already selected."
    def ensure_controller():
        if unavailable:
            raise RuntimeError(unavailable)
        if not monitor_command:
            ensure(root, "control")
    def repair():
        # A restarted service manager may have lost transient units. Reapply the current
        # policy, even if this particular receipt is from a previous revision.
        if not unavailable and not active_lock(root / "control-supervisor.lock"):
            try:
                ensure_controller()
            except (RuntimeError, OSError, subprocess.TimeoutExpired):
                pass  # The original acceptance receipt stays valid. GET reports service health.
    wallet = command.get("paperWalletId") if monitor_command else None
    if wallet and not (root / "monitor").is_dir():
        return 409, {"error": "Select the campaign's Paper wallet."}
    # Match the Monitor's lock order. A change of wallet cannot race the commit or a receipt retry.
    with wallet_selection_lock(root / "monitor") if wallet else nullcontext():
        if wallet and active_wallet(root) != wallet:
            return 409, {"error": "Select the campaign's Paper wallet."}
        return gate.store(command, validate, ensure_controller, lambda policy: projection(root, policy),
                          repair=None if monitor_command else repair, same_research=same_research)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("verb", choices=("status", "command", "period", "research", "receipt",
                                         "capabilities", "supervise", "bootstrap"))
    args = parser.parse_args()
    root = args.state_dir.resolve()
    if args.verb == "supervise":
        supervisor(root)
        return
    try:
        if args.verb == "bootstrap":
            current = ControlGate(root).policy()
            if current["intent"]:
                ensure_unit(root, "control")
                result = (200, projection(root, current))
            else:
                result = dispatch(root, "command", dict(action="start", expectedRevision=0, requestId=str(uuid4())))
        else:
            raw = sys.stdin.buffer.read(8193) if args.verb not in ("status", "capabilities") else b""
            if len(raw) > 8192:
                result = (400, {"error":"Command too large."})
            else:
                command = json.loads(raw) if args.verb not in ("status", "capabilities") else None
                if args.verb == "research":
                    command = destination_replay.expand(root, command)
                result = dispatch(root, args.verb, command)
    except (json.JSONDecodeError, UnicodeDecodeError):
        result = (400, {"error":"Invalid JSON."})
    except Exception as exc:
        result = (503, {"error":str(exc)[:320], "available":False})
    print(json.dumps(dict(status=result[0], body=result[1]), allow_nan=False))
    if args.verb == "bootstrap" and result[0] >= 400:
        sys.exit(1)


if __name__ == "__main__":
    main()
