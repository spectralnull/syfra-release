"""Drive the installed Windows CLI with a disposable, loopback-only Responses fixture."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
from unittest.mock import patch

import agent
from research import interpreter


def run_cli(mode, manifest, row, url, token, profile):
    if mode not in ("codex", "host"):
        raise ValueError("Unknown Codex probe")
    commands = [
        ("algomaker_motor", "capacidades", {"grupo": "generator"}),
        ("syfra", "explorar_mineracao", {"profile": profile}),
        ("syfra", "iniciar_pesquisa", {"profile": profile, "explicitFields": list(profile)}),
    ]
    received = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if self.path != "/v1/responses":
                self.send_error(404)
                return
            request = json.loads(self.rfile.read(int(self.headers["content-length"])))
            for item in request["input"]:
                if item["type"] in ("function_call_output", "custom_tool_call_output"):
                    received[item["call_id"]] = str(item["output"])
            step = len(received)
            if step < len(commands):
                namespace, name, args = commands[step]
                ident = "call_" + str(step)
                if mode == "host":
                    code = f"text(await tools.mcp__{namespace}__{name}({json.dumps(args)}));"
                    tool = dict(type="custom_tool_call", name="exec", input=code,
                                id=f"ctc_{step}", call_id=ident, status="completed")
                else:
                    tool = dict(type="function_call", namespace="mcp__" + namespace, name=name,
                                arguments=json.dumps(args), id=f"fc_{step}", call_id=ident, status="completed")
            else:
                answer = json.dumps({"outcome": "tool_called", "message": ""})
                tool = dict(id="msg_1", type="message", role="assistant", status="completed",
                            content=[dict(type="output_text", text=answer, annotations=[])])
            response = dict(id=f"resp_{step}", object="response", created_at=1730000000, model="gpt-5.4",
                            status="completed", output=[tool], usage=dict(input_tokens=10, output_tokens=10, total_tokens=20))
            events = [
                dict(type="response.created", response=dict(response, status="in_progress", output=[])),
                dict(type="response.output_item.done", output_index=0, item=tool),
                dict(type="response.completed", response=response),
            ]
            wire = "".join("event: " + e["type"] + "\ndata: " + json.dumps(dict(e, sequence_number=i)) +
                           "\n\n" for i, e in enumerate(events)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(wire)))
            self.end_headers()
            self.wfile.write(wire)

    @contextmanager
    def isolated_workspace(*_):
        with tempfile.TemporaryDirectory(prefix="syfra-cli-") as temp:
            home, work = Path(temp)/"codex", Path(temp)/"work"
            home.mkdir()
            work.mkdir()
            yield work, {"CODEX_HOME": str(home)}

    original = interpreter.codex_command
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        base = f"http://127.0.0.1:{server.server_port}/v1"

        def offline_command(*args):
            command = original(*args)
            if mode == "host":
                command[command.index("code_mode") - 1] = "--enable"
            options = [
                'model_provider="fixture"', 'model_providers.fixture.name="Fixture"',
                f'model_providers.fixture.base_url="{base}"', 'model_providers.fixture.wire_api="responses"',
                'model_providers.fixture.request_max_retries=0', 'model_providers.fixture.stream_max_retries=0',
                'analytics.enabled=false',
            ]
            return [arg for option in options for arg in ("-c", option)] + command

        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with patch.object(agent, "workspace", isolated_workspace), patch.object(interpreter, "codex_command", offline_command):
                result = agent.interpret_with(dict(provider="codex", model="gpt-5.4", mcpMode="none"),
                                              manifest, row, url, token)
        finally:
            server.shutdown()
    for i, marker in enumerate(("ok", "factoryCpuCores", "awaitingResearchConfirmation")):
        output = received.get(f"call_{i}", "")
        if marker not in output:
            raise AssertionError(f"Missing {marker} in {mode} step {i + 1}")
        if mode == "host" and "Script completed" not in output:
            raise AssertionError(f"Host did not complete step {i + 1}")
    print(f"PASS: Codex {mode}, motor, compilation, confirmation via mock model")
    return result
