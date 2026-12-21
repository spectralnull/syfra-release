"""Activate a license using the same native panel and data home as the Databank."""
import contextlib
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

from .databank import motor_python
from .journal import ResearchError


MAX_KEY_BYTES = 16 * 1024
UNAVAILABLE = "O serviço de licenças do AlgoMaker está indisponível."


def _key(data):
    if not isinstance(data, dict) or set(data) != {"licenseKey"} or not isinstance(data["licenseKey"], str):
        raise ResearchError("Informe a chave de licença do AlgoMaker.")
    key = data["licenseKey"].strip()
    if not key or not key.isprintable() or len(key.encode("utf-8")) > MAX_KEY_BYTES:
        raise ResearchError("Informe uma chave de licença válida do AlgoMaker.")
    return key


def _expiry(value):
    # The panel exposes the signed expiration as an ISO date or as a Unix timestamp.
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 16:
        value = int(value)
    try:
        if type(value) in (int, float) and value > 0:
            stamp = datetime.fromtimestamp(value / 1000 if value >= 10**11 else value, UTC)
        elif isinstance(value, str) and len(value) <= 40:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if not stamp.tzinfo:
                stamp = stamp.replace(tzinfo=UTC)
        else:
            return None
    except (ValueError, OSError, OverflowError):
        return None
    return stamp.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _refusal(result):
    # The vendor's free-form error may contain a key, a token, or personal information.
    message = " ".join(str(result.get(field, "")) for field in ("erro", "motivo"))
    reason = unicodedata.normalize("NFKD", message).encode("ascii", "ignore").decode().lower()
    if any(word in reason for word in ("outra maquina", "outro computador", "another machine", "another device")):
        return ResearchError("O AlgoMaker informou que a licença está vinculada a outra máquina.", 409)
    if "revog" in reason or "revok" in reason:
        return ResearchError("O AlgoMaker informou que a licença foi revogada.", 422)
    if "expir" in reason or "vencid" in reason:
        return ResearchError("O AlgoMaker informou que a licença expirou.", 422)
    if any(word in reason for word in ("timeout", "timed out", "conex", "connection", "rede", "unreachable",
                                       "indisponivel", "sem internet", "nao foi possivel contatar")):
        return ResearchError("Não foi possível contatar o servidor de ativação do AlgoMaker.", 503)
    return ResearchError("O AlgoMaker recusou a ativação. Confira a chave e a situação da licença.", 422)


def _panel_request(action, key, panel, permits):
    if action == "activate":
        result = panel.ativar(key)
        if result.get("ativada") is not True:
            raise _refusal(result)
        return None  # The host confirms the effective plan in a fresh Databank motor.
    screen = panel.info_tela()
    if type(screen.get("ok")) is not bool:
        raise ResearchError(UNAVAILABLE, 503)
    active = screen["ok"]
    info = screen.get("info") if active else None
    info = info if isinstance(info, dict) else {}
    plan = info.get("plan")
    return {"active": active, "plan": plan if isinstance(plan, str) and re.fullmatch(r"[\w -]{1,40}", plan) else None,
            "expiresAt": _expiry(info.get("expires")), "canExportAlg": bool(permits("databank.export_alg"))}


def load_panel_license():
    # 0.0.219 starts its native panel with this routine. It restores an activation
    # stored by AlgoMaker for this machine into the current motor process.
    with contextlib.redirect_stdout(sys.stderr):
        from mm_engine.painel.entrada import _licenca_do_disco
        _licenca_do_disco()


def _call_motor(action, key=None):
    try:
        child = subprocess.run([motor_python(), "-B", "-m", "research.algomaker_license", action],
                               cwd=Path(__file__).resolve().parents[1], input=key or "", text=True, encoding="utf-8",
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=40, check=True)
        reply = json.loads(child.stdout)
        if reply["status"] != 200:
            raise ResearchError(reply["body"]["error"], reply["status"])
        return reply["body"]
    except ResearchError:
        raise
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        raise ResearchError(UNAVAILABLE, 503) from None


def license_request(action, data=None):
    if action not in ("status", "activate"):
        raise ResearchError("Operação de licença desconhecida.")
    if action == "activate":
        _call_motor(action, _key(data))
    # The fresh process must pick up the durable native activation just as an export does.
    result = _call_motor("status")
    if action == "activate" and result["active"] is not True:
        raise ResearchError("O AlgoMaker não confirmou a ativação local. Atualize o status.", 503)
    return result


def main():
    os.umask(0o077)
    try:
        action, = sys.argv[1:]
        if action not in ("status", "activate"):
            raise ResearchError("Operação de licença desconhecida.")
        key = _key({"licenseKey": sys.stdin.buffer.read(MAX_KEY_BYTES + 1).decode("utf-8")}) if action == "activate" else None
        # stdout belongs to the local JSON protocol; vendor messages stay in the child.
        with contextlib.redirect_stdout(sys.stderr):
            from mm_engine import license_guard
            from mm_engine.painel.licenca import Licenca
            load_panel_license()
            body = _panel_request(action, key, Licenca(), license_guard.premium_allowed)
        status = 200
    except ResearchError as exc:
        body, status = {"error": str(exc)}, exc.status
    except Exception:
        body, status = {"error": UNAVAILABLE}, 503
    print(json.dumps({"status": status, "body": body}, ensure_ascii=False))


if __name__ == "__main__":
    main()
