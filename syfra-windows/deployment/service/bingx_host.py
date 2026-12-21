"""BingX service binding. The shared executor remains the only order engine."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import time
from uuid import uuid4

from execution.store import ExecutionError, host_accounts, open_ledger, parse_host_accounts
from ops.control_state import active_lock, read_json
from research.account_runtime import base_root, isolated_path, PAPER
from research.admission import scope_key


def enabled(base):
    return read_json(base.parent/"installation.json").get("bingx") is True


def config_target(config):
    return dict(venue=config["venue"], environment=config["environment"], accountId=config["id"])


def registry(base):
    rows = host_accounts(base/"live/accounts.json")
    for key, config in rows.items():
        if (config["venue"] != "bingx" or not re.fullmatch("bx[0-9a-f]{24}", key)
                or not re.fullmatch("[0-9a-f]{64}", config.get("expected_uid_sha256", ""))):
            raise ExecutionError("Cadastro incompatível com o executor BingX do Windows.", 409)
    return rows


def target_for(root):
    root = root.resolve()
    base = base_root(root)
    if root == base:
        return PAPER
    if enabled(base):
        config = registry(base).get(root.name)
        if config and root == isolated_path(base, config_target(config)):
            return config_target(config)
    raise ValueError("Conta de campanha não registrada.")


def campaign_allowed(root, verb, obj):
    target = target_for(root)
    paper = target == PAPER
    if verb == "research":
        if obj.get("paperEntries", True) is not paper or not paper and obj.get("paperWalletId"):
            return False
        if not paper and os.environ.get("SYFRA_CAMPAIGN_SCOPE") != scope_key(target):
            return False
    return not (not paper and (verb == "period" or obj.get("paperWalletId")))


def service_status(root, live, venue=None):
    try:
        root, live = Path(root).resolve(), Path(live).resolve()
        if (venue is not None or root != Path(os.environ["SYFRA_STATE"]).resolve()
                or live != root/"live" or not enabled(root)):
            return "missing"
        state = read_json(root/"windows-status.json")
        if state.get("phase") != "on" or read_json(root/"syfra-power.json").get("phase") != "on":
            return "inactive"
        if (abs(time.time()-state["at"]) > 30 or not active_lock(root/"control-supervisor.lock")
                or not state["workers"].get("execution") or not active_lock(live/"worker.lock")):
            return "unknown"
        with closing(open_ledger(live, read_only=True)) as db:
            heartbeat = db.execute("SELECT heartbeat FROM meta WHERE id=1").fetchone()[0]
            if not heartbeat or abs(time.time()*1000-heartbeat) > 15000:
                return "unknown"
        return "active"
    except (OSError, ValueError, KeyError, TypeError):
        return "unknown"


def check_unit_scope(root, live, venue=None):
    if service_status(root, live, venue) != "active":
        raise ExecutionError("Executor BingX indisponível. Confira o controle geral e o Supervisor.",503)


def register(home, body, probe=None):
    from codex_session import dpapi
    from execution.bingx import BingX
    from ops.state_io import replace_snapshot
    import fcntl
    if (not isinstance(body, dict) or set(body) != {"environment","alias","apiKey","apiSecret"}
            or body["environment"] not in ("mainnet","vst")
            or not isinstance(body["alias"],str) or not 1 <= len(body["alias"].strip()) <= 64
            or not body["alias"].isprintable() or any(not isinstance(body[k],str) or
                not re.fullmatch(r"[!-~]{1,512}",body[k]) for k in ("apiKey","apiSecret"))):
        raise ExecutionError("Confira o ambiente, o apelido e as duas credenciais da BingX.")
    key, secret = body["apiKey"], body["apiSecret"]
    if key in body["alias"] or secret in body["alias"]:
        raise ExecutionError("Não use credenciais no apelido.")
    base, vault = home/"state", home/"broker"
    live = base/"live"
    with (vault/"register.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
        env = body["environment"]
        try:
            adapter = (probe or BingX)("bingx",env,key,secret,allow_writes=False)
            adapter.permission_state_dir = live
            uid = adapter.account([])["accountId"]
            if not re.fullmatch("[0-9a-f]{64}",uid):
                raise ValueError()
        except Exception:
            raise ExecutionError("A BingX não confirmou a conta. Confira o ambiente, as permissões e o IP do servidor.",409) from None
        rows = registry(base)
        alias = body["alias"].strip()
        existing = next((r for r in rows.values() if r["environment"] == env and
                         r["expected_uid_sha256"] == uid), None)
        if existing:
            raise ExecutionError("Conta já cadastrada neste ambiente. Nenhuma chave foi substituída.",409)
        if any(r["alias"].casefold()==alias.casefold() for r in rows.values()):
            raise ExecutionError("Escolha outro apelido para a conta.",409)
        with closing(open_ledger(live,read_only=True)) as db:
            if db.execute("SELECT 1 FROM accounts WHERE venue='bingx' AND env=? AND uid=?",(env,uid)).fetchone():
                raise ExecutionError("Conta existente no histórico. Reconcilie antes de cadastrar.",409)
        ident = "bx"+uuid4().hex[:24]
        prefix = "SYFRA_"+ident.upper()
        row = dict(id=ident,alias=alias,venue="bingx",environment=env,expected_uid_sha256=uid,
                   api_key_ref=prefix+"_KEY",secret_key_ref=prefix+"_SECRET")
        data = json.dumps([*rows.values(),row]).encode()
        parse_host_accounts(data)
        if not enabled(base) or read_json(base/"syfra-power.json").get("phase") != "on":
            raise ExecutionError("Controle geral desligado.",409)
        sealed = dpapi(json.dumps([ident,env,uid,key,secret]).encode(),protect=True)
        with (vault/(ident+".dpapi")).open("xb") as stream:
            stream.write(sealed)
            stream.flush()
            os.fsync(stream.fileno())
        pending = live/(ident+".tmp")
        try:
            with pending.open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            replace_snapshot(pending,live/"accounts.json")
        finally:
            pending.unlink(missing_ok=True)
        return {"accountId":ident}


def credentials(config):
    from codex_session import dpapi
    from execution.venue_http import VenueError
    try:
        home = Path(os.environ["SYFRA_HOME"])
        ident = config["id"]
        if not re.fullmatch("bx[0-9a-f]{24}",ident) or config["venue"] != "bingx":
            raise ValueError()
        secret = home/"broker"/(ident+".dpapi")
        if secret.resolve() != secret:
            raise ValueError()
        ref, env, uid, key, token = json.loads(dpapi(secret.read_bytes()))
        if (ref,env,uid) != (ident,config["environment"],config["expected_uid_sha256"]):
            raise ValueError()
        return key,token
    except Exception:
        raise VenueError("Credencial BingX ausente ou incompatível com esta conta.") from None
