"""Checks requested explicitly in the Windows operator's Settings, using the installed runtime."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

HERE = Path(__file__).resolve().parent
LIMIT = 1024 * 1024
OFFICIAL_MCP = "https://algomakers.com/mcp"


class CheckError(Exception):
    """Only constant/operator-safe text may be included in the desktop response."""


def install_runtime():
    sys.path.insert(0, str(HERE))
    from windows_locks import install
    install()
    sys.path.insert(0, str(HERE.parent / "runtime" / "syfra"))


def secret(value, size):
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > size or not value.isprintable():
        raise CheckError("Preencha as credenciais para esta verificação.")
    return value


def license_check(action, body):
    from research.algomaker_license import _key, _panel_request, load_panel_license
    from research.journal import ResearchError
    try:
        from mm_engine import license_guard
        from mm_engine.painel.licenca import Licenca
    except ImportError:
        raise CheckError("Instale o AlgoMaker no venv Windows selecionado.") from None
    try:
        if action == "license-activate":
            key = _key(body)
            load_panel_license()
            _panel_request("activate", key, Licenca(), license_guard.premium_allowed)
            # Check native persistence from an independent process with the same interpreter.
            probe = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "license-status"],
                                   input=b"{}", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=True)
            if json.loads(probe.stdout).get("ok") is not True:
                raise CheckError("O AlgoMaker ainda não confirmou a ativação neste perfil Windows.")
            return "Licença ativada e confirmada pelo AlgoMaker neste perfil Windows."
        load_panel_license()
        state = _panel_request("status", None, Licenca(), license_guard.premium_allowed)
        if not state["active"]:
            raise CheckError("O AlgoMaker informa que a licença deste perfil Windows está inativa.")
        return "Licença ativa no AlgoMaker" + (f" · expira em {state['expiresAt'][:10]}." if state['expiresAt'] else ".")
    except ResearchError as exc:
        # The shared license adapter maps the vendor's free-form response to a fixed public message.
        raise CheckError(str(exc)) from None


def account_check(body):
    from execution.bingx import BingX, SERVER_TIME
    from execution.bybit import Bybit
    from execution.venue_http import HOSTS, VenueAPIError, VenueError
    venue, env = body.get("venue"), body.get("environment")
    if not isinstance(venue, str) or not isinstance(env, str) or (venue, env) not in HOSTS:
        raise CheckError("Bolsa ou ambiente inválido.")
    key, password = secret(body.get("apiKey"), 512), secret(body.get("apiSecret"), 512)
    try:
        if venue == "bybit":
            adapter = Bybit(venue, env, key, password, False)
            adapter._sync_clock()
            uid = adapter.call("GET", "user/query-api", {})["userID"]
        else:
            adapter = BingX(venue, env, key, password, False)
            adapter.call(SERVER_TIME, public=True)
            uid = adapter.call("account/v1/uid")["uid"]
        adapter.identity(uid)
    except VenueAPIError as exc:
        code = str(exc.code)
        reason = f" (código {code})" if re.fullmatch(r"[0-9-]{1,12}", code) else ""
        raise CheckError(f"A corretora recusou a consulta{reason}. Confira a chave, o ambiente e a permissão de leitura.") from None
    except (VenueError, KeyError, TypeError, OSError):
        raise CheckError("A corretora não confirmou a leitura da conta. Confira a conexão e tente novamente.") from None
    name = "Bybit" if venue == "bybit" else "BingX"
    return f"Leitura autenticada confirmada · {name} {env}."


class FixedEndpoint(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise CheckError("O MCP redirecionou a consulta. Configure a URL final do servidor.")


def rpc_result(message, ident):
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or type(message.get("id")) is not int or message["id"] != ident:
        return None
    if not isinstance(message.get("result"), dict) or "error" in message:
        raise CheckError("O servidor MCP recusou a consulta.")
    return message["result"]


def read_result(response, ident):
    media = response.headers.get_content_type()
    if media == "application/json":
        wire = response.read(LIMIT + 1)
        if len(wire) <= LIMIT:
            result = rpc_result(json.loads(wire), ident)
            if result is not None:
                return result
    if media == "text/event-stream":
        total = 0
        parts = []
        while total < LIMIT:
            line = response.readline(LIMIT - total + 1)
            total += len(line)
            if not line or total > LIMIT:
                break
            line = line.rstrip(b"\r\n")
            if line.startswith(b"data:"):
                parts.append(line[5:].lstrip(b" "))
            if not line and parts:
                result = rpc_result(json.loads(b"\n".join(parts)), ident)
                if result is not None:
                    return result
                parts.clear()
    raise CheckError("O MCP não retornou uma resposta compatível com HTTP Streamable.")


def mcp_check(body):
    from research.agent_settings import validate_config
    settings = validate_config({"provider": "codex", "model": "", "mcpMode": body.get("mcpMode"),
                                "mcpUrl": body.get("mcpUrl", ""), "mcpTools": body.get("mcpTools", [])})
    mode = settings["mcpMode"]
    if mode == "none":
        return "O perfil está configurado sem MCP adicional."
    url = OFFICIAL_MCP if mode == "official" else settings["mcpUrl"]
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if mode == "custom" and body.get("mcpToken"):
        headers["Authorization"] = "Bearer " + secret(body["mcpToken"], 8192)
    opener = build_opener(FixedEndpoint())
    versions = ("2025-11-25", "2025-06-18", "2025-03-26")

    def post(method, params=None, ident=None):
        packet = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            packet["params"] = params
        if ident is not None:
            packet["id"] = ident
        req = Request(url, json.dumps(packet).encode(), headers, method="POST")
        with opener.open(req, timeout=6) as response:
            if ident is None:
                return None
            result = read_result(response, ident)
            if method == "initialize" and response.headers.get("Mcp-Session-Id"):
                sid = response.headers["Mcp-Session-Id"]
                if not re.fullmatch(r"[!-~]{1,2048}", sid):
                    raise CheckError("O MCP retornou uma sessão inválida.")
                headers["Mcp-Session-Id"] = sid
            return result

    try:
        hello = post("initialize", {"protocolVersion": versions[0], "capabilities": {},
                                    "clientInfo": {"name": "syfra-windows", "version": "1"}}, 1)
        if hello.get("protocolVersion") not in versions or not isinstance(hello.get("capabilities", {}).get("tools"), dict):
            raise CheckError("O servidor não anunciou ferramentas MCP compatíveis.")
        headers["MCP-Protocol-Version"] = hello["protocolVersion"]
        post("notifications/initialized")
        missing = set(settings["mcpTools"])
        cursor = None
        for ident in range(2, 34):
            page = post("tools/list", {"cursor": cursor} if cursor else {}, ident)
            if not isinstance(page.get("tools"), list):
                raise CheckError("O MCP não retornou um catálogo de ferramentas válido.")
            names = {tool["name"] for tool in page["tools"] if isinstance(tool, dict) and isinstance(tool.get("name"), str)}
            missing.difference_update(names)
            if not missing:
                return "Conexão MCP confirmada e catálogo de ferramentas consultado."
            cursor = page.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                break
        raise CheckError("O MCP respondeu, mas as ferramentas selecionadas não foram todas encontradas.")
    except HTTPError as exc:
        raise CheckError(f"O MCP recusou a consulta (HTTP {exc.code}).") from None
    finally:
        if "Mcp-Session-Id" in headers:
            try:
                with opener.open(Request(url, headers=headers, method="DELETE"), timeout=2):
                    pass
            except Exception:
                pass


def run(action, body):
    if not isinstance(body, dict):
        raise CheckError("Dados de configuração inválidos.")
    if action in ("license-status", "license-activate"):
        return license_check(action, body)
    if action == "account-check":
        return account_check(body)
    if action == "mcp-check":
        return mcp_check(body)
    raise CheckError("Consulta desconhecida.")


def main(action):
    result = {"ok": False, "message": "A verificação não foi concluída. Confira o venv, a configuração e a conexão."}
    # Native extensions can write directly to fd 1. Only the sanitized envelope is returned to the UI.
    reply = os.dup(1)
    try:
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
            raw = sys.stdin.buffer.read(65537)
            if len(raw) > 65536:
                raise CheckError("Configuração grande demais.")
            install_runtime()
            message = run(action, json.loads(raw.decode("utf-8-sig")))
            result = {"ok": True, "message": message}
    except CheckError as exc:
        result["message"] = str(exc)
    except (ImportError, ModuleNotFoundError):
        result["message"] = "Dependência indisponível. Confira o venv Windows selecionado e a instalação do motor."
    except Exception:
        pass
    finally:
        with os.fdopen(reply, "wb") as stream:
            stream.write(json.dumps(result, ensure_ascii=True).encode("ascii") + b"\n")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) == 2 else "")
