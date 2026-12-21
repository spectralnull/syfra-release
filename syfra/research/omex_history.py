"""Read OMEX market-history evidence through the configured local forward."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext
import hashlib
import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode

from .omex_data import OmexDataError, _unique_keys, tunnel_opener, tunnel_origin


BAR_MS = 15 * 60_000
DAY_MS = BAR_MS * 96
SPREAD_LIMIT_BPS = Decimal(15)
MAX_QUOTE_AGE_MS = 5_000
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MILLISECOND = timedelta(milliseconds=1)
PATHS = {
    "spread": "/v1/terminal/derivatives/bybit-spread/history",
    "flow": "/v1/terminal/derivatives/position-flow/history",
}


class OmexHistoryError(OmexDataError):
    def __init__(self, dataset, message, *, http_status=None):
        super().__init__(f"Histórico OMEX de {dataset}. {message}")
        self.dataset = dataset
        self.http_status = http_status
        self.partial = ()


@dataclass(frozen=True)
class SpreadCut:
    cutoff_ms: int
    status: str
    reason: str | None
    within_15bps: bool | None
    bid: Decimal | None
    ask: Decimal | None
    spread_bps: Decimal | None
    event_ms: int | None
    published_at_ms: int | None
    observed_at_ms: int | None
    recorded_at_ms: int | None
    evidence_id: str


@dataclass(frozen=True)
class FlowSource:
    venue: str
    instrument: str | None
    status: str
    reason: str | None
    complete_bars: int
    expected_bars: int
    effective_cutoff_ms: int | None


@dataclass(frozen=True)
class FlowCut:
    cutoff_ms: int
    status: str
    coverage: int
    sources: tuple[FlowSource, ...]
    value: Decimal | None
    retrieved_at_ms: int
    evidence_id: str
    perspective: str = "reconciled"
    as_known_supported: bool = False
    available_at_ms: None = None


@dataclass(frozen=True)
class HistoryCut:
    symbol: str
    cutoff_ms: int
    spread: SpreadCut | None
    flow: FlowCut | None


def _stamp(value):
    if not isinstance(value, str) or not 19 <= len(value) <= 35:
        raise ValueError("Relógio UTC da API inválido.")
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() is None:
        raise ValueError("Relógio da API sem fuso horário.")
    ms, remainder = divmod(instant - EPOCH, MILLISECOND)
    if ms < 0 or remainder:
        raise ValueError("Relógio da API fora da precisão de milissegundos.")
    return ms


def _optional_stamp(value):
    return None if value is None else _stamp(value)


def _decimal(value):
    if not isinstance(value, (str, int, Decimal)) or isinstance(value, bool) or len(str(value)) > 128:
        raise ValueError("Decimal da API inválido.")
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise ValueError("Decimal da API inválido.") from None
    if not number.is_finite() or abs(number.adjusted()) > 80:
        raise ValueError("Decimal da API fora dos limites.")
    return number


def _text(value):
    if not isinstance(value, str) or not 0 < len(value) <= 128 or not value.isprintable():
        raise ValueError("Estado da API inválido.")
    return value


def _count(value):
    if type(value) is not int or value < 0:
        raise ValueError("Contagem da API inválida.")
    return value


def _evidence(dataset, symbol, row):
    encoded = json.dumps([symbol, row], sort_keys=True, ensure_ascii=True, default=str)
    return f"omex:{dataset}:{hashlib.sha256(encoded.encode()).hexdigest()}"


def _parse_spread(symbol, cutoff, row):
    evidence = _evidence("spread", symbol, row)
    recorded = _optional_stamp(row["recorded_at"])
    if recorded is not None and recorded < cutoff:
        raise ValueError("A gravação do corte de spread antecede o próprio corte.")
    fields = ("within_15bps", "bid", "ask", "spread_bps", "event_at", "published_at", "observed_at")
    if row["status"] == "unavailable":
        if any(row[field] is not None for field in fields):
            raise ValueError("Corte de spread indisponível contém cotação ou elegibilidade.")
        return SpreadCut(cutoff, "unavailable", _text(row["reason"]), None, None, None, None,
                         None, None, None, recorded, evidence)
    if row["status"] != "valid" or row["reason"] is not None or type(row["within_15bps"]) is not bool:
        raise ValueError("Estado de corte de spread inválido.")
    bid, ask, spread = (_decimal(row[key]) for key in ("bid", "ask", "spread_bps"))
    event, published, observed = (_stamp(row[key]) for key in ("event_at", "published_at", "observed_at"))
    if not (0 < bid < ask and event <= published <= observed < cutoff and cutoff - published <= MAX_QUOTE_AGE_MS):
        raise ValueError("Bid/ask ou relógios de spread fora do contrato.")
    with localcontext() as context:
        context.prec = 300
        numerator, denominator = (ask - bid) * 20_000, ask + bid
        within_limit = numerator <= SPREAD_LIMIT_BPS * denominator
        calculated = numerator / denominator
        agrees = abs(spread - calculated) <= calculated * Decimal("1e-24")
    if row["within_15bps"] is not within_limit or not agrees:
        raise ValueError("O resultado do teste de 15 bps diverge do bid/ask.")
    return SpreadCut(cutoff, "valid", None, within_limit, bid, ask, spread, event, published, observed, recorded, evidence)


def _parse_flow(symbol, cutoff, row, retrieved):
    if row["available_at"] is not None:
        raise ValueError("Position Flow reconciliado não tem horário de disponibilidade original.")
    source_rows = row["sources"]
    if not isinstance(source_rows, list) or len(source_rows) != 2:
        raise ValueError("Position Flow exige as fontes Binance e Bybit.")
    sources = []
    for source in source_rows:
        source_cut = _optional_stamp(source["effective_cutoff"])
        complete, expected = _count(source["complete_bars"]), _count(source["expected_bars"])
        status, reason, instrument = _text(source["status"]), source["reason"], source["instrument"]
        has_metrics = isinstance(source["current"], dict)
        if (
            (instrument is not None and not isinstance(instrument, str))
            or (reason is not None and not isinstance(reason, str))
            or complete > expected or expected != 4
            or has_metrics != (status == "valid")
            or (has_metrics and (source_cut != cutoff or complete != expected or instrument != symbol))
            or (not has_metrics and source_cut is not None)
        ):
            raise ValueError("Cobertura ou corte por fonte do Position Flow inválido.")
        sources.append(FlowSource(_text(source["venue"]), instrument, status, reason, complete, expected, source_cut))
    if {source.venue for source in sources} != {"binance", "bybit"}:
        raise ValueError("Position Flow exige as fontes Binance e Bybit.")
    valid = sum(source.status == "valid" for source in sources)
    status = ("unavailable", "partial", "available")[valid]
    if row["coverage"] != {"valid": valid, "expected": 2} or row["status"] != status:
        raise ValueError("O agregado do Position Flow diverge da cobertura por fonte.")
    value = None
    if valid == 2:
        if _stamp(row["effective_cutoff"]) != cutoff:
            raise ValueError("O agregado do Position Flow pertence a outro corte.")
        value = _decimal(row["current"]["imbalance_pct"])
        if not -100 <= value <= 100:
            raise ValueError("Desequilíbrio percentual do Position Flow inválido.")
    elif row["current"] is not None or row["effective_cutoff"] is not None:
        raise ValueError("O agregado do Position Flow exige cobertura de ambas as fontes no mesmo corte.")
    return FlowCut(cutoff, status, valid, tuple(sources), value, retrieved, _evidence("flow", symbol, row))


def _parse(dataset, doc, symbol, start, end):
    if (
        doc["symbol"] != symbol or doc["quote_asset"] != "USDT" or doc["interval_minutes"] != 15
        or _stamp(doc["start"]) != start or _stamp(doc["end"]) != end
    ):
        raise ValueError("Ativo ou janela retornada não coincide com a solicitação.")
    expected = range(start, end, BAR_MS)
    raw = doc["cuts"]
    if not isinstance(raw, list) or len(raw) != len(expected):
        raise ValueError("A resposta não contém todos os cortes solicitados.")
    if dataset == "spread":
        if (
            doc["schema_version"] != "bybit_spread_history.v1" or doc["venue"] != "bybit"
            or doc["product"] != "linear_perpetual" or _decimal(doc["spread_limit_bps"]) != SPREAD_LIMIT_BPS
            or doc["max_quote_age_ms"] != MAX_QUOTE_AGE_MS
        ):
            raise ValueError("Versão, venue ou limite de spread da API incompatível.")
        parse_cut = _parse_spread
        extra = ()
    else:
        if (
            doc["schema_version"] != "position_flow.v1" or doc["base_asset"] != symbol[:-4]
            or doc["perspective"] != "reconciled" or doc["as_known_supported"] is not False
        ):
            raise ValueError("Versão ou perspectiva histórica do Position Flow incompatível.")
        retrieved = _stamp(doc["retrieved_at"])
        if retrieved < expected[-1]:
            raise ValueError("A leitura histórica antecede o último corte solicitado.")
        parse_cut = _parse_flow
        extra = (retrieved,)
    parsed = {}
    for cutoff, row in zip(expected, raw):
        if _stamp(row["cutoff"]) != cutoff:
            raise ValueError("Corte duplicado, fora de ordem ou fora da janela na resposta.")
        parsed[cutoff] = parse_cut(symbol, cutoff, row, *extra)
    if dataset == "spread":
        valid = sum(row.status == "valid" for row in parsed.values())
        coverage = {"requested": len(parsed), "valid": valid, "unavailable": len(parsed) - valid}
    else:
        coverage = {"requested_cuts": len(parsed), **{
            f"{status}_cuts": sum(row.status == status for row in parsed.values())
            for status in ("available", "partial", "unavailable")
        }}
    if doc["coverage"] != coverage:
        raise ValueError("A cobertura total da API diverge dos cortes apresentados.")
    return parsed


def _utc(ms):
    return (EPOCH + ms * MILLISECOND).isoformat(timespec="seconds").replace("+00:00", "Z")


def _load(opener, origin, dataset, symbol, start, end):
    params = urlencode({"asset": symbol[:-4], "start": _utc(start), "end": _utc(end)})
    url = f"{origin}{PATHS[dataset]}?{params}"
    for attempt in range(2):
        try:
            with opener.open(url, timeout=22) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError("Resposta histórica maior que 2 MiB.")
            data = json.loads(raw, parse_float=Decimal, object_pairs_hook=_unique_keys)
            return _parse(dataset, data, symbol, start, end)
        except HTTPError as error:
            delay = error.headers.get("Retry-After") if error.headers else None
            error.close()
            if attempt == 0 and error.code == 429 and delay and delay.isascii() and delay.isdigit() and len(delay) == 1:
                time.sleep(int(delay))
                continue
            raise OmexHistoryError(dataset, f"A API retornou HTTP {error.code}.", http_status=error.code) from None
        except (OSError, URLError):
            raise OmexHistoryError(dataset, "A API não respondeu pelo túnel local.") from None
        except (ValueError, TypeError, KeyError, ArithmeticError, RecursionError, AttributeError):
            raise OmexHistoryError(dataset, "A resposta diverge do contrato histórico esperado.") from None


def _selection(origin, symbol):
    validated = tunnel_origin({"SYFRA_OMEX_URL": origin})
    if not validated:
        raise OmexDataError("Configure SYFRA_OMEX_URL para consultar os históricos OMEX.")
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9]{1,30}USDT", symbol):
        raise OmexDataError("O símbolo não corresponde ao formato de ativos da API histórica OMEX.")
    return validated


def _aligned(stamp):
    if type(stamp) is not int or stamp < 0 or stamp > 253_402_300_799_999 or stamp % BAR_MS:
        raise OmexDataError("O corte do histórico OMEX deve estar na grade UTC de 15 minutos.")
    return stamp


def _window(opener, origin, symbol, start, end, targets, include_spread, include_flow):
    spreads = _load(opener, origin, "spread", symbol, start, end) if include_spread else {}
    try:
        flows = _load(opener, origin, "flow", symbol, start, end) if include_flow else {}
    except OmexHistoryError as error:
        if spreads:
            error.partial = tuple(HistoryCut(symbol, at, spreads[at], None) for at in targets)
        raise
    return (HistoryCut(symbol, at, spreads.get(at), flows.get(at)) for at in targets)


def _read_windows(origin, symbol, windows, include_spread, include_flow):
    opener = tunnel_opener()
    rows = []
    try:
        for start, end, targets in windows:
            rows.extend(_window(opener, origin, symbol, start, end, targets, include_spread, include_flow))
    except OmexHistoryError as error:
        error.partial = (*rows, *error.partial)
        raise
    return tuple(rows)


def read_history(origin, symbol, start_ms, end_ms, *, include_spread=True, include_flow=True):
    """Read aligned historical cuts in [start_ms, end_ms), at most 96 per GET."""
    origin = _selection(origin, symbol)
    start, end = _aligned(start_ms), _aligned(end_ms)
    if end <= start:
        raise OmexDataError("O fim do histórico OMEX deve suceder seu início.")
    chunks = ((first, min(first + DAY_MS, end)) for first in range(start, end, DAY_MS))
    windows = ((first, stop, range(first, stop, BAR_MS)) for first, stop in chunks)
    return _read_windows(origin, symbol, windows, include_spread, include_flow)


def read_cutoffs(origin, symbol, cutoffs, *, include_spread=True, include_flow=True):
    """Fetch only days with target cuts, then keep just the cuts requested."""
    targets = sorted({_aligned(stamp) for stamp in cutoffs})
    if not targets:
        return ()
    origin = _selection(origin, symbol)
    by_day = {}
    for target in targets:
        by_day.setdefault(target // DAY_MS, []).append(target)
    windows = ((day[0], _aligned(day[-1] + BAR_MS), day) for day in by_day.values())
    return _read_windows(origin, symbol, windows, include_spread, include_flow)
