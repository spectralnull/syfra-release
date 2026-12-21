"""Point-in-time membership of Bybit's public crypto USDT linear perpetual universe."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import InitVar, dataclass, field
from decimal import Decimal, InvalidOperation
import gzip
from hashlib import sha256
import json
from pathlib import Path
from time import time_ns
from types import MappingProxyType
from urllib.parse import unquote

from quantinsight.data.exchanges.bybit.endpoints import BybitMarketRestEndpoint
from quantinsight.market_data.models import Exchange, ExchangeProduct

VERSION = "bybit.crypto_usdt_linear_universe.v1"
ENDPOINT = BybitMarketRestEndpoint.INSTRUMENTS_INFO.value


def _clock(value: int) -> int:
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError("expected UTC Unix milliseconds")
    return value


def _venue_ms(value) -> int:
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value)
    return _clock(value)


def _now_ms():
    # The first integral millisecond at or after reception.
    return (time_ns() + 999_999) // 1_000_000


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


class UniverseUnavailable(ValueError):
    """No complete, timely snapshot or eligible instrument was known at the cut."""


@dataclass(frozen=True, slots=True)
class BybitContract:
    symbol: str
    base_asset: str
    quote_asset: str
    settlement_asset: str
    tick_size: Decimal
    quantity_step: Decimal
    minimum_quantity: Decimal
    minimum_notional: Decimal
    launch_time_ms: int
    delivery_time_ms: int | None
    symbol_type: str
    symbol_id: int | None

    def __post_init__(self):
        if self.symbol_type not in ("", "innovation"):
            raise ValueError("invalid crypto USDT perpetual identity")
        self._validate_linear()

    def _validate_linear(self):
        if (self.quote_asset != "USDT" or self.settlement_asset != "USDT"
                or not isinstance(self.base_asset, str)
                or not self.base_asset.isalnum() or self.base_asset.upper() != self.base_asset
                or self.symbol != self.base_asset + "USDT"):
            raise ValueError("invalid crypto USDT perpetual identity")
        if self.symbol_id is not None and (type(self.symbol_id) is not int or self.symbol_id <= 0):
            raise ValueError("invalid native symbol ID")
        if not _clock(self.launch_time_ms):
            raise ValueError("missing launch time")
        if self.delivery_time_ms is not None and _clock(self.delivery_time_ms) <= self.launch_time_ms:
            raise ValueError("invalid delivery time")
        for number in (self.tick_size, self.quantity_step, self.minimum_quantity, self.minimum_notional):
            if not isinstance(number, Decimal) or not number.is_finite() or number <= 0:
                raise ValueError("expected positive instrument filters")

    @property
    def book_key(self):
        return f"bybit:linear:{self.symbol}"

    def check_native(self, row, *, observed_at_ms):
        """Verify that a fresh venue row still describes this exact listing and filter vintage."""
        at = _clock(observed_at_ms)
        if not isinstance(row, Mapping) or row.get("symbol") != self.symbol:
            raise UniverseUnavailable("native_contract_identity_differs")
        contract, reason = _admit(row, at, at)
        if reason:
            raise UniverseUnavailable(reason)
        if contract != self:
            raise UniverseUnavailable("native_contract_metadata_changed")


def _positive(raw, name):
    if not isinstance(raw, Mapping) or not isinstance(raw.get(name), str):
        raise ValueError(f"missing {name}")
    value = Decimal(raw[name])
    if not value.is_finite() or value <= 0:
        raise ValueError(f"invalid {name}")
    return value


def _classification(row):
    kind = row.get("symbolType")
    if kind not in ("", "innovation"):
        if kind in ("commodity", "stock", "forex", "ETF", "xstocks", "mstocks"):
            return "tradfi_" + kind.lower()
        return "unclassified_symbol_type"
    if row.get("marketRegion") or row.get("underlyingTicker"):
        return "tradfi_underlying"
    return None


def _listing_period(row, observed_at, published_at):
    if row.get("status") != "Trading":
        return None, "not_trading"
    if row.get("isPreListing") is not False or row.get("preListingInfo") is not None:
        return None, "prelisting_or_unverified"
    try:
        launch = _venue_ms(row.get("launchTime"))
        delivery = _venue_ms(row.get("deliveryTime")) or None
    except ValueError:
        return None, "incomplete_instrument_metadata"
    if not launch or launch > observed_at:
        return None, "unverified_launch"
    if delivery is not None and delivery <= published_at:
        return None, "past_delivery_time"
    return (launch, delivery), None


def _admit(row, observed_at, published_at):
    reason = _classification(row)
    if reason:
        return None, reason
    if row.get("contractType") != "LinearPerpetual":
        return None, "dated_linear_future" if row.get("contractType") == "LinearFutures" else "other_contract_type"
    if row.get("quoteCoin") != "USDT" or row.get("settleCoin") != "USDT":
        usdc = row.get("quoteCoin") == row.get("settleCoin") == "USDC"
        return None, "usdc_perpetual" if usdc else "other_quote_or_settlement"
    period, reason = _listing_period(row, observed_at, published_at)
    if reason:
        return None, reason
    base, symbol = row.get("baseCoin"), row["symbol"]
    if not isinstance(base, str) or not base.isalnum() or symbol != base + "USDT" or base != base.upper():
        return None, "unverified_native_identity"
    try:
        launch, delivery = period
        symbol_id = row.get("symbolId")
        if symbol_id is not None and (type(symbol_id) is not int or symbol_id <= 0):
            return None, "unverified_native_identity"
        lot = row["lotSizeFilter"]
        contract = BybitContract(symbol, base, "USDT", "USDT", _positive(row["priceFilter"], "tickSize"),
                                 _positive(lot, "qtyStep"), _positive(lot, "minOrderQty"),
                                 _positive(lot, "minNotionalValue"), launch, delivery, row["symbolType"], symbol_id)
    except (KeyError, InvalidOperation, ValueError):
        return None, "incomplete_instrument_metadata"
    return contract, None


@dataclass(frozen=True, slots=True)
class BybitUniverseSnapshot:
    """All cursor pages at a publication cut. Raw venue responses are pinned in the snapshot hash."""
    started_at_ms: int
    available_at_ms: int
    page_size: int
    _page_json: tuple[str, ...] = field(repr=False)
    _publish_clock: InitVar[Callable[[], int] | None] = None
    members: tuple[BybitContract, ...] = field(init=False, repr=False)
    _by_symbol: Mapping[str, BybitContract] = field(init=False, repr=False, compare=False)
    exclusions: Mapping[str, str] = field(init=False, repr=False)
    outside_crypto_bases: tuple[str, ...] = field(init=False)
    observed_from_ms: int = field(init=False)
    observed_until_ms: int = field(init=False)
    snapshot_id: str = field(init=False)

    def __post_init__(self, _publish_clock):
        start, end = _clock(self.started_at_ms), _clock(self.available_at_ms)
        if start > end or not self._page_json or type(self.page_size) is not int or not 1 <= self.page_size <= 1000:
            raise ValueError("invalid Bybit universe traversal")
        cursor = ""
        received = start
        seen_cursors, seen_symbols, other_crypto = set(), set(), set()
        clocks, members, exclusions = [], [], {}
        for page_number, encoded in enumerate(self._page_json):
            page = json.loads(encoded)
            if type(page["request_cursor"]) is not str or page["request_cursor"] != cursor or (page_number and not cursor):
                raise ValueError("missing or unordered Bybit catalog page")
            received_at = _clock(page["received_at_ms"])
            if not received <= received_at <= end:
                raise ValueError("catalog receipt clocks outside traversal")
            received = received_at
            payload = page["response"]
            result = payload["result"]
            observed = _venue_ms(payload["time"])
            if (str(payload.get("retCode")) != "0" or observed <= 0 or observed > received_at
                    or result.get("category") != "linear" or not isinstance(result.get("list"), list)
                    or len(result["list"]) > self.page_size or not isinstance(result.get("nextPageCursor"), str)):
                raise ValueError("unverified Bybit linear catalog page")
            clocks.append(observed)
            cursor = result["nextPageCursor"]
            if cursor and (unquote(cursor) in seen_cursors or not result["list"]):
                raise ValueError("Bybit universe cursor did not advance")
            if cursor:
                seen_cursors.add(unquote(cursor))
            for row in result["list"]:
                symbol = row.get("symbol") if isinstance(row, Mapping) else None
                if not isinstance(symbol, str) or not symbol or symbol != symbol.strip() or symbol in seen_symbols:
                    raise ValueError("missing or duplicate symbol during Bybit universe traversal")
                seen_symbols.add(symbol)
                contract, reason = _admit(row, observed, end)
                if contract:
                    members.append(contract)
                else:
                    exclusions[symbol] = reason
                    if (reason in {"dated_linear_future", "usdc_perpetual", "other_quote_or_settlement"}
                            and isinstance(row.get("baseCoin"), str) and row["baseCoin"]):
                        period, _ = _listing_period(row, observed, end)
                        if period is not None:
                            other_crypto.add((row["baseCoin"], period[1]))
        if cursor or not seen_symbols:
            raise ValueError("empty or unfinished Bybit universe traversal")
        if _publish_clock is not None:
            published = _clock(_publish_clock())
            if published < end:
                raise ValueError("publication clock regressed")
            object.__setattr__(self, "available_at_ms", published)
            for contract in members:
                if contract.delivery_time_ms is not None and contract.delivery_time_ms <= published:
                    exclusions[contract.symbol] = "past_delivery_time"
            members = [contract for contract in members if contract.symbol not in exclusions]
        object.__setattr__(self, "members", tuple(sorted(members, key=lambda m: m.symbol)))
        object.__setattr__(self, "_by_symbol", MappingProxyType({member.symbol: member for member in members}))
        object.__setattr__(self, "exclusions", MappingProxyType(exclusions))
        active_bases = {base for base, delivery in other_crypto
                        if delivery is None or delivery > self.available_at_ms}
        object.__setattr__(self, "outside_crypto_bases", tuple(sorted(active_bases - {m.base_asset for m in members})))
        object.__setattr__(self, "observed_from_ms", min(clocks))
        object.__setattr__(self, "observed_until_ms", max(clocks))
        object.__setattr__(self, "snapshot_id", sha256(_json(self._wire()).encode()).hexdigest())

    @property
    def observation_rank(self):
        """Prefer the freshest traversal. Late receipt alone cannot supersede fresher evidence."""
        return self.observed_from_ms, self.observed_until_ms, self.started_at_ms, self.available_at_ms

    @property
    def symbols(self):
        return tuple(m.symbol for m in self.members)

    def summary(self):
        return {"snapshot_id": self.snapshot_id, "available_at_ms": self.available_at_ms,
                "observed_from_ms": self.observed_from_ms, "observed_until_ms": self.observed_until_ms,
                "pages": len(self._page_json), "raw_contracts": len(self.members) + len(self.exclusions),
                "admitted_contracts": len(self.members), "excluded": dict(sorted(Counter(self.exclusions.values()).items())),
                "crypto_bases_only_in_other_linear_products": list(self.outside_crypto_bases)}

    def _wire(self):
        return {"version": VERSION, "endpoint": ENDPOINT, "category": "linear", "page_size": self.page_size,
                "started_at_ms": self.started_at_ms, "available_at_ms": self.available_at_ms,
                "pages": [json.loads(p) for p in self._page_json]}

    def to_dict(self):
        return {**self._wire(), "snapshot_id": self.snapshot_id}

    @classmethod
    def from_dict(cls, wire):
        if isinstance(wire, Mapping) and wire.get("assetClass") == "stock_perpetuals":
            return BybitStockSnapshot(_json(wire))
        if (set(wire) != {"version", "endpoint", "category", "page_size", "started_at_ms", "available_at_ms",
                           "pages", "snapshot_id"} or wire["version"] != VERSION
                or wire["endpoint"] != ENDPOINT or wire["category"] != "linear"):
            raise ValueError("unsupported Bybit universe schema or source")
        result = cls(wire["started_at_ms"], wire["available_at_ms"], wire["page_size"],
                     tuple(_json(p) for p in wire["pages"]))
        if result.snapshot_id != wire["snapshot_id"]:
            raise ValueError("Bybit universe snapshot hash mismatch")
        return result

    def stock_catalog(self, reviews=(), *, schedules=(), events=(), environment="mainnet"):
        """Explicit second view of the full traversal. Never changes crypto membership."""
        from .stock_perpetuals import build_catalog
        rows = [row for p in self._page_json for row in json.loads(p)["response"]["result"]["list"]]
        return build_catalog("bybit", rows, reviews, self.available_at_ms, environment=environment,
                             observed_at_ms=self.observed_from_ms, schedules=schedules, events=events)

    def _check_cut(self, decision_at_ms, max_age_ms):
        if _clock(decision_at_ms) < self.available_at_ms:
            raise UniverseUnavailable("universe_not_yet_available")
        if decision_at_ms - self.observed_from_ms > _clock(max_age_ms):
            raise UniverseUnavailable("universe_stale")

    def members_at(self, decision_at_ms, *, max_age_ms):
        self._check_cut(decision_at_ms, max_age_ms)
        return tuple(m for m in self.members if m.delivery_time_ms is None or decision_at_ms < m.delivery_time_ms)

    def contract_at(self, symbol, *, decision_at_ms, max_age_ms):
        self._check_cut(decision_at_ms, max_age_ms)
        member = self._by_symbol.get(symbol)
        if member is None:
            raise UniverseUnavailable(self.exclusions.get(symbol, "not_in_observed_catalog"))
        if member.delivery_time_ms is not None and decision_at_ms >= member.delivery_time_ms:
            raise UniverseUnavailable("past_delivery_time")
        return member

    def activate(self, decision_at_ms, *, max_age_ms):
        from quantinsight.trade_flow import bybit_linear_books
        return bybit_linear_books(self.members_at(decision_at_ms, max_age_ms=max_age_ms))


def load_bybit_universe(path: str | Path) -> BybitUniverseSnapshot:
    """Load an archived JSON or gzip JSON catalog and verify its complete traversal and digest."""
    path = Path(path)
    source = gzip.open if path.suffix == ".gz" else open
    with source(path, "rt", encoding="utf-8") as handle:
        return BybitUniverseSnapshot.from_dict(json.load(handle))


def bybit_universe_at(snapshots: Iterable[BybitUniverseSnapshot | BybitStockSnapshot], *, decision_at_ms: int,
                      max_age_ms: int, asset_class="crypto") -> BybitUniverseSnapshot | BybitStockSnapshot:
    """Choose the newest observed catalog actually published by the decision time."""
    _clock(decision_at_ms)
    _clock(max_age_ms)
    latest = None
    ambiguous = False
    if asset_class not in ("crypto", "stock_perpetuals"):
        raise ValueError("unknown Bybit asset class")
    for candidate in snapshots:
        if isinstance(candidate, BybitStockSnapshot) != (asset_class == "stock_perpetuals"):
            continue
        if candidate.available_at_ms > decision_at_ms:
            continue
        rank = candidate.observation_rank
        if latest is None or rank > latest[0]:
            latest = rank, candidate
            ambiguous = False
        elif rank == latest[0] and candidate.snapshot_id != latest[1].snapshot_id:
            ambiguous = True
    if ambiguous:
        raise UniverseUnavailable("ambiguous_universe_revision")
    if latest is None:
        raise UniverseUnavailable("no_universe_snapshot_at_decision")
    latest[1]._check_cut(decision_at_ms, max_age_ms)
    return latest[1]


def capture_bybit_universe(provider=None, *, clock_ms=_now_ms, page_size=500) -> BybitUniverseSnapshot:
    """Capture the complete default linear catalog using the normalized provider's cursor and retry policy."""
    if provider is None:
        import requests
        from quantinsight.data.providers.normalized_rest import BybitNormalizedProvider
        with requests.Session() as session:
            return capture_bybit_universe(BybitNormalizedProvider(session=session), clock_ms=clock_ms, page_size=page_size)
    start = _clock(clock_ms())
    pages = []
    for cursor, payload in provider.instrument_pages(exchange=Exchange.BYBIT, product=ExchangeProduct.PERPETUALS,
                                                    page_size=page_size):
        pages.append(_json({"request_cursor": cursor, "received_at_ms": _clock(clock_ms()), "response": payload}))
    return BybitUniverseSnapshot(start, _clock(clock_ms()), page_size, tuple(pages), _publish_clock=clock_ms)


@dataclass(frozen=True, slots=True)
class BybitStockContract(BybitContract):
    """Separate constructor and native check. Crypto admission remains unchanged."""
    stock_revision: str
    underlying_ticker: str
    full_name: str
    region: str
    units_per_contract: Decimal
    regular_from_ms: int
    native_launch_ms: int

    def __post_init__(self):
        self._validate_linear()
        if (self.symbol_type != "stock" or self.symbol_id is None or not self.underlying_ticker
                or not self.full_name or not self.region or not self.stock_revision
                or not self.units_per_contract.is_finite() or self.units_per_contract <= 0
                or not 0 < _clock(self.native_launch_ms) <= _clock(self.regular_from_ms)):
            raise ValueError("invalid stock USDT perpetual identity")

    @property
    def book_key(self):
        from quantinsight.trade_flow.domain import stock_book_key
        return stock_book_key(self.symbol, self.stock_revision)

    def check_native(self, row, *, observed_at_ms):
        from .stock_perpetuals import _bybit
        at = _clock(observed_at_ms)
        if (at < self.regular_from_ms or (self.delivery_time_ms is not None and at >= self.delivery_time_ms)
                or not isinstance(row, Mapping) or row.get("symbol") != self.symbol
                or str(row.get("symbolId")) != str(self.symbol_id)):
            raise UniverseUnavailable("native_contract_identity_differs")
        try:
            native = _bybit(row, at, at)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise UniverseUnavailable("unverified_native_contract") from exc
        if ((native["underlyingTicker"], native["marketRegion"], native["fullName"], native["launchTimeMs"])
                != (self.underlying_ticker, self.region, self.full_name, self.native_launch_ms)
                or tuple(Decimal(native[k]) for k in ("tickSize", "qtyStep", "minQty", "minNotional")) != (
                    self.tick_size, self.quantity_step, self.minimum_quantity, self.minimum_notional)):
            raise UniverseUnavailable("native_contract_metadata_changed")


@dataclass(frozen=True, slots=True)
class BybitStockSnapshot:
    """Immutable stock catalog implementing the worker's snapshot interface."""
    _encoded: str = field(repr=False)
    members: tuple[BybitStockContract, ...] = field(init=False, repr=False)
    available_at_ms: int = field(init=False)
    observed_from_ms: int = field(init=False)
    snapshot_id: str = field(init=False)
    exclusions: Mapping[str, str] = field(init=False, repr=False)

    def __post_init__(self):
        from .stock_perpetuals import _verify, CLASS, PRODUCT
        catalog = self.to_dict()
        _verify(catalog)
        if (catalog["exchange"] != "bybit" or not 0 < _clock(catalog["observedAtMs"])
                <= _clock(catalog["availableAtMs"])):
            raise ValueError("expected a published Bybit stock catalog")
        contracts = []
        for symbol, r in sorted(catalog["listings"].items()):
            if (symbol != r["symbol"] or r["exchange"] != "bybit" or r["assetClass"] != CLASS
                    or r["environment"] != catalog["environment"] or r["product"] != PRODUCT):
                raise ValueError("stock listing scope differs")
            contracts.append(BybitStockContract(
                symbol, r["baseAsset"], r["quoteAsset"], r["settlementAsset"], Decimal(r["tickSize"]),
                Decimal(r["qtyStep"]), Decimal(r["minQty"]), Decimal(r["minNotional"]),
                r["regularFromMs"], r["validUntilMs"], "stock", int(r["listingId"]), r["revision"],
                r["underlyingTicker"], r["fullName"], r["marketRegion"], Decimal(r["unitsPerContract"]),
                r["regularFromMs"], r["launchTimeMs"]))
        object.__setattr__(self, "members", tuple(contracts))
        object.__setattr__(self, "exclusions", MappingProxyType(catalog["excluded"]))
        object.__setattr__(self, "available_at_ms", catalog["availableAtMs"])
        object.__setattr__(self, "observed_from_ms", catalog["observedAtMs"])
        object.__setattr__(self, "snapshot_id", catalog["revision"])

    def to_dict(self):
        return json.loads(self._encoded)

    @property
    def symbols(self):
        return tuple(m.symbol for m in self.members)

    @property
    def observation_rank(self):
        return self.observed_from_ms, self.observed_from_ms, self.observed_from_ms, self.available_at_ms

    def summary(self):
        raw = self.to_dict()
        return {"assetClass": raw["assetClass"], "snapshot_id": self.snapshot_id,
                "observed_from_ms": self.observed_from_ms, "available_at_ms": self.available_at_ms,
                "raw_contracts": raw["listedCount"], "admitted_contracts": len(self.members),
                "excluded": dict(sorted(Counter(self.exclusions.values()).items()))}

    _check_cut = BybitUniverseSnapshot._check_cut
    members_at = BybitUniverseSnapshot.members_at
    activate = BybitUniverseSnapshot.activate

    def contract_at(self, symbol, *, decision_at_ms, max_age_ms):
        for member in self.members_at(decision_at_ms, max_age_ms=max_age_ms):
            if member.symbol == symbol:
                return member
        raise UniverseUnavailable(self.exclusions.get(symbol, "not_in_observed_catalog"))
