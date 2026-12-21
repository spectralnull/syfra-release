import { describe, expect, it } from 'vitest'
import { paperActivity } from './paperActivity'
import { normalizePortfolio } from './portfolio'

const trade = { symbol: 'SKYAIUSDT', campaign_id: 'campaign-1', strategy_id: 'sweep-3r', side: 'long' }
const start = Date.parse('2026-12-03T18:30:00Z')
const enter = { ...trade, receipt_id: 'long-receipt', purpose: 'entry', mode: 'chase_continuous',
  order_id: 'order-1', status: 'filled', created_ms: start, updated_ms: start + 5, fill_price: '2', quantity: '3' }
const openFill = { ...trade, action: 'open', receipt_id: 'long-receipt', at_ms: start + 5, price: '2', quantity: '3' }
const signal = { ...trade, time: start, entry_receipt_id: 'combined-receipt',
  receipts: { long: { outcome: 'PASS' } } }

function activity(raw: Record<string, unknown>) {
  return paperActivity(normalizePortfolio({ mode: 'paper', ...raw }))
}

describe('selected paper wallet execution activity', () => {
  it('shows orders and explicit refusals sorted by event time and excludes passive evaluations', () => {
    const rows = activity({
      campaign_id: 'other-current-campaign',
      orders: [{ ...enter, status: 'cancelled', reason: 'entry_window_expired', fill_price: null }],
      observations: [signal, { ...signal, side: null }, { ...signal, time: start + 8, paper_entry_reason: 'spread_exceeds_limit' }],
      fills: [{ ...openFill, action: 'funding' }],
    })
    expect(rows).toHaveLength(2)
    expect(rows?.[0]).toMatchObject({ result: 'Entry not admitted · spread exceeds limit',
      symbol: trade.symbol, strategyId: trade.strategy_id, reference: 'combined-receipt' })
    expect(rows?.[1]).toMatchObject({ result: 'entry order · Chase Order contínuo · cancelled · entry window expired',
      reference: 'order-1', time: new Date(start + 5).toISOString() })
  })

  it('preserves historical entry and exit fills, even without published orders', () => {
    const rows = activity({
      fills: [openFill, { ...openFill, action: 'close', at_ms: start + 10, reason: 'time_exit', receipt_id: null }],
      observations: [signal],
    })
    expect(rows?.map(row => row.result)).toEqual(['Exit filled · time exit', 'Entry filled'])
  })

  it('joins a fill only to the filled order with the same scope and directional receipt', () => {
    const rows = activity({
      orders: [enter], observations: [signal],
      fills: [openFill,
        { ...openFill, campaign_id: 'campaign-2' }, { ...openFill, strategy_id: 'another-variant' },
        { ...openFill, receipt_id: 'different-receipt' }],
    })
    expect(rows?.map(row => row.reference)).toEqual(['order-1', 'long-receipt', 'long-receipt', 'different-receipt'])
    expect(new Set(rows?.map(row => row.id)).size).toBe(4)
  })

  it('matches a protective order to its exact exit fill alongside the cancelled sibling', () => {
    const exit = { ...enter, purpose: 'target', order_id: 'target', updated_ms: start + 50 }
    const fill = { ...openFill, action: 'close', reason: 'take_profit', receipt_id: null, at_ms: start + 50 }
    const rows = activity({ orders: [exit, { ...exit, purpose: 'stop', order_id: 'stop', status: 'cancelled',
      reason: 'other_exit_filled' }], fills: [fill, { ...fill, at_ms: start + 51 }] })
    expect(rows?.map(row => row.reference)).toEqual([null, 'target', 'stop'])
  })

  it('distinguishes missing sources from an empty snapshot and keeps undated records last', () => {
    expect(activity({})).toBeNull()
    expect(activity({ observations: [signal] })).toEqual([])
    expect(activity({ orders: [{ ...enter, updated_ms: null, created_ms: null }], fills: [
      { ...openFill, action: 'exit', reason: 'time_exit' },
    ] })?.map(row => row.time)).toEqual([new Date(start + 5).toISOString(), null])
  })

  it('displays one event for each IOC partial execution and preserves older partial fills', () => {
    const exit = { ...enter, purpose: 'target', order_id: 'target', mode: 'ioc', filled_quantity: '1',
      status: 'partially_filled_cancelled', reason: 'ioc_remainder_cancelled' }
    const fill = { ...openFill, action: 'reduce', quantity: '1', reason: 'take_profit' }
    const rows = activity({ orders: [exit], fills: [fill, { ...fill, at_ms: start - 8 }] })
    expect(rows?.map(row => row.result)).toEqual([
      'target order · IOC · partially filled cancelled · ioc remainder cancelled',
      'Partial exit filled · take profit',
    ])
  })
})

it('displays each confirmed Paper leg with receipt, fee and effective side', () => {
  const rows = activity({ observations: [{
    ...signal, position_policy: 'stop_and_reverse@1.1.0', actual_side: 'flat', reversal_reason: 'spread_exceeds_limit',
    received_ms: start, decision_ms: start + 1, legs: { close: { id: 'proof:close', side: 'short',
      price: '99', quantity: '0.999', fee_usdt: '0.05439555', executed_ms: start + 10 } },
  }] })
  expect(rows?.[0].result).toContain('SHORT encerrado. LONG recusado por spread. Posição zerada.')
  expect(rows?.[0].result).toContain('proof:close')
  expect(rows?.[0].result).toContain('0.05439555 USDT')
})

it('shows requested and reconciled sides and the completed leg when reentry fails', () => {
  const rows = activity({ observations: [{
    ...signal, actual_side: 'flat', reversal_reason: 'spread_exceeds_limit', legs: { close: { id: 'x' } },
  }] })
  expect(rows?.[0].result).toBe('Stop and Reverse · desired long · actual flat · spread_exceeds_limit · close')
})
