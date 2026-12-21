"""Prepare the Factory's native AlgoMaker variants with QuantInsight, without starting workers."""
import json
import sys
from decimal import Decimal
from importlib.metadata import version

from campaign import sweep_strategy
from mm_engine.strategy.ast import StrategyDef
from quantinsight.structure_flow.common import canonical_hash
from research_profile import available_equity, capabilities, normalize_profile, sweep_minutes
from strategy_rules import column, rule_hash
from sweep_bracket import EXIT_MODE


# Only the opt-in branch changes sizing. Match exact audited source hashes
# for fixed-quote receipts, never for an available-equity model.
FIXED_KERNELS = {
    "6e0b2bded5238884fb32995a6fa7773b7dadf84fefae402d7aa8abd1399ed80c": "ee01c2f6fda2f0814e63cf9a84faec5f989b58dac379d37d11069c9a3c64b0d2",
    "a191dd822c972e1fc8e7f037a8087f9f8c8138d5e5e1d3dc967cf5e48295fa28": "dec31fb498902583bfc1ba94b6f9f2eeedfce87c999257d39d9239c9411b59df",
    "3711b948de0ba363c0f397b0079e5b2d43bf4b9aa2d6b448629c40441e33142b": "17ff0e05dc653790ab58f3c4e54f7e5787d15a17d869244cddfbe2489b6881d9",
    "4e4d907863e2abec39774863aead714cf5f9ce1a6a99c229049cfb459d2619dd": "6adfd804af9bdd6dae91dbb98a23af91735b8297598c33f217c56d69f3a310b3"
}


def fixed_definition(models):
    if isinstance(models, list):
        return models
    kernel = models["kernel"]
    return {**models, "kernel": FIXED_KERNELS.get(kernel, kernel),
            "definitions": fixed_definition(models["definitions"])}


def prepare(profile):
    normalized = normalize_profile(profile)
    result = compile_profile(normalized)
    if "whatIf" in normalized:
        import whatif
        from position_producers import selected
        model = result["model"]
        if not selected(normalized):
            result.pop("compatibleModels", None)
            model["modelsHash"] = canonical_hash((model["modelsHash"],normalized["whatIf"],whatif.SOURCE))
        result["whatIf"] = whatif.CAPABILITY
    if "exitPolicy" in normalized:
        import exit_policy
        model = result["model"]
        if "provenance" not in model:
            result.pop("compatibleModels", None)
            model["modelsHash"] = canonical_hash((model["modelsHash"], normalized["exitPolicy"], exit_policy.SOURCE))
        result["exitPolicy"] = exit_policy.CAPABILITY
    return result


def compile_profile(normalized):
    from research_profile import MSS_PRESET, SMA_PRESET, V6_PRESET, V6_EXITS, OCC_PRESET
    import position_producers as producers
    if producers.selected(normalized):
        compatible = []
        model = producers.factory(normalized["preset"]).prepare_model(normalized, compatible=compatible)
        return dict(profile=normalized,model=model,**({"compatibleModels": compatible} if compatible else {}))
    if normalized["preset"] == V6_PRESET:
        import sweep_v6
        import inspect
        import hashlib
        import ledger, bracket_ledger, paper_replay
        from factory import v6_research, v6_signals, v6_report
        models = [StrategyDef.model_validate(sweep_v6.strategy(
            "TEMPLATE", hold, normalized.get("fixedQuoteUsdt")).model_dump(mode="json")).model_dump(mode="json")
            for hold in V6_EXITS[normalized["sweepExits"]]]
        sources = [sweep_v6, v6_signals, v6_research, v6_report, ledger, bracket_ledger, paper_replay]
        if normalized["observeV6B"]:
            import sweep_memory
            sources.append(sweep_memory)
        kernel = hashlib.sha256("\n".join(map(inspect.getsource, sources)).encode()).hexdigest()
        if "exitPolicy" not in normalized:
            from roi_compat import V6_KERNELS
            kernel = V6_KERNELS.get(kernel, kernel)
        if "whatIf" not in normalized:
            from whatif_compat import original_kernel
            kernel = original_kernel(kernel)
        params = {k: normalized.get(k) for k in ("sweepExits", "observeV6B", "minClosedTrades", "paperExecution")}
        if available_equity(normalized):
            if any(model["risk"]["sizing"] != "all_in" for model in models):
                raise ValueError("Dimensionamento V6 divergente.")
            params["backtestSizing"] = normalized["backtestSizing"]
        result = {"profile": normalized, "model": {"engine": "AlgoMaker", "version": version("mm-engine"),
                "signals": "QuantInsight", "ruleHash": sweep_v6.rule_hash(),
                "modelsHash": canonical_hash((models, params, kernel))}}
        if not available_equity(normalized) and kernel in FIXED_KERNELS:
            result["compatibleModels"] = [{**result["model"], "modelsHash": canonical_hash((models, params, FIXED_KERNELS[kernel]))}]
        return result
    if normalized["preset"] == MSS_PRESET:
        from factory.mss_research import prepare_model
        return {"profile": normalized, "model": prepare_model(normalized)}
    if normalized["preset"] == SMA_PRESET:
        from factory.sma_research import prepare_model
        compatible = []
        result = {"profile": normalized, "model": prepare_model(normalized, compatible=compatible)}
        if compatible:
            result["compatibleModels"] = compatible
        return result
    nominal = normalized.get("fixedQuoteUsdt")
    minutes = sweep_minutes(normalized)
    models = []
    plan = normalized.get("technicalSearch")
    if plan:
        from candidates import build_candidate, technical_rules
        rules = technical_rules(plan)
    else:
        rules = []
    bracket = normalized.get("exitMode") == EXIT_MODE
    for hold in ([None] if bracket else capabilities()["inherited"]["holdBars"]):
        variants = [build_candidate("TEMPLATE", hold, nominal, rule, plan) for rule in rules]
        if not plan or plan["compareSweep"]:
            variants.append(sweep_strategy("TEMPLATE", hold, nominal, normalized.get("riskRewardMultiple", 3), sweep_minutes=minutes))
        for strategy in variants:
            model = StrategyDef.model_validate(strategy.model_dump(mode="json"))
            if (model.entry_long is None or model.entry_short is None
                    or not {column("long", minutes), column("short", minutes)} <= {indicator.id for indicator in model.indicators}
                    or model.risk.sizing != ("all_in" if available_equity(normalized) else "fixed_quote") or model.risk.exit_after_bars != hold
                    or (nominal is not None and Decimal(str(model.risk.fixed_quote)) != Decimal(str(nominal)))):
                raise ValueError("O modelo nativo diverge do preset ou do nominal solicitado.")
            models.append(model.model_dump(mode="json"))
    if plan:
        import hashlib
        import inspect
        from candidates import mine, native_directions
        from ledger import campaign_screen, simulate
        from strategy_rules import NATIVE_HISTORY_BARS, native_confirmation
        kernel = "\n".join(inspect.getsource(fn) for fn in (mine, native_directions, native_confirmation, simulate, campaign_screen))
        models = {"definitions": models, "plan": plan, "historyBars": NATIVE_HISTORY_BARS,
                  "kernel": hashlib.sha256(kernel.encode()).hexdigest()}
    if bracket:
        import hashlib
        import inspect
        from bracket_ledger import simulate_bracket
        from ledger import campaign_screen, fill
        from sweep_bracket import exit_touch, levels
        kernel = "\n".join(inspect.getsource(fn) for fn in (levels, exit_touch, simulate_bracket, fill, campaign_screen))
        models = {"definitions": models, "exitMode": EXIT_MODE, "kernel": hashlib.sha256(kernel.encode()).hexdigest()}
    if "whatIf" not in normalized and isinstance(models, dict):
        from whatif_compat import original_kernel
        models["kernel"] = original_kernel(models["kernel"])
    if "paperExecution" in normalized:
        import hashlib
        import inspect
        import paper_replay
        from sweep_bracket import paper_levels
        kernel = inspect.getsource(paper_replay) + inspect.getsource(paper_levels)
        models = {"definitions": models, "paperExecution": normalized["paperExecution"],
                  "riskRewardMultiple": normalized.get("riskRewardMultiple"),
                  "maxPositions": normalized.get("maxPositions", 1),
                  "kernel": hashlib.sha256(kernel.encode()).hexdigest()}
    model = {"engine": "AlgoMaker", "version": version("mm-engine"), "signals": "QuantInsight",
             "ruleHash": rule_hash(minutes), "modelsHash": canonical_hash(models)}
    result = {"profile": normalized, "model": model}
    if isinstance(models, dict) and not available_equity(normalized) and reviewed_15m_dependencies():
        fixed = fixed_definition(models)
        previous = prior_15m_definition(fixed) if minutes == 15 else None
        compatible = [item for item in (previous, fixed) if item is not None and item != models]
        if compatible:
            result["compatibleModels"] = [{**model, "modelsHash": canonical_hash(item)} for item in compatible]
    return result


# Source hashes of only the three replay kernels whose 15m clocks remain identical
# in the 2h implementation. Imported 15m receipts may refer to the previous source.
# Keep returning the actual current hash in model; equivalence is never transitive.
# An edited kernel, a different AST, sizing, exit, engine or signal timeframe
# must be reproduced independently before it can claim compatibility.
LEGACY_15M_KERNELS = {
    # MSS added opt-in compounding. The fixed-quote v5 caller never enables it.
    "cbde56a171529ca99d16db943db60869ae58a5d8fd815bf0c51987b075d68857": "993503257217680fa6b8b99fa66fbcac81d61fbdbf03303e590564276f5b965e",
    "8065774261730656a8136b2781d9a1894104578143ff264ee1c44c7d514dac5e": "993503257217680fa6b8b99fa66fbcac81d61fbdbf03303e590564276f5b965e",
    "17ff0e05dc653790ab58f3c4e54f7e5787d15a17d869244cddfbe2489b6881d9": "b2dd55682ee66ebf4fb000fd5f7ca06c7046be26141bc797372570ad4845ca7a",
    "6adfd804af9bdd6dae91dbb98a23af91735b8297598c33f217c56d69f3a310b3": "e907e2ee69a2cacc50d20105cd2d41087c80c6ba4172dbac54bdf397f15e4d71",
}


def replay_dependency_digest():
    """Identify the numerical worker and signal dependencies used by the migration.

    Use source objects from the active installation (including QuantInsight), not a
    checkout path. Limit this to strategy, prices, signal timing and accounting so a
    platform-specific change to process startup or file locks is immaterial.
    """
    import hashlib
    import inspect
    import bracket_ledger, candidates, ledger, native_entries, paper_replay, strategy_rules, sweep_bracket
    from campaign import directional_frame, run_symbol, table
    from market import STEP, capture, capture_execution_minutes, capture_sweep_candles
    from research_profile import TIMEFRAME_MINUTES
    from quantinsight.structure_flow.bybit_history import build_bybit_structure_history, recorded_bybit_klines
    from quantinsight.structure_flow.bybit_factory_prices import validate_price_bars
    from quantinsight.structure_flow.sweep import SweepDetector
    from quantinsight.structure_flow.zones import PivotClusterSource
    sources = (bracket_ledger, candidates, ledger, native_entries, paper_replay, strategy_rules, sweep_bracket,
               sweep_minutes, directional_frame, run_symbol, table, capture, capture_execution_minutes,
               capture_sweep_candles, ledger.quantinsight_screen, validate_price_bars,
               build_bybit_structure_history, recorded_bybit_klines, SweepDetector, PivotClusterSource)
    parts = [inspect.getsource(source).replace("\r\n", "\n").encode() for source in sources]
    # Module-level constants imported from other modules, including the two fee terms.
    parts.append(json.dumps([STEP, TIMEFRAME_MINUTES, str(ledger.FEE), str(ledger.SLIPPAGE)],
                            sort_keys=True).encode())
    return hashlib.sha256(b"\x00".join(parts)).hexdigest()


def reviewed_15m_dependencies():
    try:
        # Only run_symbol's event producer dispatch changed. The Sweep branch is byte-identical.
        from whatif_compat import original_kernel
        return original_kernel(replay_dependency_digest()) == "0f7a4d6283f23b6208f018c941220b01d9d3621b1b0dc267fe659e43292190c4"
    except (OSError, TypeError):
        # A source-less installation can still compile its current model.
        return False


def prior_15m_definition(current):
    if isinstance(current, list):
        return current
    previous = LEGACY_15M_KERNELS.get(current["kernel"])
    if not previous:
        return None
    children = prior_15m_definition(current["definitions"])
    if children is None:
        return None
    return {**current, "definitions": children, "kernel": previous}



if __name__ == "__main__":
    try:
        body = prepare(json.load(sys.stdin)["profile"])
        status = 200
    except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
        if hasattr(exc, "errors"):
            problem = exc.errors(include_input=False, include_url=False)[0]
            detail = ".".join(str(key) for key in problem["loc"]) + " " + problem["msg"]
        else:
            detail = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        status, body = 422, {"error": "O compilador do AlgoMaker recusou a configuração. " + detail[:300]}
    print(json.dumps({"status": status, "body": body}, ensure_ascii=False, allow_nan=False))
