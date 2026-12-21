"""Position profit protection: pure persisted state, never order execution.

Prices are gross executed/observed prices. Fees, leverage, ATR updates and
transport are intentionally absent from the transition function.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from dataclasses import dataclass


def decimal(value):
    if isinstance(value, bool):
        raise ValueError('protection values must be numeric')
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError('protection values must be numeric') from exc
    if not result.is_finite():
        raise ValueError('protection values must be finite')
    return result


@dataclass(frozen=True)
class RFloorConfig:
    arm_at_r: float = 1.0
    floor_r: float = .25
    move_stop_to_breakeven: bool = True
    exit_execution_policy: str = 'MAKER_CHASE'

    def __post_init__(self):
        if not 0 <= decimal(self.floor_r) < decimal(self.arm_at_r):
            raise ValueError('R-Floor requires 0 <= floorR < armAtR')
        if not isinstance(self.move_stop_to_breakeven, bool):
            raise ValueError('moveStopToBreakeven must be boolean')
        if self.exit_execution_policy not in ('STANDARD', 'MAKER_CHASE'):
            raise ValueError('unsupported R-Floor exit policy')


@dataclass(frozen=True)
class ProtectionExitIntent:
    id: str
    position_id: str
    side: str
    execution_policy: str
    reason: str = 'r_floor'


def initialize(*, position_id, side, entry_price, initial_stop, atr_at_entry,
               atr_length, stop_atr_multiplier, config: RFloorConfig, at):
    entry, stop = decimal(entry_price), decimal(initial_stop)
    risk = abs(entry - stop)
    if side not in ('LONG', 'SHORT') or entry <= 0 or stop <= 0 or risk <= 0:
        raise ValueError('R-Floor requires a positive original protective stop/risk')
    if (side == 'LONG' and stop >= entry) or (side == 'SHORT' and stop <= entry):
        raise ValueError('initial stop is on the wrong side of entry')
    if (decimal(atr_at_entry) <= 0 or decimal(stop_atr_multiplier) <= 0
            or isinstance(atr_length, bool) or not isinstance(atr_length, int) or atr_length < 1):
        raise ValueError('invalid entry ATR snapshot')
    return dict(mode='R_FLOOR', position_id=position_id, side=side,
        initial_entry_price=str(entry), initial_stop_price=str(stop), initial_risk=str(risk),
        atr_at_entry=str(decimal(atr_at_entry)), atr_length=atr_length,
        stop_atr_multiplier=str(decimal(stop_atr_multiplier)), risk_frozen_at=at,
        arm_at_r=str(decimal(config.arm_at_r)), floor_r=str(decimal(config.floor_r)),
        move_stop_to_breakeven=config.move_stop_to_breakeven,
        exit_execution_policy=config.exit_execution_policy, status='INACTIVE',
        armed_at=None, armed_price=None, armed_r=None, max_r_reached='0',
        triggered_at=None, current_r='0', exit_intent_id=None, exit_execution_id=None,
        stop_update_requested=False, stop_update_confirmed=False, closed_at=None)


def current_r(state, price):
    sign = 1 if state['side'] == 'LONG' else -1
    return sign * (decimal(price) - decimal(state['initial_entry_price'])) / decimal(state['initial_risk'])


def emergency_stop_price(*, entry_price, initial_risk, side, threshold_r, soft_stop_price=None):
    """Hard boundary in original R, never a universal percentage-price buffer.

    thresholdR=1.25 means a soft original -1R stop with hard -1.25R.
    When a soft stop tightens to BE, the hard stop can tighten to -0.25R.
    Caller acknowledges/installs the protective order; this function has no
    order lifecycle or maker/taker execution responsibilities.
    """
    entry, risk, threshold = decimal(entry_price), decimal(initial_risk), decimal(threshold_r)
    if side not in ('LONG', 'SHORT') or entry <= 0 or risk <= 0 or threshold <= 1:
        raise ValueError('emergency stop requires positive original risk and threshold > 1R')
    sign = 1 if side == 'LONG' else -1
    original = entry - sign * risk
    soft = decimal(soft_stop_price) if soft_stop_price is not None else original
    soft = max(original, soft) if sign == 1 else min(original, soft)
    hard = soft - sign * risk * (threshold - 1)
    if hard <= 0:
        raise ValueError('emergency stop price must be positive')
    return hard


def observe(state, *, price, at):
    """One observation, at most one durable Exit Intent for this position.

    Caller must commit returned state and the execution ledger atomically.
    EXIT_TRIGGERED is retained until an executor acknowledges the intent.
    """
    result = deepcopy(state)
    if result['status'] == 'CLOSED':
        return result, None
    r = current_r(result, price)
    result['current_r'] = str(r)
    result['max_r_reached'] = str(max(decimal(result['max_r_reached']), r))
    if result['status'] == 'INACTIVE' and r >= decimal(result['arm_at_r']):
        result.update(status='ARMED', armed_at=at, armed_price=str(decimal(price)), armed_r=str(r),
                      stop_update_requested=result['move_stop_to_breakeven'])
    elif result['status'] == 'ARMED' and r <= decimal(result['floor_r']):
        identifier = 'r_floor:' + result['position_id']
        result.update(status='EXIT_TRIGGERED', triggered_at=at, exit_intent_id=identifier)
        return result, ProtectionExitIntent(identifier, result['position_id'], result['side'],
                                             result['exit_execution_policy'])
    return result, None


def acknowledge_exit(state, execution_id):
    result = deepcopy(state)
    if result['status'] == 'EXIT_TRIGGERED':
        result.update(status='EXITING', exit_execution_id=execution_id)
    return result


def close(state, at):
    result = deepcopy(state)
    result.update(status='CLOSED', closed_at=at)
    return result
