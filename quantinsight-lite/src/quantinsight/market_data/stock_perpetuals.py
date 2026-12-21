"""Stock perpetuals v1. A venue listing, a share, an open market and a permission are distinct.

Inputs are public endpoint rows and explicit, dated evidence supplied by the caller.
No discovery on import, exchange account state or inferred cross-venue symbols.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re

from .bybit_universe import UniverseUnavailable, _clock, _json, _listing_period, _venue_ms
from .stock_sessions import coverage, session_at, timed_exit

__all__ = ["build_catalog", "capture_bingx_catalog", "select_universe", "catalog_at",
           "coverage", "session_at", "timed_exit"]

CLASS = "stock_perpetuals"
PRODUCT = "linear_perpetual_usdt"
SOURCE = {"bybit": "/v5/market/instruments-info?category=linear",
          "bingx": "/openApi/swap/v2/quote/contracts"}
_EXCLUDED = re.compile(r"\b(?:ET[FNPS]s?|funds?|trust|index|indices|CFDs?|options?|futures?|"
                       r"derivatives?|leveraged|bull|bear|\d+x|tokenized|pre[ -]?ipo)\b", re.I)


def _hash(data):
    return sha256(_json(data).encode()).hexdigest()


def _text(value):
    if not isinstance(value, str) or not value.strip() or value.strip() != value:
        raise ValueError("incomplete_identity")
    return value


def _decimal(value, *, signed=False):
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("invalid_decimal") from exc
    if (not amount.is_finite() or (not signed and amount <= 0) or abs(amount.adjusted()) > 36
            or abs(amount.as_tuple().exponent) > 36 or len(amount.as_tuple().digits) > 38):
        raise ValueError("invalid_decimal")
    return format(amount, "f")


def _optional(value, *, signed=False):
    return None if value in (None, "") else _decimal(value, signed=signed)


def _step(value):
    n = _venue_ms(value)
    if n > 18:
        raise ValueError("unsupported_precision")
    return format(Decimal(1).scaleb(-n), "f")


def _permission(value):
    if type(value) is bool:
        return value
    if value in ("true", "false"):
        return value == "true"
    return None


def _bybit(row, observed, available, *, native=False):
    if not native and row.get("symbolType") != "stock":
        raise ValueError("not_stock:" + (row.get("symbolType") or "crypto_or_unknown"))
    if row.get("contractType") != "LinearPerpetual" or row.get("category", "linear") != "linear":
        raise ValueError("not_linear_perpetual")
    if row.get("quoteCoin") != "USDT" or row.get("settleCoin") != "USDT":
        raise ValueError("not_usdt")
    period, reason = _listing_period(row, observed, available)
    if reason:
        raise ValueError(reason)
    if period[1] is not None:
        raise ValueError("dated_contract")
    base = _text(row["baseCoin"])
    if not base.isalnum() or base.upper() != base or row["symbol"] != base + "USDT":
        raise ValueError("unverified_native_identity")
    name = _text(row["fullName"])
    if not native and _EXCLUDED.search(name):
        raise ValueError("ambiguous_or_non_share:" + name)
    lot, price = row["lotSizeFilter"], row["priceFilter"]
    leverage = row.get("leverageFilter", {})
    return dict(baseAsset=base, launchTimeMs=period[0], fullName=name,
                marketRegion=row.get("marketRegion") if native else _text(row["marketRegion"]),
                underlyingTicker=row.get("underlyingTicker") if native else _text(row["underlyingTicker"]),
                canOpen=not row.get("reduceOnly", False), canClose=True,
                tickSize=_decimal(price["tickSize"]), qtyStep=_decimal(lot["qtyStep"]),
                minQty=_decimal(lot["minOrderQty"]), minNotional=_decimal(lot["minNotionalValue"]),
                maxQty=_optional(lot.get("maxOrderQty")), maxMarketQty=_optional(lot.get("maxMktOrderQty")),
                minPrice=_optional(price.get("minPrice")), maxPrice=_optional(price.get("maxPrice")),
                minLeverage=_optional(leverage.get("minLeverage")),
                maxLeverage=_optional(leverage.get("maxLeverage")),
                leverageStep=_optional(leverage.get("leverageStep")),
                fundingIntervalMs=_venue_ms(row["fundingInterval"]) * 60_000 if row.get("fundingInterval") else None,
                riskParameters=row.get("riskParameters"))


def _bingx(row, schedule, observed, *, contract_type="nonCryptoStock"):
    if not schedule:
        raise ValueError("missing_stock_classification")
    if schedule.get("contractType") != contract_type:
        raise ValueError("not_stock:" + str(schedule.get("contractType")))
    if "contractId" in schedule and str(schedule["contractId"]) != str(row["contractId"]):
        raise ValueError("schedule_identity_changed")
    if (row.get("currency") != "USDT" or row.get("settleCoin", "USDT") != "USDT"
            or not row["symbol"].endswith("-USDT") or row["symbol"][:-5] != _text(row["asset"])
            or row.get("product", PRODUCT) != PRODUCT
            or row.get("contractType", contract_type) not in (contract_type, "LinearPerpetual")
            or row.get("isPreListing", False) is not False or row.get("preListingInfo") is not None):
        raise ValueError("not_verified_usdt_swap")
    launch, off = _venue_ms(row["launchTime"]), _venue_ms(row["offTime"])
    # The captured exchange uses 25 for a closed session. Accept it only
    # alongside that corroborating schedule and never assume reopening.
    state = str(row["status"])
    closed = state == "25" and schedule.get("marketStatus") == "close"
    if (state != "1" and not closed) or not 0 < launch <= observed or off or _venue_ms(row.get("deliveryTime", 0)):
        raise ValueError("inactive_or_dated")
    return dict(baseAsset=row["asset"], launchTimeMs=launch, nativeSize=_decimal(row["size"]),
                tradingStatus=state,
                apiStateOpen=_permission(row.get("apiStateOpen")), apiStateClose=_permission(row.get("apiStateClose")),
                canOpen=False if closed else _permission(row.get("apiStateOpen")),
                canClose=_permission(row.get("apiStateClose")),
                tickSize=_step(row["pricePrecision"]), qtyStep=_step(row["quantityPrecision"]),
                minQty=_decimal(row["tradeMinQuantity"]), minNotional=_decimal(row["tradeMinUSDT"]),
                maxQty=_optional(row.get("maxOrderQty")), maxMarketQty=_optional(row.get("maxMktOrderQty")),
                maxLeverage=_optional(row.get("maxLeverage")), minLeverage=_optional(row.get("minLeverage")),
                leverageStep=_optional(row.get("leverageStep")),
                fundingIntervalMs=_venue_ms(row["fundingIntervalHours"]) * 3_600_000
                if row.get("fundingIntervalHours") else None)


def _identity(row, metadata, ident, evidence, at):
    exchange, environment, listing_id = ident
    if not evidence:
        if exchange == "bingx":
            raise ValueError("missing_individual_stock_review")
        # Bybit names ETFs separately. These native units cannot establish a share
        # conversion or the start of the regular period before the first observation.
        return dict(underlyingId=f"{exchange}:{environment}:{listing_id}:{metadata['launchTimeMs']}",
                    shareClass=None, referenceMarket=metadata["marketRegion"], issuer=metadata["fullName"],
                    validFromMs=metadata["launchTimeMs"], regularFromMs=at, validUntilMs=None,
                    reviewed=False, simulated=False, unitsPerContract="1", priceFactor="1",
                    evidenceSource=SOURCE[exchange], reviewedAtMs=None)
    active = [r for r in evidence if _clock(r["validFromMs"]) <= at
              and (r.get("validUntilMs") is None or at < _clock(r["validUntilMs"]))]
    if len(active) != 1:
        raise ValueError("ambiguous_or_expired_review")
    review = active[0]
    if review["kind"] != "individual_stock":
        raise ValueError("not_individual_stock:" + str(review["kind"]))
    if type(review.get("simulated", False)) is not bool:
        raise ValueError("invalid_review_origin")
    if (row["symbol"] != review["symbol"] or review.get("displayName", row.get("displayName")) != row.get("displayName")
            or review.get("launchTimeMs", metadata["launchTimeMs"]) != metadata["launchTimeMs"]
            or review.get("product", PRODUCT) != PRODUCT):
        raise ValueError("review_identity_changed")
    ticker = _text(review["underlyingTicker"])
    if exchange == "bybit" and (ticker != metadata["underlyingTicker"]
                               or review.get("marketRegion", metadata["marketRegion"]) != metadata["marketRegion"]
                               or review.get("fullName", metadata["fullName"]) != metadata["fullName"]):
        raise ValueError("underlying_changed")
    if exchange == "bingx" and _text(review.get("displayName")) != _text(row.get("displayName")):
        raise ValueError("display_name_changed")
    if exchange == "bingx" and Decimal(_decimal(review.get("nativeSize"))) != Decimal(metadata["nativeSize"]):
        raise ValueError("native_size_changed")
    values = {k: _text(review[k]) for k in ("underlyingId", "issuer", "shareClass", "referenceMarket")}
    if _EXCLUDED.search(values["issuer"]):
        raise ValueError("ambiguous_issuer")
    start = max(metadata["launchTimeMs"], review["validFromMs"])
    return dict(**values, underlyingTicker=ticker, validFromMs=start, regularFromMs=start,
                validUntilMs=review.get("validUntilMs"), reviewed=True, simulated=review.get("simulated") is True,
                unitsPerContract=_decimal(review["unitsPerContract"]), priceFactor=_decimal(review["priceFactor"]),
                evidenceSource=_text(review["source"]), reviewedAtMs=review["reviewedAtMs"],
                reviewRevision=_hash(review), calendar=review.get("calendar"))


def _session_window(window, published):
    kind = window["type"]
    state = {"REGULAR": "open", "EXTENDED": "open", "NO_TRADING": "closed",
             "MAINTENANCE": "maintenance", "TRADING_HALT": "suspended", "AUCTION": "auction"}.get(kind, "unknown")
    return dict(startMs=_venue_ms(window["startTime"]), endMs=_venue_ms(window["endTime"]),
                state=state, publishedAtMs=published, type=kind)


def _archived_windows(rows, current, at):
    """Only earlier, individually dated, non-overlapping observations of the same listing."""
    if not current:
        raise ValueError("invalid_session_archive")
    boundary = min(at, min(window["startMs"] for window in current))
    history = [_session_window(row, _venue_ms(row["publishedAtMs"])) for row in rows]
    previous = 0
    for window in sorted(history, key=lambda w: w["startMs"]):
        if (not 0 < window["publishedAtMs"] <= at or not 0 < window["startMs"] < window["endMs"] <= boundary
                or window["startMs"] < previous):
            raise ValueError("invalid_session_archive")
        previous = window["endMs"]
    return history


def _calendar(listing, schedule, at):
    calendar = listing.get("calendar")
    if not calendar and listing["exchange"] == "bybit":
        calendar = dict(mode="continuous", publishedAtMs=listing["regularFromMs"], windows=[],
                        source="https://www.bybit.com/en/help-center/article/Introduction-to-TradFi-Perpetual-Contracts")
    archive = schedule.get("archivedSessions", ()) if schedule else ()
    if not isinstance(archive, (tuple, list)) or archive and "sessions" not in schedule:
        raise ValueError("invalid_session_archive")
    if schedule and "sessions" in schedule:
        published = _venue_ms(schedule.get("updateTime", at))
        if published > at:
            raise ValueError("schedule_not_available")
        windows = [_session_window(window, published) for window in schedule["sessions"]]
        calendar = dict(mode="sessions", windows=windows, publishedAtMs=published, bounded=True,
                        source="/openApi/swap/v1/quote/tradingSchedule",
                        marketStatus=schedule.get("marketStatus"), statusAtMs=at)
        if archive:
            previous = _archived_windows(archive, windows, at)
            calendar["archivedUntilMs"] = max(w["endMs"] for w in previous)
            calendar["publishedAtMs"] = min(published, min(w["publishedAtMs"] for w in previous))
            windows.extend(previous)
    if not calendar:
        return dict(mode="unknown", publishedAtMs=at, windows=[])
    if calendar["mode"] not in ("continuous", "sessions") or _clock(calendar["publishedAtMs"]) > at:
        raise ValueError("invalid_calendar")
    known = []
    for w in calendar.get("windows", []):
        if _clock(w.get("publishedAtMs", calendar["publishedAtMs"])) > at:
            continue
        if _clock(w["startMs"]) >= _clock(w["endMs"]) or w["state"] not in (
                "open", "closed", "maintenance", "suspended", "auction", "unknown"):
            raise ValueError("invalid_session")
        known.append(w)
    return dict(calendar, windows=sorted(known, key=lambda w: w["startMs"]))


def _events(rows, at):
    records = {}
    for event in rows:
        if _clock(event["publishedAtMs"]) > at:
            continue
        if event["kind"] not in ("split", "reverse_split", "unit", "dividend", "rename", "regular"):
            raise ValueError("unknown_corporate_action")
        _text(event["source"])
        _clock(event["effectiveAtMs"])
        if "factor" in event:
            _decimal(event["factor"])
        if "suspendedUntilMs" in event and _clock(event["suspendedUntilMs"]) <= event["effectiveAtMs"]:
            raise ValueError("invalid_halt_interval")
        key = _text(event["id"])
        if key in records and records[key] != event:
            raise ValueError("conflicting_corporate_action")
        records[key] = event
    return sorted(records.values(), key=lambda e: (e["effectiveAtMs"], e["id"]))


def build_catalog(exchange, rows, reviews, at_ms, *, environment="mainnet", schedules=(), events=(),
                  observed_at_ms=None):
    """Normalize complete V5 linear or swap/v2/quote/contracts records, including closed sessions.

    Inputs are snapshots. Times are UTC epoch milliseconds, validity intervals half open.
    Review and event identifiers refer to one venue, environment and native listing.
    """
    return _build_catalog(CLASS, exchange, rows, reviews, at_ms, environment, schedules, events, observed_at_ms)


def _build_catalog(asset_class, exchange, rows, reviews, at_ms, environment, schedules, events, observed_at_ms):
    if asset_class != CLASS:
        from .tradfi_perpetuals import _classification, _native_identity

    at = _clock(at_ms)
    observed = at if observed_at_ms is None else _clock(observed_at_ms)
    environments = {"bybit": ("mainnet", "testnet"), "bingx": ("mainnet", "vst")}
    if not 0 < observed <= at or environment not in environments.get(exchange, ()):
        raise ValueError("invalid_catalog_source_or_clock")
    rows = list(rows)
    if not rows:
        raise UniverseUnavailable("empty_stock_catalog")
    bybit = exchange == "bybit"
    id_key = "symbolId" if bybit else "contractId"
    ids = Counter(str(r.get(id_key)) for r in rows)
    symbols = Counter(_text(r["symbol"]) for r in rows)
    calendar_rows, evidence, actions = defaultdict(list), defaultdict(list), defaultdict(list)
    for item in schedules:
        calendar_rows[item["symbol"]].append(item)
    reviewed_symbols = set()
    for item in reviews:
        if 0 < _clock(item["reviewedAtMs"]) <= at:
            evidence[(item["exchange"], item["environment"], str(item["listingId"]))].append(item)
            reviewed_symbols.add((item["exchange"], item["environment"], item["symbol"]))
    for item in events:
        actions[(item["exchange"], item["environment"], str(item["listingId"]))].append(item)
    included, excluded = {}, {}
    count = tradfi_count = 0
    for row in rows:
        symbol, native_id = row["symbol"], str(row.get(id_key))
        schedule = calendar_rows.get(symbol, [])
        count += int(row.get("symbolType") == "stock" if bybit else
                     any(s.get("contractType") == "nonCryptoStock" for s in schedule))
        try:
            if symbols[symbol] != 1 or (native_id != "None" and ids[native_id] != 1):
                raise ValueError("ambiguous_listing_identity")
            if not bybit and len(schedule) > 1:
                raise ValueError("ambiguous_schedule")
            schedule = None if bybit or not schedule else schedule[0]
            if asset_class == CLASS:
                values = _bybit(row, observed, at) if bybit else _bingx(row, schedule, observed)
            else:
                kind = _classification(exchange, row, schedule)
                tradfi_count += 1
                values = (_bybit(row, observed, at, native=True) if bybit else
                          _bingx(row, schedule, observed, contract_type=schedule["contractType"]))
                if not bybit and schedule["marketStatus"] == "close":
                    values["canOpen"] = False
            if not re.fullmatch(r"[1-9][0-9]{0,18}", native_id):
                raise ValueError("unverified_listing_id")
            ident = exchange, environment, native_id
            if ident not in evidence and (exchange, environment, symbol) in reviewed_symbols:
                raise ValueError("review_listing_id_changed")
            if asset_class == CLASS:
                values.update(_identity(row, values, ident, evidence.get(ident, []), at))
            else:
                values.update(_native_identity(kind, row, values, ident, evidence.get(ident, []), at))
            listing = dict(values, assetClass=asset_class, exchange=exchange, environment=environment, product=PRODUCT,
                           listingId=native_id, symbol=symbol, displayName=row.get("displayName", symbol),
                           quoteAsset="USDT", settlementAsset="USDT", source=SOURCE[exchange],
                           observedAtMs=observed, availableAtMs=at, events=_events(actions.get(ident, []), at))
            for name in ("makerFeeRate", "takerFeeRate", "lowerFundingRate", "upperFundingRate"):
                listing[name] = _optional(row.get(name), signed=True)
            for event in listing["events"]:
                if event["kind"] == "regular":
                    listing["regularFromMs"] = max(listing["validFromMs"], event["effectiveAtMs"])
                    if at < event["effectiveAtMs"]:
                        raise ValueError("prelisting_or_unverified")
            if Decimal(listing["minQty"]) % Decimal(listing["qtyStep"]):
                raise ValueError("invalid_minimum_lot")
            if listing.get("maxQty") and Decimal(listing["maxQty"]) < Decimal(listing["minQty"]):
                raise ValueError("invalid_lot_limit")
            listing["calendar"] = _calendar(listing, schedule, at)
            listing["session"] = session_at(listing, at)
            # Refreshes do not relabel an unchanged listing. The catalog itself
            # pins the exact observation clock, schedule and permissions.
            listing["revision"] = _listing_revision(listing)
            included[symbol] = listing
        except (KeyError, TypeError, AttributeError, ValueError, InvalidOperation) as exc:
            excluded[symbol] = str(exc) if isinstance(exc, ValueError) else "incomplete_listing_metadata"
    result = dict(schema=1, assetClass=asset_class, exchange=exchange, environment=environment,
                  observedAtMs=observed, availableAtMs=at, listedCount=len(rows), stockCount=count,
                  listings=included, excluded=excluded, rawHash=_hash(rows))
    if asset_class != CLASS:
        result["tradfiCount"] = tradfi_count
        result["classCounts"] = dict(Counter(row["marketClass"] for row in included.values()))
    result["revision"] = _hash(result)
    return json.loads(_json(result))


def _listing_revision(listing):
    return _hash({k: v for k, v in listing.items() if k not in {
        "observedAtMs", "availableAtMs", "session", "calendar", "canOpen", "canClose", "regularFromMs",
        "apiStateOpen", "apiStateClose", "tradingStatus", "revision"}})


def capture_bingx_catalog(provider, reviews, *, events=()):
    """Use the normalized BingX public provider. No filter on marketStatus or ticker activity."""
    from quantinsight.data.exchanges.bingx import BingXSwapRestEndpoint as Swap
    rows, start, _ = provider._request(Swap.CONTRACTS, {})
    schedules, _, end = provider._request(Swap.TRADING_SCHEDULE, {})
    if not isinstance(rows, list) or not rows or not isinstance(schedules, list) or not schedules:
        raise UniverseUnavailable("incomplete_bingx_catalog")
    return build_catalog("bingx", rows, reviews, int(end.timestamp() * 1000 + .999),
                         observed_at_ms=int(start.timestamp() * 1000), schedules=schedules, events=events)


def _verify(catalog, expected=CLASS):
    if (catalog.get("schema") != 1 or catalog.get("assetClass") != expected
            or catalog.get("exchange") not in SOURCE
            or catalog.get("revision") != _hash({k: v for k, v in catalog.items() if k != "revision"})):
        raise UniverseUnavailable("stock_catalog_hash_or_schema_mismatch")


def _check(catalog, at, max_age, expected=CLASS):
    _verify(catalog, expected)
    if at < _clock(catalog["availableAtMs"]):
        raise UniverseUnavailable("universe_not_yet_available")
    if at - _clock(catalog["observedAtMs"]) > _clock(max_age):
        raise UniverseUnavailable("universe_stale")


def catalog_at(catalogs, at_ms, *, max_age_ms=7_200_000):
    """Select the last unambiguous, already published revision of one venue."""
    return _catalog_at(CLASS, catalogs, at_ms, max_age_ms)


def _catalog_at(asset_class, catalogs, at_ms, max_age_ms):
    eligible = {}
    scope = set()
    for item in catalogs:
        if item["availableAtMs"] > _clock(at_ms):
            continue
        _verify(item, asset_class)
        scope.add((item["exchange"], item["environment"]))
        rank = item["observedAtMs"], item["availableAtMs"]
        eligible.setdefault(rank, {})[item["revision"]] = item
    if not eligible:
        raise UniverseUnavailable("no_universe_snapshot_at_decision")
    latest = eligible[max(eligible)]
    if len(scope) != 1 or len(latest) != 1:
        raise UniverseUnavailable("ambiguous_universe_revision")
    result = next(iter(latest.values()))
    _check(result, at_ms, max_age_ms, asset_class)
    return result


def _active(listing, at):
    return listing["validFromMs"] <= at and (listing["validUntilMs"] is None or at < listing["validUntilMs"])


def _equivalent(source, candidates):
    if len(candidates) != 1:
        return "ambiguous_destination" if candidates else "missing_destination_listing"
    target = candidates[0]
    if source["exchange"] == target["exchange"] and source["environment"] == target["environment"]:
        if (source["listingId"] != target["listingId"] or source["launchTimeMs"] != target["launchTimeMs"]
                or source["symbol"] != target["symbol"]):
            return "listing_identity_changed"
    elif (source["underlyingId"].startswith("native:") or
          not (source["reviewed"] and target["reviewed"])):
        return "unreviewed_equivalence"
    if source.get("marketClass") != target.get("marketClass"):
        return "market_class_mismatch"
    if any(source[k] != target[k] for k in ("issuer", "shareClass", "referenceMarket", "simulated")):
        return "share_identity_mismatch"
    if any(Decimal(source[k]) != Decimal(target[k]) for k in ("unitsPerContract", "priceFactor")):
        return "incompatible_units_or_price_factor"
    return None


def select_universe(source, destination, at_ms, *, symbols=None, intersection=False, max_age_ms=7_200_000):
    """Never replace a missing source. Destination failures only affect mappings or an explicit intersection."""
    return _select_universe(CLASS, source, destination, at_ms, symbols, intersection, max_age_ms)


def _select_universe(asset_class, source, destination, at_ms, symbols, intersection, max_age_ms):
    at = _clock(at_ms)
    _check(source, at, max_age_ms, asset_class)
    if isinstance(symbols, (str, bytes)) or type(intersection) is not bool:
        raise ValueError("invalid_stock_selection")
    requested = list(source["listings"] if symbols is None else dict.fromkeys(symbols))
    selected, mapped, unmapped = {}, {}, {}
    excluded = dict(source["excluded"]) if symbols is None else {}
    index = defaultdict(list)
    problem = "missing_destination_catalog"
    if destination is not None:
        try:
            _check(destination, at, max_age_ms, asset_class)
            for item in destination["listings"].values():
                if _active(item, at):
                    index[item["underlyingId"]].append(item)
            problem = None
        except UniverseUnavailable as exc:
            problem = "destination_" + str(exc)
    for symbol in requested:
        row = source["listings"].get(_text(symbol))
        if row is None or not _active(row, at):
            excluded[symbol] = source["excluded"].get(symbol, "not_in_observed_catalog" if row is None else "expired")
            continue
        candidates = index.get(row["underlyingId"], [])
        reason = problem or _equivalent(row, candidates)
        if reason:
            unmapped[symbol] = reason
            if intersection:
                excluded[symbol] = reason
                continue
        else:
            mapped[symbol] = dict(candidates[0], session=session_at(candidates[0], at))
        selected[symbol] = dict(row, session=session_at(row, at))
    return dict(listings=selected, mappings=mapped, unmapped=unmapped, excluded=excluded)
