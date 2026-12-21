"""Shared validation and read-only connections for the OMEX tunnel."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
import ipaddress
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler

from .omex_study import SYMBOL_PATTERN

MAX_MS = 253_402_300_799_999
EPOCH = datetime(1970, 1, 1)


class OmexDataError(ValueError):
    """The OMEX tunnel cannot supply the requested input."""


def _symbol(value):
    if not isinstance(value, str) or not re.fullmatch(SYMBOL_PATTERN, value):
        raise OmexDataError("Símbolo de pesquisa inválido.")
    return value


def _time(value):
    if type(value) is not int or not 0 <= value <= MAX_MS:
        raise OmexDataError("Horário deve estar em milissegundos UTC.")
    return value


def _range(start_ms, end_ms):
    start = 0 if start_ms is None else _time(start_ms)
    end = MAX_MS if end_ms is None else _time(end_ms)
    if start >= end:
        raise OmexDataError("O início deve preceder o fim da janela de pesquisa.")
    return start, end


def _numeric(value, *, positive=False):
    if not isinstance(value, (int, str, Decimal)) or isinstance(value, bool) or len(str(value)) > 64:
        raise OmexDataError("Valor decimal inválido.")
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise OmexDataError("Valor decimal inválido.") from None
    if not number.is_finite() or abs(number.adjusted()) > 36 or (positive and number <= 0):
        raise OmexDataError("Valor decimal fora dos limites.")
    return number


def _price(value):
    return _numeric(value, positive=True)


def _text(value):
    if not isinstance(value, str) or len(value) > 256 or value != value.strip() or not value.isprintable():
        raise OmexDataError("Identificador de evidência inválido.")
    return value


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise OmexDataError("O documento OMEX contém campos repetidos.")
    return result


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def tunnel_origin(env=None):
    """Return the validated loopback origin of the configured SSH forward."""
    settings = os.environ if env is None else env
    configured = settings.get("SYFRA_OMEX_URL")
    if not configured:
        return None
    try:
        parsed = urlsplit(configured)
        if (
            parsed.scheme not in ("http", "https") or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or parsed.path not in ("", "/", "/health/ready")
            or not ipaddress.ip_address(parsed.hostname).is_loopback or parsed.port == 0
        ):
            raise ValueError()
    except (AttributeError, TypeError, ValueError):
        raise OmexDataError("Configure SYFRA_OMEX_URL com a origem de loopback ou sua rota /health/ready.") from None
    return urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))


def tunnel_opener():
    return build_opener(ProxyHandler({}), _NoRedirect())


def tunnel_api_status(env=None):
    """Verify the readiness endpoint exposed by the local OMEX SSH forward."""
    origin = tunnel_origin(env)
    if origin is None:
        return {"status": "unconfigured"}
    try:
        with tunnel_opener().open(origin + "/health/ready", timeout=5) as response:
            body = response.read(16_385)
        if len(body) > 16_384:
            return {"status": "unavailable"}
        data = json.loads(body)
    except HTTPError as error:
        error.close()
        return {"status": "unavailable", "http_status": error.code}
    except (OSError, URLError, UnicodeError, ValueError, RecursionError):
        return {"status": "unavailable"}
    if not isinstance(data, dict) or data.get("status") != "ready":
        return {"status": "unavailable"}
    dependencies = data.get("dependencies")
    if not isinstance(dependencies, dict):
        return {"status": "unavailable"}
    return {
        "status": "ready",
        "dependencies": {
            key: dependencies[key] for key in ("mariadb", "schema", "redis") if dependencies.get(key) == "ok"
        },
    }
