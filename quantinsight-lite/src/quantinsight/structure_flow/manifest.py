"""Serializable contract of the flat research projection and the versioned explanation."""
from quantinsight.trade_flow.features import FEATURE_VERSION
from dataclasses import fields
from .common import SCHEMA_VERSION, canonical_hash, wire
from .mss import MSS_VERSION, MSSConfig
from .projection import EXPORT_COLUMNS, PROFILES, RULE_VERSION, SOURCE_POLICIES, FilterPolicy
from .sweep import SWEEP_VERSION, SweepConfig
from .zones import EXTRACTOR, ClusterConfig


REGISTRY_VERSION = "structure_flow.registry.v2"

_DESCRIPTIONS = {
    "structure_direction": "Current protected-swing regime",
    "mss_direction": "Direction of the last confirmed structural shift",
    "mss_failed": "Subsequent failure of the last MSS under its configured return-close rule",
    "mss_age_seconds": "Elapsed time since logical confirmation of the last MSS",
    "break_distance_atr": "Price distance of the last structural break divided by prior ATR",
    "cluster_distance_atr": "Distance of the close outside the selected zone divided by frozen ATR",
    "cluster_strength_raw": "Source quantity in the selected cluster at its frozen version",
    "cluster_strength_percentile": "Within-source, within-snapshot rank of the strongest qualifying bin",
    "cluster_observed_age_seconds": "Observed span of consecutive zone publications at interaction",
    "cluster_staleness_seconds": "Elapsed time from last frozen zone observation to sweep candle close",
    "approach_rate_atr_per_bar": "Decrease in distance over the configured approach bars in ATR per bar",
    "overshoot_atr": "Largest observed price extension beyond the far edge since traversal divided by frozen ATR",
    "sweep_age_seconds": "Elapsed time since logical confirmation of the last sweep",
    "sweep_reclaim_direction": "Direction of the reclaim of the last confirmed sweep",
    "cvd_normalized_delta": "Classified buy minus sell quantity divided by classified quantity in the source window",
}

# JSON scalar domains. Decimal bounds describe mathematical values and the default
# preserves the exact wire representation. Constructor validation remains authoritative.
def parameter_registry():
    domains = {
        "cluster": (ClusterConfig, {
            "minimum_raw": ("decimal","native modeled base quantity",0,None),
            "minimum_score": ("decimal","fraction",0,1), "minimum_percentile": ("decimal?","midrank",0,1),
            "min_percentile_bins": ("integer","bins",2,512), "bridge_bins": ("integer","bins",0,8),
            "max_width_bins": ("integer","bins",1,512), "max_width_price": ("positive_decimal?","price",0,None),
            "link_distance_bins": ("decimal","bin widths",0,4), "ttl_ms": ("integer","ms since effective close",1,604800000),
            "max_observation_gap_ms": ("integer","ms between receipts",1,604800000)}),
        "sweep": (SweepConfig, {
            "atr_period": ("integer","bars",1,512), "approach_bars": ("integer","bars",1,128),
            "approach_distance_atr": ("positive_decimal","ATR",0,1000),
            "penetration_ticks": ("integer","ticks",1,100000), "penetration_atr": ("decimal","ATR",0,1000),
            "reclaim_ticks": ("integer","ticks",0,100000), "reclaim_atr": ("decimal","ATR",0,1000),
            "reclaim_max_bars": ("integer","additional bars",0,512),
            "acceptance_close_count": ("integer","consecutive bars",1,512),
            "event_ttl_bars": ("integer","bars since sweep",1,4096),
            "interaction_max_bars": ("integer","bars",1,4096), "rearm_bars": ("integer","bars",1,512),
            "rearm_distance_atr": ("positive_decimal","ATR",0,1000)}),
        "structure": (MSSConfig, {
            "left": ("integer","bars",1,64), "right": ("integer","bars",1,64),
            "atr_period": ("integer","bars",1,512), "break_ticks": ("integer","ticks",0,10000),
            "break_atr": ("decimal","ATR",0,100), "failure_ticks": ("integer","ticks",0,10000),
            "failure_closes": ("integer","consecutive bars",1,64)}),
        "policy": (FilterPolicy, {
            "min_strength_percentile": ("decimal?","frozen midrank",0,1),
            "min_persistence_ms": ("integer","ms observed",0,2**63-2),
            "event_window_ms": ("integer","ms since event",1,604800000),
            "cvd_threshold": ("decimal","normalized delta magnitude",0,1),
            "cvd_window_minutes": ("integer","minutes",1,10080)}),
    }
    requires = {
        "cluster": "estimated grid and source configuration known by cutoff",
        "sweep": "closed candles and compatible native zone, tick and eligible ATR",
        "structure": "closed candles from the designated 2h or 4h book",
        "policy": "projected values at decision cutoff",
    }
    result = {}
    for group,(cls,rows) in domains.items():
        defaults = {f.name:f.default for f in fields(cls)}
        for name,(kind,unit,lo,hi) in rows.items():
            prefix = group+"."+name
            dependency = requires[group]
            if prefix in ("policy.min_strength_percentile","policy.min_persistence_ms"):
                dependency = "SWEEP_ONLY, SWEEP_MSS or HTF_CONTEXT with require_sweep"
            elif prefix.startswith("policy.cvd"):
                dependency = "require_cvd and compatible TradeFlow snapshot"
            result[prefix] = dict(type=kind, unit=unit, minimum=lo, exclusive_minimum=kind.startswith("positive"),
                                  maximum=hi, default=wire(defaults[name]), requires=dependency)
    result["sweep.timeframe_minutes"] = dict(type="integer",unit="minutes",minimum=1,maximum=1440,default=15,
                                                requires="UTC aligned closed candles in that timeframe")
    for name,values,default,requires_when in (
        ("profile",list(PROFILES),"INDEPENDENT","independent input series"),
        ("source_policy",list(SOURCE_POLICIES),"ANY_COMPATIBLE_SOURCE","source class must be fixed for each hypothesis"),
        ("direction",["BULLISH","BEARISH"],"BULLISH","directional profile or CVD"),
        ("sequence",["none","physical","confirmation"],"none","ordering requires HTF_CONTEXT with both mandatory events"),
        ("require_sweep",[False,True],True,"mandatory for SWEEP_ONLY and SWEEP_MSS, optional in HTF_CONTEXT"),
        ("require_mss_2h",[False,True],True,"false for SWEEP_ONLY, true for SWEEP_MSS, optional in HTF_CONTEXT"),
        ("require_cvd",[False,True],False,"applies independently across profiles"),
    ):
        result["policy."+name] = dict(type="enum",unit="policy setting",allowed_values=values,default=default,
                                     requires=requires_when)
    fixed = {"policy.source_policy", "policy.profile", "policy.require_cvd", "policy.require_sweep", "policy.require_mss_2h"}
    for key, descriptor in result.items():
        descriptor["category"] = "hypothesis_definition" if key in fixed else "research_parameter"
    return result


def feature_manifest() -> dict:
    parameters = parameter_registry()
    rows = []
    for name in sorted(EXPORT_COLUMNS):
        structural = name.endswith(("_2h","_4h"))
        cvd = name == "cvd_normalized_delta"
        source = "mss" if structural else "TradeFlow.FeatureSnapshot" if cvd else "sweep"
        unit = "ATR" if "_atr" in name else "seconds" if "_seconds" in name else "fraction"
        dtype = "decimal"
        enum = None
        if "direction" in name:
            unit, dtype, enum = "direction","integer",{"1":"bullish/up","-1":"bearish/down"}
        elif "failed" in name:
            unit,dtype = "boolean","boolean"
        elif "strength_raw" in name:
            unit = "selected zone.unit (modeled_base_quantity for native V2.5)"
        elif "per_bar" in name:
            unit = "ATR/bar"
        rows.append(dict(name="qi_sf_"+name,type=dtype,unit=unit,enum=enum,nullable=True,origin=source,
                         version=MSS_VERSION if structural else FEATURE_VERSION if cvd else SWEEP_VERSION,
                         window=name[-2:] if structural else "cvd_window_minutes" if cvd else "sweep_minutes",
                         quality="validity_mask=true; closed and published by cutoff",
                         update="as-of publication, identified corrections replace by economic close"))
        measurement = name.removeprefix("above_").removeprefix("below_")
        measurement = measurement.removesuffix("_2h").removesuffix("_4h")
        groups = ("structure.", "policy.event_window") if structural else ("policy.cvd",) if cvd else ("cluster.", "sweep.", "policy.source_policy", "policy.event_window_ms", "policy.min_")
        quality = ("fresh valid closed structural lane by cutoff" if structural else
                   "eligible TradeFlow input with matching universe, decision and horizon" if cvd else
                   "fresh closed sweep lane, compatible native source and price basis; qualified frozen inputs")
        deps = ["closed native candles"] if structural else ["TradeFlow eligible normalized_delta"] if cvd else [
            "single native cluster source allowed by source_policy", "closed same-basis sweep candles"]
        warmup = ("left+right+1 consecutive closed bars for a pivot, then a qualifying protected break; "
                  "ATR features additionally require positive prior ATR" if structural else
                  "complete classified trade-flow window" if cvd else
                  "atr_period+1 closed bars for prior ATR; trajectory fields also require approach_bars and zone history")
        if enum:
            domain = [-1, 1]
        elif dtype == "boolean":
            domain = [False, True]
        else:
            domain = {"finite": True, "minimum": -1 if cvd else 0,
                      "maximum": 1 if cvd or "percentile" in name else None}
        rows[-1].update(feature_id=rows[-1]["name"], description=_DESCRIPTIONS[measurement],
                        data_type=dtype, allowed_values=domain,
                        source_dependencies=deps, market_dependencies=["single venue USDT perpetual: Binance BTC/ETH or Bybit admitted linear contract"],
                        timeframe=rows[-1]["window"], warmup_requirements=warmup, quality_requirements=quality,
                        update_policy=rows[-1]["update"], feature_version=rows[-1]["version"],
                        parameter_schema=[k for k in parameters if k.startswith(groups)])
    result = dict(registry_version=REGISTRY_VERSION,parameter_definitions=parameters,schema_version=SCHEMA_VERSION,rule_version=RULE_VERSION,extractor=EXTRACTOR,
                  profiles=list(PROFILES),native_registration="verified_process_local",
                  native_adapters={"mm_engine":{"verified_version":"0.0.219","registry":"in_process",
                      "verification":"offline_native_ast_and_generator","deployment_registration":"integration_pending",
                      "entrypoint":"quantinsight.structure_flow.algomaker.register_features"}},
                  columns=rows,
                  required_invariants=["single venue/product/symbol","qualified price basis","confirmed UTC bars",
                                       "knowledge cutoff","explicit missing values","evidence and revision identity"],
                  research_parameters={
                      "cluster":["minimum_raw","minimum_score","minimum_percentile","max_width_bins","bridge_bins"],
                      "sweep":["approach_distance_atr","penetration_ticks","penetration_atr","reclaim_ticks",
                               "reclaim_atr","reclaim_max_bars","acceptance_close_count","event_ttl_bars"],
                      "structure":["left","right","break_ticks","break_atr","failure_ticks","failure_closes"],
                      "policy":["event_window_ms","sequence","cvd_threshold","min_strength_percentile","min_persistence_ms"]},
                  structured_outputs=[
                      dict(name="selected_above / selected_below / episodes[]",type="episode",
                           fields={"cluster_id":"stable source entity", "cluster_version":"source revision",
                                   "snapshot_id":"source receipt", "source_type":"heatmap | pivot | book",
                                   "nature":"estimated | proxy | observed","cluster_price_basis":"MARK | LAST | INDEX",
                                   "source_side":"original source label","zone_side_at_start":"ABOVE | BELOW",
                                   "sweep_state":"TRACKED | APPROACHING | TOUCHED | BREACHED | SWEEP_CONFIRMED | ACCEPTED_BEYOND | INVALIDATED | EXPIRED",
                                   "sweep_timeframe":"minutes","cross_direction":"UP | DOWN | null",
                                   "reclaim_direction":"UP | DOWN | null","cluster_unit":"source mass unit"},
                           selection="distance, strength and stable ID per side",origin=SWEEP_VERSION,
                           update="per closed sweep candle, active interaction retains its source revision"),
                      dict(name="mss_2h_event / mss_4h_event / latest_sweep",type="Event or null",
                           window="last occurrence in the detector",origin=[MSS_VERSION,SWEEP_VERSION],
                           update="published occurrence or revision",quality="consult channels and operational validity"),
                      dict(name="last_sweep_operationally_valid",type="boolean or null",window="at decision",
                           origin=RULE_VERSION,update="deadline or subsequent episode transition"),
                      dict(name="channels / validity_mask / policy_checks",type="quality and evidence",
                           window="at decision",origin=RULE_VERSION,update="each projected decision",
                           enum=["PASS","FAIL","UNAVAILABLE"])],
                  external_execution=["position sizing","orders","stop loss","take profit","breakeven","leverage","exposure",
                                      "deduplication at execution","expiry enforcement"])
    return {**result,"manifest_hash":canonical_hash(result)}
