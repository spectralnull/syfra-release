"""Public diagnostics for unexpected worker failures. Never include exception arguments."""

import re
import sqlite3


_STAGES = {
    "cycle_account": "account cycle",
    "reconcile": "account reconciliation",
    "bound_selection": "campaign admission",
    "read_signal_batch": "signal outbox",
    "producer": "signal outbox",
    "process_signal": "signal admission",
    "capture_history": "history reconciliation",
    "reduce_due": "position exits",
    "open_ledger": "execution ledger",
}
_MODULES = {"engine", "store", "worker", "bingx", "venue_http", "bybit", "bingx_stream",
            "campaign_policy", "research_binding", "catalog", "venues"}
_KINDS = (sqlite3.IntegrityError, sqlite3.OperationalError, sqlite3.DatabaseError, sqlite3.Error,
          KeyError, IndexError, TypeError, ValueError, ArithmeticError, TimeoutError, OSError)
_SQL_CODES = {getattr(sqlite3, name): name for name in (
    "SQLITE_BUSY", "SQLITE_LOCKED", "SQLITE_READONLY", "SQLITE_IOERR", "SQLITE_FULL",
    "SQLITE_CORRUPT", "SQLITE_NOTADB", "SQLITE_CANTOPEN", "SQLITE_CONSTRAINT",
)}
_PUBLIC = re.compile(
    r"Execution (?:" + "|".join(sorted(set(_STAGES.values()))) + r") failed: (?:"
    + "|".join(t.__name__ for t in _KINDS) + r"|unexpected exception)"
    + r"(?: \((?:" + "|".join(sorted(_SQL_CODES.values())) + r")\))?"
    + r"(?: at (?:" + "|".join(sorted(_MODULES)) + r")\.py:[1-9][0-9]{0,4})?\."
)


def is_account_runtime_diagnostic(value):
    return isinstance(value, str) and len(value) <= 160 and _PUBLIC.fullmatch(value) is not None


def runtime_diagnostic(exc):
    kind = next((t.__name__ for t in _KINDS if isinstance(exc, t)), "unexpected exception")
    if isinstance(exc, sqlite3.Error):
        code = getattr(exc, "sqlite_errorcode", None)
        name = _SQL_CODES.get(code & 255) if isinstance(code, int) else None
        if name:
            kind += " (" + name + ")"
    stage, location = "account cycle", ""
    trace = exc.__traceback__
    while trace:
        package, _, module = trace.tb_frame.f_globals.get("__name__", "").rpartition(".")
        if package == "execution" and module in _MODULES:
            stage = _STAGES.get(trace.tb_frame.f_code.co_name, stage)
            location = f" at {module}.py:{trace.tb_lineno}"
        trace = trace.tb_next
    return f"Execution {stage} failed: {kind}{location}."
