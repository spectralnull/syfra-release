"""Only locally registered adapters can opt a profile into a position policy."""
from dataclasses import dataclass
from importlib import import_module
import hashlib
from pathlib import Path

from native_contract import PRESET as NATIVE, SIGNAL_EXIT
from position_policy import REVERSAL, VERSION, PROTOCOL, ACCOUNTING

OCC_PRESET = "open_close_cross_ema_15m@1.0.0"


@dataclass(frozen=True)
class Producer:
    factory: str
    monitor: str
    history: str
    policies: tuple = ()
    defaults: dict | None = None
    signal: str = ''
    exit_modes: tuple = (REVERSAL,)


NATIVE_DEFAULTS = dict(preset=NATIVE, timeframe="15m", strategyParameters={}, exitMode=REVERSAL,
    backtestSizing="available_equity", drawdownComparison="lte", feeBps=5.5, slippageBps=2, maxPositions=1,
    paperExecution=dict(entryMode="market",exitMode="market",leverage=1,positionSizing="margin_per_slot",maxSpreadBps=15))

PRODUCERS = {NATIVE: Producer("factory.native_research","native_market","native_history",(VERSION,),
                               NATIVE_DEFAULTS,"AlgoMaker.evaluate",(REVERSAL,SIGNAL_EXIT)),
             OCC_PRESET: Producer("factory.occ_research", "occ_market", "occ_history", (VERSION,))}


def supports(preset):
    return isinstance(preset, str) and preset in PRODUCERS and VERSION in PRODUCERS[preset].policies


def selected(profile):
    return bool(profile and supports(profile.get("preset")) and
                profile.get("exitMode") in PRODUCERS[profile["preset"]].exit_modes)


def factory(preset):
    if not supports(preset):
        raise ValueError("unregistered_position_producer")
    return import_module(PRODUCERS[preset].factory)


# Pin the loaded worker at process start, not the files that happen to be on disk after an update.
_ROOT = Path(__file__).resolve().parent
_LOADED = {path: hashlib.sha256((_ROOT / path).read_bytes()).hexdigest() for path in (
    "position_policy.py", "position_size.py", "position_producers.py", "research_profile.py",
    "monitor/stop_and_reverse.py", "monitor/paper.py", "monitor/paper_orders.py")}


def verified(profile):
    proof = profile.get("model", {}).get("provenance", {})
    loaded = _LOADED
    from roi_compat import before_destination
    earlier = before_destination(loaded)
    if earlier and all(proof.get("sources",{}).get(k)==v for k,v in earlier.items()):
        loaded = earlier
    if "exitPolicy" not in (profile.get("research_profile") or {}):
        from roi_compat import previous_sources
        prior_roi = previous_sources(loaded)
        if prior_roi and all(proof.get("sources",{}).get(k)==v for k,v in prior_roi.items()):
            loaded = prior_roi
    if "whatIf" not in (profile.get("research_profile") or {}):
        from whatif_compat import prior
        previous = prior(loaded)
        if previous and all(proof.get("sources",{}).get(k)==v for k,v in previous.items()):
            loaded = previous
    if profile.get("rule_version")==OCC_PRESET and "whatIf" not in (profile.get("research_profile") or {}):
        from composition_compat import compatible_sources
        for prior in compatible_sources(_LOADED,"mining" in (profile.get("research_profile") or {})):
            if all(proof.get("sources",{}).get(k)==v for k,v in prior.items()):
                loaded = prior
    return (profile.get("position_policy") == proof.get("positionPolicy") == VERSION
            and proof.get("accounting") == ACCOUNTING and proof.get("backtestLeverage") == 1
            and all(proof.get("sources", {}).get(name) == digest for name, digest in loaded.items()))


def approved(row, profile):
    if not selected(profile) or row.get("exit_mode") != profile["exitMode"] or row.get("preset") != profile["preset"]:
        return False
    if row.get("position_policy") != VERSION:
        return False
    return import_module(PRODUCERS[profile["preset"]].monitor).matches_approval(row, profile)


def history(feed, spec):
    preset = spec["preset"]
    if not selected(dict(preset=preset,exitMode=spec.get("exit_mode"))):
        raise ValueError("unregistered_position_producer")
    return getattr(feed, PRODUCERS[preset].history)


def catalog():
    return {REVERSAL: dict(version=VERSION, protocol=PROTOCOL, accounting=ACCOUNTING,
                           strategies=sorted(p for p in PRODUCERS if supports(p)),
                           destinations=["paper"], reenter=True, requiresFlat=True,
                           entryMode="market", exitMode="market",
                           backtestLeverage=1, maintenanceMargin=False, liquidation=False),
            SIGNAL_EXIT: dict(version=VERSION, protocol=PROTOCOL, accounting=ACCOUNTING,
                              strategies=sorted(k for k,v in PRODUCERS.items() if SIGNAL_EXIT in v.exit_modes),
                              destinations=["paper"], reenter=False, requiresFlat=True, entryMode="market",
                              exitMode="market", backtestLeverage=1, maintenanceMargin=False, liquidation=False),
            "opposite_signal": dict(reenter=False, strategies=[], destinations=[])}
