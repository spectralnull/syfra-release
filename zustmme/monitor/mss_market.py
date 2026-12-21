"""Authorize MSS signals from the approved Factory seed plus observed closed candles."""
import gzip
import hashlib
import json
from decimal import Decimal
from functools import lru_cache
from itertools import chain
from math import isfinite

import mss_signal as mss
from market import DAY, CapturePending
from research_profile import FEE_BPS, MSS_PARAMETERS, MSS_PRESET, SLIPPAGE_BPS
from sma_market import ClosedHistory


@lru_cache(maxsize=8)
def factory_seed(path, expected_hash, symbol, anchor, cut):
    with path.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != expected_hash:
            raise ValueError("factory_mss_history_digest_mismatch")
        handle.seek(0)
        with gzip.open(handle, "rt", encoding="utf-8") as stream:
            raw = json.load(stream)
    if (raw["symbol"], raw["from_ms"], raw["to_ms"]) != (symbol, anchor, cut):
        raise ValueError("factory_mss_history_identity_mismatch")
    rows, received = [], 0
    for page in raw["last"]:
        result = page["response"]["result"]
        if result["symbol"] != symbol or result["category"] != "linear":
            raise ValueError("factory_mss_history_identity_mismatch")
        rows.extend(result["list"])
        received = max(received, page["received_at_ms"])
    return sorted(rows, key=lambda row: int(row[0])), received


def matches_approval(row, research):
    hold = row["hold_bars"]
    if hold not in mss.HOLDS:
        return False
    strategy = mss.native_strategy(row["symbol"], hold)
    return (row["rule_version"] == row["preset"] == MSS_PRESET and row["source"] == mss.SOURCE
            and row["zone_source"] is None and row.get("exit_mode") is None and row["timeframe"] == "15m"
            and row["sweep_minutes"] == 15 and row["backtest_sizing"] == research["backtestSizing"]
            and row["strategy_parameters"] == MSS_PARAMETERS and row["rule_hash"] == mss.rule_hash()
            and row["strategy_id"] == strategy.name and row["strategy_def"] == strategy.model_dump(mode="json")
            and row["fee_bps"] == FEE_BPS and row["slippage_bps"] == SLIPPAGE_BPS)


def verify_listing(spec, catalog, now):
    member = catalog.contract_at(spec["symbol"], decision_at_ms=now, max_age_ms=DAY)
    listing = [member.symbol_id, member.launch_time_ms]
    if listing != spec["listing_version"] or any(Decimal(spec[key]) != getattr(member, name) for key, name in (
        ("tick_size", "tick_size"), ("quantity_step", "quantity_step"), ("minimum_quantity", "minimum_quantity"),
        ("minimum_notional_usdt", "minimum_notional"),
    )):
        raise ValueError("mss_active_listing_changed")
    return listing


class MssHistory(ClosedHistory):
    minutes = 15
    step_ms = mss.STEP_MS
    table = "observed_mss_bars_15m"
    validate_frame = staticmethod(mss.candle_frame)

    def signal(self, spec, now, clock, catalog):
        symbol, anchor, cut = spec["symbol"], spec["history_start_ms"], spec["history_end_ms"]
        end = now // mss.STEP_MS * mss.STEP_MS
        deadline = end + spec["entry_window_seconds"] * 1000
        close, listing, direction, valid, features = None, None, 0, False, {}
        reason = "decision_deadline_missed"
        if end > cut and now <= deadline:
            if not self.ensure(symbol, cut, end):
                if clock() <= deadline:
                    raise CapturePending(symbol)
                reason = "mss_history_unavailable_by_deadline"
            else:
                try:
                    active_catalog = catalog()
                    observed = clock()
                    listing = verify_listing(spec, active_catalog, observed)
                    path = self.archive_root / spec["campaign_id"] / "public_data" / f"{symbol}.json.gz"
                    seed, received = factory_seed(path, spec["history_sha256"], symbol, anchor, cut)
                    if received > observed:
                        raise ValueError("factory_mss_history_not_yet_available")
                    rows = self.rows(symbol, cut, end, observed)
                    frame = mss.candle_frame(chain(seed, (row for row, _ in rows)), anchor, end, observed)
                    strategy = mss.native_strategy(symbol, spec["hold_bars"])
                    last = mss.evaluate(strategy, frame).iloc[-1]
                    if clock() <= deadline:
                        valid, direction = last["valid"] == 1, int(last["direction"])
                        close = str(rows[-1][0][4])
                        reason = "no_mss_pulse" if valid else "mss_indicator_invalid"
                        features = {"bar_received_ms": rows[-1][1], "valid": bool(valid),
                                    "bullish_mss": bool(valid and last["bullish_mss"] == 1),
                                    "bearish_mss": bool(valid and last["bearish_mss"] == 1)}
                        if isfinite(last["mss_level"]):
                            features["mss_level"] = float(last["mss_level"])
                except (ArithmeticError, EOFError, IndexError, KeyError, OSError, TypeError, ValueError) as error:
                    reason = str(error) or "mss_history_unavailable"
        elif end <= cut:
            reason = "mss_bar_in_factory_period"
        at = clock()
        if at > deadline:
            valid, direction = False, 0
        receipts = {}
        side = "long" if direction == 1 else "short" if direction == -1 else None
        for leg, event in (("long", "bullish_mss"), ("short", "bearish_mss")):
            outcome = "PASS" if leg == side else "FAIL" if valid else "UNAVAILABLE"
            why = event if outcome == "PASS" else reason
            identity = hashlib.sha256(json.dumps([spec["campaign_id"], symbol, end, leg, outcome, why]).encode()).hexdigest()
            receipts[leg] = dict(id=identity, outcome=outcome, reasons=[why], available_at=at,
                                 valid_until=deadline + 1, evidence_ids=[identity] if outcome == "PASS" else [],
                                 features={**features, "evaluated_ms": at, "strategy_id": MSS_PRESET})
        return dict(bar_end=end, timeframe="15m", sweep_minutes=15, side=side,
                    bybit_reference_price=close, listing_version=listing, receipts=receipts)
