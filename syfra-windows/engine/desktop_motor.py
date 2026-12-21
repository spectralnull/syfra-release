"""Request-scoped, read-only MCP bridge to the AlgoMaker executable in the selected venv."""

import asyncio
import json
import os
import sys
import threading
from pathlib import Path

from research.official_motor import RESEARCH_READS


def executable():
    return Path(sys.executable).with_name("mm-engine.exe")


def child_env():
    # No API keys for exchanges, LLMs or custom MCPs are needed by this reader.
    keys = ("SystemRoot", "WINDIR", "COMSPEC", "PATH", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
            "PROGRAMDATA", "TEMP", "TMP", "HOMEDRIVE", "HOMEPATH", "USERNAME", "COMPUTERNAME")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    env.update(PYTHONIOENCODING="utf-8", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    return env


class DesktopMotor:
    TIMEOUT = 25
    MAX_REPLY = 4_000_000

    def __init__(self):
        self.command = [str(executable()), "--mcp", "--port", "8348"]
        self.lock = threading.Lock()
        self.loop = None
        self.proc = None
        self.capabilities_read = False

    @staticmethod
    def available():
        return executable().is_file()

    def invoke(self, packet):
        if not isinstance(packet, dict) or packet.get("jsonrpc") != "2.0":
            raise ValueError("Invalid MCP request")
        ident, method, params = packet.get("id"), packet.get("method"), packet.get("params", {})
        envelope = {"jsonrpc": "2.0", "id": ident}

        def reject(code, message):
            return None if ident is None else {**envelope, "error": {"code": code, "message": message}}

        if not isinstance(params, dict):
            return reject(-32602, "Invalid parameters")
        tool = params.get("name")
        if method == "tools/call" and (not isinstance(tool, str) or tool not in RESEARCH_READS):
            return reject(-32601, "Tool outside the research session")
        if method not in ("initialize", "notifications/initialized", "tools/list", "tools/call", "ping"):
            return reject(-32601, "Unknown request")
        wire = json.dumps(packet, allow_nan=False).encode() + b"\n"
        if len(wire) > 131072:
            return reject(-32602, "Request too large")
        with self.lock:
            if self.proc is None and method != "initialize":
                return reject(-32002, "Initialize the AlgoMaker MCP first")
            if self.loop is None:
                # Proactor on native Windows supports asynchronous stdin *and* stdout pipes.
                self.loop = asyncio.new_event_loop()
            try:
                reply = self.loop.run_until_complete(asyncio.wait_for(self._exchange(wire, ident), self.TIMEOUT))
                if reply is None or "error" in reply:
                    return reply
                body = reply["result"]
                if method == "tools/list":
                    tools = body.get("tools")
                    if not isinstance(tools, list):
                        raise ValueError("Invalid list from AlgoMaker MCP")
                    body["tools"] = [item for item in tools if isinstance(item, dict)
                                     and isinstance(item.get("name"), str) and item["name"] in RESEARCH_READS]
                if method == "tools/call" and tool == "capacidades" and not body.get("isError"):
                    for item in body.get("content") or ():
                        if not isinstance(item, dict) or item.get("type") != "text":
                            continue
                        try:
                            data = json.loads(item.get("text", ""))
                        except (TypeError, ValueError):
                            continue
                        if isinstance(data, dict) and data.get("ok") is True:
                            self.capabilities_read = True
                            break
                return reply
            except (OSError, ValueError, TypeError, RecursionError):
                self._close()
                raise

    async def _exchange(self, wire, ident):
        if self.proc is None:
            self.proc = await asyncio.create_subprocess_exec(
                *self.command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=self.MAX_REPLY, env=child_env(),
            )
        self.proc.stdin.write(wire)
        await self.proc.stdin.drain()
        if ident is None:
            return None
        total = 0
        while total <= self.MAX_REPLY:
            line = await self.proc.stdout.readline()
            total += len(line)
            if not line or total > self.MAX_REPLY:
                break
            reply = json.loads(line)
            if not isinstance(reply, dict) or reply.get("jsonrpc") != "2.0":
                raise ValueError("Invalid response from AlgoMaker MCP")
            if type(reply.get("id")) is type(ident) and reply["id"] == ident:
                if isinstance(reply.get("result"), dict) or isinstance(reply.get("error"), dict):
                    return reply
                break
        raise ValueError("Incomplete or oversized response from AlgoMaker MCP")

    async def _stop(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        proc.stdin.close()
        # Drain a legitimate final message and avoid a child blocked on a full stdout pipe.
        async def drain():
            while await proc.stdout.read(65536):
                pass
        reader = asyncio.create_task(drain())
        try:
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except TimeoutError:
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                await asyncio.wait_for(proc.wait(), timeout=2)
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)

    def _close(self):
        self.capabilities_read = False
        if self.loop is not None:
            try:
                self.loop.run_until_complete(self._stop())
            finally:
                self.loop.close()
                self.loop = None

    def close(self):
        with self.lock:
            self._close()
