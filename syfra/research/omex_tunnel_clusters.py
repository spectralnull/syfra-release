"""Read the published OMEX liquidation zones at their original decision clocks."""

from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import Request

from .journal import ResearchError
from .omex_data import OmexDataError, _text, _time, _unique_keys, tunnel_opener, tunnel_origin
from .omex_history import BAR_MS, DAY_MS, _stamp
from .omex_reactions import Zone


CALCULATE = "/v1/terminal/market/indicators/calculate"
CONFIG = "/v1/terminal/derivatives/config"
SYMBOL = re.compile(r"[A-Z0-9]{1,20}USDT")
MAX_BYTES = 2 * 1024 * 1024
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
LINES = frozenset(f"{side}_{edge}" for side in ("long", "short") for edge in ("lower", "center", "upper"))
WINDOW_MS = DAY_MS - BAR_MS
PROGRESS_INTERVAL_S = 2


@dataclass(frozen=True)
class ClusterBand:
    id: str
    version: int
    side: str
    lower: Decimal
    center: Decimal
    upper: Decimal
    available_at_ms: int
    valid_until_ms: int


@dataclass(frozen=True)
class ClusterPublication:
    decision_ms: int
    status: str
    reasons: tuple[str, ...]
    snapshot_id: str | None
    evidence_id: str | None
    effective_ms: int | None
    received_at_ms: int | None
    available_at_ms: int | None
    valid_until_ms: int | None
    bands: tuple[ClusterBand, ...]


@dataclass(frozen=True)
class ClusterHistory:
    symbol: str
    zones: tuple[Zone, ...]
    publications: tuple[ClusterPublication, ...]
    source_hash: str
    errors: tuple[str, ...]
    requests: int


def _origin(value):
    origin = tunnel_origin({"SYFRA_OMEX_URL": value})
    if origin is None:
        raise OmexDataError("Configure SYFRA_OMEX_URL para ler os clusters do OMEX.")
    return origin


def _json(opener, request):
    try:
        with opener.open(request, timeout=22) as response:
            raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError()
        document = json.loads(raw, parse_float=Decimal, object_pairs_hook=_unique_keys)
        if not isinstance(document, dict):
            raise ValueError()
        return document
    except HTTPError as error:
        error.close()
        raise OmexDataError(f"A leitura de clusters no OMEX retornou HTTP {error.code}.") from None
    except (OSError, URLError):
        raise OmexDataError("A API de clusters do OMEX não respondeu pelo túnel.") from None
    except (ValueError, TypeError, RecursionError):
        raise OmexDataError("A resposta de clusters do OMEX contém JSON inválido.") from None


def cluster_symbols(origin):
    """Use the Terminal's own enabled heatmap universe."""
    document = _json(tunnel_opener(), _origin(origin) + CONFIG)
    assets = document.get("squeeze_assets", document.get("assets"))
    if not isinstance(assets, list):
        raise OmexDataError("O catálogo OMEX de ativos do heatmap não está disponível.")
    symbols = set()
    for asset in assets:
        if isinstance(asset, str):
            symbol = asset if len(asset) > 4 and asset.endswith("USDT") else asset + "USDT"
            if SYMBOL.fullmatch(symbol):
                symbols.add(symbol)
    return tuple(sorted(symbols))


def _utc(ms):
    return (EPOCH + timedelta(milliseconds=ms)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _price(value):
    if not isinstance(value, (str, int, Decimal)) or isinstance(value, bool) or len(str(value)) > 212:
        raise ValueError("Preço da zona inválido.")
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise ValueError("Preço da zona inválido.") from None
    if (not number.is_finite() or number <= 0 or not -64 <= number.adjusted() <= 64
            or len(number.as_tuple().digits) > 144):
        raise ValueError("Preço da zona inválido.")
    return number


def _band(row, symbol, snapshot, source_available, expiry, decision):
    version = row["cluster_version"]
    if (
        row["book"] != f"binance:usd_m:{symbol}"
        or row["price_basis"] != "MARK" or row["source_type"] != "heatmap" or row["nature"] != "estimated"
        or row["snapshot_id"] != snapshot or row["source_side"] not in ("long", "short")
        or type(version) is not int or version < 1
    ):
        raise ValueError("Zona estrangeira à publicação.")
    lower, center, upper = [_price(row[key]) for key in ("lower", "center", "upper")]
    available, until = (_time(row[key]) for key in ("available_at_ms", "valid_until_ms"))
    if not (lower < upper and lower <= center <= upper and available <= source_available <= decision < min(until, expiry)):
        raise ValueError("Zona com bordas ou relógios inválidos.")
    return ClusterBand(_text(row["cluster_id"]), version, row["source_side"], lower, center, upper, available, until)


def _publication(doc, symbol, decision):
    if (
        doc.get("indicatorId", doc.get("indicator_id")) != "liquidity_cluster"
        or doc["instrument"] != {"venue": "binance", "product": "perpetuals", "symbol": symbol}
    ):
        raise ValueError("O indicador não pertence ao heatmap Binance do ativo.")
    metadata = doc["metadata"]
    status, available = metadata["status"], metadata["available"]
    if (
        _time(metadata["decision_ms"]) != decision or metadata["clock_kind"] != "observed"
        or metadata["estimated"] is not True or metadata["price_basis"] != "MARK"
        or status not in ("valid", "unavailable", "stale", "partial", "warmup", "ambiguous")
        or available is not (status == "valid")
    ):
        raise ValueError("A perspectiva do cluster ou o corte diverge do solicitado.")
    reasons = metadata["reasons"]
    raw = metadata["zones"]
    if not isinstance(reasons, list) or not isinstance(raw, list) or (status != "valid" and raw):
        raise ValueError("Estado de cobertura do cluster inválido.")
    reasons = tuple(_text(item) for item in reasons)
    source = metadata["source"]
    if source is None and status != "valid":
        return ClusterPublication(decision, status, reasons, None, None, None, None, None, None, ())
    snapshot, evidence = _text(source["snapshot_id"]), _text(source["evidence_id"])
    effective, received, publication = (
        _time(source[key]) for key in ("effective_ms", "received_at_ms", "available_at_ms")
    )
    expiry = _time(source["valid_until_ms"]) if source["valid_until_ms"] is not None else None
    if not effective <= received <= publication <= decision:
        raise ValueError("A publicação histórica veio de depois da decisão solicitada.")
    if status == "valid" and (
        effective % BAR_MS or expiry is None or expiry <= decision
        or source["model_version"] != "estimated_liquidation_density.v2.5"
    ):
        raise ValueError("A publicação vigente não confirma o modelo e a validade esperados.")
    bands = tuple(_band(row, symbol, snapshot, publication, expiry, decision) for row in raw)
    if len({band.id for band in bands}) != len(bands):
        raise ValueError("Publicação contém IDs de zonas repetidos.")
    return ClusterPublication(decision, status, reasons, snapshot, evidence, effective, received, publication, expiry, bands)


def _decisions(doc, start, stop):
    series = doc["series"]
    if not isinstance(series, list) or len(series) != len(LINES) or {line["id"] for line in series} != LINES:
        raise ValueError("As séries de descoberta de mudanças do cluster estão incompletas.")
    times = [tuple(_stamp(point["time"]) for point in line["points"]) for line in series]
    decisions = times[0]
    if (
        not decisions or decisions != tuple(sorted(set(decisions))) or decisions[0] != start or decisions[-1] != stop - 1
        or any(line != decisions for line in times)
    ):
        raise ValueError("A janela não traz todos os limites de consulta solicitados.")
    # The native adapter emits null on all six lines precisely when neither
    # modeled side has a visible zone. Non-null projections only describe the
    # leaders per side and cannot verify that the full surface stayed unchanged.
    empty = tuple(all("value" in point and point["value"] is None for point in points)
                  for points in zip(*(line["points"] for line in series)))
    return tuple(zip(decisions, empty))


class _Reader:
    def __init__(self, origin, symbol, progress):
        self.origin = origin
        self.symbol = symbol
        self.opener = tunnel_opener()
        self.requests = 0
        self.progress = progress

    def window(self, start, stop, *, limit=500):
        body = {
            "indicatorId": "liquidity_cluster", "instanceId": "syfra-omex-replay",
            "instrument": {"venue": "binance", "product": "perpetuals", "symbol": self.symbol},
            "startTime": _utc(start), "endTime": _utc(stop), "limit": limit,
        }
        request = Request(self.origin + CALCULATE, data=json.dumps(body).encode(),
                          headers={"Content-Type": "application/json"}, method="POST")
        self.requests += 1
        self.progress()
        return _json(self.opener, request)

    def point(self, anchor, at):
        return _publication(self.window(anchor, at + 1, limit=1), self.symbol, at)


def _geometry(band):
    return band.side, band.lower, band.center, band.upper, band.available_at_ms, band.valid_until_ms


def _stitch(previous, overlap, aliases):
    if (
        previous.status != overlap.status or previous.snapshot_id != overlap.snapshot_id
        or previous.evidence_id != overlap.evidence_id or previous.available_at_ms != overlap.available_at_ms
    ):
        raise ValueError("A mesma publicação OMEX mudou entre duas consultas históricas.")
    old = {_geometry(band): aliases.get(band.id, band.id) for band in previous.bands}
    if len(old) != len(previous.bands) or set(old) != {_geometry(band) for band in overlap.bands}:
        raise ValueError("A mesma superfície OMEX mudou entre duas consultas históricas.")
    return {band.id: old[_geometry(band)] for band in overlap.bands}


def _close(zone, at):
    if zone.available_at_ms >= at:
        raise ValueError("Substituição do cluster sem intervalo de validade.")
    return replace(zone, valid_until_ms=min(zone.valid_until_ms, at))


def _append_changes(publication, aliases, zones, active):
    at = publication.decision_ms
    current = {}
    for band in publication.bands:
        ident = aliases.get(band.id, band.id)
        evidence = f"{publication.evidence_id}:{ident}"
        current[ident] = Zone(ident, "binance", band.lower, band.upper,
                              max(band.available_at_ms, publication.available_at_ms),
                              min(band.valid_until_ms, publication.valid_until_ms), evidence)
    # Each response is a full surface. A later surface can retire a band even
    # before its original model TTL, and that cut is observable only at this time.
    for ident, index in tuple(active.items()):
        original = zones[index]
        if current.get(ident) != original:
            zones[index] = _close(original, at)
            del active[ident]
    for ident, zone in current.items():
        if ident not in active:
            active[ident] = len(zones)
            zones.append(zone)


def read_clusters(origin, symbol, start_ms, end_ms, *, progress=None):
    """Recover each full observed zone surface in the requested half-open range."""
    start, end = _time(start_ms), _time(end_ms)
    if not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol) or start >= end:
        raise OmexDataError("Informe um ativo e uma janela compatíveis com o heatmap histórico OMEX.")
    windows_total = (end - start + WINDOW_MS - 1) // WINDOW_MS
    windows_done, last_report = 0, None

    def report(*, force=False):
        nonlocal last_report
        if progress is None:
            return
        now = monotonic()
        if force or last_report is None or now - last_report >= PROGRESS_INTERVAL_S:
            progress(windows_done, windows_total, reader.requests)
            last_report = now

    reader = _Reader(_origin(origin), symbol, report)
    report(force=True)
    publications, zones, errors = [], [], []
    active, aliases = {}, {}
    previous = None
    # Keep a fixed anchor within each request window. The same raw vintage at
    # adjacent anchors ties their cluster IDs together without guessing lineage.
    for first in range(start, end, WINDOW_MS):
        stop = min(first + WINDOW_MS, end)
        anchor = max(0, first - BAR_MS) if previous else first
        try:
            discovery = reader.window(anchor, stop)
            decisions = _decisions(discovery, anchor, stop)
            last = _publication(discovery, symbol, stop - 1)
            if decisions[-1][1] and last.bands:
                raise ValueError("As séries do cluster divergem da superfície publicada no mesmo corte.")
            if previous is not None:
                overlap_empty = next(empty for at, empty in reversed(decisions) if at < first)
                aliases = {} if not previous.bands and overlap_empty else _stitch(previous, reader.point(anchor, first - 1), aliases)
            for at, empty in decisions:
                if at < first:
                    continue
                if at == stop - 1:
                    publication = last
                elif empty:
                    publication = ClusterPublication(at, "empty_projection", ("no_zones_at_cutoff",),
                                                     None, None, None, None, None, None, ())
                else:
                    publication = reader.point(anchor, at)
                _append_changes(publication, aliases, zones, active)
                publications.append(publication)
            previous = last
            windows_done += 1
            report()
        except ResearchError:
            raise
        except (OmexDataError, ValueError, TypeError, KeyError, ArithmeticError, AttributeError) as error:
            if not publications:
                if isinstance(error, OmexDataError):
                    raise
                raise OmexDataError("A resposta histórica dos clusters diverge do contrato OMEX.") from None
            message = str(error) if isinstance(error, OmexDataError) else "A resposta histórica dos clusters diverge do contrato OMEX."
            errors.append(message)
            for index in active.values():
                zones[index] = _close(zones[index], publications[-1].decision_ms + 1)
            break
    report(force=True)
    evidence = [symbol, [asdict(row) for row in publications], [asdict(zone) for zone in zones]]
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True, default=str).encode()).hexdigest()
    return ClusterHistory(symbol, tuple(zones), tuple(publications), digest, tuple(errors), reader.requests)
