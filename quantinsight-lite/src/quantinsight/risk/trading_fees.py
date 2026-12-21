"""Linear execution fees and read-only fill analytics (not an execution ledger).

Rates are decimal fractions. Missing rates/commissions stay unknown. Currency
groups are never converted or summed together; funding is supplied separately.
"""
from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping


def amount(value):
    if isinstance(value, bool):
        raise ValueError('financial values cannot be boolean')
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError('financial values must be finite')
    return result


@dataclass(frozen=True, kw_only=True)
class TradingFeeConfig:
    maker_fee_rate: Decimal | None = None
    taker_fee_rate: Decimal | None = None
    fee_source: str = 'unknown'
    fee_currency: str = 'QUOTE'

    def __post_init__(self):
        for key, low in (('maker_fee_rate', -1), ('taker_fee_rate', 0)):
            value = getattr(self, key)
            if value is not None:
                value = amount(value)
                if not low <= value <= 1:
                    raise ValueError(f'{key} outside [{low}, 1]')
                object.__setattr__(self, key, value)
        if (not isinstance(self.fee_source, str) or not isinstance(self.fee_currency, str)
                or not self.fee_source.strip() or not self.fee_currency.strip()):
            raise ValueError('fee source and currency are required')

    def snapshot(self):
        return {key: str(value) if isinstance(value, Decimal) else value
                for key, value in vars(self).items()}

    def commission(self, notional, role):
        role = str(role or 'UNKNOWN').upper()
        rate = self.maker_fee_rate if role == 'MAKER' else self.taker_fee_rate if role == 'TAKER' else None
        if rate is None:
            raise ValueError('fee rate is unknown for this liquidity role')
        notional = amount(notional)
        if notional < 0:
            raise ValueError('notional cannot be negative')
        return notional * rate


def fill_record(*, fill_id, order_id, execution_id, instrument, side, quantity,
                price, role, fee_rate, fee_amount, fee_currency, executed_at,
                fee_source='unknown', taker_fee_rate=None, bot_id=None,
                backtest_id=None, kind=None, position_id=None, notional_currency=None, operation_id=None):
    """Project an existing fill. Never recalculate its booked commission."""
    role = str(role or 'UNKNOWN').upper()
    role = role if role in ('MAKER', 'TAKER') else 'UNKNOWN'
    notional = amount(quantity) * amount(price)
    return dict(fill_id=str(fill_id), order_id=str(order_id) if order_id is not None else None,
        execution_id=execution_id, bot_id=bot_id, backtest_id=backtest_id,
        instrument=dict(instrument), side=str(side).upper(), quantity=str(amount(quantity)),
        fill_price=str(amount(price)), notional=str(notional), liquidity_role=role,
        fee_rate=str(amount(fee_rate)) if fee_rate is not None else None,
        fee_amount=str(amount(fee_amount)) if fee_amount is not None else None,
        fee_currency=fee_currency or 'UNKNOWN', fee_source=fee_source,
        notional_currency=notional_currency or fee_currency or 'UNKNOWN', executed_at=str(executed_at),
        kind=kind, position_id=position_id, operation_id=operation_id,
        equivalent_taker_fee=str(notional * amount(taker_fee_rate)) if taker_fee_rate is not None else None)


def liquidity_summary(fills):
    roles = {f['liquidity_role'] for f in fills}
    return next(iter(roles)) if len(roles) == 1 else 'MIXED' if roles else 'UNKNOWN'


def fee_analytics(fills, *, gross_pnl: Mapping = None, unrealized_pnl: Mapping = None,
                  funding: Mapping = None, scope='execution', model='execution_reported'):
    """Idempotent projection: stable fill IDs count once, partials remain distinct.

    Gross PnL includes realized PnL only; net PnL includes all booked entry/exit
    commissions. Unrealized PnL is gross and separately exposed. Unknown or
    cross-currency costs make net unavailable rather than imply a conversion.
    """
    unique = {}
    for fill in fills:
        unique.setdefault(fill['fill_id'], fill)
    fills = list(unique.values())
    gross_pnl, unrealized_pnl, funding = gross_pnl or {}, unrealized_pnl or {}, funding or {}
    currencies = set(gross_pnl) | set(unrealized_pnl) | set(funding) | {f['fee_currency'] for f in fills}
    groups = []
    notionals = {}
    for currency in sorted(currencies):
        rows = [f for f in fills if f['fee_currency'] == currency]
        complete = all(f['fee_amount'] is not None for f in rows) and currency != 'UNKNOWN'
        def total(role=None):
            return sum((amount(f['fee_amount']) for f in rows if f['fee_amount'] is not None
                        and (role is None or f['liquidity_role'] == role)), Decimal(0))
        fees = total()
        gross = amount(gross_pnl[currency]) if currency in gross_pnl else None
        upnl = amount(unrealized_pnl.get(currency, 0))
        fund = amount(funding.get(currency, 0))
        # Cross-currency commissions cannot be subtracted from quote PnL.
        relevant = [f for f in fills if f['notional_currency'] == currency]
        convertible = all(f['fee_currency'] == currency and f['fee_amount'] is not None for f in relevant)
        net = gross - fees - fund if gross is not None and complete and convertible else None
        savings = (sum((amount(f['equivalent_taker_fee']) - amount(f['fee_amount']) for f in rows), Decimal(0))
                   if complete and rows and all(f['liquidity_role'] != 'UNKNOWN' and f['equivalent_taker_fee'] is not None and f['notional_currency'] == currency for f in rows) else None)
        groups.append(dict(currency=currency, total_fees=str(fees) if complete else None,
            known_fees=str(fees), maker_fees=str(total('MAKER')), taker_fees=str(total('TAKER')),
            unknown_liquidity_fees=str(total('UNKNOWN')), commissions_complete=complete,
            gross_pnl=str(gross) if gross is not None else None, net_pnl=str(net) if net is not None else None,
            unrealized_pnl=str(upnl), net_pnl_including_unrealized=str(net + upnl) if net is not None else None,
            funding=str(fund), estimated_fee_savings=str(savings) if savings is not None else None))
    for currency in sorted({f['notional_currency'] for f in fills}):
        rows = [f for f in fills if f['notional_currency'] == currency]
        values = {role: sum((amount(f['notional']) for f in rows if f['liquidity_role'] == role), Decimal(0))
                  for role in ('MAKER', 'TAKER', 'UNKNOWN')}
        total = sum(values.values())
        notionals[currency] = dict(total_filled_notional=str(total), maker_filled_notional=str(values['MAKER']),
            taker_filled_notional=str(values['TAKER']), unknown_filled_notional=str(values['UNKNOWN']),
            maker_fill_ratio=str(values['MAKER'] / total) if total else None,
            taker_fill_ratio=str(values['TAKER'] / total) if total else None)
    operations, operation_rows = [], {}
    for fill in fills:
        key = fill.get('operation_id') or fill.get('position_id') or fill.get('execution_id') or fill.get('order_id') or fill['fill_id']
        operation_rows.setdefault(str(key), []).append(fill)
    for key, rows in operation_rows.items():
        fees = []
        for currency in sorted({f['fee_currency'] for f in rows}):
            parts = [f for f in rows if f['fee_currency'] == currency]
            known = all(f['fee_amount'] is not None for f in parts)
            fees.append(dict(currency=currency, amount=str(sum((amount(f['fee_amount']) for f in parts), Decimal(0))) if known else None))
        operations.append(dict(operation_id=key, liquidity_role=liquidity_summary(rows),
            fill_count=len(rows), fill_ids=[f['fill_id'] for f in rows], fees=fees))
    return dict(scope=scope, model=model, by_currency=groups, by_notional_currency=notionals, operations=operations,
        fill_count=len(fills), fills=fills, funding_model='supplied' if funding else 'not_modeled',
        estimated_fee_savings_basis='same fills/prices/notional; commission estimate only')
