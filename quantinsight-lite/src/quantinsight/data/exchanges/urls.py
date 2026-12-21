"""Helpers for consuming the method/path values in exchange endpoint catalogs."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from string import Formatter


@dataclass(frozen=True)
class RestEndpoint:
    method: str
    path: str


def _enum_value(value: str | Enum) -> str:
    return str(value.value if isinstance(value, Enum) else value)


def parse_rest_endpoint(endpoint: str | Enum) -> RestEndpoint:
    """Turn a catalog value such as ``GET /api/v3/klines`` into typed parts."""

    raw = _enum_value(endpoint).strip()
    try:
        method, path = raw.split(maxsplit=1)
    except ValueError as exc:
        raise ValueError(f"Invalid REST endpoint value: {raw!r}") from exc

    method = method.upper()
    if method not in {"DELETE", "GET", "PATCH", "POST", "PUT"} or not path.startswith("/"):
        raise ValueError(f"Invalid REST endpoint value: {raw!r}")
    return RestEndpoint(method=method, path=path)


def build_rest_url(base: str | Enum, endpoint: str | Enum, **path_params: object) -> str:
    """Build an absolute URL from a base URL and endpoint catalog member."""

    path = parse_rest_endpoint(endpoint).path
    fields = tuple(
        field_name
        for _, field_name, _, _ in Formatter().parse(path)
        if field_name is not None
    )
    missing_fields = tuple(dict.fromkeys(field for field in fields if field not in path_params))
    if missing_fields:
        missing = ", ".join(missing_fields)
        raise ValueError(f"Missing REST path parameters: {missing}")

    path = path.format_map({key: str(value) for key, value in path_params.items()})
    unresolved_fields = tuple(
        field_name
        for _, field_name, _, _ in Formatter().parse(path)
        if field_name is not None
    )
    if unresolved_fields:
        unresolved = ", ".join(dict.fromkeys(unresolved_fields))
        raise ValueError(f"Unresolved REST path placeholders: {unresolved}")
    return f"{_enum_value(base).rstrip('/')}{path}"
