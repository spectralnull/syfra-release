"""Pure, one-position transitions. No clocks, I/O, producers or order side effects."""
from dataclasses import dataclass
from typing import Literal

REVERSAL = "stop_and_reverse"
VERSION = REVERSAL + "@1.1.0"
PROTOCOL = 2
ACCOUNTING = "stop_and_reverse@1.0.0"


@dataclass(frozen=True)
class Event:
    source_id: str
    version: str
    instrument: str
    period_ms: int
    side: str
    close_ms: int
    available_ms: int
    received_ms: int

    def __post_init__(self):
        if (not all(isinstance(x, str) and x for x in (self.instrument, self.source_id, self.version))
                or self.side not in ("long", "short")
                or any(type(t) is not int for t in (self.period_ms, self.close_ms, self.available_ms, self.received_ms))
                or self.period_ms <= 0 or not 0 <= self.close_ms <= self.available_ms <= self.received_ms):
            raise ValueError("invalid_confirmed_event")


@dataclass(frozen=True)
class Decision:
    action: Literal["hold", "close", "open", "wait", "reject"]
    reason: str


def target(signal, actual):
    """Resolve predicates against the position at execution. Exit rules can only reduce."""
    if not isinstance(signal,list):
        return signal
    if actual == "flat":
        for direction, side in ((1,"long"),(-1,"short")):
            if "entry_"+side in signal and "exit_"+side not in signal:
                return direction
    elif "exit_"+actual in signal:
        return -1 if actual=="long" else 1
    return 0


def decide(event, actual, *, own=True, origin_matches=True, requires_close=False,
           closed=False, opened=False, pending=False, blocked=None, status="no_signal"):
    """Call again on reconciled state after each leg. Only an open consumes admission."""
    if event is None:
        return Decision("wait" if pending else "hold", "reconcile_pending" if pending else status)
    if not isinstance(event, Event):
        raise TypeError("confirmed event required")
    if opened:
        return Decision("hold", "already_opened")
    if actual not in ("long", "short", "flat") or pending:
        return Decision("wait", "partial_or_uncertain_close")
    if actual != "flat":
        if not own:
            return Decision("reject", "other_position")
        if not origin_matches or closed:
            return Decision("reject", "position_changed")
        if actual == event.side:
            return Decision("hold", "same_side")
        return Decision("close", "opposite_signal")
    if requires_close and not closed:
        return Decision("reject", "missing_close_confirmation")
    if blocked:
        return Decision("reject", blocked)
    return Decision("open", "admit")
