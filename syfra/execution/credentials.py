"""Read only a registered account's credential references on the execution host."""

import os
import re
import stat
from pathlib import Path

from .venue_http import VenueError


def credential_file():
    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config_home / "syfra" / "execution.env"


def private_contents(path, *, for_update=False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise VenueError("execution.env must be a private file owned by the syfra user (chmod 600).")
            if for_update and info.st_nlink != 1:
                raise VenueError("Cannot update a hard-linked syfra/execution.env file.")
            data = stream.read(65537)
            if len(data) > 65536:
                raise VenueError("execution.env exceeds 64 KiB.")
            data.decode("utf-8-sig")
            return data
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        raise VenueError("Cannot read the execution host's private syfra/execution.env file.") from None


def from_file(names):
    content = (private_contents(credential_file()) or b"").decode("utf-8-sig")
    selected = {}
    for line in content.splitlines():
        assignment = re.fullmatch(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*", line)
        if not assignment or assignment[1] not in names:
            continue
        value = assignment[2]
        if value.startswith(('"', "'")):
            if len(value) < 2 or value[-1] != value[0]:
                raise VenueError("Unclosed quote in the account credential in syfra/execution.env.")
            value = value[1:-1]
        selected[assignment[1]] = value
    return selected


def resolve_credentials(*names):
    if any(not isinstance(name, str) or not re.fullmatch("[A-Z_][A-Z0-9_]{0,127}", name) for name in names):
        raise VenueError("Invalid host credential reference")
    # Resolve the entire pair from a single snapshot so a stale key cannot be
    # combined with a rotated secret. Never source shell code or export file values.
    source = {name: os.environ[name] for name in names if name in os.environ}
    if source and len(source) != len(set(names)):
        raise VenueError(
            "Incomplete account credentials in the process environment. Set both references there or keep both only in syfra/execution.env."
        )
    if not source:
        source = from_file(names)
    for name in names:
        value = source.get(name)
        if not value or not value.isascii() or not value.isprintable() or len(value) > 512:
            raise VenueError(
                f"Missing or invalid credential {name}. Check the host environment or syfra/execution.env."
            )
    return tuple(source[name] for name in names)
