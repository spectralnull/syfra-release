"""Read local deployment data without evaluating shell code or choosing a public default."""
import json
import os
from pathlib import Path
import re
import sys


def field(value, pattern):
    if not isinstance(value, str) or not re.fullmatch(pattern, value, flags=re.ASCII):
        raise ValueError
    return value


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def target(path, initial=False):
    if not path.is_file() or path.resolve() != path or path.stat().st_mode & 0o022:
        raise ValueError
    document = json.loads(path.read_bytes(), object_pairs_hook=unique)
    alias = field(os.getenv("SYFRA_WINDOWS_TARGET", document.get("default")), r"[a-zA-Z0-9][\w.-]*")
    config = document["targets"][alias]
    if not isinstance(config, dict):
        raise ValueError
    host = field(config["host"], r"[a-zA-Z0-9][a-zA-Z0-9.-]*")
    user = field(os.getenv("SYFRA_SSH_USER", config["user"]), r"[a-zA-Z0-9_][\w.-]*")
    key = os.path.expanduser(field(os.getenv("SYFRA_SSH_KEY", config["key"]), r"[^\x00-\x1f]+"))
    if not os.path.isabs(key) or not Path(key).is_file():
        raise ValueError
    mode = field(config["mode"], "standalone|shared")
    pools = config.get("pools", [])
    if not isinstance(pools, list) or bool(pools) != (mode == "shared"):
        raise ValueError
    required = ",".join(field(name, r"[a-zA-Z0-9_][\w.-]*") for name in pools)
    # Emit validated, single-line fields only. No generated commands or shell quoting.
    result = [alias, host, user, key, mode, required or "-"]
    if initial:
        if mode != "standalone" or user != config["user"]:
            raise ValueError
        result += [field(config[k], r"SHA256:[A-Za-z0-9+/]{43}") for k in ("clientFingerprint", "hostFingerprint")]
    return result


if __name__ == "__main__":
    try:
        print(*target(Path(__file__).resolve().parents[1]/".state/targets.json",
                      initial=sys.argv[1:] == ["--initial"]), sep="\n")
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        print("Confira .state/targets.json, SYFRA_WINDOWS_TARGET e a chave local. Consulte deployment/README.md.", file=sys.stderr)
        sys.exit(2)
