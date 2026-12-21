"""Pace BingX private reads by operation, environment and verified UID."""

import fcntl
import os
import time
from contextlib import contextmanager
from pathlib import Path

from .venue_http import VenueAPIError, VenueError


class IncomeDeferred(VenueError):
    """An earlier quota response on this account is still in effect."""


@contextmanager
def _locked(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield lock


def _record(lock, timestamp):
    lock.seek(0)
    lock.write(str(timestamp))
    lock.truncate()
    lock.flush()


@contextmanager
def permission_read_slot(root, host, account_id):
    if root is None:
        yield
        return
    # BingX documents 2 requests/s per UID. Different API keys for the same UID
    # share this slot. Only the time of the last call is stored here.
    path = Path(root) / f".permissions-{host}-{account_id}.lock"
    with _locked(path) as lock:
        previous = lock.read(32).strip()
        if previous.isdecimal():
            elapsed = time.monotonic_ns() - int(previous)
            if 0 <= elapsed < 550_000_000:
                time.sleep((550_000_000 - elapsed) / 1_000_000_000)
        _record(lock, time.monotonic_ns())
        yield


@contextmanager
def income_read_slot(root, host, account_id):
    """Transfers and settlements share 5 GETs/s per UID. Leave one slot of headroom."""
    if root is None or not account_id:
        yield
        return
    path = Path(root) / f".income-{host}-{account_id}.lock"
    cooldown = 5_000_000_000
    with _locked(path) as lock:
        raw = lock.read(32).strip()
        now = time.monotonic_ns()
        # A negative timestamp marks a server refusal. Never sleep through a
        # cooldown inside the execution cycle, or trust a pre-reboot clock.
        if raw.startswith("-") and raw[1:].isdecimal() and 0 <= now - int(raw[1:]) < cooldown:
            raise IncomeDeferred("BingX income history waiting for quota.")
        if raw.isdecimal() and 0 <= now - int(raw) < 260_000_000:
            time.sleep((260_000_000 - (now - int(raw))) / 1_000_000_000)
        _record(lock, time.monotonic_ns())
    # Never hold the interprocess lock across an HTTP call.
    try:
        yield
    except VenueAPIError as exc:
        if exc.venue == "bingx" and exc.code == "100410":
            with _locked(path) as lock:
                _record(lock, -time.monotonic_ns())
        raise
