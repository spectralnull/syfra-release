"""Evaluate the same native declaration on pinned, closed LAST windows after enrollment."""
from pathlib import Path
from functools import lru_cache

from market import CapturePending
from mss_market import factory_seed, verify_listing
from sma_market import ClosedHistory
from native_contract import PRESET, SIGNAL_EXIT
from native_signal import SOURCE, STEP, evaluate_signal, strategy
from occ_signal import candle_frame, digest as file_hash
from parametric import digest, frozen_matches

ROOT = Path(__file__).resolve().parents[1]


@lru_cache(maxsize=1)
def loaded():
    from mm_engine.indicators import registry, builtin, extra
    from mm_engine.strategy import evaluator, ast
    result = {m.__name__:file_hash(m.__file__) for m in (registry,builtin,extra,ast,evaluator)}
    for key in ("native_signal.py","native_entries.py","native_contract.py","parametric.py","strategy_rules.py",
                "occ_signal.py","monitor/native_market.py","monitor/sma_market.py","monitor/mss_market.py",
                "monitor/market.py","monitor/stop_and_reverse.py"):
        result[key] = file_hash(ROOT/key)
    return result


def verified(spec):
    proof = spec.get("signal_sources",{})
    return all(proof.get(k)==v for k,v in loaded().items())


def matches_approval(row,research):
    definition = research["nativeStrategy"]
    mode = research["exitMode"]
    expected = strategy(row["symbol"],definition,mode,row["strategy_parameters"])
    cfg = research["mining"]
    warm = definition.get("warmupBars",384)
    days = research["oosDays"]+cfg["trainDays"]+cfg["folds"]*cfg["validationDays"]
    return (frozen_matches(row,research) and verified(row) and row["rule_version"]==row["preset"]==PRESET
            and row["native_strategy"]==definition and row["rule_hash"]==digest([definition,mode])
            and row["source"]==SOURCE and row["zone_source"] is None and row["exit_mode"]==mode
            and row["hold_bars"] is None and row["timeframe"]=="15m" and row["sweep_minutes"]==15
            and row["paper_eligible"] is True and row["strategy_id"]==expected.name
            and row["strategy_def"]==expected.model_dump(mode="json")
            and row["fee_bps"]==research["feeBps"] and row["slippage_bps"]==research["slippageBps"]
            and row["warmup_bars"]==warm and row["history_end_ms"]-row["history_start_ms"]==STEP*(warm+days*96))


class NativeHistory(ClosedHistory):
    minutes = 15
    step_ms = STEP
    table = "observed_native_bars_15m"
    validate_frame = staticmethod(candle_frame)

    def observe(self,root,spec,wallet,cursor,end,clock,catalog):
        symbol,anchor,cut = spec["symbol"],spec["history_start_ms"],spec["history_end_ms"]
        if not verified(spec) or spec["rule_hash"]!=digest([spec["native_strategy"],spec["exit_mode"]]):
            raise ValueError("native_signal_sources_changed")
        if cursor>=end:
            return []
        if end<cut or not self.ensure(symbol,cut,end):
            raise CapturePending(symbol)
        active = catalog()
        now = clock()
        verify_listing(spec,active,now)
        start = max(cursor,cut)
        first = start-spec["warmup_bars"]*STEP
        rows = []
        if first<cut:
            path = root/"campaigns"/spec["campaign_id"]/"public_data"/(symbol+".json.gz")
            seed,received = factory_seed(path,spec["history_sha256"],symbol,anchor,cut)
            if received>now:
                raise ValueError("native_history_not_yet_available")
            rows = [r for r in seed if int(r[0])>=first]
        observed = self.rows(symbol,max(first,cut),end,now)
        frame = candle_frame(rows+[r for r,_ in observed],first,end,now)
        profile = dict(nativeStrategy=spec["native_strategy"],exitMode=spec["exit_mode"])
        model,events = evaluate_signal(symbol,spec["strategy_parameters"],frame,start,profile)
        if model.model_dump(mode="json")!=spec["strategy_def"]:
            raise ValueError("native_signal_definition_changed")
        result = []
        for stamp,(signal,event) in events.items():
            row,received = observed[(stamp-max(first,cut))//STEP]
            intent = (dict(predicates=signal) if spec["exit_mode"]==SIGNAL_EXIT else
                      dict(side="long" if signal==1 else "short"))
            result.append(dict(event=event,bar_end=stamp+STEP,available_ms=received,received_ms=now,
                               version=PRESET,reference_price=str(row[4]),**intent))
        return result
