"""Point-in-time Bybit linear USDT funding features and settlement accounting."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Context, Decimal, InvalidOperation, localcontext

from quantinsight.data.exchanges.bybit.endpoints import BybitMarketRestEndpoint
from quantinsight.market_data.derivative_observations import SCHEMA_VERSION as OBSERVATION_VERSION
from quantinsight.market_data.models import FundingRatePoint
from quantinsight.structure_flow.common import Book, book_for, clock, frozen, require_book, stable_id, wire
from quantinsight.trade_flow import bybit_linear_listing


INDICATIVE = "funding_indicative_fraction"
REALIZED = "funding_realized_fraction"
PREDICTED = "funding_predicted_fraction"
RECEIPT_VERSION = "bybit.funding_receipt.v1"
TICKER = BybitMarketRestEndpoint.TICKERS.value
HISTORY = BybitMarketRestEndpoint.FUNDING_RATE_HISTORY.value


def _bybit(book: Book) -> Book:
    if require_book(book).venue != "bybit":
        raise ValueError("expected a Bybit linear USDT perpetual")
    return book


def _decimal(value) -> Decimal:
    if not isinstance(value, (Decimal, str, int)) or isinstance(value, bool):
        raise ValueError("expected an exact finite decimal")
    try:
        value = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("invalid decimal") from exc
    if not value.is_finite():
        raise ValueError("expected a finite decimal")
    return value


@dataclass(frozen=True, slots=True)
class FundingReceipt:
    """Immutable canonical observation plus the actual completion/publication clock."""

    observation: Mapping
    available_at_ms: int
    book: Book = field(init=False, repr=False)

    def __post_init__(self):
        obs = self.observation
        if (obs["schema_version"] != OBSERVATION_VERSION or obs["timezone"] != "UTC"
                or obs["metric"] != "funding"):
            raise ValueError("expected a canonical UTC funding observation")
        instrument = obs["instrument"]
        book = book_for("bybit", instrument["symbol"])
        object.__setattr__(self, "book", book)
        if (instrument["exchange"] != book.venue or instrument["product"] != book.product.value
                or instrument["native_id"] != book.symbol or instrument["contract_type"] != "linear_perpetual"
                or instrument["base"] != book.base_asset
                or instrument["quote"] != "USDT" or instrument["settlement"] != "USDT"
                or obs["source"]["namespace"] != "bybit:linear" or obs["source"]["transport"] != "rest"
                or obs["source"]["metadata"].get("category") != "linear"):
            raise ValueError("inconsistent Bybit linear USDT instrument")
        if clock(self.available_at_ms) < max(clock(obs["ingested_at_ms"]), clock(obs["event_time_ms"])):
            raise ValueError("funding availability precedes a required input")
        raw = obs["raw_record"]
        values = obs["values"]
        if raw["symbol"] != book.symbol or _decimal(raw["fundingRate"]) != _decimal(values["rate_fraction"]):
            raise ValueError("Bybit funding row disagrees with the canonical observation")
        endpoint = obs["source"]["endpoint"]
        basis, generated = self.generation_clock
        if endpoint == TICKER:
            if (values["state"] not in {"predicted", "current"} or obs["timestamp_basis"] != "response_time"
                    or values["settlement_ms"] is not None
                    or basis != "response_time_ms" or generated != obs["event_time_ms"]):
                raise ValueError("expected an indicative ticker with an exchange response clock")
            if values["next_funding_ms"] is not None:
                next_ms = clock(values["next_funding_ms"])
                if int(raw["nextFundingTime"]) != next_ms:
                    raise ValueError("inconsistent next funding time")
        elif endpoint == HISTORY:
            if (values["state"] != "realized" or obs["timestamp_basis"] != "settlement"
                    or values["settlement_ms"] != obs["event_time_ms"]
                    or int(raw["fundingRateTimestamp"]) != obs["event_time_ms"]):
                raise ValueError("expected a realized funding settlement")
        else:
            raise ValueError("unsupported Bybit funding endpoint")
        object.__setattr__(self, "observation", frozen(obs))

    @property
    def feature(self) -> str:
        return INDICATIVE if self.observation["source"]["endpoint"] == TICKER else REALIZED

    @property
    def event_time_ms(self) -> int:
        return self.observation["event_time_ms"]

    @property
    def generation_clock(self) -> tuple[str, int]:
        """Exchange response generation, or a labelled local proxy for legacy history."""
        meta = self.observation["source"]["metadata"]
        for basis in ("response_time_ms", "request_started_at_ms"):
            stamp = meta.get(basis)
            if stamp is None:
                continue
            if isinstance(stamp, str) and stamp.isascii() and stamp.isdigit():
                stamp = int(stamp)
            stamp = clock(stamp)
            if basis == "response_time_ms" and not self.event_time_ms <= stamp <= self.available_at_ms:
                raise ValueError("funding response clock outside event/publication interval")
            if basis == "request_started_at_ms" and stamp > self.observation["ingested_at_ms"]:
                raise ValueError("funding request started after receipt")
            return basis, stamp
        return "ingested_at_ms", self.observation["ingested_at_ms"]

    @property
    def revision_rank(self) -> tuple[int, int, int, int]:
        basis, stamp = self.generation_clock
        authority = {"response_time_ms": 2, "request_started_at_ms": 1, "ingested_at_ms": 0}
        return self.event_time_ms, authority[basis], stamp, self.observation["ingested_at_ms"]

    @property
    def rate(self) -> Decimal:
        return _decimal(self.observation["values"]["rate_fraction"])

    @property
    def evidence_id(self) -> str:
        return stable_id(RECEIPT_VERSION, self.book.book, self.observation, self.available_at_ms)

    def to_dict(self) -> dict:
        return {"schema_version": RECEIPT_VERSION, "observation": wire(self.observation),
                "available_at_ms": self.available_at_ms}

    @classmethod
    def from_dict(cls, row: Mapping) -> FundingReceipt:
        if row["schema_version"] != RECEIPT_VERSION:
            raise ValueError("unsupported funding receipt schema")
        receipt = cls(row["observation"], row["available_at_ms"])
        if "evidence_id" in row and row["evidence_id"] != receipt.evidence_id:
            raise ValueError("funding evidence ID does not match its contents")
        return receipt

    @classmethod
    def from_point(cls, point: FundingRatePoint, *, available_at_ms: int) -> FundingReceipt:
        if not isinstance(point, FundingRatePoint):
            raise TypeError("expected a normalized funding rate")
        obs = point.to_canonical_dict(historical=True)
        received = point.source_metadata.received_at
        if received is None or available_at_ms < obs["ingested_at_ms"] + bool(received.microsecond % 1000):
            raise ValueError("expected publication at or after actual receipt")
        return cls(obs, available_at_ms)

    def quality_reasons(self) -> list[str]:
        flags = set(self.observation["flags"]) - {"funding_interval_unverified"}
        if self.observation["quality"] not in {"real_time", "historical"}:
            flags.add("funding_source_quality_ineligible")
        return sorted(flags)


@dataclass(slots=True)
class _LatestFunding:
    """Bounded selection over an unordered stream of revisions."""
    receipt: FundingReceipt | None = None
    conflict: bool = False

    def observe(self, row: FundingReceipt) -> None:
        previous = self.receipt
        key = row.revision_rank
        if previous is None or key > previous.revision_rank:
            self.receipt, self.conflict = row, False
        elif key == previous.revision_rank:
            if self._economics(row) != self._economics(previous):
                self.conflict = True
            elif (row.available_at_ms, row.evidence_id) < (previous.available_at_ms, previous.evidence_id):
                self.receipt = row

    @staticmethod
    def _economics(row: FundingReceipt):
        values = row.observation["values"]
        hours = values["interval_hours"]
        return row.rate, values["next_funding_ms"], _decimal(hours) if hours is not None else None, row.quality_reasons()

    def result(self) -> tuple[FundingReceipt | None, list[str]]:
        if self.conflict:
            return None, ["conflicting_funding_receipts"]
        if self.receipt is None:
            return None, ["missing_funding_receipt"]
        issues = self.receipt.quality_reasons()
        listing = bybit_linear_listing(self.receipt.book.symbol)
        if listing is not None and (self.receipt.event_time_ms < listing.launch_time_ms or
                listing.delivery_time_ms is not None and self.receipt.event_time_ms >= listing.delivery_time_ms):
            issues.append("funding_outside_bybit_listing_lifetime")
        return self.receipt, issues


def funding_time_reasons(feature: str, *, event_time_ms: int, next_funding_ms: int | None,
                         decision_at_ms: int, max_age_ms: int) -> list[str]:
    """Check the same maturity and TTL at economic projection or delayed execution."""
    event, decision, ttl = clock(event_time_ms), clock(decision_at_ms), clock(max_age_ms)
    if feature not in {INDICATIVE, REALIZED}:
        raise ValueError("expected a Bybit indicative or realized rate")
    if event > decision:
        return ["funding_event_after_decision"]
    reasons = []
    if decision - event > ttl:
        reasons.append("funding_stale")
    if feature == INDICATIVE:
        if next_funding_ms is None:
            reasons.append("missing_next_funding_time")
        elif decision >= clock(next_funding_ms):
            reasons.append("indicative_period_ended")
    return reasons


def funding_features(book: Book, receipts: Iterable[FundingReceipt], *, evaluation_end_ms: int,
                     decision_at_ms: int, indicative_max_age_ms: int = 300_000,
                     realized_max_age_ms: int = 28_800_000, perspective: str = "as_known",
                     analysis_at_ms: int | None = None) -> dict:
    """Latest eligible rates. Reconciliation may admit late backfills at an explicit cutoff."""
    _bybit(book)
    if clock(decision_at_ms) < clock(evaluation_end_ms):
        raise ValueError("decision precedes evaluation end")
    if perspective not in {"as_known", "reconciled"}:
        raise ValueError("unsupported funding perspective")
    if perspective == "reconciled":
        if analysis_at_ms is None or clock(analysis_at_ms) < decision_at_ms:
            raise ValueError("reconciliation requires an explicit later analysis cutoff")
        publication_cutoff = analysis_at_ms
    else:
        publication_cutoff = decision_at_ms
    admitted = {INDICATIVE: _LatestFunding(), REALIZED: _LatestFunding()}
    for receipt in receipts:
        if (receipt.book == book and receipt.event_time_ms <= evaluation_end_ms
                and receipt.available_at_ms <= publication_cutoff):
            admitted[receipt.feature].observe(receipt)
    values, reasons = {PREDICTED: None}, {PREDICTED: ["no_distinct_bybit_forecast"]}
    evidence, coverage = {PREDICTED: None}, {PREDICTED: False}
    for feature, ttl in [(INDICATIVE, indicative_max_age_ms), (REALIZED, realized_max_age_ms)]:
        ttl = clock(ttl)
        row, problems = admitted[feature].result()
        if row is not None:
            problems.extend(funding_time_reasons(
                feature, event_time_ms=row.event_time_ms, next_funding_ms=row.observation["values"]["next_funding_ms"],
                decision_at_ms=decision_at_ms, max_age_ms=ttl,
            ))
        coverage[feature] = row is not None and not problems
        values[feature] = row.rate if coverage[feature] else None
        reasons[feature] = problems
        evidence[feature] = {**row.to_dict(), "evidence_id": row.evidence_id} if row else None
    return {"values": values, "reasons": reasons, "coverage": coverage, "evidence": evidence}


@dataclass(frozen=True, slots=True)
class FundingExposure:
    """Caller-attested signed position and settlement MARK, specific to one book and event."""
    book: Book
    settlement_ms: int
    signed_base_quantity: Decimal
    mark_price: Decimal
    mark_time_ms: int
    available_at_ms: int
    position_id: str
    mark_id: str
    boundary_confirmed: bool

    def __post_init__(self):
        _bybit(self.book)
        if clock(self.settlement_ms) != clock(self.mark_time_ms):
            raise ValueError("settlement mark must be dated at the funding instant")
        if clock(self.available_at_ms) < self.settlement_ms:
            raise ValueError("settlement exposure published before its inputs")
        if not self.position_id or not self.mark_id or type(self.boundary_confirmed) is not bool:
            raise ValueError("expected position, MARK and explicit settlement eligibility evidence")
        quantity, mark = _decimal(self.signed_base_quantity), _decimal(self.mark_price)
        if mark <= 0:
            raise ValueError("invalid settlement MARK price")
        object.__setattr__(self, "signed_base_quantity", quantity)
        object.__setattr__(self, "mark_price", mark)


def funding_cashflows(book: Book, receipts: Iterable[FundingReceipt], exposures: Iterable[FundingExposure],
                      *, expected_settlements_ms: Iterable[int], as_of_ms: int) -> dict:
    """Model signed P&L for an explicit venue schedule, once per book/settlement.

    The caller owns the schedule and attests whether its position participated in settlement.
    The event key is stable across corrections. Replace the prior entry when reconciling.
    """
    _bybit(book)
    cutoff = clock(as_of_ms)
    expected = sorted({clock(t) for t in expected_settlements_ms})
    rates = {t: _LatestFunding() for t in expected}
    positions = {t: [] for t in expected}
    for receipt in receipts:
        if (receipt.book == book and receipt.feature == REALIZED and receipt.available_at_ms <= cutoff
                and receipt.event_time_ms in rates):
            rates[receipt.event_time_ms].observe(receipt)
    for position in exposures:
        if position.book == book and position.available_at_ms <= cutoff and position.settlement_ms in positions:
            positions[position.settlement_ms].append(position)
    entries, subtotal = [], Decimal(0)
    accounted = 0
    for t in expected:
        rate, reasons = rates[t].result()
        position = None
        if not positions[t]:
            reasons.append("settlement_exposure_unavailable")
        else:
            newest = max(p.available_at_ms for p in positions[t])
            latest = {p for p in positions[t] if p.available_at_ms == newest}
            if len(latest) != 1:
                reasons.append("conflicting_settlement_exposures")
            else:
                position = latest.pop()
                if not position.boundary_confirmed:
                    reasons.append("position_at_settlement_ambiguous")
        amount = None
        if not reasons:
            with localcontext(Context(prec=80)):
                amount = -position.signed_base_quantity * position.mark_price * rate.rate
                subtotal += amount
            accounted += 1
        entries.append({"settlement_id": stable_id("bybit.funding_settlement.v1", book.book, t),
                        "settlement_ms": t, "cashflow_usdt": amount, "reasons": reasons,
                        "rate_evidence_id": rate.evidence_id if rate else None,
                        "rate_evidence": rate.to_dict() if rate else None,
                        "exposure": wire(position) if position else None})
    complete = all(not row["reasons"] for row in entries)
    return {"book": book.book, "as_of_ms": cutoff, "complete": complete, "entries": entries,
            "known_subtotal_usdt": subtotal if accounted or complete else None,
            "total_usdt": subtotal if complete else None}


@dataclass(frozen=True, slots=True)
class EquityBeforeFunding:
    """An original USDT backtest equity point. The input producer attests the funding basis."""
    book: Book
    close_ms: int
    equity_ex_funding_usdt: Decimal
    available_at_ms: int
    curve_id: str
    basis: str = "ex_funding"

    def __post_init__(self):
        _bybit(self.book)
        if self.basis != "ex_funding":
            raise ValueError("expected equity before funding")
        if clock(self.available_at_ms) < clock(self.close_ms):
            raise ValueError("equity published before its economic close")
        if not isinstance(self.curve_id, str) or not self.curve_id.strip():
            raise ValueError("expected an original strategy equity curve ID")
        object.__setattr__(self, "equity_ex_funding_usdt", _decimal(self.equity_ex_funding_usdt))


def funding_adjusted_backtest(book: Book, equity_points: Iterable[EquityBeforeFunding],
                             receipts: Iterable[FundingReceipt], exposures: Iterable[FundingExposure], *,
                             bar_minutes: int, expected_settlements_ms: Iterable[int], as_of_ms: int) -> dict:
    """Reconcile a fixed position path to funding-inclusive USDT equity at the report cutoff.

    The first close is the opening equity anchor. Subsequent rows include settlements in
    (previous_close, close]. Original, unadjusted equity is required on every call.
    """
    _bybit(book)
    cutoff = clock(as_of_ms)
    if type(bar_minutes) is not int or bar_minutes <= 0:
        raise ValueError("bar_minutes must be a positive integer")
    step = bar_minutes * 60_000
    points = tuple(equity_points)
    if not points:
        raise ValueError("provide the opening equity point")
    for i, p in enumerate(points):
        if not isinstance(p, EquityBeforeFunding) or p.basis != "ex_funding":
            raise ValueError("expected original EquityBeforeFunding points")
        if p.book != book or p.curve_id != points[0].curve_id:
            raise ValueError("one Bybit book and original strategy equity curve are required")
        if p.available_at_ms > cutoff:
            raise ValueError("equity unavailable at report cutoff")
        if p.close_ms % step or (i and p.close_ms != points[i - 1].close_ms + step):
            raise ValueError("expected consecutive UTC-aligned equity closes")
    opening, final = points[0], points[-1]
    schedule = sorted({clock(t) for t in expected_settlements_ms})
    if any(not opening.close_ms < t <= final.close_ms for t in schedule):
        raise ValueError("schedule must lie after the opening anchor through the final close")
    ledger = funding_cashflows(book, receipts, exposures, expected_settlements_ms=schedule, as_of_ms=cutoff)
    entries = ledger["entries"]
    curve, cumulative, cursor = [], Decimal(0), 0
    with localcontext(Context(prec=80)):
        for p in points:
            fee, ids = Decimal(0), []
            while cursor < len(entries) and entries[cursor]["settlement_ms"] <= p.close_ms:
                entry = entries[cursor]
                ids.append(entry["settlement_id"])
                amount = entry["cashflow_usdt"]
                fee = None if amount is None or fee is None else fee + amount
                cursor += 1
            cumulative = None if fee is None or cumulative is None else cumulative + fee
            equity = p.equity_ex_funding_usdt
            adjusted = None if cumulative is None else equity + cumulative
            curve.append({"basis": "funding_included", "close_ms": p.close_ms,
                          "equity_available_at_ms": p.available_at_ms, "settlement_ids": ids,
                          "equity_ex_funding_usdt": equity, "pnl_ex_funding_usdt": equity - opening.equity_ex_funding_usdt,
                          "period_funding_usdt": fee, "cumulative_funding_usdt": cumulative,
                          "equity_including_funding_usdt": adjusted,
                          "pnl_including_funding_usdt": None if adjusted is None else adjusted - opening.equity_ex_funding_usdt})
    return {"schema_version": "bybit.funding_adjusted_backtest.v1", "basis": "funding_included",
            "book": book.book, "curve_id": opening.curve_id, "currency": "USDT", "bar_minutes": bar_minutes,
            "as_of_ms": cutoff, "complete": ledger["complete"], "ledger": ledger, "curve": curve,
            "final_equity_usdt": curve[-1]["equity_including_funding_usdt"],
            "net_pnl_usdt": curve[-1]["pnl_including_funding_usdt"]}
