"""Streamable HTTP to stdio transport for the installed, request-scoped AlgoMaker MCP."""
import json
import os
import selectors
import signal
import subprocess
import threading
import time
from pathlib import Path


RESEARCH_READS = frozenset(("capacidades", "chip", "destinos_listar"))


class OfficialMotor:
    def __init__(self, executable=None):
        python = Path(os.environ.get("ALGOMAKER_PYTHON") or
                      Path.home() / ".local/share/algomaker/motor/0.0.219/tools/mm-engine/bin/python")
        self.executable = executable or python.with_name("mm-engine")
        self.process = None
        self.lock = threading.Lock()
        self.buffer = b""
        self.capabilities_read = False

    def invoke(self, packet):
        if not isinstance(packet, dict) or packet.get("jsonrpc") != "2.0":
            raise ValueError("Invalid MCP request")
        ident, method = packet.get("id"), packet.get("method")
        error = {"jsonrpc": "2.0", "id": ident}
        params = packet.get("params", {})
        if not isinstance(params, dict):
            return {**error, "error": {"code": -32602, "message": "Invalid parameters"}}
        if method == "tools/call" and params.get("name") not in RESEARCH_READS:
            return {**error, "error": {"code": -32601, "message": "Tool outside the research session"}}
        if method not in ("initialize", "notifications/initialized", "tools/list", "tools/call", "ping"):
            return None if ident is None else {**error, "error": {"code": -32601, "message": "Unknown request"}}
        with self.lock:
            if self.process is None:
                if method != "initialize":
                    return {**error, "error": {"code": -32002, "message": "Initialize the AlgoMaker MCP first"}}
                self.process = subprocess.Popen(
                    [str(self.executable), "--mcp", "--port", "8348"],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    start_new_session=True, bufsize=0,
                )
            try:
                wire = json.dumps(packet, allow_nan=False).encode() + b"\n"
                pending = memoryview(wire)
                while pending:
                    written = self.process.stdin.write(pending)
                    if not written:
                        raise OSError("AlgoMaker MCP closed its input")
                    pending = pending[written:]
                if ident is None:
                    return None
                result = self._read(ident)
            except (OSError, ValueError, TimeoutError):
                self._close()
                raise
            body = result.get("result", {})
            if method == "tools/list" and "tools" in body:
                body["tools"] = [t for t in body["tools"] if t["name"] in RESEARCH_READS]
            if method == "tools/call" and params["name"] == "capacidades" and not body.get("isError"):
                for block in body.get("content", []):
                    try:
                        data = json.loads(block.get("text", ""))
                    except (TypeError, ValueError):
                        continue
                    if isinstance(data, dict) and data.get("ok") is True:
                        self.capabilities_read = True
                        break
            return result

    def _read(self, ident):
        stop = time.monotonic() + 20
        with selectors.DefaultSelector() as poll:
            poll.register(self.process.stdout, selectors.EVENT_READ)
            while time.monotonic() < stop:
                if b"\n" in self.buffer:
                    line, self.buffer = self.buffer.split(b"\n", 1)
                    reply = json.loads(line)
                    if reply.get("jsonrpc") == "2.0" and reply.get("id") == ident:
                        return reply
                    continue
                if not poll.select(max(0, stop - time.monotonic())):
                    break
                piece = os.read(self.process.stdout.fileno(), 65536)
                if not piece or len(self.buffer) + len(piece) > 4_000_000:
                    raise ValueError("Invalid response from AlgoMaker MCP")
                self.buffer += piece
        raise TimeoutError("AlgoMaker MCP took too long to answer")

    def _close(self):
        proc, self.process = self.process, None
        self.buffer = b""
        self.capabilities_read = False
        if not proc:
            return
        try:
            proc.stdin.close()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
        finally:
            proc.stdout.close()

    def close(self):
        with self.lock:
            self._close()
