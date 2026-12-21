"""Durable command journal shared by the controller and the two paper workers."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import sqlite3
import time

from research_profile import MSS_PRESET, normalize_profile, same_profile

DEFAULT = dict(revision=0, intent=None, periodEnd=None, resumeAfterMs=0, lastCommand=None)
MONITOR_ACTIONS = ("pause-monitor", "resume-monitor", "configure-monitor")


def mss_paper_execution(policy, wallet_id):
    return (policy.get("mssPaperExecution") is True and policy.get("paperEntries", True) is True
            and bool(wallet_id) and policy.get("paperWalletId") == wallet_id
            and (policy.get("researchProfile") or {}).get("preset") == MSS_PRESET)


def valid_monitor_execution(value):
    if not isinstance(value, dict) or set(value) != {"entry", "exit"}:
        return False
    for leg in value.values():
        if not isinstance(leg, dict):
            return False
        mode = leg.get("mode")
        if mode not in ("market", "limit_gtc", "ioc", "chase_once", "chase_continuous"):
            return False
        limits = set()
        if mode in ("chase_once", "chase_continuous"):
            limits.add("expirySeconds")
        if mode == "chase_continuous":
            limits.add("maxAttempts")
        if set(leg) != {"mode", *limits} or any(type(leg[k]) is not int or not 0 < leg[k] < 2**53 for k in limits):
            return False
    return True


class ControlGate:
    def __init__(self, root):
        self.root = Path(root)
        self.file = self.root / "control.sqlite3"

    @contextmanager
    def lock(self, *, exclusive=False):
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / "control.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def policy(self):
        if not self.file.exists():
            return dict(DEFAULT)
        with closing(sqlite3.connect(self.file.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='commands'").fetchone():
                return dict(DEFAULT)
            row = db.execute("SELECT policy FROM commands ORDER BY revision DESC LIMIT 1").fetchone()
            return json.loads(row[0]) if row else dict(DEFAULT)

    def research_receipt(self, request_id):
        if self.file.exists():
            with closing(sqlite3.connect(self.file.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='commands'").fetchone():
                    row = db.execute("SELECT command,accepted FROM commands WHERE request_id=?", (request_id,)).fetchone()
                    if row:
                        if json.loads(row[0])["action"] != "research":
                            return 409, {"error": "Request ID belongs to another command."}
                        return 200, json.loads(row[1])
        return 404, {"error": "No controller receipt for this request."}

    def store(self, command, validate, ensure, project, now=None, repair=None, same_research=None):
        """Start the durable supervisor before committing its work. Never write the paper ledger."""
        self.root.mkdir(parents=True, exist_ok=True)
        with self.lock(exclusive=True), closing(sqlite3.connect(self.file)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS commands (
                revision INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
                command TEXT NOT NULL, policy TEXT NOT NULL, accepted TEXT NOT NULL)""")
            row = db.execute("SELECT command, accepted FROM commands WHERE request_id=?",
                             (command["requestId"],)).fetchone()
            if row:
                previous = json.loads(row[0])
                if previous["action"] == "research":
                    previous["profile"] = normalize_profile(previous["profile"])
                if previous != command:
                    return 409, dict(error="Request ID already used for a different command.")
                if repair:
                    repair()
                return 202, json.loads(row[1])
            row = db.execute("SELECT policy FROM commands ORDER BY revision DESC LIMIT 1").fetchone()
            old = json.loads(row[0]) if row else dict(DEFAULT)
            if old["revision"] != command["expectedRevision"]:
                return 409, dict(error="Controller revision changed.", revision=old["revision"])
            conflict = validate(old)
            if conflict:
                code, reason = conflict
                return code, dict(error=reason, revision=old["revision"])
            ensure()
            at = time.time_ns() // 1_000_000 if now is None else now
            action = command["action"]
            intent = "start" if action in ("period", "research") else action
            start_mss_paper = (action == "research" and command.get("paperEntries", True)
                               and bool(command.get("paperWalletId")) and command["profile"]["preset"] == MSS_PRESET)
            if action in MONITOR_ACTIONS:
                intent = old["intent"]
            rev = old["revision"] + 1
            receipt = dict(action=action, requestId=command["requestId"], revision=rev,
                           requestedAt=datetime.fromtimestamp(at / 1000, timezone.utc).isoformat())
            if action in ("period", "research"):
                receipt["periodEnd"] = command["periodEnd"]
            policy = dict(old, revision=rev, intent=intent, lastCommand=receipt)
            if action in MONITOR_ACTIONS:
                policy["factoryRevision"] = old.get("factoryRevision", old["revision"])
                if "paperWalletId" in command:
                    policy["paperWalletId"] = command["paperWalletId"]
                if action == "configure-monitor":
                    policy["monitorExecution"] = command["monitorExecution"]
                    if (policy.get("paperEntries", True) and command.get("paperWalletId")
                            and (policy.get("researchProfile") or {}).get("preset") == MSS_PRESET):
                        policy["mssPaperExecution"] = True
                else:
                    policy["monitorPaused"] = action == "pause-monitor"
                    if action == "resume-monitor":
                        policy["monitorResumeAfterMs"] = at
            else:
                policy.pop("factoryRevision", None)
            if action in ("research", "period", "reset"):
                for key in ("modelHash", "monitorExecution", "monitorPaused", "monitorResumeAfterMs", "mssPaperExecution"):
                    policy.pop(key, None)
            if action == "reset":
                policy.update(intent="pause", periodEnd=None, paperEntries=False,
                              resumeAfterMs=at, lastResetRevision=rev)
                policy.pop("researchProfile", None)
                policy.pop("paperWalletId", None)
            if intent == "start" and (old["intent"] != "start" or action == "period" or
                                      (action == "research" and (not same_research(old) or
                                       (not old.get("paperEntries", True) and command.get("paperEntries", True)) or
                                       (start_mss_paper and old.get("mssPaperExecution") is not True)))):
                policy["resumeAfterMs"] = at
            if action in ("period", "research"):
                policy["periodEnd"] = command["periodEnd"]
                policy["paperEntries"] = command.get("paperEntries", True)
                policy.pop("paperWalletId", None)
                if "paperWalletId" in command:
                    policy["paperWalletId"] = command["paperWalletId"]
            if action in ("period", "research", "reset"):
                policy.pop("whatIfSource", None)
            if action == "research":
                if "whatIfSource" in command:
                    policy["whatIfSource"] = command["whatIfSource"]
                policy["researchProfile"] = command["profile"]
                if "modelHash" in command:
                    policy["modelHash"] = command["modelHash"]
                if start_mss_paper:
                    policy["mssPaperExecution"] = True
            elif action == "period":
                policy.pop("researchProfile", None)
            accepted = project(policy)
            db.execute("INSERT INTO commands VALUES(?,?,?,?,?)",
                       (rev, command["requestId"], json.dumps(command), json.dumps(policy), json.dumps(accepted)))
            return 202, accepted


def monitor_admits(policy, bar_end):
    return not policy.get("monitorPaused", False) and bar_end > policy.get("monitorResumeAfterMs", 0)


def allows_entries(policy, bar_end, campaign_end, research_profile=None, *, already_admitted=False):
    return (policy.get("paperEntries", True) and policy["intent"] != "pause" and bar_end > policy["resumeAfterMs"] and
            (already_admitted or monitor_admits(policy, bar_end)) and
            (not policy["periodEnd"] or campaign_end == policy["periodEnd"]) and
            same_profile(policy.get("researchProfile"), research_profile))


def active_lock(path):
    try:
        with path.open("rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return False
            except BlockingIOError:
                return True
    except FileNotFoundError:
        return False


def read_json(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def atomic_json(path, value):
    import os
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp.open("w") as stream:
        json.dump(value, stream, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)
