"""Windows research credentials. No personal profiles or auth material in argv."""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from research.journal import ResearchError


def dpapi(raw, *, protect=False):
    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

    buf = ctypes.create_string_buffer(raw)
    source = Blob(len(raw), ctypes.cast(buf, ctypes.c_void_p))
    result = Blob()
    api = ctypes.windll.crypt32
    call = api.CryptProtectData if protect else api.CryptUnprotectData
    try:
        # CRYPTPROTECT_LOCAL_MACHINE on encryption, UI forbidden on both calls.
        if not call(ctypes.byref(source), None, None, None, None, 5 if protect else 1, ctypes.byref(result)):
            raise ResearchError("Falha de DPAPI na credencial do agente.", 503)
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(buf, 0, len(buf))
        if result.data:
            ctypes.memset(result.data, 0, result.size)
            ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(result.data))


def session_dir(home):
    marker = home/"config/codex.configured"
    if not marker.is_file():
        return None
    mode = marker.read_text(encoding="ascii").strip()
    if mode == "1":
        return None
    if not re.fullmatch("chatgpt-[0-9a-f]{32}", mode):
        raise ResearchError("Modo de autenticação inválido. Use Conectar Codex no servidor.", 503)
    folder = home/"codex-sessions"/mode
    if not folder.is_dir() or folder.resolve() != folder:
        raise ResearchError("Sessão indisponível. Use Conectar Codex no servidor.", 503)
    return folder


def valid_login(raw):
    try:
        obj = json.loads(raw)
        tokens = obj.get("tokens")
        return (obj.get("auth_mode", "chatgpt") == "chatgpt" and not obj.get("OPENAI_API_KEY") and
                all(isinstance(tokens.get(k), str) and tokens[k] for k in ("access_token", "refresh_token")))
    except (ValueError, AttributeError, TypeError):
        return False


def save_login(folder, raw):
    if not valid_login(raw):
        raise ResearchError("Login ChatGPT inválido. Use Conectar Codex no servidor.", 503)
    sealed = dpapi(raw, protect=True)
    temp = folder/"next.dpapi"
    with temp.open("wb") as stream:
        stream.write(sealed)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, folder/"session.dpapi")


def finish_profile(folder, original):
    # Keep a rotated refresh token even if the interpreter timed out.
    profile = folder/"active"
    if not profile.exists():
        return
    auth = profile/"codex/auth.json"
    try:
        if auth.is_file() and auth.resolve() == auth:
            current = auth.read_bytes()
            if current != original and valid_login(current):
                save_login(folder, current)
    finally:
        shutil.rmtree(profile)


@contextmanager
def exclusive(folder):
    with (folder/"session.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ResearchError("Já há uma pesquisa na sessão do Codex.", 409) from None
        yield


def recover_session(home):
    folder = session_dir(home)
    if folder is not None and (folder/"active").exists():
        with exclusive(folder):
            finish_profile(folder, None)


@contextmanager
def workspace(home, provider):
    folder = session_dir(home) if provider == "codex" else None
    if folder is None:
        key = home/"agents"/(provider+".dpapi")
        if not key.is_file():
            raise ResearchError("Configure a credencial do agente de pesquisa no servidor.",503)
        with tempfile.TemporaryDirectory(prefix="syfra-agent-") as tmp:
            field = "CODEX_API_KEY" if provider == "codex" else "ANTHROPIC_API_KEY"
            yield Path(tmp), {field: dpapi(key.read_bytes()).decode()}
        return

    with exclusive(folder):
        finish_profile(folder, None)
        raw = dpapi((folder/"session.dpapi").read_bytes())
        if not valid_login(raw):
            raise ResearchError("Refaça o login no atalho Conectar Codex.",503)
        profile = folder/"active"
        codex = profile/"codex"
        work = profile/"work"
        profile.mkdir()
        try:
            codex.mkdir()
            work.mkdir()
            (codex/"auth.json").write_bytes(raw)
            yield work, {"CODEX_HOME": str(codex)}
        finally:
            finish_profile(folder, raw)
