"""Verify a Bybit account without dispatching orders, then publish its host registration."""

import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from codecs import BOM_UTF8
from contextlib import closing, contextmanager
from pathlib import Path

from .allocation import margin_account
from .bybit import Bybit
from .credentials import credential_file, private_contents
from .engine import account_for, save_snapshot, verify_account
from .store import ExecutionError, dispatch_lock, now_ms, open_ledger, parse_host_accounts, registration, transaction
from .venue_http import VenueAPIError


def owner_controls(path, info):
    # Linux desktops often create group-writable files inside a 0700 state or
    # XDG config directory. Only the owner can traverse to those files.
    if info.st_uid != os.getuid() or info.st_mode & 0o002:
        return False
    if not info.st_mode & 0o022:
        return True
    for parent in path.resolve().parents:
        parent_info = parent.lstat()
        if (stat.S_ISDIR(parent_info.st_mode) and parent_info.st_uid == os.getuid()
                and not parent_info.st_mode & 0o077):
            return True
    return False


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or not owner_controls(path, info):
        raise ExecutionError("A configuração precisa de um diretório local pertencente ao usuário do syfra.", 409)


@contextmanager
def credential_lock(directory):
    private_directory(directory)
    fd = os.open(directory / ".account-registration.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise ExecutionError("Arquivo de bloqueio das credenciais inválido.", 409)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield


def registry_contents(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not owner_controls(path, info):
                raise ExecutionError("O cadastro de contas precisa de um arquivo seguro pertencente ao usuário.", 409)
            return f.read()
    except FileNotFoundError:
        return None


def replace_file(path, contents):
    if contents is None:
        path.unlink(missing_ok=True)
    else:
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".syfra-account-")
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(contents)
                output.flush()
                os.fsync(fd)
            os.replace(temp, path)
        finally:
            Path(temp).unlink(missing_ok=True)
    directory = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def load_registries(root):
    shared, bybit = (root / name for name in ("accounts.json", "accounts-bybit.json"))
    sources = {p: registry_contents(p) for p in (shared, bybit)}
    groups = {p: parse_host_accounts(raw or b"[]") for p, raw in sources.items()}
    if (groups[shared].keys() & groups[bybit].keys() or
            any(c["venue"] != "bybit" for c in groups[bybit].values())):
        raise ExecutionError("Conflicting execution account registries.", 409)
    return sources, groups


def bybit_registry(root, ident, sources, groups):
    common = root / "accounts.json"
    separate = root / "accounts-bybit.json"
    # Existing installations without a dedicated service keep using their registered worker.
    return common if ident in groups[common] or sources[separate] is None else separate


def selected_account(accounts, env):
    registered = [a for a in accounts.values() if a["venue"] == "bybit"]
    if len(registered) > 1 or (registered and registered[0]["environment"] != env):
        raise ExecutionError("Já existe um cadastro Bybit em outro ambiente ou há várias contas Bybit no host.", 409)
    if registered:
        account = registered[0]
        refs = {account["api_key_ref"], account["secret_key_ref"]}
        if len(refs) != 2 or refs.intersection(other_credential_refs(accounts, account["id"])):
            raise ExecutionError("As referências de credenciais da Bybit precisam ser exclusivas da conta.", 409)
        return account
    ident = "bybit-" + env
    if ident in accounts:
        raise ExecutionError("O identificador do cadastro Bybit já está em uso.", 409)
    return {"id": ident, "venue": "bybit", "environment": env, "alias": "Bybit " + env.title()}


def observed_identity(db, account):
    row = account_for(db, account["id"])
    if row and (row["mode"] != "observe" or row["venue"] != "bybit" or row["env"] != account["environment"]):
        raise ExecutionError("Este cadastro só pode ser configurado na conta Bybit original em observação.", 409)
    if db.execute("""SELECT 1 FROM accounts WHERE venue='bybit' AND id<>?
                     AND mode IN ('live','draining')""", (account["id"],)).fetchone():
        raise ExecutionError("Outra conta Bybit ainda está gerenciando a execução.", 409)
    return row["uid"] if row else None


def other_credential_refs(accounts, ident):
    return {value for a in accounts.values() if a["id"] != ident for key, value in a.items()
            if key in ("api_key_ref", "secret_key_ref", "source_key_ref", "sourceKeyRef") and isinstance(value, str)}


def without_assignments(content, names):
    start = BOM_UTF8 if content.startswith(BOM_UTF8) else b""
    kept = []
    for line in content[len(start):].splitlines(keepends=True):
        assignment = re.match(rb"\s*(?:export\s+)?([A-Z0-9_]+)\s*=", line)
        if not assignment or assignment[1].decode("ascii") not in names:
            kept.append(line)
    return start + b"".join(kept)


def configure_bybit(root, payload, *, adapter=Bybit, clock=now_ms):
    if not isinstance(payload, dict) or set(payload) != {"environment", "apiKey", "apiSecret"}:
        raise ExecutionError("Informe o ambiente e o par de chaves HMAC da Bybit.")
    env, key, secret = (payload[k] for k in ("environment", "apiKey", "apiSecret"))
    # HMAC tokens must fit a single literal assignment in execution.env.
    if env not in ("mainnet", "testnet") or not all(isinstance(s, str) and 0 < len(s) <= 512
            and s.isascii() and s.isprintable() and s == s.strip() and "'" not in s for s in (key, secret)):
        raise ExecutionError("Ambiente ou formato de chave HMAC da Bybit inválido.")

    if (root / ".bybit-handoff.json").exists():
        raise ExecutionError("Aguarde a transferência do executor Bybit.", 409)
    sources, groups = load_registries(root)
    accounts = {k: v for group in groups.values() for k, v in group.items()}
    original = selected_account(accounts, env)
    ident = original["id"]
    path = bybit_registry(root, ident, sources, groups)
    with closing(open_ledger(root, read_only=True)) as db:
        uid = observed_identity(db, original)
        pinned = original.get("expected_uid_sha256") or original.get("expectedUidSha256")
        venue = adapter("bybit", env, key, secret, allow_writes=False, expected_uid=pinned)
        try:
            snapshot = margin_account(db, ident, venue)
        except VenueAPIError as exc:
            code = str(exc.code)
            status = 429 if code in ("10006", "429") else 503 if code in ("10000", "10016") else 422
            raise ExecutionError(str(exc), status) from None
        verify_account({"uid": uid}, snapshot)
        if pinned and snapshot["accountId"] != pinned:
            raise ExecutionError("As chaves pertencem a outra conta Bybit.", 409)
    at = clock()
    # Use fresh references when rotating. A running service may have inherited
    # an earlier key from its environment, which takes precedence over the file.
    scope = hashlib.sha256(f"{root.resolve()}:{ident}".encode()).hexdigest()[:16].upper()
    generation = hashlib.sha256(json.dumps([key, secret]).encode()).hexdigest()[:24].upper()
    prefix = f"SYFRA_BYBIT_{scope}_"
    names = [f"{prefix}{generation}_{suffix}" for suffix in ("KEY", "SECRET")]
    if any(name in os.environ for name in names) and any(os.environ.get(n) != v for n, v in zip(names, (key, secret))):
        raise ExecutionError("Conflito com as credenciais exportadas no ambiente do executor.", 409)
    updated = dict(original, api_key_ref=names[0], secret_key_ref=names[1], expected_uid_sha256=snapshot["accountId"])
    private_directory(root)
    envfile = credential_file()
    with credential_lock(envfile.parent), closing(open_ledger(root)) as db, dispatch_lock(db, ident):
        sources, groups = load_registries(root)
        current_source = sources[path]
        current = {k: v for group in groups.values() for k, v in group.items()}
        if ((root / ".bybit-handoff.json").exists() or selected_account(current, env) != original
                or path != bybit_registry(root, ident, sources, groups)):
            raise ExecutionError("O cadastro Bybit mudou durante a consulta. Atualize e tente novamente.", 409)
        other_refs = other_credential_refs(current, ident)
        if other_refs.intersection(names):
            raise ExecutionError("As credenciais de destino estão em uso por outra conta.", 409)
        groups[path][ident] = updated
        next_registry = (json.dumps(list(groups[path].values()), ensure_ascii=False, indent=2) + "\n").encode()
        parse_host_accounts(next_registry)
        old_env = private_contents(envfile, for_update=True)
        body = without_assignments(old_env or b"", names)
        if body and not body.endswith(b"\n"):
            body += b"\n"
        body += "".join(f"{n}='{v}'\n" for n, v in zip(names, (key, secret))).encode()
        if len(body) > 65536:
            raise ExecutionError("execution.env excederia o limite de 64 KiB.", 409)

        # Include staged pairs left by a process that died before publishing
        # its registry. Only this state directory and account use this prefix.
        old_names = re.findall(r"(?m)^\s*(?:export\s+)?(" + prefix + r"[A-F0-9]{24}_(?:KEY|SECRET))\s*=",
                               (old_env or b"").decode("utf-8-sig"))
        obsolete = set(old_names)
        obsolete -= other_refs.union(names)
        final_env = without_assignments(body, obsolete)

        # Publish the verified pair first, keeping previous references usable
        # until the registry switches. The ledger commit is the final step.
        env_changed = registry_changed = False
        try:
            with transaction(db):
                verify_account({"uid": observed_identity(db, original)}, snapshot)
                duplicate = db.execute("SELECT id FROM accounts WHERE venue='bybit' AND env=? AND uid=? AND id<>?",
                                       (env, snapshot["accountId"], ident)).fetchone()
                if duplicate:
                    raise ExecutionError("Esta conta Bybit já possui outro identificador no histórico.", 409)
                registration(db, updated)
                db.execute("UPDATE accounts SET uid=?,error=NULL WHERE id=?", (snapshot["accountId"], ident))
                save_snapshot(db, ident, dict(snapshot, positionSnapshotMs=at), at)
                db.execute("UPDATE meta SET revision=revision+1 WHERE id=1")
                if (any(registry_contents(p) != source for p, source in sources.items())
                        or private_contents(envfile, for_update=True) != old_env):
                    raise ExecutionError("Os arquivos de configuração mudaram. Atualize e tente novamente.", 409)
                if old_env != body:
                    env_changed = True
                    replace_file(envfile, body)
                if current_source != next_registry:
                    registry_changed = True
                    replace_file(path, next_registry)
                if final_env != body:
                    replace_file(envfile, final_env)
        except BaseException:
            if final_env != body and private_contents(envfile, for_update=True) == final_env:
                replace_file(envfile, body)
            if registry_changed and registry_contents(path) == next_registry:
                replace_file(path, current_source)
            if env_changed and private_contents(envfile, for_update=True) == body:
                replace_file(envfile, old_env)
            raise
    return {"accountId": ident, "venue": "bybit", "environment": env, "connected": True}
