"""Observed publications of estimated liquidation density and causal price-pivot proxies."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Context, Decimal, InvalidOperation, localcontext
from typing import Protocol

from quantinsight.derivatives.liquidation_heatmap_v25 import BYBIT_VERSION, STEP_MS, VERSION
from quantinsight.derivatives.liquidation_paired import _known_inputs, _publication
from quantinsight.derivatives.liquidation_research_data import digest, instant, observation_rows
from quantinsight.trade_flow import bybit_linear_listing

from .common import Book, Candle, canonical_hash, clock as _clock, read_book as _book, require_book, stable_id, wire

EXTRACTOR = "liquidation_bin_clusters.v1"
PIVOT_SOURCE = "confirmed_wick_body_proxy.v1"
_CONTEXT = Context(prec=72)
_ZERO, _ONE = Decimal(0), Decimal(1)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MAX_BINS = 512
_SIDES = ("long", "short")


def _catalog_hash(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _same_listing(metadata, listing):
    if not isinstance(metadata, Mapping):
        return False
    if any(key not in metadata or metadata[key] != expected for key, expected in (
            ("launch_time_ms", listing.launch_time_ms), ("symbol_id", listing.symbol_id),
            ("delivery_time_ms", listing.delivery_time_ms), ("book", "bybit:linear:" + listing.symbol),
            ("base", listing.base_asset), ("settlement", listing.settlement_asset))):
        return False
    try:
        return all(_d(metadata.get(key)) == expected for key, expected in (
            ("tick", listing.tick_size), ("qty_step", listing.quantity_step),
            ("minimum_quantity", listing.minimum_quantity), ("minimum_notional", listing.minimum_notional)))
    except ValueError:
        return False


def _d(value) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (float, int, str, Decimal)):
        raise ValueError("expected a finite decimal")
    try:
        x = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("invalid decimal price or density") from exc
    if not x.is_finite() or (x and not -64 <= x.adjusted() <= 64) or len(x.as_tuple().digits) > 144:
        raise ValueError("unsupported decimal price or density")
    return x


def _time(value):
    t = instant(value) - _EPOCH
    # First millisecond at which this input could be observed. Never round down a receipt.
    return t.days * 86_400_000 + t.seconds * 1000 + (t.microseconds + 999) // 1000


@dataclass(frozen=True, slots=True)
class Zone:
    book: Book
    price_basis: str
    cluster_id: str
    cluster_version: int
    lower: Decimal
    upper: Decimal
    center: Decimal
    source_type: str
    nature: str
    source_side: str
    snapshot_id: str
    strength_raw: Decimal | None
    strength_score: Decimal | None
    strength_percentile: Decimal | None
    unit: str
    bin_width: Decimal | None  # maximum native cell width within this cluster
    first_seen_at_ms: int
    last_seen_at_ms: int
    observed_since_ms: int
    available_at_ms: int
    valid_until_ms: int
    model_version: str
    model_config_hash: str
    config_hash: str
    methodology: str
    parent_ids: tuple[str, ...] = ()
    side_at_reference: str | None = None
    reference_price: Decimal | None = None
    bin_count: int | None = None
    normalization_id: str | None = None
    observations: int = 1
    normalization_peak: Decimal | None = None
    percentile_population: int | None = None
    source_refs: tuple[str, ...] = ()

    def __post_init__(self):
        require_book(self.book)
        for name in ("source_refs", "parent_ids"):
            items = tuple(getattr(self, name))
            if len(items) > 128 or any(not isinstance(s,str) or not s for s in items):
                raise ValueError("invalid zone evidence references")
            object.__setattr__(self, name, items)
        for key in ("lower", "upper", "center", "strength_raw", "strength_score", "strength_percentile",
                    "bin_width", "reference_price", "normalization_peak"):
            if (v := getattr(self, key)) is not None:
                object.__setattr__(self, key, _d(v))
        if (not 0 < self.lower <= self.center <= self.upper or not self.cluster_id or not self.snapshot_id
                or type(self.cluster_version) is not int or self.cluster_version <= 0):
            raise ValueError("invalid cluster geometry or identity")
        for key in ("first_seen_at_ms", "last_seen_at_ms", "observed_since_ms", "available_at_ms", "valid_until_ms"):
            _clock(getattr(self, key))
        if not self.first_seen_at_ms <= self.observed_since_ms <= self.last_seen_at_ms <= self.available_at_ms < self.valid_until_ms:
            raise ValueError("invalid cluster observation or validity interval")
        if (self.source_type, self.nature) not in (("heatmap", "estimated"), ("pivot", "proxy"), ("book", "observed")):
            raise ValueError("unsupported source and nature")
        if self.price_basis not in ("LAST","MARK","INDEX") or self.side_at_reference not in (None,"ABOVE","BELOW","INSIDE"):
            raise ValueError("invalid price basis or geometric side")
        if (self.strength_raw is not None and self.strength_raw < 0
                or any(x is not None and not 0 <= x <= 1 for x in (self.strength_score, self.strength_percentile))
                or self.bin_width is not None and self.bin_width <= 0
                or self.reference_price is not None and self.reference_price <= 0
                or type(self.observations) is not int or self.observations < 1):
            raise ValueError("invalid cluster evidence")

    @property
    def width(self):
        with localcontext(_CONTEXT):
            return self.upper - self.lower

    @property
    def evidence_ids(self):
        return (self.snapshot_id, stable_id(self.cluster_id, self.cluster_version), *self.source_refs)

    def to_dict(self):
        return {**wire(self), "width": wire(self.width)}

    @classmethod
    def from_dict(cls, data):
        fields = dict(data)
        width = fields.pop("width", None)
        zone = cls(**{**fields, "book": _book(data["book"]), "parent_ids": tuple(data.get("parent_ids", ())),
                      "source_refs": tuple(data.get("source_refs", ()))})
        if width is not None and _d(width) != zone.width:
            raise ValueError("zone width differs from its source boundaries")
        return zone


@dataclass(frozen=True, slots=True)
class ZoneFrame:
    book: Book
    price_basis: str
    effective_ms: int  # exclusive boundary of the last closed source interval
    received_at_ms: int
    available_at_ms: int
    snapshot_id: str
    clusters: tuple[Zone, ...]
    status: str = "valid"
    reasons: tuple[str, ...] = ()
    revision: int = 1
    clock_kind: str = "observed"
    source_type: str = "heatmap"
    timeframe_minutes: int = 15
    config_hash: str = ""
    model_version: str = ""
    model_config_hash: str = ""
    schema_version: str = "structure_flow.zone_frame.v1"
    valid_until_ms: int | None = None
    bybit_listing_identity: tuple[int, int | None] | None = field(default=None, metadata={"omit_none": True})
    universe_snapshot_id: str | None = field(default=None, metadata={"omit_none": True})

    def __post_init__(self):
        require_book(self.book)
        object.__setattr__(self,"clusters",tuple(self.clusters))
        object.__setattr__(self,"reasons",tuple(self.reasons))
        for t in (self.effective_ms, self.received_at_ms, self.available_at_ms):
            _clock(t)
        if self.bybit_listing_identity is not None:
            listing = bybit_linear_listing(self.book.symbol)
            identity = tuple(self.bybit_listing_identity)
            if (len(identity) != 2 or type(identity[0]) is not int or
                    identity[1] is not None and type(identity[1]) is not int
                    or self.book.venue != "bybit" or self.source_type != "heatmap" or listing is None
                    or identity != (listing.launch_time_ms, listing.symbol_id)):
                raise ValueError("zone belongs to another Bybit listing")
            object.__setattr__(self, "bybit_listing_identity", identity)
            if self.status == "valid" and (not _catalog_hash(self.universe_snapshot_id)
                    or self.valid_until_ms is None or self.effective_ms-STEP_MS < listing.launch_time_ms
                    or listing.delivery_time_ms is not None and self.valid_until_ms > listing.delivery_time_ms):
                raise ValueError("invalid universe snapshot or lease for Bybit listing")
        elif self.universe_snapshot_id is not None:
            raise ValueError("unbound Bybit universe snapshot")
        if not self.effective_ms <= self.received_at_ms <= self.available_at_ms:
            raise ValueError("zone frame availability precedes its dependencies")
        if self.valid_until_ms is not None and (_clock(self.valid_until_ms) <= self.effective_ms
                or self.status == "valid" and self.available_at_ms >= self.valid_until_ms):
            raise ValueError("zone frame cannot declare validity beyond its expiration")
        if type(self.revision) is not int or self.revision < 1 or not self.snapshot_id:
            raise ValueError("invalid zone frame identity")
        if (self.schema_version != "structure_flow.zone_frame.v1"
                or self.source_type not in ("heatmap", "pivot", "book")
                or self.status not in ("valid", "unavailable", "stale", "partial", "warmup", "ambiguous")
                or self.price_basis not in ("LAST", "MARK", "INDEX")
                or self.clock_kind not in ("observed", "simulated", "reconciled")
                or type(self.timeframe_minutes) is not int or self.timeframe_minutes <= 0):
            raise ValueError("invalid zone frame status, schema or price basis")
        if len(self.clusters) > 128 or len({z.cluster_id for z in self.clusters}) != len(self.clusters):
            raise ValueError("unexpected cluster count or duplicate identity")
        for z in self.clusters:
            if ((z.book, z.price_basis, z.source_type) != (self.book, self.price_basis, self.source_type)
                    or z.available_at_ms > self.available_at_ms):
                raise ValueError("foreign or future cluster in frame")

    @property
    def evidence_id(self):
        return stable_id(self.book.book, self.snapshot_id, self.revision, self.config_hash, self.source_type)

    def delivered(self, at_ms: int):
        """Expose a source publication at the actual listener clock, retaining frozen zone evidence."""
        if _clock(at_ms) < self.available_at_ms:
            raise ValueError("zone delivery precedes source availability")
        if self.status == "valid" and self.valid_until_ms is not None and at_ms >= self.valid_until_ms:
            return replace(self, available_at_ms=at_ms, status="stale", reasons=(*self.reasons, "expired_before_delivery"))
        return replace(self, available_at_ms=at_ms)

    def to_dict(self):
        return {**wire(self), "clusters": [zone.to_dict() for zone in self.clusters]}

    @classmethod
    def from_dict(cls, data):
        return cls(**{**data, "book": _book(data["book"]), "clusters": tuple(Zone.from_dict(r) for r in data["clusters"]),
                      "reasons": tuple(data.get("reasons", ()))})


class ClusterSource(Protocol):
    """Price detectors consume frames from any producer, regardless of its input transport."""
    @property
    def latest(self) -> ZoneFrame | None: ...


@dataclass(frozen=True, slots=True)
class ClusterConfig:
    minimum_raw: Decimal = _ZERO
    minimum_score: Decimal = Decimal("0.35")
    minimum_percentile: Decimal | None = None
    min_percentile_bins: int = 4
    bridge_bins: int = 0
    max_width_bins: int = 8
    max_width_price: Decimal | None = None
    max_clusters: int = 16
    link_distance_bins: Decimal = Decimal("0.5")
    ttl_ms: int = 2 * STEP_MS
    max_observation_gap_ms: int = 2 * STEP_MS

    def __post_init__(self):
        for k in ("minimum_raw","minimum_score","minimum_percentile","max_width_price","link_distance_bins"):
            if (v := getattr(self,k)) is not None:
                object.__setattr__(self, k, _d(v))
        if (self.minimum_raw < 0 or not 0 <= self.minimum_score <= 1
                or self.minimum_percentile is not None and not 0 <= self.minimum_percentile <= 1
                or self.max_width_price is not None and self.max_width_price <= 0 or not 0 <= self.link_distance_bins <= 4):
            raise ValueError("invalid strength, width or association threshold")
        for v, lo, hi in ((self.min_percentile_bins,2,_MAX_BINS), (self.bridge_bins,0,8),
                          (self.max_width_bins,1,_MAX_BINS), (self.max_clusters,1,64),
                          (self.ttl_ms,1,7*86_400_000), (self.max_observation_gap_ms,1,7*86_400_000)):
            if type(v) is not int or not lo <= v <= hi:
                raise ValueError("cluster limit outside supported range")


@dataclass(frozen=True, slots=True)
class _Band:
    side: str
    lower: Decimal
    upper: Decimal
    center: Decimal
    quantity: Decimal
    score: Decimal
    percentile: Decimal | None
    resolution: Decimal
    bins: int


def _bins(raster):
    n = raster["price_bins"]
    if type(n) is not int or not 1 <= n <= _MAX_BINS:
        raise ValueError("unsupported source raster resolution")
    lo, hi = _d(raster["price_min"]), _d(raster["price_max"])
    if not 0 < lo < hi:
        raise ValueError("invalid source bounds")
    grid = raster.get("price_edges")
    if grid is None:
        edges = tuple(lo + (hi-lo)*i/n for i in range(n)) + (hi,)
    else:
        if len(grid) != n+1:
            raise ValueError("invalid source grid size")
        edges = tuple(map(_d,grid))
        if edges[0] != lo or edges[-1] != hi or any(a >= b for a,b in zip(edges,edges[1:])):
            raise ValueError("invalid source grid edges")
    out = {}
    for side in _SIDES:
        values = raster[side]
        if not isinstance(values,(tuple,list)) or len(values) != n:
            raise ValueError("incomplete side raster")
        out[side] = tuple(map(_d,values))
        if min(out[side]) < 0:
            raise ValueError("negative source mass")
    return edges, out


def _extract(cfg, edges, sides):
    """Snapshot-local, side-specific ranks. Each grouping starts at its lowest admitted bin."""
    peak = max(max(sides[s]) for s in _SIDES)
    if not peak:
        return ()
    bands = []
    for side in _SIDES:
        values = sides[side]
        ordered = sorted(values)
        n = len(values)

        def rank(value):
            if n < cfg.min_percentile_bins:
                return None
            return Decimal(bisect_left(ordered, value) + bisect_right(ordered, value)) / (2*n)

        def emit(group):
            if not group:
                return
            low, high = group[0], group[-1]
            quantity = sum(values[j] for j in group)
            center = sum(values[j] * (edges[j]+edges[j+1])/2 for j in group) / quantity
            top = max(values[j] for j in group)
            bands.append(_Band(side,edges[low],edges[high+1],center,quantity,top/peak,rank(top),
                               max(edges[j+1]-edges[j] for j in range(low,high+1)),len(group)))
        group = []
        for i,v in enumerate(values):
            if not v or v < cfg.minimum_raw or v / peak < cfg.minimum_score:
                continue
            if cfg.minimum_percentile is not None and rank(v) < cfg.minimum_percentile:
                continue
            if cfg.max_width_price is not None and edges[i+1]-edges[i] > cfg.max_width_price:
                continue
            if group and (i-group[-1]-1 > cfg.bridge_bins or i-group[0]+1 > cfg.max_width_bins
                          or cfg.max_width_price is not None and edges[i+1]-edges[group[0]] > cfg.max_width_price):
                emit(group)
                group = []
            group.append(i)
        emit(group)
    bands.sort(key=lambda b:(-b.quantity,-b.score,b.side,b.lower,b.upper))
    return tuple(bands[:cfg.max_clusters])


def _relative(lower, upper, price):
    if price is None:
        return None
    return "ABOVE" if lower > price else "BELOW" if upper < price else "INSIDE"


def _checkpoint_body(checkpoint, book, config_hash, version):
    body = {k:v for k,v in checkpoint.items() if k != "checksum"}
    if (canonical_hash(body) != checkpoint.get("checksum") or body.get("version") != version
            or body.get("book") != book.book or body.get("config_hash") != config_hash):
        raise ValueError("source checkpoint checksum or identity mismatch")
    return body


class HeatmapClusterSource:
    """Extract the *current closed* native surface once per original receipt; one instance per book.

    Keep each returned ZoneFrame in the caller's publication journal. Scanning today’s
    list of historical display columns would not reconstruct yesterday's observations.
    """
    def __init__(self, book: Book, config: ClusterConfig | None = None, *,
                 known_at_ms: int = 0, clock_kind: str = "observed"):
        self.book = require_book(book)
        self._listing = bybit_linear_listing(book.symbol) if book.venue == "bybit" else None
        self._listing_identity = (self._listing.launch_time_ms, self._listing.symbol_id) if self._listing else None
        self._listing_hash = canonical_hash(self._listing) if self._listing else None
        self.config = config or ClusterConfig()
        self.model_version = VERSION if book.venue == "binance" else BYBIT_VERSION
        if clock_kind not in ("observed", "simulated", "reconciled"):
            raise ValueError("invalid cluster clock provenance")
        self.known_at_ms, self.clock_kind = _clock(known_at_ms), clock_kind
        self.config_hash = stable_id(EXTRACTOR,self.config)
        self.latest: ZoneFrame | None = None
        self._before: ZoneFrame | None = None
        self._capture = None

    def capture(self) -> dict | None:
        """Portable current native inputs or explicit outage, with their original receipt clocks."""
        if self._capture is None:
            return None
        body = wire(self._capture)
        return {**body, "checksum": canonical_hash(body)}

    def replay_capture(self, record: Mapping) -> ZoneFrame:
        """Replay an unmodified native input at its original publication, through the same extractor."""
        b = {k:v for k,v in record.items() if k != "checksum"}
        catalog_bound = b.get("schema_version") == "structure_flow.cluster_capture.v2"
        if (not (catalog_bound or b.get("schema_version") == "structure_flow.cluster_capture.v1")
                or record.get("checksum") != canonical_hash(b)
                or b.get("book") != self.book.book or b.get("model_version") != self.model_version
                or b.get("clock_kind") != self.clock_kind):
            raise ValueError("cluster capture schema, checksum, instrument or perspective mismatch")
        t = self._clock_pair(b["received_at_ms"],b["available_at_ms"])
        if catalog_bound:
            if not self._listing_hash or b.get("bybit_listing_hash") != self._listing_hash:
                raise ValueError("cluster capture Bybit listing mismatch")
        elif self._listing and b["reason"] is None:
            raise ValueError("legacy cluster capture has no Bybit listing proof")
        if b["reason"] is not None:
            return self._missing(b["reason"],b["received_at_ms"],t,end=b["end_ms"],
                                 revision=b["revision"],status=b["status"])
        if not b["end_ms"] <= b["received_at_ms"]:
            raise ValueError("invalid native capture")
        with localcontext(_CONTEXT):
            return self._publish(b["raster"],b["mark"],b["end_ms"],b["received_at_ms"],t,
                                 b["revision"],b["model_config_hash"],b["normalization_id"],tuple(b["source_refs"]),
                                 universe_snapshot_id=b.get("universe_snapshot_id"))

    def _save_capture(self,end,received,at,revision,reason,**extra):
        self._capture = {"schema_version":"structure_flow.cluster_capture.v1","book":self.book.book,
                         "model_version":self.model_version,"clock_kind":self.clock_kind,"end_ms":end,
                         "received_at_ms":received,"available_at_ms":at,"revision":revision,"reason":reason,**extra}
        if self._listing:
            self._capture.update(schema_version="structure_flow.cluster_capture.v2", bybit_listing_hash=self._listing_hash)

    def checkpoint(self) -> dict:
        body = {"version": EXTRACTOR, "book": self.book.book, "config_hash": self.config_hash,
                "known_at_ms": self.known_at_ms, "clock_kind": self.clock_kind,
                "latest": wire(self.latest), "before": wire(self._before), "capture": self._capture}
        if self._listing:
            body["bybit_listing_hash"] = self._listing_hash
        return {**wire(body), "checksum": canonical_hash(body)}

    def restore(self, checkpoint: Mapping):
        body = _checkpoint_body(checkpoint, self.book, self.config_hash, EXTRACTOR)
        self._check_listing_scope()
        if body.get("bybit_listing_hash") != self._listing_hash:
            raise ValueError("heatmap checkpoint Bybit listing mismatch")
        if (body["known_at_ms"],body["clock_kind"]) != (self.known_at_ms,self.clock_kind):
            raise ValueError("incompatible clock history")
        latest, before = (ZoneFrame.from_dict(body[k]) if body[k] is not None else None
                          for k in ("latest","before"))
        if any(f is not None and (f.book != self.book or f.config_hash != self.config_hash or f.source_type != "heatmap")
               for f in (latest,before)):
            raise ValueError("incompatible heatmap checkpoint")
        self.latest, self._before, self._capture = latest, before, body["capture"]

    def _check_listing_scope(self):
        if self.book.venue == "bybit" and self._listing != bybit_linear_listing(self.book.symbol):
            raise ValueError("heatmap source requires its original Bybit listing scope")

    def _clock_pair(self, received, available):
        self._check_listing_scope()
        _clock(received)
        at = received if available is None else _clock(available)
        if at < max(received,self.known_at_ms) or self.latest and at < self.latest.available_at_ms:
            raise ValueError("zone publications require nondecreasing availability")
        return at

    def _missing(self, reason, received, available, *, end=None, revision=1, status="unavailable"):
        # An expired previously published surface is a *new* timeliness observation.
        # Backdating that failure to its valid grid's key would retract a valid past decision.
        target = received if end is None or status == "stale" else end
        frame = ZoneFrame(self.book,"MARK",target,received,available,
                          stable_id(self.book.book,reason,end,received),(),status,(reason,),revision,
                          clock_kind=self.clock_kind,config_hash=self.config_hash,model_version=self.model_version,
                          bybit_listing_identity=self._listing_identity)
        self._save_capture(end,received,available,revision,reason,status=status)
        self.latest, self._before = frame, None
        return frame

    def outage(self, reason: str, *, received_at_ms: int) -> ZoneFrame:
        """Record loss of the native feed at the time it was observed."""
        if not isinstance(reason, str) or not reason:
            raise ValueError("missing heatmap outage reason")
        at = self._clock_pair(received_at_ms, None)
        return self._missing(reason, received_at_ms, at)

    def _identity(self, payload):
        if ((payload.get("venue"),payload.get("product"),payload.get("symbol"),payload.get("asset"))
                != (self.book.venue,"perpetuals",self.book.symbol,self.book.base_asset)):
            raise ValueError("heatmap snapshot belongs to another book or lacks native identity")

    def observe(self, payload: Mapping, *, received_at_ms: int, available_at_ms: int | None = None,
                revision: int = 1) -> ZoneFrame:
        """Capture the V2.5 model result or its closed public latest view at the receiver clock."""
        at = self._clock_pair(received_at_ms,available_at_ms)
        if self.book.venue == "bybit":
            if payload.get("venue") != "bybit" or payload.get("calculation_version") != self.model_version:
                return self._missing("native_heatmap_unavailable",received_at_ms,at,revision=revision)
            if payload.get("clock_kind") != self.clock_kind:
                raise ValueError("cannot mix Bybit model and source clock provenance")
            if _time(payload["generated_at"]) > received_at_ms:
                raise ValueError("native model generation clock exceeds source receipt")
            quality = payload.get("model_quality", {})
            if not payload.get("available"):
                self._identity(payload)
                reason = quality.get("reason") or "native_heatmap_unavailable"
                return self._missing(reason,received_at_ms,at,revision=revision,
                                     status="stale" if reason in ("expired_interval","stale_native_metadata") else "unavailable")
        self._identity(payload)
        if (payload.get("calculation_version") != self.model_version or payload.get("estimated") is not True
                or payload.get("interval") != "15m" or payload.get("unit") != "relative_density"
                or payload.get("quote_asset") != "USDT"):
            raise ValueError("expected estimated native closed USDT surface")
        if not payload.get("available") or not payload.get("model_effective_at"):
            return self._missing("closed_density_unavailable",received_at_ms,at,revision=revision)
        end = _time(payload["model_effective_at"])+1
        if end % STEP_MS or not end <= _time(payload["generated_at"]) <= received_at_ms:
            raise ValueError("invalid closed heatmap or publication clocks")
        if payload.get("stale") or (payload.get("model_quality") or {}).get("collection_failed"):
            return self._missing("stale_or_failed_collection",received_at_ms,at,end=end,revision=revision,status="stale")
        columns = payload["columns"]
        if not 1 <= len(columns) <= 672:
            raise ValueError("invalid length of heatmap history")
        latest = [col for col in columns if col.get("timestamp") == payload["model_effective_at"]]
        if len(latest) != 1:
            return self._missing("missing_unique_effective_column",received_at_ms,at,end=end,revision=revision)
        col = latest[0]
        if any(col.get(s+"_density") is None for s in _SIDES):
            return self._missing("effective_density_unavailable",received_at_ms,at,end=end,revision=revision)
        norm = payload["normalization"]
        if (norm.get("reference_unit") != "modeled_base_quantity" or norm.get("method") not in
                ("shared_source_window_peak","full_inventory_shared_window_peak","shared_requested_window_peak")):
            raise ValueError("unknown mass normalization")
        scale = _d(norm["reference"])
        if scale < 0:
            raise ValueError("negative mass scale")
        with localcontext(_CONTEXT):
            # Public/display columns retain the cell mass divided by this shared reference.
            # colour_density_reference is a rendering attribute and never prices a cell.
            raster = {k:col[k] for k in ("price_min","price_max","price_bins")}
            if col.get("price_edges") is not None:
                raster["price_edges"] = col["price_edges"]
            for side in _SIDES:
                cells = col[side+"_density"]
                if not isinstance(cells,(list,tuple)) or not 1 <= len(cells) <= _MAX_BINS:
                    raise ValueError("invalid cell count")
                values = tuple(map(_d,cells))
                if any(x < 0 or x > 1 for x in values) or (not scale and any(values)):
                    raise ValueError("invalid normalized cell or missing normalization scale")
                raster[side] = tuple(x*scale for x in values)
            # Prefer exact stored masses over inverse normalization if the native grid is available.
            state = payload.get("model_state")
            if state and not payload.get("display_projection"):
                if state["symbol"] != self.book.symbol or state["version"] != self.model_version or state["venue"] != self.book.venue:
                    raise ValueError("foreign model state")
                last = state["history"][-1] if state["history"] else None
                if last is None or last["time"] != end-1:
                    return self._missing("latest_inventory_unavailable",received_at_ms,at,end=end,revision=revision)
                if any(last[key] != col[key] for key in ("price_bins","price_min","price_max")):
                    raise ValueError("model state and public grid disagree")
                for side in _SIDES:
                    raster[side] = last[side+"_raw"]
            model_config = payload.get("methodology")
            if not isinstance(model_config, Mapping) or not model_config.get("parameters"):
                return self._missing("model_configuration_unavailable",received_at_ms,at,end=end,revision=revision)
            config_id = canonical_hash(model_config)
            norm_id = stable_id(norm["method"],scale,norm.get("revision"),col.get("grid_epoch"),
                                (payload.get("display_projection") or {}).get("version"))
            lineage = ()
            catalog_id = None
            if self.book.venue == "bybit":
                if not payload.get("native_capture_hash") or not quality.get("latest_input_hash") or not quality.get("source_capture_hash"):
                    return self._missing("native_lineage_unavailable",received_at_ms,at,end=end,revision=revision)
                if quality.get("created_cohorts") == 0:
                    return self._missing("unlocalized_initial_oi",received_at_ms,at,end=end,revision=revision,status="warmup")
                if quality.get("gap_count") and quality.get("localized_base_quantity") == 0:
                    return self._missing("unlocalized_after_gap",received_at_ms,at,end=end,revision=revision,status="warmup")
                # Identical economic inputs delivered twice conserve the original publication.
                lineage = (quality["latest_input_hash"],quality["source_capture_hash"])
                catalog_id = quality.get("source_universe_snapshot_id")
                if catalog_id is not None and self._listing is None:
                    return self._missing("bybit_listing_scope_required",received_at_ms,at,end=end,revision=revision)
                if self._listing:
                    native = model_config.get("native_metadata") or {}
                    if not _catalog_hash(catalog_id) or not _same_listing(native, self._listing):
                        return self._missing("native_listing_proof_mismatch",received_at_ms,at,end=end,revision=revision)
            return self._publish(raster,col.get("mark_price"),end,received_at_ms,at,revision,config_id,norm_id,lineage,
                                 universe_snapshot_id=catalog_id)

    def from_forecast(self, payload: Mapping, *, received_at_ms: int, available_at_ms: int | None = None,
                      revision: int = 1) -> ZoneFrame:
        """Consume the immutable V2.5 research export completed with an actual publication receipt."""
        at = self._clock_pair(received_at_ms,available_at_ms)
        if self.book.venue != "binance":
            return self._missing("native_heatmap_unavailable",received_at_ms,at,revision=revision)
        self._identity(payload)
        if (payload.get("model_version") != VERSION or payload.get("schema_version") != "liquidation_research_forecast.v1"
                or payload.get("forecast_kind") != "published_closed_interval_scenario"):
            raise ValueError("unsupported research forecast")
        if not all(payload.get(k) for k in ("published_at","effective_at","calculated_at","state_hash","source_hash","config_hash")):
            return self._missing("publication_or_lineage_unavailable",received_at_ms,at,revision=revision)
        if payload.get("configuration") is not None and digest(payload["configuration"]) != payload["config_hash"]:
            raise ValueError("research forecast configuration hash mismatch")
        _, calculated, _ = _publication(payload)
        end = _time(payload["effective_at"])+1
        if end % STEP_MS or not end <= _time(payload["calculated_at"]) <= _time(payload["published_at"]) <= received_at_ms:
            raise ValueError("research forecast publication clock mismatch")
        if payload.get("raw_density") is None:
            return self._missing("latest_inventory_unavailable",received_at_ms,at,end=end,revision=revision)
        mark = None
        if "source_data" in payload or "arrived_at" in payload:
            # Reuse P0 clock/hash checks whenever the archive includes its input lineage.
            reason = _known_inputs(payload,calculated)
            if reason:
                return self._missing(reason,received_at_ms,at,end=end,revision=revision)
            marks = [o["raw"][4] for o in observation_rows(payload) if o["source"] == "mark_price_klines"
                     and o["period_end_ms"] == end]
            if len(marks) == 1:
                mark = _d(marks[0])
        with localcontext(_CONTEXT):
            return self._publish(payload["raw_density"],mark,end,received_at_ms,at,revision,payload["config_hash"],
                                 stable_id("raw_forecast",payload["config_hash"]),lineage=(payload["state_hash"],payload["source_hash"]))

    def _publish(self, raster, mark, end, received, at, revision, config_id, norm_id, lineage=(), *, universe_snapshot_id=None):
        if type(revision) is not int or not 1 <= revision < 2**31:
            raise ValueError("invalid source revision")
        edges,sides = _bins(raster)
        if self.config.minimum_percentile is not None and len(edges)-1 < self.config.min_percentile_bins:
            return self._missing("insufficient_percentile_population",received,at,end=end,revision=revision)
        if at >= end+self.config.ttl_ms:
            return self._missing("model_effective_ttl_elapsed",received,at,end=end,revision=revision,status="stale")
        expiry = end+self.config.ttl_ms
        if self._listing:
            if not _catalog_hash(universe_snapshot_id):
                raise ValueError("catalog-bound cluster capture lacks universe snapshot")
            if self._listing.delivery_time_ms is not None:
                expiry = min(expiry, self._listing.delivery_time_ms)
            if end-STEP_MS < self._listing.launch_time_ms:
                return self._missing("outside_contract_lifetime",received,at,end=end,revision=revision)
            if at >= expiry:
                return self._missing("outside_contract_lifetime",received,at,end=end,revision=revision,status="stale")
        mark = None if mark is None else _d(mark)
        if mark is not None and mark <= 0:
            raise ValueError("invalid aligned Mark")
        sid = stable_id(self.book.book,self.model_version,end,config_id,norm_id,edges,sides,mark,lineage)
        old = self.latest
        if old and old.status == "valid":
            if end < old.effective_ms:
                raise ValueError("replay earlier effective heatmaps in a fresh source")
            if end == old.effective_ms:
                if old.snapshot_id == sid and revision == old.revision:
                    return old  # polling the same inventory never extends evidence or its lifetime
                if revision <= old.revision:
                    raise ValueError("conflicting heatmap revision")
                old = self._before
        contiguous = bool(old and old.status == "valid" and old.model_config_hash == config_id
                          and end == old.effective_ms+STEP_MS and at-old.available_at_ms <= self.config.max_observation_gap_ms
                          and at < old.effective_ms+self.config.ttl_ms)
        prior = old.clusters if contiguous else ()
        bands = _extract(self.config,edges,sides)
        links = []
        for band in bands:
            linked = []
            for z in prior:
                if z.source_side != band.side:
                    continue
                overlap = min(z.upper,band.upper) - max(z.lower,band.lower)
                if overlap > 0 or abs(z.center-band.center) <= self.config.link_distance_bins*min(z.bin_width,band.resolution):
                    linked.append(z)
            links.append(linked)
        children = {}
        for linked in links:
            for z in linked:
                children[z.cluster_id] = children.get(z.cluster_id,0)+1
        peak = max(max(values) for values in sides.values())
        zones = []
        for band,linked in zip(bands,links):
            keep = linked[0] if len(linked)==1 and children[linked[0].cluster_id]==1 else None
            parents = tuple(sorted(z.cluster_id for z in linked))
            identity = keep.cluster_id if keep else stable_id(self.book.book, config_id, self.config_hash, end,
                                                               band.side,band.lower,band.upper,parents,revision)
            zones.append(Zone(self.book,"MARK",identity,(keep.cluster_version if keep else 0)+revision,band.lower,band.upper,band.center,
                              "heatmap","estimated",band.side,sid,band.quantity,band.score,band.percentile,
                              "modeled_base_quantity",band.resolution,keep.first_seen_at_ms if keep else at,at,
                              keep.observed_since_ms if keep else at,at,expiry,
                              self.model_version,config_id,self.config_hash,EXTRACTOR,keep.parent_ids if keep else parents,
                              _relative(band.lower,band.upper,mark),mark,band.bins,norm_id,
                              keep.observations+1 if keep else 1,peak,len(edges)-1,tuple(lineage)))
        frame = ZoneFrame(self.book,"MARK",end,received,at,sid,tuple(zones),revision=revision,clock_kind=self.clock_kind,
                          config_hash=self.config_hash,model_version=self.model_version,model_config_hash=config_id,
                          valid_until_ms=expiry,bybit_listing_identity=self._listing_identity,
                          universe_snapshot_id=universe_snapshot_id)
        self._save_capture(end,received,at,revision,None,model_config_hash=config_id,normalization_id=norm_id,
                           source_refs=tuple(lineage),mark=mark,raster={"price_min":edges[0],"price_max":edges[-1],
                           "price_bins":len(edges)-1,"price_edges":edges,**sides})
        if self._listing:
            self._capture["universe_snapshot_id"] = universe_snapshot_id
        self.latest, self._before = frame, old
        return frame


class PivotClusterSource:
    """Expose the legacy low-wick/body and high-body/wick pivot geometry as a price proxy.

    Inputs must be consecutive closed candles in publication order. Corrections replay
    from a prior input checkpoint. Tied extrema qualify, matching core.pivot_low/high.
    """
    def __init__(self, book: Book, timeframe_minutes: int, price_basis: str, *, swing_length: int = 20,
                 max_per_side: int = 5, ttl_bars: int = 48):
        self.book = require_book(book)
        if (type(timeframe_minutes) is not int or not 1 <= timeframe_minutes <= 1440
                or price_basis not in ("MARK","LAST","INDEX")):
            raise ValueError("invalid pivot series")
        if any(type(v) is not int or not 1 <= v <= limit for v,limit in
               ((swing_length,128),(max_per_side,64),(ttl_bars,10_080))):
            raise ValueError("invalid pivot lookback or retention")
        self.timeframe_minutes, self.price_basis = timeframe_minutes, price_basis
        self.swing_length, self.max_per_side = swing_length, max_per_side
        self.ttl_ms = timeframe_minutes*60_000*ttl_bars
        self.config_hash = stable_id(PIVOT_SOURCE,timeframe_minutes,price_basis,swing_length,max_per_side,ttl_bars)
        self._candles = deque(maxlen=2*swing_length+1)
        self.latest: ZoneFrame | None = None
        self._clock_kind = None

    def checkpoint(self):
        body = {"version": PIVOT_SOURCE, "book": self.book.book, "config_hash": self.config_hash,
                "candles": [wire(c) for c in self._candles], "latest": wire(self.latest)}
        return {**body, "checksum": canonical_hash(body)}

    def restore(self, checkpoint: Mapping):
        body = _checkpoint_body(checkpoint,self.book,self.config_hash,PIVOT_SOURCE)
        latest = None if body["latest"] is None else ZoneFrame.from_dict(body["latest"])
        if len(body["candles"]) > self._candles.maxlen:
            raise ValueError("oversize pivot checkpoint")
        candles = [Candle.from_dict(c) for c in body["candles"]]
        if (any((c.book,c.timeframe_minutes,c.price_basis) != (self.book,self.timeframe_minutes,self.price_basis)
                for c in candles) or bool(candles) != (latest is not None)
                or latest and (latest.effective_ms != candles[-1].end_ms or latest.book != self.book
                               or latest.config_hash != self.config_hash or latest.source_type != "pivot")):
            raise ValueError("incompatible pivot checkpoint")
        self._candles = deque(candles,maxlen=self._candles.maxlen)
        self.latest, self._clock_kind = latest, (candles[-1].clock_kind if candles else None)

    def push(self, candle: Candle) -> ZoneFrame:
        if (candle.book,candle.timeframe_minutes,candle.price_basis) != (self.book,self.timeframe_minutes,self.price_basis):
            raise ValueError("pivot source received incompatible candle")
        if not candle.closed:
            raise ValueError("pivot source requires closed candles")
        if self._clock_kind not in (None,candle.clock_kind):
            raise ValueError("cannot mix price clock provenance")
        self._clock_kind = candle.clock_kind
        gap = False
        if self.latest:
            if candle == self._candles[-1]:
                return self.latest
            if candle.start_ms < self.latest.effective_ms or candle.available_at_ms < self.latest.available_at_ms:
                raise ValueError("replay old price revisions from the previous input checkpoint")
            gap = candle.start_ms != self.latest.effective_ms
        if gap:
            self._candles.clear()
        self._candles.append(candle)
        at = candle.available_at_ms
        sid = stable_id(PIVOT_SOURCE,self.config_hash,tuple(c.evidence_id for c in self._candles))
        active = []
        if not gap and self.latest:
            for z in self.latest.clusters:
                if (z.valid_until_ms <= at or z.source_side == "pivot_low" and candle.close < z.lower
                        or z.source_side == "pivot_high" and candle.close > z.upper):
                    continue
                active.append(replace(z,last_seen_at_ms=at,available_at_ms=at,observations=z.observations+1,
                                      cluster_version=z.cluster_version+1,reference_price=candle.close,
                                      side_at_reference=_relative(z.lower,z.upper,candle.close),snapshot_id=sid))
        ready = len(self._candles) == self._candles.maxlen
        if ready and at < candle.end_ms+self.ttl_ms:
            p = self._candles[self.swing_length]
            sides = []
            if p.low == min(c.low for c in self._candles):
                sides.append(("pivot_low",p.low,min(p.open,p.close)))
            if p.high == max(c.high for c in self._candles):
                sides.append(("pivot_high",max(p.open,p.close),p.high))
            for side,lo,hi in sides:
                cluster_id = stable_id(self.book.book,self.config_hash,p.start_ms,side)
                with localcontext(_CONTEXT):
                    center = (lo+hi)/2
                z = Zone(self.book,self.price_basis,cluster_id,1,lo,hi,center,"pivot","proxy",side,sid,
                         None,None,None,"price_proxy",None,at,at,at,at,candle.end_ms+self.ttl_ms,
                         PIVOT_SOURCE,self.config_hash,self.config_hash,"confirmed_wick_body.v1",
                         side_at_reference=_relative(lo,hi,candle.close),reference_price=candle.close,
                         source_refs=(p.evidence_id,sid))
                active.append(z)
                same = [item for item in active if item.source_side == side]
                if len(same)>self.max_per_side:
                    active.remove(same[0])
        status,reasons = ("valid",()) if ready else ("warmup",("right_confirmed_pivot_warmup",))
        if gap:
            reasons = ("source_candle_gap",*reasons)
        if at >= candle.end_ms+self.ttl_ms:
            active, status, reasons = [], "stale", ("pivot_candle_ttl_elapsed",)
        self.latest = ZoneFrame(self.book,self.price_basis,candle.end_ms,candle.received_at_ms,at,sid,tuple(active),
                                status,reasons,candle.revision,candle.clock_kind,"pivot",self.timeframe_minutes,
                                self.config_hash,PIVOT_SOURCE,self.config_hash,
                                valid_until_ms=candle.end_ms+self.ttl_ms)
        return self.latest
