"""TradFi USDT perpetuals with native venue identities and revision-scoped books.

The broader research universe never reclassifies an unreviewed BingX listing
as a share or infers equivalence from a display symbol or an order lot.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
import json
import re
from types import MappingProxyType

from . import stock_perpetuals as stock
from .bybit_universe import BybitUniverseSnapshot, UniverseUnavailable, _clock, _json
from .stock_sessions import coverage, session_at, timed_exit

__all__ = ["build_catalog", "select_universe", "catalog_at", "coverage", "session_at", "timed_exit",
           "PerpetualSnapshot", "PerpetualContract", "normalize_bingx_kline_rows"]

CLASS = "tradfi_perpetuals"
_BYBIT = {"stock": "stock", "ETF": "etf", "commodity": "commodity", "forex": "forex", "index": "index"}
_BINGX = {"nonCryptoStock": ("NCSK", "stock_unclassified"), "nonCryptoCommodity": ("NCCO", "commodity"),
          "nonCryptoForex": ("NCFX", "forex"), "nonCryptoStockIndex": ("NCSI", "index")}
_CLASSES = frozenset((*_BYBIT.values(), "stock_unclassified"))


def _classification(exchange, row, schedule):
    if exchange == "bybit":
        kind = _BYBIT.get(row.get("symbolType"))
        if not kind:
            raise ValueError("not_tradfi")
        if kind == "stock":
            name = stock._text(row["fullName"])
            if re.search(r"\bETF\b", name, re.I):
                return "etf"
            if stock._EXCLUDED.search(name) or not row.get("marketRegion") or not row.get("underlyingTicker"):
                return "stock_unclassified"
        return kind
    if not schedule or schedule.get("contractType") not in _BINGX:
        raise ValueError("missing_tradfi_classification")
    prefix, kind = _BINGX[schedule["contractType"]]
    # Require the schedule plus an independently matching native instrument.
    if (schedule.get("symbol") != row["symbol"] or not row["symbol"].startswith(prefix)
            or not re.fullmatch("[A-Z0-9]+-USDT", row["symbol"])
            or schedule.get("marketStatus") not in ("open", "close")):
        raise ValueError("conflicting_tradfi_classification")
    return kind


def _native_identity(kind, row, metadata, ident, evidence, at):
    venue, env, listing_id = ident
    launch = metadata["launchTimeMs"]
    name = stock._text(row.get("displayName") or row.get("fullName") or row["symbol"])
    values = dict(marketClass=kind, underlyingId=f"native:{venue}:{env}:{listing_id}:{launch}",
                  underlyingTicker=metadata.get("underlyingTicker") or metadata["baseAsset"],
                  shareClass=None, referenceMarket=metadata.get("marketRegion") or venue, issuer=name,
                  validFromMs=launch, regularFromMs=launch, validUntilMs=None,
                  unitsPerContract="1", priceFactor="1", reviewed=False, simulated=False,
                  evidenceSource=stock.SOURCE[venue], reviewedAtMs=None)
    if not evidence:
        return values
    active = [r for r in evidence if _clock(r["validFromMs"]) <= at
              and (r.get("validUntilMs") is None or at < _clock(r["validUntilMs"]))]
    if len(active) != 1:
        raise ValueError("ambiguous_or_expired_review")
    review = active[0]
    if review["kind"] == "individual_stock":
        if kind not in ("stock", "stock_unclassified"):
            raise ValueError("conflicting_tradfi_review")
        values.update(stock._identity(row, metadata, ident, active, at), marketClass="stock")
        return values
    if (review["kind"] != kind and not
            (kind in ("stock", "stock_unclassified") and review["kind"] == "etf")):
        raise ValueError("conflicting_tradfi_review")
    if (row["symbol"] != review["symbol"] or review.get("launchTimeMs", launch) != launch
            or review.get("product", stock.PRODUCT) != stock.PRODUCT
            or review.get("displayName", name) != name or type(review.get("simulated", False)) is not bool
            or (venue == "bingx" and "nativeSize" in review and
                Decimal(stock._decimal(review["nativeSize"])) != Decimal(metadata["nativeSize"]))):
        raise ValueError("review_identity_changed")
    start = max(launch, review["validFromMs"])
    values.update(marketClass=review["kind"], validFromMs=start, regularFromMs=start,
                  validUntilMs=review.get("validUntilMs"), evidenceSource=stock._text(review["source"]),
                  reviewedAtMs=review["reviewedAtMs"], reviewRevision=stock._hash(review),
                  simulated=review.get("simulated") is True, calendar=review.get("calendar"))
    # Class evidence alone must not authorize a conversion between venues.
    if "underlyingId" in review:
        if (venue == "bingx" and not {"nativeSize", "displayName"} <= review.keys()
                or venue == "bybit" and metadata.get("underlyingTicker")
                and review.get("underlyingTicker") != metadata["underlyingTicker"]):
            raise ValueError("incomplete_equivalence_evidence")
        values.update({k: stock._text(review[k]) for k in
                       ("underlyingId", "issuer", "shareClass", "referenceMarket", "underlyingTicker")})
        values.update(reviewed=True, unitsPerContract=stock._decimal(review["unitsPerContract"]),
                      priceFactor=stock._decimal(review["priceFactor"]))
    return values


def build_catalog(exchange, rows, reviews, at_ms, *, environment="mainnet", schedules=(), events=(),
                  observed_at_ms=None):
    """Build a dated full TradFi research catalog, including closed and API-restricted sessions."""
    return stock._build_catalog(CLASS, exchange, rows, reviews, at_ms, environment, schedules, events, observed_at_ms)


def select_universe(source, destination, at_ms, *, symbols=None, intersection=False, max_age_ms=7_200_000):
    return stock._select_universe(CLASS, source, destination, at_ms, symbols, intersection, max_age_ms)


def catalog_at(catalogs, at_ms, *, max_age_ms=7_200_000):
    return stock._catalog_at(CLASS, catalogs, at_ms, max_age_ms)


@dataclass(frozen=True, slots=True)
class PerpetualContract:
    exchange: str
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
    symbol_id: int
    stock_revision: str
    underlying_ticker: str
    full_name: str
    region: str
    units_per_contract: Decimal
    regular_from_ms: int
    native_launch_ms: int
    display_name: str
    native_size: Decimal | None

    def __post_init__(self):
        suffix = {"bybit": "USDT", "bingx": "-USDT"}.get(self.exchange)
        if (not suffix or not re.fullmatch("[A-Z0-9]+", self.base_asset)
                or self.symbol != self.base_asset + suffix or self.symbol_type not in _CLASSES
                or self.quote_asset != "USDT" or self.settlement_asset != "USDT" or self.symbol_id <= 0
                or not re.fullmatch("[0-9a-f]{64}", self.stock_revision)
                or not 0 < _clock(self.native_launch_ms) <= _clock(self.regular_from_ms) == self.launch_time_ms
                or self.delivery_time_ms is not None and _clock(self.delivery_time_ms) <= self.launch_time_ms):
            raise ValueError("invalid native perpetual identity")
        for n in (self.tick_size, self.quantity_step, self.minimum_quantity, self.minimum_notional,
                  self.units_per_contract):
            if not n.is_finite() or n <= 0:
                raise ValueError("invalid native perpetual filter")

    def check_native(self, row, *, observed_at_ms, schedule=None):
        """Validate a fresh native contract and its filters. Account permissions remain separate."""
        at = _clock(observed_at_ms)
        is_bybit = self.exchange == "bybit"
        id_field = "symbolId" if is_bybit else "contractId"
        if (at < self.regular_from_ms or self.delivery_time_ms is not None and at >= self.delivery_time_ms
                or not isinstance(row, Mapping) or row.get("symbol") != self.symbol
                or str(row.get(id_field)) != str(self.symbol_id)
                or row.get("displayName", self.symbol) != self.display_name):
            raise UniverseUnavailable("native_contract_identity_differs")
        try:
            kind = _classification(self.exchange, row, schedule)
            native = (stock._bybit(row, at, at, native=True) if is_bybit else
                      stock._bingx(row, schedule, at, contract_type=schedule["contractType"]))
            if not is_bybit and "updateTime" in schedule and stock._venue_ms(schedule["updateTime"]) > at:
                raise ValueError("schedule_not_available")
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise UniverseUnavailable("unverified_native_contract") from exc
        compatible = (kind == self.symbol_type or
                      kind == "stock_unclassified" and self.symbol_type in ("stock", "etf"))
        if (not compatible or native["launchTimeMs"] != self.native_launch_ms or
                is_bybit and (native["fullName"] != self.full_name or
                              native["marketRegion"] and native["marketRegion"] != self.region or
                              native["underlyingTicker"] and native["underlyingTicker"] != self.underlying_ticker)
                or not is_bybit and Decimal(native["nativeSize"]) != self.native_size
                or tuple(Decimal(native[k]) for k in ("tickSize", "qtyStep", "minQty", "minNotional")) != (
                    self.tick_size, self.quantity_step, self.minimum_quantity, self.minimum_notional)):
            raise UniverseUnavailable("native_contract_metadata_changed")

    @property
    def book_key(self):
        from quantinsight.trade_flow.domain import perpetual_book_key
        return perpetual_book_key(self.exchange, self.symbol, self.stock_revision)


@dataclass(frozen=True, slots=True)
class PerpetualSnapshot:
    """A native book scope for either venue. Existing Bybit stock tapes keep their original keys."""
    _encoded: str = field(repr=False)
    members: tuple[PerpetualContract, ...] = field(init=False, repr=False)
    available_at_ms: int = field(init=False)
    observed_from_ms: int = field(init=False)
    snapshot_id: str = field(init=False)
    exclusions: Mapping[str, str] = field(init=False, repr=False)

    @classmethod
    def from_dict(cls, catalog):
        if catalog.get("exchange") == "bybit" and catalog.get("assetClass") == stock.CLASS:
            return BybitUniverseSnapshot.from_dict(catalog)
        return cls(_json(catalog))

    def __post_init__(self):
        raw = self.to_dict()
        asset = raw.get("assetClass")
        venue = raw.get("exchange")
        if asset != CLASS and not (asset == stock.CLASS and venue == "bingx"):
            raise UniverseUnavailable("unsupported_perpetual_catalog")
        stock._verify(raw, asset)
        if not 0 < _clock(raw["observedAtMs"]) <= _clock(raw["availableAtMs"]):
            raise ValueError("invalid native catalog publication")
        contracts = []
        for symbol, r in sorted(raw["listings"].items()):
            if (symbol != r["symbol"] or r["exchange"] != venue or r["assetClass"] != asset
                    or r["environment"] != raw["environment"] or r["product"] != stock.PRODUCT
                    or r["regularFromMs"] > raw["availableAtMs"] or r["revision"] != stock._listing_revision(r)
                    or asset == CLASS and r.get("marketClass") not in _CLASSES):
                raise ValueError("native listing scope differs")
            contracts.append(PerpetualContract(
                venue, symbol, r["baseAsset"], r["quoteAsset"], r["settlementAsset"], Decimal(r["tickSize"]),
                Decimal(r["qtyStep"]), Decimal(r["minQty"]), Decimal(r["minNotional"]),
                r["regularFromMs"], r["validUntilMs"], r.get("marketClass", "stock"), int(r["listingId"]),
                r["revision"], r["underlyingTicker"], r.get("fullName") or r["displayName"],
                r.get("marketRegion") or r["referenceMarket"], Decimal(r["unitsPerContract"]),
                r["regularFromMs"], r["launchTimeMs"], r["displayName"],
                Decimal(r["nativeSize"]) if venue == "bingx" else None))
        object.__setattr__(self, "members", tuple(contracts))
        object.__setattr__(self, "exclusions", MappingProxyType(raw["excluded"]))
        object.__setattr__(self, "available_at_ms", raw["availableAtMs"])
        object.__setattr__(self, "observed_from_ms", raw["observedAtMs"])
        object.__setattr__(self, "snapshot_id", raw["revision"])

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
        return {"assetClass": raw["assetClass"], "exchange": raw["exchange"], "snapshot_id": self.snapshot_id,
                "observed_from_ms": self.observed_from_ms, "available_at_ms": self.available_at_ms,
                "raw_contracts": raw["listedCount"], "admitted_contracts": len(self.members),
                "excluded": dict(sorted(Counter(self.exclusions.values()).items()))}

    _check_cut = BybitUniverseSnapshot._check_cut
    members_at = BybitUniverseSnapshot.members_at

    def contract_at(self, symbol, *, decision_at_ms, max_age_ms):
        for member in self.members_at(decision_at_ms, max_age_ms=max_age_ms):
            if member.symbol == symbol:
                return member
        raise UniverseUnavailable(self.exclusions.get(symbol, "not_in_observed_catalog"))

    def activate(self, decision_at_ms, *, max_age_ms):
        from quantinsight.trade_flow.domain import perpetual_books
        return perpetual_books(self.members_at(decision_at_ms, max_age_ms=max_age_ms))


def normalize_bingx_kline_rows(symbol, rows, *, interval="15m", requested_at_ms, received_at_ms,
                               price_basis="LAST"):
    """Offline native REST page. LAST arrays contain open time, OHLC, base volume and optional null quote."""
    from datetime import datetime, timedelta, timezone
    from quantinsight.data.exchanges.bingx import BingXSwapRestEndpoint as Swap
    from quantinsight.data.providers.bingx_rest import BingXNormalizedProvider
    from .models import ExchangeProduct

    if (not re.fullmatch("[A-Z0-9]+-USDT", symbol) or price_basis not in ("LAST", "MARK")
            or not 0 < _clock(requested_at_ms) <= _clock(received_at_ms)):
        raise ValueError("invalid native BingX kline request")
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    start = epoch + timedelta(milliseconds=requested_at_ms)
    end = epoch + timedelta(milliseconds=received_at_ms)
    endpoint = Swap.KLINES if price_basis == "LAST" else Swap.MARK_PRICE_KLINES
    page = []
    for row in rows:
        if isinstance(row, (tuple, list)):
            if price_basis != "LAST" or len(row) not in (6, 7) or len(row) == 7 and row[6] is not None:
                raise ValueError("invalid BingX LAST array")
            row = dict(zip(("time", "open", "high", "low", "close", "volume"), row))
        if not isinstance(row, Mapping) or ("openTime" in row) != (price_basis == "MARK"):
            raise ValueError("incompatible BingX price basis")
        page.append((row, start, end))
    parsed = BingXNormalizedProvider()._normalize_candles(
        symbol, ExchangeProduct.PERPETUALS, interval, endpoint, page, archived=True)
    if len({r.open_time for r in parsed}) != len(parsed) or any(r.open_time > end for r in parsed):
        raise ValueError("duplicate or future BingX bar")
    return tuple(sorted(parsed, key=lambda row: row.open_time))
