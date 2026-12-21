"""Native Bybit V5 linear-USDT inputs for the shared V2.5 inventory transition.

The neutral prior and small isolated position are versioned scenarios. HTTP
receipts describe this observer, and as-of metadata has its own clock.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from time import time_ns

from quantinsight.data.exchanges.bybit.endpoints import BybitMarketRestEndpoint as Endpoints, BybitBase
from quantinsight.data.exchanges.bybit.open_interest import bybit_single_side_open_interest
from quantinsight.data.providers.normalized_rest import BybitNormalizedProvider
from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot, UniverseUnavailable
from .liquidation_heatmap_v2 import CohortConfig, MaintenanceTier
from .liquidation_heatmap_v25 import BYBIT_VERSION, STEP_MS, RasterConfig, _build_sparse_from_sources
from .liquidation_research_data import digest

CAPTURE_VERSION = "bybit_linear_heatmap.rest_capture.v1"
CATALOG_CAPTURE_VERSION = "bybit_linear_heatmap.rest_capture.v2"
_LEGACY_SYMBOLS = frozenset(("BTCUSDT", "ETHUSDT"))
METADATA_TTL_MS = 86_400_000
MAX_BARS = 200  # one bounded V5 page per endpoint
MAX_ATOMS = 65_536
RESPONSE_CLOCK_TOLERANCE_MS = 30_000  # clock skew budget for the REST envelope
ENDPOINTS = {
    "instrument": Endpoints.INSTRUMENTS_INFO,
    "risk": Endpoints.RISK_LIMIT,
    "trade": Endpoints.KLINE,
    "mark": Endpoints.MARK_PRICE_KLINE,
    "oi": Endpoints.OPEN_INTEREST,
}


def _clock(value):
    if type(value) is not int or not 0 <= value < 2**63-1:
        raise ValueError("invalid Unix millisecond clock")
    return value


def _native_stamp(value):
    if isinstance(value,str) and value.isascii() and value.isdecimal():
        return _clock(int(value))
    return _clock(value)


def _utc(ms):
    return datetime.fromtimestamp(ms // 1000, timezone.utc).replace(microsecond=ms % 1000 * 1000)


def _capture_identity(capture):
    symbol = capture.get("symbol")
    if (not isinstance(symbol, str) or not symbol.endswith("USDT")
            or not symbol[:-4].isalnum() or symbol != symbol.upper()):
        raise ValueError("invalid Bybit capture symbol")
    version = capture.get("schema_version")
    if version == CAPTURE_VERSION and symbol in _LEGACY_SYMBOLS:
        if "universe_snapshot_id" in capture or "universe_available_at_ms" in capture:
            raise ValueError("catalog reference on a legacy Bybit capture")
    elif version != CATALOG_CAPTURE_VERSION:
        raise ValueError("invalid Bybit capture version or unpinned symbol")
    return symbol


def _contract(universe, symbol, at, max_age):
    if not isinstance(universe, BybitUniverseSnapshot):
        raise UniverseUnavailable("archived_bybit_universe_required")
    return universe.contract_at(symbol, decision_at_ms=at, max_age_ms=max_age)


def _capture_contract(capture, universe, symbol, at, max_age):
    if capture["schema_version"] == CAPTURE_VERSION:
        return None
    contract = _contract(universe, symbol, at, max_age)
    if (capture.get("universe_snapshot_id") != universe.snapshot_id
            or capture.get("universe_available_at_ms") != universe.available_at_ms):
        raise UniverseUnavailable("bybit_universe_reference_mismatch")
    return contract


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError("missing or invalid number")
    decimal = Decimal(str(value))
    if not decimal.is_finite() or decimal < 0 or decimal > Decimal("1e30"):
        raise ValueError("invalid native value")
    return decimal


def _result(page, key, symbol, at):
    endpoint = ENDPOINTS[key].value
    params, payload = page["params"], page["payload"]
    if (page["endpoint"] != endpoint or params.get("symbol") != symbol or params.get("category") != "linear"
            or payload.get("retCode") != 0):
        raise ValueError("foreign or unsuccessful Bybit response")
    receipt, requested = _clock(page["received_at_ms"]), _clock(page["requested_at_ms"])
    if not requested <= receipt <= at:
        raise ValueError("unpublished source receipt")
    server = _native_stamp(payload["time"])
    if server < requested-RESPONSE_CLOCK_TOLERANCE_MS or server > receipt+RESPONSE_CLOCK_TOLERANCE_MS:
        raise ValueError("stale response or inconsistent native server clock")
    result = payload["result"]
    if result.get("category") != "linear" or result.get("symbol", symbol) != symbol:
        raise ValueError("Bybit response changed product or symbol")
    if key in ("trade", "mark", "oi") and result.get("symbol") != symbol:
        raise ValueError("missing native series identity")
    rows = result["list"]
    if not isinstance(rows,list) or len(rows)>MAX_BARS:
        raise ValueError("invalid or excessive page")
    if key in ("instrument","risk","oi") and any(
            not isinstance(row,dict) or row.get("symbol",symbol) != symbol for row in rows):
        raise ValueError("unexpected row identity")
    return rows


def _economics(instrument, risk, asset, *, contract=None, observed_at_ms=None):
    symbol = asset + "USDT"
    if len(instrument) != 1:
        raise ValueError("expected one instrument")
    row = instrument[0]
    if tuple(row.get(k) for k in ("symbol","baseCoin","quoteCoin","settleCoin","contractType","status")) != (
            symbol,asset,"USDT","USDT","LinearPerpetual","Trading"):
        raise ValueError("incompatible instrument or settlement")
    if contract is not None:
        contract.check_native(row, observed_at_ms=observed_at_ms)
    lowest = [r for r in risk if r.get("isLowestRisk") == 1 and r.get("symbol") == symbol]
    if len(lowest) != 1:
        raise ValueError("missing unique native lowest risk tier")
    tier = lowest[0]
    cap, mmr = _number(tier["riskLimitValue"]), _number(tier["maintenanceMargin"])
    lev = min(_number(tier["maxLeverage"]), _number(row["leverageFilter"]["maxLeverage"]))
    tick = _number(row["priceFilter"]["tickSize"])
    qty_step = _number(row["lotSizeFilter"]["qtyStep"])
    # The first tier has no preceding tier deduction. This exception is not
    # applied to any later tier. No entry or possible trigger can reach tier 2.
    deduction = tier["mmDeduction"]
    if deduction not in ("", "0", 0) and _number(deduction) != 0:
        raise ValueError("invalid first-tier deduction")
    notional = Decimal(10_000)
    if contract is not None:
        # The maximum possible trigger notional is <1.5x entry notional
        # for leverage >=2 and nonnegative MMR. Keep a conservative 2x margin.
        notional = min(notional, cap / 2)
        if notional < max(1, contract.minimum_notional):
            raise ValueError("native tier cannot fit the minimum scenario notional")
    if ((contract is None and cap <= 20_000)
            or not (0 < mmr < Decimal(".5") and lev >= 2 and tick > 0 and qty_step > 0)):
        raise ValueError("tier does not cover the fixed small-position scenario")
    metadata = {"book": "bybit:linear:"+symbol, "contract_type": row["contractType"],
                "settlement": row["settleCoin"], "base": asset, "quantity_unit": asset,
                "tick": str(tick.normalize()), "qty_step": str(qty_step.normalize()),
                "risk_id": tier["id"], "first_tier_cap": str(cap.normalize()),
                "mmr": str(mmr.normalize()), "native_effective_max_leverage": str(lev.normalize()),
                "mm_deduction": "0"}
    if contract is not None:
        metadata.update(launch_time_ms=contract.launch_time_ms, symbol_id=contract.symbol_id,
                        delivery_time_ms=contract.delivery_time_ms, minimum_quantity=str(contract.minimum_quantity),
                        minimum_notional=str(contract.minimum_notional), scenario_position_notional=str(notional.normalize()))
    config = CohortConfig(aggressor_bias=0, tier_source="bybit_v5_native_lowest_risk",
                          scenario_position_notional=float(notional),
                          tiers=(MaintenanceTier(0,float(cap),float(mmr),0,float(min(125,lev))),))
    if contract is not None and not any(
        leverage * multiplier <= float(lev) and 1 / (leverage * multiplier) > float(mmr)
        for leverage in config.leverage for multiplier in (.9, 1, 1.1)
    ):
        raise ValueError("no modeled leverage band fits native risk tier")
    return config, metadata


def _unique(target, stamp, row):
    if stamp in target and target[stamp] != row:
        raise ValueError("conflicting duplicate data")
    target[stamp] = row


def _bars(rows, lo, hi, *, trades):
    out = {}
    for row in rows:
        stamp = _native_stamp(row[0])
        if stamp < lo or stamp >= hi:
            continue
        if stamp % STEP_MS:
            raise ValueError("unaligned native candle")
        o,h,l,c = map(_number,row[1:5])
        if not 0 < l <= min(o,c) <= max(o,c) <= h:
            raise ValueError("invalid candle geometry")
        item = dict(zip(("open","high","low","close"),map(float,(o,h,l,c))))
        if trades:
            item.update(volume=float(_number(row[5])),trade_count=None)
        _unique(out,stamp,item)
    return out


def _stock(rows, lo, hi, qty_step):
    points, fields = {}, set()
    max_discrepancy = Decimal(0)
    for row in rows:
        t = _native_stamp(row["timestamp"])
        if not lo < t <= hi:
            continue
        if t % STEP_MS:
            raise ValueError("OI observation not at the UTC grid boundary")
        qty, field = bybit_single_side_open_interest(row)
        if qty is None:
            raise ValueError("missing single-side open interest")
        if row.get("singleOpenInterest") not in (None,"") and row.get("openInterest") not in (None,""):
            total = _number(row["openInterest"])
            discrepancy = abs(total - qty * 2)
            # The one-sided field can be quantized to the base-size step.
            # Doubling a nearest-step value can differ by one full step,
            # plus the bilateral field's final printed fractional place.
            quantum = Decimal(1).scaleb(min(0, total.as_tuple().exponent))
            if discrepancy > qty_step + min(qty_step, quantum):
                raise ValueError("conflicting counting units in open interest")
            max_discrepancy = max(max_discrepancy, discrepancy)
        fields.add(field)
        _unique(points,t-STEP_MS,{"value":float(_number(qty)),"observed_at":t,"semantic_time":"boundary_sample"})
    return points, sorted(fields), str(max_discrepancy)


def build_bybit_liquidation_heatmap(capture, *, available_at_ms, previous_state=None, raster=None,
                                    metadata_ttl_ms=METADATA_TTL_MS, clock_kind="observed",
                                    universe=None, universe_max_age_ms=METADATA_TTL_MS):
    """Replay an immutable capture. Unavailable input cannot publish an older surface as current.

    Observed analysis uses only metadata receipts available by the interval open.
    Reconciled analysis explicitly applies the captured metadata vintage to past bars.
    For a historical correction replay from a checkpoint before the corrected bar.
    """
    at = _clock(available_at_ms)
    symbol = _capture_identity(capture)
    if clock_kind not in ("observed", "reconciled", "simulated") or type(metadata_ttl_ms) is not int or metadata_ttl_ms <= 0:
        raise ValueError("invalid clock policy or metadata TTL")
    asset = symbol[:-4]
    if previous_state is not None and (previous_state.get("symbol"),previous_state.get("venue"),previous_state.get("version")) != (
            symbol,"bybit",BYBIT_VERSION):
        raise ValueError("checkpoint belongs to a different book or model")
    lo, hi = _clock(capture["start_ms"]), _clock(capture["end_ms"])
    if lo % STEP_MS or hi % STEP_MS or not lo < hi <= lo+MAX_BARS*STEP_MS or hi > at:
        raise ValueError("invalid or open requested interval")
    raster = raster or RasterConfig()
    capture_hash = digest(capture)
    def missing(reason):
        return {"asset":asset,"venue":"bybit","symbol":symbol,"product":"perpetuals","quote_asset":"USDT",
                "estimated":True,"unit":"relative_density","calculation_version":BYBIT_VERSION,"available":False,
                "interval":"15m","generated_at":_utc(at).isoformat(),"model_effective_at":None,"clock_kind":clock_kind,
                "model_quality":{"status":"unavailable","reason":reason},"model_state":previous_state,
                "native_capture":capture,"native_capture_hash":capture_hash}
    if at-hi >= 2*STEP_MS and clock_kind != "reconciled":
        return missing("expired_interval")
    try:
        contract = _capture_contract(capture, universe, symbol, at, universe_max_age_ms)
        pages = capture["pages"]
        data = {k:_result(pages[k],k,symbol,at) for k in ENDPOINTS}
        for key in ("trade","mark","oi"):
            query = pages[key]["params"]
            if (pages[key]["requested_at_ms"] < hi or _native_stamp(pages[key]["payload"]["time"]) < hi or
                    (key == "oi" and (query.get("intervalTime"),query.get("startTime"),query.get("endTime")) != ("15min",lo+STEP_MS,hi))
                    or (key != "oi" and (query.get("interval"),query.get("start"),query.get("end")) != ("15",lo,hi-1))):
                return missing("unverified_closed_interval_request")
        config,metadata = _economics(data["instrument"],data["risk"],asset,contract=contract,
                                    observed_at_ms=_native_stamp(pages["instrument"]["payload"]["time"]))
        for key in ("instrument","risk"):
            if at-pages[key]["received_at_ms"] >= metadata_ttl_ms:
                return missing("stale_native_metadata")
        metadata_received = max(pages[k]["received_at_ms"] for k in ("instrument","risk"))
        known = metadata_received
        if contract is not None:
            if _native_stamp(pages["risk"]["payload"]["time"]) < contract.launch_time_ms:
                return missing("risk_tier_predates_listing")
            known = max(known, universe.available_at_ms)
            # Even reconciled bars may not predate the current contract's launch.
            lo = max(lo, ((contract.launch_time_ms+STEP_MS-1)//STEP_MS)*STEP_MS)
            if lo >= hi:
                return missing("no_full_interval_since_listing")
        if clock_kind != "reconciled":
            lo = max(lo, ((known+STEP_MS-1)//STEP_MS)*STEP_MS)
            if lo >= hi:
                return missing("metadata_not_known_at_interval_open")
        bars = _bars(data["trade"],lo,hi,trades=True)
        marks = _bars(data["mark"],lo,hi,trades=False)
        oi, fields, discrepancy = _stock(data["oi"],lo,hi,Decimal(metadata["qty_step"]))
    except UniverseUnavailable as exc:
        return missing(str(exc))
    except (ValueError, KeyError, TypeError, IndexError, OverflowError, InvalidOperation) as exc:
        return missing(f"invalid_native_input:{exc}")
    stamp = hi - STEP_MS
    if any(stamp not in observations for observations in (bars,marks,oi)):
        return missing("missing_aligned_trade_mark_or_oi")
    metadata_hash = digest(metadata)
    latest_hash = digest([bars[stamp],marks[stamp],oi[stamp],metadata_hash,clock_kind])
    if previous_state is not None:
        listing = (previous_state.get("bybit_listing_launch_ms"), previous_state.get("bybit_listing_symbol_id"))
        if contract is not None and listing != (contract.launch_time_ms, contract.symbol_id):
            # Legacy BTC/ETH can start a new bound baseline via the model config hash.
            if listing[0] is not None or symbol not in _LEGACY_SYMBOLS:
                return missing("checkpoint_listing_mismatch")
        if contract is None and listing[0] is not None:
            return missing("checkpoint_requires_pinned_catalog")
        if previous_state.get("bybit_clock_kind") != clock_kind:
            raise ValueError("checkpoint mixes observed and research clocks")
        cursor = previous_state["last_processed"]
        if cursor is not None and (hi-1 < cursor or (hi-1 == cursor and
                previous_state.get("bybit_last_input_hash") != latest_hash)):
            return missing("historical_revision_requires_prior_checkpoint")
        if cursor is not None and lo < cursor+1 and (hi-1 != cursor or lo != stamp):
            return missing("overlapping_history_requires_prior_checkpoint")
        if len(previous_state.get("atoms",()))+90*len(bars) > MAX_ATOMS:
            return missing("sparse_inventory_capacity")
    model = _build_sparse_from_sources(
        (bars,marks,oi,{}), asset=asset, symbol=symbol, now=_utc(at), previous_state=previous_state,
        config=config,raster=raster,venue="bybit",version=BYBIT_VERSION,venue_metadata_hash=metadata_hash,
        price_tick=float(contract.tick_size) if contract is not None else None)
    # Retransmission of the same closed inputs keeps its original observation.
    original = previous_state if previous_state and previous_state["last_processed"] == hi-1 else {}
    evidence_hash = original.get("bybit_source_capture_hash", capture_hash)
    model["model_state"].update(bybit_clock_kind=clock_kind, bybit_last_input_hash=latest_hash,
                                bybit_source_capture_hash=evidence_hash)
    # Source receipts change on polling. Economic configuration identity must not.
    model["methodology"].update(
        native_metadata=metadata, side_prior="neutral_half_each", metadata_ttl_ms=metadata_ttl_ms,
        notes=["Bybit OI is a base-asset, single-sided stock sampled at the exact UTC boundary.",
               "Closed native MARK retires inventory. LAST supplies the entry center.",
               "Scenario equity equals linear maintenance at liquidation; funding, fees, cross-margin and extra margin excluded."])
    model.update(clock_kind=clock_kind,native_capture=capture,native_capture_hash=capture_hash)
    model["model_quality"].update(oi_fields=fields, max_observed_oi_discrepancy_base=discrepancy, metadata_received_at_ms=metadata_received,
                                  source_capture_hash=evidence_hash, latest_input_hash=latest_hash, observed_liquidation_validation="unmeasured")
    if contract is not None:
        original_universe_id = original.get("bybit_source_universe_snapshot_id", universe.snapshot_id)
        model["model_state"].update(bybit_listing_launch_ms=contract.launch_time_ms, bybit_listing_symbol_id=contract.symbol_id,
                                    bybit_source_universe_snapshot_id=original_universe_id)
        model["model_quality"]["source_universe_snapshot_id"] = original_universe_id
        model["model_quality"].update(
            requested_intervals=(hi-capture["start_ms"])//STEP_MS,
            aligned_intervals=len(bars.keys() & marks.keys() & oi.keys()),
            model_inputs_known_at_ms=known,
        )
        model["methodology"]["price_grid_policy"] = "relative_range_closed_bar_span_and_native_tick.v1"
    return model


class BybitLiquidationIntelligence:
    """A shared REST client, per-book risk receipts and an injectable point-in-time catalog."""
    def __init__(self, client=None, *, clock_ms=None, raster=None, metadata_ttl_ms=METADATA_TTL_MS,
                 universe=None, universe_max_age_ms=METADATA_TTL_MS):
        self.client = client if client is not None else BybitNormalizedProvider()
        self.clock_ms = clock_ms or (lambda: (time_ns()+999_999)//1_000_000)
        self.raster = raster or RasterConfig()
        if type(metadata_ttl_ms) is not int or metadata_ttl_ms <= 0:
            raise ValueError("invalid metadata TTL")
        self.metadata_ttl_ms = metadata_ttl_ms
        if universe is not None and not isinstance(universe, BybitUniverseSnapshot):
            raise TypeError("expected BybitUniverseSnapshot")
        self.universe = universe
        self.universe_max_age_ms = _clock(universe_max_age_ms)
        self._metadata = {}

    def restore_metadata(self, capture):
        """Restore the exact instrument and risk receipts after a process restart.

        An expired or superseded pair returns False. Foreign, corrupted or future
        input raises ValueError. No request occurs and no receipt clock advances.
        """
        at = _clock(self.clock_ms())
        try:
            symbol = _capture_identity(capture)
            # Restore metadata under the current catalog only after independently
            # comparing the native row to that listing, including its launch and filters.
            contract = None
            if self.universe is not None or capture["schema_version"] == CATALOG_CAPTURE_VERSION:
                contract = _contract(self.universe, symbol, at, self.universe_max_age_ms)
            pairs = {k:capture["pages"][k] for k in ("instrument","risk")}
            instrument = _result(pairs["instrument"],"instrument",symbol,at)
            risk = _result(pairs["risk"],"risk",symbol,at)
            _economics(instrument,risk,symbol[:-4],contract=contract,
                       observed_at_ms=_native_stamp(pairs["instrument"]["payload"]["time"]))
            if contract and _native_stamp(pairs["risk"]["payload"]["time"]) < contract.launch_time_ms:
                raise ValueError("risk tier predates listing")
        except (ValueError, TypeError, KeyError, AttributeError, InvalidOperation) as exc:
            raise ValueError(f"invalid Bybit metadata archive: {exc}") from exc
        current = self._metadata.get(symbol)
        for k,page in pairs.items():
            stamp = page["received_at_ms"]
            if at-stamp >= self.metadata_ttl_ms or current and current[k]["received_at_ms"] > stamp:
                return False
            if current and current[k]["received_at_ms"] == stamp and current[k] != page:
                raise ValueError("conflicting Bybit metadata at the same receipt")
        self._metadata[symbol] = deepcopy(pairs)
        return True

    def capture(self, asset, *, intervals=1):
        if not isinstance(asset,str) or not asset.isalnum() or asset != asset.upper():
            raise ValueError("expected the native base asset")
        if type(intervals) is not int or not 1 <= intervals <= MAX_BARS:
            raise ValueError("expected 1..200 closed intervals")
        symbol = asset + "USDT"
        now = _clock(self.clock_ms())
        contract = None
        header = {"schema_version":CAPTURE_VERSION}
        if self.universe is not None or symbol not in _LEGACY_SYMBOLS:
            contract = _contract(self.universe, symbol, now, self.universe_max_age_ms)
            header = {"schema_version":CATALOG_CAPTURE_VERSION, "universe_snapshot_id":self.universe.snapshot_id,
                      "universe_available_at_ms":self.universe.available_at_ms}
        hi = now // STEP_MS * STEP_MS
        lo = hi - intervals * STEP_MS
        def page(key, extra):
            endpoint = ENDPOINTS[key]
            query = {"category":"linear","symbol":symbol,**extra}
            started = _clock(self.clock_ms())
            body = self.client._get(BybitBase.REST.value + endpoint.value.split()[1],query)
            return {"endpoint":endpoint.value,"params":query,"requested_at_ms":started,
                    "received_at_ms":_clock(self.clock_ms()),"payload":body}
        pages = {}
        cached = self._metadata.get(symbol)
        if cached is not None and contract is not None:
            try:
                native = cached["instrument"]["payload"]
                contract.check_native(native["result"]["list"][0], observed_at_ms=_native_stamp(native["time"]))
            except UniverseUnavailable:
                cached = None
        if cached is not None and all(0 <= now-p["received_at_ms"] < self.metadata_ttl_ms for p in cached.values()):
            pages.update(deepcopy(cached))
        else:
            for key in ("instrument", "risk"):
                pages[key] = page(key,{})
            try:
                at = max(p["received_at_ms"] for p in pages.values())
                _economics(*(_result(pages[k],k,symbol,at) for k in ("instrument","risk")), asset,
                           contract=contract, observed_at_ms=_native_stamp(pages["instrument"]["payload"]["time"]))
            except (ValueError, TypeError, KeyError, InvalidOperation):
                pass  # Keep the raw failure for replay. Retry metadata on the next poll.
            else:
                self._metadata[symbol] = deepcopy(pages)
        for key in ("trade","mark"):
            pages[key] = page(key,{"interval":"15","start":lo,"end":hi-1,"limit":intervals})
        pages["oi"] = page("oi",{"intervalTime":"15min","startTime":lo+STEP_MS,"endTime":hi,"limit":intervals})
        return {**header,"symbol":symbol,"start_ms":lo,"end_ms":hi,"pages":pages}

    def build_snapshot(self, asset, *, previous_state=None):
        capture = self.capture(asset)
        snapshot = build_bybit_liquidation_heatmap(
            capture,available_at_ms=self.clock_ms(),previous_state=previous_state,
            raster=self.raster,metadata_ttl_ms=self.metadata_ttl_ms,
            universe=self.universe,universe_max_age_ms=self.universe_max_age_ms)
        snapshot["generated_at"] = _utc(self.clock_ms()).isoformat()
        if "freshness" in snapshot:
            snapshot["freshness"]["generated_at"] = snapshot["generated_at"]
        return snapshot
