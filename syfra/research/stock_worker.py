"""Process-local contracts for the opt-in TradFi perpetual universes.

The native controller remains responsible for campaign IDs, locks, scheduling,
selection, accounting and recovery. A stock selection is pinned before the
worker resolves any catalog or reuses any market data.
"""
from contextvars import ContextVar
from functools import lru_cache, wraps
from hashlib import sha256
from pathlib import Path
from . import stock_mixed

FIELD = "stockUniverse"
UNIVERSE = "stock_perpetuals"
TRADFI = "tradfi_perpetuals"
VENUES = {"bybit": "Bybit Linear", "bingx": "BingX Linear"}
_base_description = ContextVar("stock_base_description", default=False)


def supports_bingx(preset, meta):
    """Accept the contracts the BingX adapter can actually replay on closed native LAST."""
    if not isinstance(preset, str) or not isinstance(meta, dict) or meta.get("timeframe", "15m") != "15m":
        return False
    tape = meta.get("executionTape") or {}
    if tape.get("clockMs") == 900_000 and tape.get("predicate") == "v6a" and tape.get("timers"):
        return True
    mining = meta.get("mining") or {}
    return (mining.get("version") == "parametric@1"
            and mining.get("execution") == "Factory.stop_and_reverse@1.0.0"
            and {"LAST 15m", "MARK 15m", "settlements"} <= set(mining.get("inputs", ())))


@lru_cache(maxsize=1)
def source_hash():
    from quantinsight.market_data import bybit_universe, stock_perpetuals, stock_sessions, tradfi_perpetuals

    sources = [Path(__file__).with_name(name) for name in (
        "stock_worker.py", "stock_replay.py", "stock_monitor.py", "stock_mixed.py", "sweep_factory.py",
        "stock_catalog.py", "stock_universe.py", "stock_reference.py", "stock_bingx.py", "stock_bingx_worker.py")]
    sources.extend(Path(module.__file__) for module in (
        bybit_universe, stock_perpetuals, stock_sessions, tradfi_perpetuals))
    package = Path(stock_perpetuals.__file__).resolve().parents[1]
    sources.extend(package / name for name in (
        "data/providers/bingx_rest.py", "structure_flow/common.py", "structure_flow/feeds.py",
        "trade_flow/domain.py"))
    return sha256(b"\0".join(path.read_bytes() for path in sources)).hexdigest()


def install_profile():
    """The upstream schema describes crypto. Extend only explicitly resolved profiles."""
    import research_profile as profiles
    from . import leverage_worker

    if getattr(profiles, "syfra_stocks", False):
        return
    leverage_worker.install_profile()
    original, identifier = profiles.normalize_profile, profiles.campaign_id
    prepare = leverage_worker.prepare

    @lru_cache(maxsize=1)
    def strategies():
        return profiles.capabilities()["registeredStrategies"]

    @wraps(original)
    def normalize(raw):
        if not isinstance(raw, dict) or FIELD not in raw:
            if (_base_description.get() and isinstance(raw, dict) and
                    raw.get("symbolUniverse") in (UNIVERSE, TRADFI, stock_mixed.MIXED) and raw.get("preset") == profiles.PRESET):
                # The installed Sweep formatter derives its base description
                # from DEFAULT_PROFILE fields and discards extension fields.
                raw = dict(raw, symbolUniverse=profiles.FIXED["symbolUniverse"], venue=profiles.FIXED["venue"])
            return original(raw)
        from .stock_universe import validate
        data = raw.copy()
        universe = validate(data.pop(FIELD))
        asset = stock_mixed.profile_class(universe)
        if "symbols" in data or data.get("symbolUniverse") != asset:
            raise ValueError("Declare a lista de contratos uma única vez, no universo selecionado.")
        venue = universe["source"] + "_linear"
        if data.get("venue", profiles.FIXED["venue"]) != venue:
            raise ValueError("A origem do contrato diverge da corretora do perfil.")
        # The upstream parser accepts one literal venue for validating rule
        # syntax. No data, order, snapshot or model sees this temporary value.
        data["venue"] = profiles.FIXED["venue"]
        data["symbolUniverse"] = profiles.FIXED["symbolUniverse"]
        normalized = original(data)
        if profiles.sweep_minutes(normalized) != 15:
            raise ValueError("O relógio de perpétuos TradFi do Factory exige LAST 15m.")
        if universe["source"] == "bingx":
            from position_producers import selected
            preset = normalized["preset"]
            if (not supports_bingx(preset, strategies().get(preset))
                    or (preset != profiles.V6_PRESET and not selected(normalized))):
                raise ValueError("O produtor solicitado não publicou um contrato LAST 15m compatível com a BingX.")
            if "mining" in normalized and len(universe["symbols"]) > normalized["mining"]["maxContracts"]:
                raise ValueError("O universo BingX excede o orçamento maxContracts declarado para a mineração.")
        return dict(normalized, venue=venue, symbolUniverse=asset, stockUniverse=universe)

    @wraps(identifier)
    def campaign_id(catalog_id, profile):
        value = identifier(catalog_id, profile)
        if (profile.get(FIELD) or {}).get("source") == "bingx":
            return "bingx-" + value.removeprefix("bybit-")
        return value

    @wraps(prepare)
    def compile_profile(raw, root=None):
        result = prepare(raw, root)
        if FIELD in raw:
            from quantinsight.structure_flow.common import canonical_hash
            from position_producers import selected
            profile = result["profile"]
            if profile[FIELD] != raw[FIELD]:
                raise ValueError("A seleção de ações mudou durante a compilação.")
            # Registered producers already bind their complete normalized
            # profile and compare that hash again during their native replay.
            if not selected(profile):
                model = result["model"]
                model["modelsHash"] = canonical_hash((model["modelsHash"], profile[FIELD], source_hash()))
            result.pop("compatibleModels", None)
        return result

    profiles.normalize_profile = normalize
    profiles.campaign_id = campaign_id
    leverage_worker.prepare = compile_profile
    profiles.syfra_stocks = True


def install_factory(campaign):
    """Install once before the native process pool starts."""
    if getattr(campaign, "syfra_stocks", False):
        return
    catalog, describe, schedule = campaign.capture_catalog, campaign.campaign_profile, campaign.schedule
    from quantinsight.market_data.bybit_universe import BybitUniverseSnapshot
    bybit_snapshot = BybitUniverseSnapshot.from_dict

    class PinnedCatalog(dict):
        """Only this worker's pinned research campaign can request another venue."""

    def read_snapshot(cls, wire):
        if isinstance(wire, dict) and wire.get("assetClass") == stock_mixed.MIXED:
            return stock_mixed.MixedSnapshot(wire, bybit_snapshot)
        if (isinstance(wire, PinnedCatalog) or
                isinstance(wire, dict) and wire.get("exchange") == "bybit" and wire.get("assetClass") == TRADFI):
            from quantinsight.market_data.tradfi_perpetuals import PerpetualSnapshot
            return PerpetualSnapshot.from_dict(dict(wire))
        return bybit_snapshot(wire)

    # campaign.research imports the Bybit reader inside the controller.
    # Ordinary payloads (including a raw BingX dict) retain its strict parser.
    BybitUniverseSnapshot.from_dict = classmethod(read_snapshot)

    @wraps(catalog)
    def capture(state, period_end, fetch):
        policy = campaign.ControlGate(state).policy()
        selected = (policy.get("researchProfile") or {}).get(FIELD)
        if selected is None:
            return catalog(state, period_end, fetch)
        from .stock_universe import source_catalog
        stocks = source_catalog(state, selected)
        if "crypto" in selected:
            return stock_mixed.campaign_catalog(state, selected, stocks)
        return PinnedCatalog(stocks)

    @wraps(describe)
    def profile(snapshot, requested=None):
        universe = (requested or {}).get(FIELD)
        if universe is None:
            if any(getattr(s, "stock_revision", None) for s in snapshot.members):
                raise ValueError("O catálogo de ações exige a seleção de ações correspondente.")
            return describe(snapshot, requested)
        revision = universe["sourceRevision"]
        if "crypto" in universe:
            revision = stock_mixed.catalog_id(universe["cryptoRevision"], revision)
        if (snapshot.snapshot_id != revision
                or not set(universe["symbols"]) <= set(snapshot.symbols)):
            raise ValueError("A seleção não pertence ao catálogo de ações fixado.")
        token = _base_description.set(True)
        try:
            result = describe(snapshot, requested)
        finally:
            _base_description.reset(token)
        result.update(symbols=list(universe["symbols"]), stockWorker=source_hash(),
                      venue=VENUES[universe["source"]])
        if universe["source"] == "bingx":
            if "source_of_zones" in result:
                result["source_of_zones"] = "QuantInsight confirmed price pivots on native BingX LAST."
            if "tick_change_source" in result:
                result["tick_change_source"] = universe["sourceRevision"]
            if "paper_replay_model" in result:
                result["paper_replay_model"] = "bingx_last_bid_minus_tick_ask_plus_tick_v1"
        # No generic crypto policy, even on a previously authorized account.
        result.pop("execution_policy", None)
        return result

    @wraps(schedule)
    def dispatch(state, workers, gate, profile, data_root, cache, symbols, rows, publish, **options):
        universe = profile.get("research_profile", {}).get(FIELD)
        if universe is not None:
            from .stock_universe import route
            from .stock_replay import run
            if not symbols or symbols != universe["symbols"]:
                raise ValueError("O lote de contratos diverge da seleção de ações.")
            for row in rows:
                crypto = row["symbol"] in universe.get("crypto", {})
                if crypto:
                    if any(not stock_mixed.matches_crypto(item, universe) or item["symbol"] != row["symbol"]
                           or item.get("stockWorker") != source_hash() for item in (row, *row.get("strategies", ()))):
                        raise ValueError("O checkpoint cripto diverge da campanha mista.")
                else:
                    expected = route(universe, row["symbol"])
                    if (row.get("stockRoute") != expected or row.get("stockWorker") != source_hash()
                            or any(item.get("stockRoute") != expected or item.get("stockWorker") != source_hash()
                                   for item in row.get("strategies", ()))):
                        raise ValueError("O checkpoint pertence a outra revisão de ações. Recompile a pesquisa.")
                if row["status"] == "evaluated" and (not crypto or "raw_sha256" in row):
                    path = cache.parent / "public_data" / (row["symbol"] + ".json.gz")
                    if not path.exists() or sha256(path.read_bytes()).hexdigest() != row.get("raw_sha256"):
                        if crypto:
                            raise ValueError(f"A captura de {row['symbol']} mudou após o backtest.")
                        raise ValueError("A captura de ações mudou após o backtest.")
            # The default callable in schedule was captured before installing
            # adapters. Pass a top-level function that the pool can pickle.
            options.setdefault("evaluate", run)
            data_root = cache.parent
            write = publish

            def publish(*args, **kwargs):
                profile["stockCoverage"] = {
                    row["symbol"]: dict(row.get("stockCoverage", {}), reason=row.get("reason"))
                    for row in rows if row["symbol"] in universe["instruments"]
                }
                return write(*args, **kwargs)
        return schedule(state, workers, gate, profile, data_root, cache, symbols, rows, publish, **options)

    campaign.capture_catalog, campaign.campaign_profile = capture, profile
    campaign.schedule = dispatch
    campaign.syfra_stocks = True


def install_monitor(paper, root):
    from .stock_monitor import install
    install(paper, root)
