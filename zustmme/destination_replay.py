"""Content-addressed destination references. This module has no account or transport access."""
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal as D
from hashlib import sha256
from functools import lru_cache
import gzip
import json
from pathlib import Path
import re

import exit_policy

PREFIX = "bingx-read-v1/"
SIDES = ("long", "short")
CAPABILITY = dict(version="destination-replay@1", venue="bingx", equity="isolated-linear",
                  source=sha256(Path(__file__).read_bytes() +
                                (Path(__file__).parent / "factory/execution_replay.py").read_bytes()).hexdigest())


def directory(root):
    return Path(root) / "research" / "distance"


def pointer(policy):
    refs = (policy or {}).get("history", {}).get("references", {})
    sources = {r["source"] for r in refs.values()}
    if not any(s.startswith(PREFIX) for s in sources):
        return None
    if len(sources) != 1:
        raise ValueError("Mixed reference sources")
    source = sources.pop()
    if not re.fullmatch(PREFIX + r"[0-9a-f]{32}/[0-9a-f]{64}", source):
        raise ValueError("Invalid snapshot reference")
    _, ident, digest = source.split("/")
    return dict(id=ident, sha256=digest)


def references(snapshot):
    if snapshot["errors"] or not snapshot["contracts"] or snapshot["engine"] != CAPABILITY:
        raise ValueError("Incomplete or incompatible leverage snapshot")
    source = PREFIX + snapshot["id"] + "/" + exit_policy.revision(snapshot)
    refs = {}
    for symbol, row in snapshot["contracts"].items():
        for side in SIDES:
            n = row["leverage"].get(side)
            if type(n) is not int or n < 1 or not row["version"]:
                raise ValueError("Missing leverage for " + symbol + ":" + side)
            refs[symbol + ":" + side] = dict(source=source, version=row["version"],
                observedMs=row["observedMs"], leverage=n)
    return refs


def load_snapshot(root, ref):
    digest = ref["sha256"]
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Invalid leverage digest")
    path = directory(root) / (digest + ".json")
    if path.is_symlink() or path.stat().st_size > 4_000_000:
        raise ValueError("Invalid snapshot")
    value = json.loads(path.read_bytes())
    if value["id"] != ref["id"] or exit_policy.revision(value) != digest:
        raise ValueError("Snapshot changed")
    return value


def frozen(root, profile, period=None):
    policy = (profile or {}).get("exitPolicy")
    ref = pointer(policy)
    if not ref:
        return None
    snapshot = load_snapshot(root, ref)
    if (references(snapshot) != policy["history"]["references"]
            or (period and snapshot["period"] != period)
            or (profile.get("runId") and snapshot["request"] != profile["runId"])
            or snapshot["expected"] != len(snapshot["contracts"])
            or profile.get("backtestSizing") != "available_equity"
            or profile.get("preset") != snapshot["preset"]
            or profile.get(snapshot["exitField"]) != snapshot["exitChoice"]
            or profile["maxPositions"] != snapshot["slots"]
            or profile["entryWindowSeconds"] != snapshot["window"]
            or profile["oosDays"] != snapshot["days"]):
        raise ValueError("Destination reference differs from the frozen profile")
    return snapshot


def compact(packet):
    profile = packet["profile"]
    rule = profile.get("exitPolicy")
    ref = pointer(rule)
    if not ref:
        return packet
    return dict(packet, destinationReference=ref, profile=dict(profile, exitPolicy=dict(
        rule, history=dict(mode="destination_distance"))))


def expand(root, packet):
    if not isinstance(packet, dict) or "destinationReference" not in packet:
        return packet
    ref = packet.pop("destinationReference")
    snapshot = load_snapshot(root, ref)
    profile = packet["profile"]
    history = profile["exitPolicy"]["history"]
    if history != {"mode": "destination_distance"}:
        raise ValueError("Conflicting destination distance")
    history["references"] = references(snapshot)
    frozen(root, profile, packet["periodEnd"])
    return packet


def interval(snapshot):
    end = datetime.combine(date.fromisoformat(snapshot["period"]), datetime.min.time(), timezone.utc)
    return (int((end-timedelta(days=snapshot["days"])).timestamp()*1000), int(end.timestamp()*1000))


def market_dir(root, snapshot):
    if snapshot["environment"] not in ("vst", "mainnet"):
        raise ValueError("Unknown environment")
    interval(snapshot)
    return Path(root) / "research" / "bingx-replay" / snapshot["environment"] / snapshot["period"]


def file_hash(path):
    digest = sha256()
    if path.is_symlink():
        raise ValueError("Invalid replay file")
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024*1024), b""):
            digest.update(block)
    return digest.hexdigest()


def check_market(root, snapshot, *, verify_files=True):
    """Only explicit, immutable BingX tapes can supply the destination leg."""
    folder = market_dir(root, snapshot)
    path = folder / "manifest.json"
    if path.is_symlink() or path.stat().st_size > 4_000_000:
        raise ValueError("Invalid market manifest")
    doc = json.loads(path.read_bytes())
    start, end = interval(snapshot)
    if (doc["version"] != "bingx-execution@1" or doc["environment"] != snapshot["environment"]
            or doc["venue"] != "bingx" or doc["marginMode"] != "isolated"
            or (doc["startMs"], doc["endMs"]) != (start, end)
            or not doc["source"] or doc["binding"] != snapshot["binding"]
            or doc.get("complete") is not True):
        raise ValueError("Incompatible replay market or coverage")
    digest = exit_policy.revision(doc)
    if snapshot.get("marketHash", digest) != digest:
        raise ValueError("Market tape changed after preview")
    for symbol, pair in snapshot["contracts"].items():
        item = doc["symbols"][symbol]
        if (item["version"] != pair["version"] or item["symbol"] != pair["symbol"]
                or item["fundingComplete"] is not True or item["bookComplete"] is not True
                or item["lastComplete"] is not True or item["markComplete"] is not True
                or type(item.get("maxGapMs")) is not int or not 0 < item["maxGapMs"] <= 60_000
                or not isinstance(item.get("fundingTimes"), list) or not item["fundingTimes"]
                or any(type(t) is not int or not start <= t < end for t in item["fundingTimes"])
                or not re.fullmatch("[A-Z0-9_-]+USDT", symbol)
                or not re.fullmatch("[a-f0-9]{64}", item["sha256"])):
            raise ValueError("Incomplete replay for " + symbol)
        if verify_files and file_hash(folder / (symbol + ".jsonl.gz")) != item["sha256"]:
            raise ValueError("Inconsistent replay checksum for " + symbol)
    return doc


def check_universe(snapshot, symbols):
    if snapshot:
        missing = set(symbols) - set(snapshot["contracts"]) - set(snapshot["excluded"])
        if missing:
            raise ValueError("Bybit contracts outside frozen coverage: " + ", ".join(sorted(missing)[:3]))


def certified(summary, profile, rows):
    return bool(summary and summary.get("engine") == CAPABILITY and summary.get("status") == "verified"
                and not summary.get("gaps") and summary.get("portfolio", {}).get("trades", 0) > 0
                and summary.get("portfolio", {}).get("openPositions") == 0
                and re.fullmatch("[0-9a-f]{64}", summary.get("evidenceHash", ""))
                and summary.get("reference") == pointer(profile["exitPolicy"])
                and summary.get("profileHash") == exit_policy.revision(profile)
                and summary.get("approvedHash") == exit_policy.revision(sorted(x["strategy_id"] for x in rows))
                and rows)



@lru_cache(maxsize=8)
def _evidence(path, revision):
    with gzip.open(path, "rt", encoding="utf8") as stream:
        data = json.load(stream)
    campaign = data.pop("campaign")
    return campaign, data["status"], exit_policy.revision(data), data["portfolio"]


def verify_evidence(root, report):
    """Revalidate an archived replay on first use and after replacement or restart."""
    name = report["campaign_id"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}", name):
        return False
    path = Path(root) / "campaigns" / name / "execution-replay.json.gz"
    if path.resolve() != path.absolute():
        return False
    stat = path.stat()
    summary = report["destinationReplay"]
    return _evidence(path, (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)) == (
        name, "verified", summary["evidenceHash"], summary["portfolio"])
