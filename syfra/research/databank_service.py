"""Local HTTP bridge worker. File bytes travel on stdin/stdout, never on the command line."""
import argparse
import json
import os
import sys
from pathlib import Path

from .databank import MAX_ALG_BYTES, databank_request
from .journal import ResearchError


def read_input(source, limit):
    value = source.read(limit + 1)
    if len(value) > limit:
        raise ResearchError("O arquivo excede o tamanho permitido.", 413)
    return value.decode("utf-8")


def dispatch(root, action, params, source):
    if action in ("license-status", "license-activate"):
        from .algomaker_license import license_request
        if action == "license-status":
            return 200, license_request("status"), None
        return 200, license_request("activate", json.loads(read_input(source, 16 * 1024))), None
    if action == "portfolio":
        data=json.loads(read_input(source,32768))
        if not isinstance(data,dict):
            raise ResearchError("Pedido de carteira inválido.")
        if data.get("op")=="manage":
            from .journal import valid_id
            from .databank_factory import read_test
            from .alg_campaign import folder
            ident=data.get("requestId")
            if not valid_id(ident) or data.get("mode") not in ("pause","drain","running"):
                raise ResearchError("Gestão inválida.")
            job=read_test(root,ident)
            if job.get("monitor")!="Paper" or job["period"]["revision"]!=data.get("revision"):
                raise ResearchError("Carteira não corresponde à revisão.")
            (folder(root)/"paper"/ident/"mode").write_text(data["mode"])
            return 200,job,None
        return 200,databank_request(root,action,data),None
    if action in ("start-test", "read-test"):
        from .databank_factory import read_test, start_test
        if action == "read-test":
            return 200, read_test(root, params["requestId"]), None
        options = json.loads(read_input(source, 1024))
        if not isinstance(options, dict):
            raise ResearchError("Parâmetros do teste inválidos.")
        job = start_test(root, params["bankId"], params["recordId"], options)
        return (202 if job["status"] in ("running", "queued") else 200), job, None
    if action == "import":
        params = {**params, "content": read_input(source, MAX_ALG_BYTES)}
    result = databank_request(root, action, params)
    if action == "export":
        content = result["content"].encode("utf-8")
        if len(content) > MAX_ALG_BYTES:
            raise ResearchError("O arquivo .alg exportado excede 32 MiB.", 413)
        return 200, content, result["filename"]
    return 200, result, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state_dir", type=Path)
    parser.add_argument("action", choices=("portfolio", "banks", "records", "import", "export", "start-test", "read-test",
                                           "license-status", "license-activate"))
    parser.add_argument("params")
    args = parser.parse_args()
    os.umask(0o077)
    filename = None
    try:
        status, result, filename = dispatch(args.state_dir.resolve(), args.action,
                                            json.loads(args.params), sys.stdin.buffer)
    except ResearchError as exc:
        status, result = exc.status, {"error": str(exc)}
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        status, result = 400, {"error": "O conteúdo deve ser um JSON válido em UTF-8."}
    header = {"status": status, **({"filename": filename} if filename else {})}
    output = sys.stdout.buffer
    output.write(json.dumps(header).encode() + b"\n")
    output.write(result if isinstance(result, bytes) else json.dumps(result, ensure_ascii=False, allow_nan=False).encode())


if __name__ == "__main__":
    main()
