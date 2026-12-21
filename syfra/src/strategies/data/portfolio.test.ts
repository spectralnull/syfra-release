import { describe, expect, it } from 'vitest'
import { normalizePortfolio } from './portfolio'
import { normalizeSnapshot } from './normalize'

const at = '2026-11-28T15:00:00.000Z'
const now = Date.parse(at)
const subject = {
  campaign_id: 'prior-period',
  strategy_id: 'ETHUSDT:sweep8',
  symbol: 'ETHUSDT',
  quantity: '0.25',
  side: 'long',
}
const local = {
  mode: 'paper',
  heartbeat_at: at,
  status: 'running',
  campaign_id: 'new-period',
  initial_balance_usdt: 1000,
  cash_usdt: '982.12',
  equity_usdt: null,
  realized_pnl_usdt: 0,
  unrealized_pnl_usdt: null,
  pending_funding_count: 1,
  equity_history: [{ time: at, equity: null }],
  positions: [
    {
      ...subject,
      entry_price: '123.45',
      mark_price: null,
      unrealized_pnl_usdt: null,
      spec: { internal: true },
    },
  ],
  trades: [{ ...subject, funding_pending: true, funding_usdt: '1.5', pnl: null }],
  fills: [{ ...subject, action: 'funding', pnl_usdt: '-0.987654321', fee_usdt: '0' }],
  errors: ['funding record unavailable'],
}
describe('paper ledger projection', () => {
  it('preserves the shared wallet and earlier campaigns, including pending valuations', () => {
    const wallet = normalizePortfolio(local, now + 125000)
    expect(wallet).toMatchObject({
      mode: 'paper',
      stale: true,
      initialCapital: 1000,
      equity: null,
      cash: 982.12,
      realized: 0,
      unrealized: null,
      history: [{ time: at, equity: null }],
      pendingFunding: 1,
      errors: local.errors,
      positions: [
        {
          symbol: subject.symbol,
          campaignId: 'prior-period',
          entryPrice: 123.45,
          quantity: 0.25,
          markPrice: null,
          pnl: null,
        },
      ],
      trades: [{ campaignId: 'prior-period', funding: 1.5, fundingPending: true, pnl: null }],
      fills: [{ campaignId: 'prior-period', action: 'funding', pnl: -0.987654321, fee: 0 }],
    })
    expect(wallet.positions?.[0]).not.toHaveProperty('spec')
    expect(normalizePortfolio({ ...local, campaign_id: 'another-period' }, now).trades).toEqual(
      wallet.trades,
    )
    expect(normalizePortfolio({ mode: 'paper', positions: null }, now).positions).toBeNull()
    expect(() => normalizePortfolio({ mode: 'live' }, now)).toThrow()
  })

  it('retains the original side-specific evidence, expiry and shared receipt without exposing the full evidence payload', () => {
    const long = {
      outcome: 'UNAVAILABLE',
      reasons: ['late_bar'],
      available_at: now + 3,
      valid_until: now + 30000,
      features: { zone_source: 'pivot_proxy', secret: 'private' },
    }
    const short = { outcome: 'FAIL', reasons: ['no_wick_rejection'] }
    const signal = {
      ...subject,
      time: at,
      bar_end: now,
      entry_receipt_id: 'shared',
      receipts: { long, short },
    }
    const wallet = normalizePortfolio(
      { ...local, observations: [signal, { ...signal, strategy_id: 'ETHUSDT:sweep16' }] },
      now,
    )
    expect(wallet.signals?.map((s) => s.entryReceiptId)).toEqual(['shared', 'shared'])
    expect(wallet.signals?.[0]).toMatchObject({
      campaignId: 'prior-period',
      barEnd: at,
      side: 'long',
      long: {
        outcome: 'UNAVAILABLE',
        reasons: ['late_bar'],
        availableAt: new Date(now + 3).toISOString(),
        validUntil: new Date(now + 30000).toISOString(),
        zoneSource: 'pivot_proxy',
      },
      short: { outcome: 'FAIL', reasons: ['no_wick_rejection'], zoneSource: null },
    })
    expect(JSON.stringify(wallet)).not.toContain('secret')
    const factory = {
      campaign_id: 'new-period',
      updated_at: at,
      approved: [
        { ...subject, campaign_id: 'new-period', outcome: 'PASS', zone_source: 'pivot_proxy' },
      ],
      profile: {},
    }
    const snapshot = normalizeSnapshot(factory, { ...local, observations: [signal] }, now)
    expect(snapshot.approved[0].monitor).toBeNull()
    expect(snapshot.approved[0].conditions).toContain('Zone source · Price pivots')
  })
})
