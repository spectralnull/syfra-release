"""Validate the supplier's wheel, then test the actual Windows venv without placing orders."""
import argparse
import asyncio
from datetime import datetime, timezone
from email.parser import BytesParser
import hashlib
import importlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import struct
import subprocess
import sys
import zipfile

VERSION = "0.0.219"
TAG = "cp311-cp311-win_amd64"
DIST_INFO = f"mm_engine-{VERSION}.dist-info"
ALLOWED_VERSIONS = (VERSION, "0.0.223")
PUBLISHED_WINDOWS_SHA = {"0.0.223": "e31e5b24209fea7732b0f9ccc824ffb0b77e6ac8582ddd06a391415f121614df"}
WHEEL_NAME = re.compile(r"mm_engine-(0\.0\.(?:219|223))-(?:\d[\w.]*-)?cp311-cp311-win_amd64\.whl")
NATIVE_MODULES = ("mm_engine.license_guard", "mm_engine.backtest.engine_v2")


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def check_wheel(path, expected_sha):
    match = WHEEL_NAME.fullmatch(path.name)
    if not match:
        raise ValueError(f"Esperado mm_engine {' ou '.join(ALLOWED_VERSIONS)} {TAG}, recebido {path.name}")
    version = match.group(1)
    info = f"mm_engine-{version}.dist-info"
    if version in PUBLISHED_WINDOWS_SHA and expected_sha.lower() != PUBLISHED_WINDOWS_SHA[version]:
        raise ValueError("SHA-256 não corresponde à publicação oficial desta versão Windows.")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", expected_sha) or digest(path) != expected_sha.lower():
        raise ValueError("SHA-256 do wheel diverge do valor de origem")
    with zipfile.ZipFile(path) as wheel:
        wheel_info = BytesParser().parsebytes(wheel.read(f"{info}/WHEEL"))
        package = BytesParser().parsebytes(wheel.read(f"{info}/METADATA"))
        if (TAG not in (wheel_info.get_all("Tag") or ())
                or wheel_info.get("Root-Is-Purelib", "").lower() != "false"
                or package.get("Name", "").replace("_", "-").lower() != "mm-engine"
                or package.get("Version") != version):
            raise ValueError("Metadados internos incompatíveis com mm-engine nativo para Windows x64")
        for module in NATIVE_MODULES:
            prefix = module.replace(".", "/")
            if not any(name in (prefix + ".pyd", prefix + ".cp311-win_amd64.pyd") for name in wheel.namelist()):
                raise ValueError(f"Extensão Windows ausente no wheel: {module}")
    return {"name": path.name, "sha256": expected_sha.lower(), "version": version, "tag": TAG}


def check_host():
    if (platform.system() != "Windows" or platform.machine().lower() not in {"amd64", "x86_64"}
            or struct.calcsize("P") != 8 or sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 11)):
        raise ValueError("Prova nativa requer Windows x64 e CPython 3.11 x64")
    if sys.prefix == sys.base_prefix:
        raise ValueError("Execute a prova com o Python do ambiente virtual do motor")


def check_runtime(wheel_path):
    dist = metadata.distribution("mm-engine")
    match = WHEEL_NAME.fullmatch(wheel_path.name)
    if match is None or dist.version != match.group(1):
        raise ValueError(f"mm-engine instalado ({dist.version}) diverge do wheel Windows selecionado.")
    importlib.import_module("mm_engine")
    with zipfile.ZipFile(wheel_path) as wheel:
        for name in NATIVE_MODULES:
            module = importlib.import_module(name)
            native = Path(module.__file__).resolve()
            suffix = name.split(".")
            member = "/".join(suffix[:-1] + [native.name])
            if native != dist.locate_file(member).resolve() or not native.is_relative_to(Path(sys.prefix).resolve()):
                raise ValueError(f"{name} carregado fora da distribuição do venv")
            if native.suffix.lower() != ".pyd" or digest(native) != hashlib.sha256(wheel.read(member)).hexdigest():
                raise ValueError(f"{name} instalado diverge do wheel fornecido")
    qi = importlib.import_module("quantinsight.structure_flow.bybit_factory")
    # A Windows checkout may use CRLF for the very same source revision.
    module_sha = hashlib.sha256(Path(qi.__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    baseline = json.loads((Path(__file__).resolve().parent / "fixtures" / "linux-reference.json").read_text(
        encoding="utf-8"))["source"]
    if module_sha != baseline["quantInsightModuleSha256"]:
        raise ValueError("O módulo QuantInsight bybit_factory diverge da referência Linux")
    versions = {key: metadata.version(pkg) for key, pkg in (("quantInsight","quantinsight"),
                                                            ("pandas","pandas"), ("numpy","numpy"))}
    if dist.version == "0.0.223" and any(versions[key] != baseline[key] for key in versions):
        raise ValueError("Instale as versões de QuantInsight, pandas e NumPy da referência de paridade.")
    return {"engine": dist.version, **versions, "quantInsightModuleSha256": module_sha, "nativeModules": list(NATIVE_MODULES)}


async def mcp_read_capabilities(command):
    # Windows' ProactorEventLoop supports subprocess pipes; selectors on Windows do not.
    proc = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL, limit=4_000_000)
    async def packet(method, params, ident=None):
        request = {"jsonrpc": "2.0", "method": method, "params": params}
        if ident is not None:
            request["id"] = ident
        proc.stdin.write(json.dumps(request).encode("utf-8") + b"\n")
        await proc.stdin.drain()
        if ident is None:
            return
        while line := await proc.stdout.readline():
            reply = json.loads(line)
            if reply.get("id") == ident and reply.get("jsonrpc") == "2.0":
                if "error" in reply or not isinstance(reply.get("result"), dict):
                    raise ValueError(f"Consulta MCP falhou em {method}")
                return reply["result"]
        raise ValueError(f"MCP encerrou antes da resposta a {method}")

    try:
        async with asyncio.timeout(35):
            hello = await packet("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                               "clientInfo": {"name": "syfra-windows-probe", "version": "1"}}, 1)
            await packet("notifications/initialized", {})
            listing = await packet("tools/list", {}, 2)
            if not any(tool.get("name") == "capacidades" for tool in listing.get("tools", [])):
                raise ValueError("MCP não anunciou a ferramenta capacidades")
            caps = await packet("tools/call", {"name": "capacidades", "arguments": {"grupo": "generator"}}, 3)
            if not caps.get("isError") and any(isinstance(data, dict) and data.get("ok") is True
                    for item in caps.get("content", []) if item.get("type") == "text"
                    for data in [json.loads(item["text"])]):
                return {"capabilities": "ok", "server": hello.get("serverInfo", {}).get("name")}
            raise ValueError("A ferramenta MCP capacidades não confirmou sucesso")
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), timeout=2)
        except TimeoutError:
            proc.kill()
            await proc.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--sha256", required=True, help="Hash oficial recebido de fonte confiável")
    parser.add_argument("--report", type=Path, help="Relatório JSON da prova; também impresso em stdout")
    parser.add_argument("--check-wheel", action="store_true", help="Verificar apenas o arquivo em qualquer plataforma")
    parser.add_argument("--mcp-port", type=int, default=8348, help="Porta do processo local do AlgoMaker")
    args = parser.parse_args()
    report = {"schema": 1, "checkedUtc": datetime.now(timezone.utc).isoformat(),
              "scope": "artifact" if args.check_wheel else "native-engine",
              "platform": platform.system(), "architecture": platform.machine(), "python": platform.python_version()}
    stage = "wheel"
    try:
        report["wheel"] = check_wheel(args.wheel, args.sha256)
        if not args.check_wheel:
            stage = "windows-runtime"
            check_host()
            if os.name == "nt":
                from windows_job import own_process_tree
                own_process_tree()
            report["runtime"] = check_runtime(args.wheel)
            stage = "local-backtest"
            from replay import verify
            report["replay"] = verify()
            if report["wheel"]["version"] == "0.0.223":
                stage = "paper-factory-monitor"
                here = Path(__file__).resolve().parent
                child = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(here/"qualify_campaign.py"),
                                        str(here.parent/"runtime")], capture_output=True, timeout=180, check=False)
                if child.returncode:
                    raise ValueError("O Factory, o pool spawn ou o Monitor Paper divergiu na fixture offline.")
                report["paperCampaign"] = json.loads(child.stdout)
                from qualify_campaign import EXPECTED
                if report["paperCampaign"] != EXPECTED:
                    raise ValueError("Prova da campanha local incompleta.")
            stage = "mcp-capacidades"
            exe = Path(sys.executable).with_name("mm-engine.exe")
            if not exe.is_file():
                raise ValueError(f"Console script ausente no venv: {exe.name}")
            if not 1 <= args.mcp_port <= 65535:
                raise ValueError("Porta MCP fora do intervalo")
            report["mcp"] = asyncio.run(mcp_read_capabilities([str(exe), "--mcp", "--port", str(args.mcp_port)]))
        report["status"] = "passed"
    except Exception as error:
        report.update(status="blocked", stage=stage, reason=f"{type(error).__name__}: {error}")
    wire = json.dumps(report, ensure_ascii=True, indent=2, allow_nan=False) + "\n"
    if args.report:
        args.report.write_text(wire, encoding="utf-8")
    print(wire, end="")
    return int(report["status"] != "passed")


if __name__ == "__main__":
    sys.exit(main())
