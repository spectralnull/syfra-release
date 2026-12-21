"""Local research interpreter preferences. Only non-secret selections belong in the journal."""

import ipaddress
import json
import os
import re
import shutil
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit


def defaults():
    return {"provider": "codex", "model": "", "mcpMode": "official", "mcpUrl": "", "mcpTools": []}


def custom_url(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 2048
            or any(c.isspace() or ord(c) < 32 or c in '\\"\'<>$`{}#' for c in value)):
        raise ValueError("Use a URL do MCP sem credenciais ou fragmento.")
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError:
        raise ValueError("Endereço do MCP inválido.") from None
    if not host or url.username is not None or url.password is not None or port == 0:
        raise ValueError("Use uma URL de MCP com um host válido e sem credenciais.")
    for key, _ in parse_qsl(url.query, keep_blank_values=True):
        if key.lower().replace("-", "_") in {"access_token", "token", "bearer", "api_key", "apikey", "key", "password", "secret", "authorization"}:
            raise ValueError("Configure a credencial do MCP no host e remova-a da URL.")
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
        if not all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                   for label in host.rstrip(".").split(".")):
            raise ValueError("Host do MCP inválido.") from None
    if url.scheme != "https" and not (url.scheme == "http" and loopback):
        raise ValueError("Use HTTPS para um MCP remoto ou HTTP em loopback para um MCP local.")
    return value


def validate_config(config):
    if not isinstance(config, dict) or set(config) != set(defaults()):
        raise ValueError("Informe o agente, o modelo e a configuração de MCP da pesquisa.")
    if config["provider"] not in ("codex", "claude"):
        raise ValueError("Selecione Codex ou Claude Code.")
    model = config["model"]
    if not isinstance(model, str) or (model and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/\[\]-]{0,127}", model)):
        raise ValueError("Informe um identificador de modelo válido ou deixe o campo vazio.")
    mode = config["mcpMode"]
    if mode not in ("official", "custom", "none"):
        raise ValueError("Selecione o MCP oficial, um personalizado ou nenhum MCP adicional.")
    url, tools = config["mcpUrl"], config["mcpTools"]
    if mode == "custom":
        custom_url(url)
        if (not isinstance(tools, list) or len(tools) > 64
                or any(not isinstance(t, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", t) for t in tools)
                or len(set(tools)) != len(tools)):
            raise ValueError("Use até 64 nomes de ferramentas distintos ou deixe a lista vazia.")
    elif url != "" or tools != []:
        raise ValueError("Endereço e ferramentas pertencem à opção de MCP personalizado.")
    return config


def request_config(row):
    raw = row["agent_config"] if "agent_config" in row.keys() else None
    return validate_config(json.loads(raw)) if raw is not None else defaults()


def saved_config(db):
    row = db.execute("SELECT config FROM research_settings WHERE id=1").fetchone()
    return validate_config(json.loads(row[0])) if row else defaults()


def auth_file(provider):
    if provider == "codex":
        return Path(os.environ.get("SYFRA_RESEARCH_CODEX_HOME") or Path.home() / ".codex") / "auth.json"
    return Path(os.environ.get("SYFRA_RESEARCH_CLAUDE_HOME") or Path.home() / ".claude") / ".credentials.json"


def host_availability():
    result = {}
    for provider in ("codex", "claude"):
        has_key = bool(os.environ.get(f"SYFRA_RESEARCH_{provider.upper()}_API_KEY"))
        has_oauth = provider == "claude" and bool(os.environ.get("SYFRA_RESEARCH_CLAUDE_OAUTH_TOKEN"))
        result[provider] = {
            "installed": shutil.which(provider) is not None,
            "authenticated": has_key or has_oauth or auth_file(provider).is_file(),
        }
    return result
