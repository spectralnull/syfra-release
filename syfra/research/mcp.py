"""Request-scoped MCP endpoint for research campaign selection."""

import hmac
import json
import secrets
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from .official_motor import OfficialMotor
from .omex_study import is_study
from .position_policy import selected as reversal_selected

NAME = "iniciar_pesquisa"
EXPLORE = "explorar_mineracao"
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")


def invoke(packet, schema, dispatch, explore=None):
    if not isinstance(packet, dict) or packet.get("jsonrpc") != "2.0":
        raise ValueError("Invalid JSON-RPC envelope")
    ident, method, params = packet.get("id"), packet.get("method"), packet.get("params", {})
    envelope = {"jsonrpc": "2.0", "id": ident}
    if not isinstance(params, dict):
        return {**envelope, "error": {"code": -32602, "message": "Invalid parameters"}}
    if "id" not in packet:
        return None
    if method == "initialize":
        version = params.get("protocolVersion")
        result = {
            "protocolVersion": version if version in VERSIONS else VERSIONS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "syfra-research", "version": "2"},
        }
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": NAME,
                    "description": "Prepara o perfil no AlgoMaker e inicia ou retoma o Factory, ou agenda um estudo histórico publicado no manifesto.",
                    "inputSchema": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["profile", "explicitFields"],
                        "properties": {
                            "profile": schema,
                            "executionClause": {
                                "type": "string",
                                "maxLength": 400,
                                "description": "Trecho literal do pedido onde o operador indica a conta de execução. Omita se apenas indicar a fonte do mercado ou a conta da topbar.",
                            },
                            "explicitFields": {
                                "type": "array",
                                "items": {"type": "string", "enum": list(schema["properties"])},
                            },
                        },
                    },
                }
            ]
        }
        if explore is not None:
            partial = {**schema, "required": []}
            result["tools"][0]["inputSchema"]["properties"]["profile"] = partial
            result["tools"].append({
                "name": EXPLORE,
                "description": "Consulta capacidades e valida um perfil sem iniciar campanha. grammar=true lê a gramática nativa.",
                "inputSchema": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "profile": partial,
                        "grammar": {"type": "boolean"},
                        "codes": {"type": "array", "items": {"type": "string"}, "maxItems": 32},
                    },
                },
            })
    elif method == "tools/call" and params.get("name") == EXPLORE and explore is not None:
        args = params.get("arguments", {})
        if not isinstance(args, dict) or args.keys() - {"profile", "grammar", "codes"}:
            return {**envelope, "error": {"code": -32602, "message": "Invalid research discovery arguments"}}
        try:
            data = explore(**args)
            if isinstance(data, dict) and (data.get("profile") or {}).get("exitPolicy"):
                from .destination import compact
                data = compact(data)
            if isinstance(data, dict) and (data.get("profile") or {}).get("backtestLeverage"):
                config = data["profile"]["backtestLeverage"]
                public = {k: config[k] for k in ("mode", "multiplier") if k in config}
                data = dict(data, profile=dict(data["profile"], backtestLeverage=public))
            if isinstance(data, dict) and (data.get("profile") or {}).get("stockUniverse"):
                selection = data["profile"]["stockUniverse"]
                summary = {k: selection[k] for k in ("assetClass", "source", "destination", "filter", "revision", "counts", "marketClass", "aliases") if k in selection}
                data = dict(data, profile=dict(data["profile"], stockUniverse=summary))
            if isinstance(data, dict) and "provenance" in (data.get("model") or {}):
                # Source paths belong to the local receipt, never to the interpreter.
                data = {**data, "model": {k: v for k, v in data["model"].items() if k != "provenance"}}
                data.pop("compatibleModels",None)
            result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}], "isError": False}
        except (TypeError, ValueError) as exc:
            result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
    elif method == "tools/call" and params.get("name") == NAME:
        args = params.get("arguments")
        if (
            not isinstance(args, dict)
            or set(args)
            not in ({"profile", "explicitFields"}, {"profile", "explicitFields", "executionClause"})
            or ("executionClause" in args and not isinstance(args["executionClause"], str))
        ):
            return {**envelope, "error": {"code": -32602, "message": "Expected profile and explicitFields"}}
        try:
            status = (
                dispatch(args["profile"], args["explicitFields"], args["executionClause"])
                if "executionClause" in args
                else dispatch(args["profile"], args["explicitFields"])
            )
            # The model needs only tool completion. Balances, registered account names and
            # binding fingerprints are kept on the host and surfaced locally to the operator.
            result_status = {k: status[k] for k in ("status", "receipt") if k in status}
            profile = status.get("profile") or {}
            preview = status["status"] == "clarification" and (
                reversal_selected(profile) or "whatIf" in profile or "exitPolicy" in profile
                or "backtestLeverage" in profile or "stockUniverse" in profile)
            if preview:
                live = (status.get("target") or {}).get("venue") in ("bingx", "bybit")
                result_status["awaitingResearchConfirmation" if live else "awaitingPaperConfirmation"] = True
            result = {
                "content": [{"type": "text", "text": json.dumps(result_status, ensure_ascii=False)}],
                "isError": status["status"] != "accepted" and not preview and not (
                    status["status"] == "interpreted" and is_study(status.get("profile"))),
            }
        except (KeyError, TypeError, ValueError) as exc:
            result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
    elif method == "ping":
        result = {}
    else:
        return {**envelope, "error": {"code": -32601, "message": "Unknown research method/tool"}}
    return {**envelope, "result": result}


@contextmanager
def endpoint(schema, dispatch, explore=None, *, require_motor=False):
    bearer = secrets.token_urlsafe(32)
    motor = OfficialMotor()

    def dispatch_from_session(*args):
        if require_motor and not motor.capabilities_read:
            raise ValueError("Consulte capacidades no MCP algomaker_motor e reenvie a chamada nesta sessão.")
        return dispatch(*args)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(5)
            super().setup()

        def log_message(self, *_):
            pass

        def do_GET(self):
            self.send_error(405)

        def do_POST(self):
            if self.path not in ("/mcp", "/algomaker-motor") or self.headers.get("Origin") or self.headers.get("Host") != address:
                return self.send_error(403)
            if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + bearer):
                return self.send_error(401)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 131072 or self.headers.get_content_type() != "application/json":
                    return self.send_error(400)
                self.connection.settimeout(5)
                packet = json.loads(self.rfile.read(size))
                if self.path == "/algomaker-motor":
                    result = motor.invoke(packet)
                else:
                    result = invoke(packet, schema, dispatch_from_session, explore)
            except (ValueError, OSError):
                return self.send_error(400)
            except Exception:  # noqa: BLE001 -- operator-side exceptions must not leak into model output
                return self.send_error(500, "Research tool unavailable")
            payload = json.dumps(result, ensure_ascii=False).encode() if result is not None else b""
            self.send_response(200 if result is not None else 202)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.daemon_threads = False  # Complete in-flight dispatches before releasing the request lock.
        address = "127.0.0.1:" + str(server.server_port)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield "http://" + address + "/mcp", bearer
        finally:
            server.shutdown()
            thread.join()
            server.server_close()
            motor.close()
