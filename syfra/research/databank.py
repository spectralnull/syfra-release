"""Host boundary for the native AlgoMaker Databank. Only data crosses the worker boundary."""
import json
import os
import subprocess
from pathlib import Path

from .journal import ResearchError

MAX_ALG_BYTES = 32 * 1024 * 1024
ACTIONS = {"banks", "records", "import", "export", "portfolio"}


def motor_python():
    return os.environ.get("ALGOMAKER_PYTHON") or str(
        Path.home() / ".local/share/algomaker/motor/0.0.219/tools/mm-engine/bin/python")


def databank_request(root, action, data):
    if action not in ACTIONS or not isinstance(data, dict):
        raise ResearchError("Operação de Databank inválida.")
    src = data.get("content")
    if action == "import" and isinstance(src, str) and len(src.encode("utf-8")) > MAX_ALG_BYTES:
        raise ResearchError("O limite por arquivo .alg é 32 MiB.", 413)
    try:
        child = subprocess.run([motor_python(), "-B", "-m", "research.databank_native", action, str(Path(root).resolve())],
                               input=json.dumps(data, ensure_ascii=False, allow_nan=False), text=True,
                               encoding="utf-8", cwd=Path(__file__).resolve().parents[1], capture_output=True,
                               timeout=180 if action in ("import", "portfolio") else 90, check=True)
        resp = json.loads(child.stdout)
    except subprocess.TimeoutExpired as exc:
        raise ResearchError("O Databank excedeu o tempo da operação. Tente novamente com o mesmo pedido.", 504) from exc
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ResearchError("O runtime local do Databank do AlgoMaker está indisponível.", 503) from exc
    if resp["status"] != 200:
        raise ResearchError(resp["body"]["error"], resp["status"])
    return resp["body"]
