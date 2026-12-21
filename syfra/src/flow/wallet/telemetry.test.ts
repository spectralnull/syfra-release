import { describe, expect, it } from 'vitest'
import type { LiveAccount } from '../../execution/contracts'
import type { ExecutionFeed } from '../../execution/useExecution'
import type { PaperFeed } from '../../strategies/data/usePaperPortfolio'
import { projectPositions } from '../positions/projection'
import { projectWallet } from './telemetry'

const account: LiveAccount = {
  venue: 'bybit', id: 'desk', environment: 'testnet', alias: 'Desk', mode: 'observe',
  accountTag: 'owner', connected: true, lastReconciledMs: 1500, lastSignalMs: null,
  error: null, policy: null, equity: '101.24', available: '82', realizedPnl: '7.9',
  unrealizedPnl: '3', orders: [], fills: [], activity: [], funding: [],
  positions: [{ symbol: 'BTCUSDT', side: 'long', quantity: '2', markPrice: '88', leverage: '10',
    initialMargin: '17.6', unrealizedPnl: '3', origin: 'shared' }],
  walletDay: { all: '1.24', manual: '-1', monitor: '2' },
}
const feed = { account, status: { live: { accounts: [account] } }, view: { venue: 'bybit', accountId: account.id } } as ExecutionFeed
const positions = projectPositions(feed, {} as PaperFeed)

describe('wallet telemetry', () => {
  it('displays account equity once and the margin from its net rows even for a shared contract', () => {
    expect(projectWallet(account, positions)).toMatchObject({
      equity: 101.24, available: 82, margin: 17.6, pnlTotal: 7.9,
      pnl24h: 1.24, pnlManual: -1, pnlMonitor: 2,
    })
  })

  it('retains reported decimal digits for the full-precision tooltip', () => {
    const equity = '101.123456789012345678'
    expect(projectWallet({ ...account, equity }, positions).reported?.equity).toBe(equity)
  })

  it('keeps missing amounts distinct from confirmed zeros and tolerates an older reader', () => {
    expect(projectWallet({ ...account, available: '0', positions: [], walletDay: undefined }, positions))
      .toMatchObject({ available: 0, margin: 0, pnl24h: null, pnlMonitor: null })
    expect(projectWallet({ ...account, positions: [{ ...account.positions[0], initialMargin: null }] }, positions).margin)
      .toBeNull()
  })

  it('does not display another selection, binding or an unwitnessed first snapshot', () => {
    for (const selection of [{ ...account, id: 'second' }, { ...account, venue: 'bingx' as const },
      { ...account, environment: 'mainnet' as const }, { ...account, accountTag: 'new-user' }]) {
      expect(projectWallet(selection, positions).equity).toBeNull()
    }
    expect(projectWallet(account, { ...positions, asOf: null }).margin).toBeNull()
    expect(projectWallet(account, { ...positions, mode: 'paper' }).equity).toBeNull()
  })
})

it('keeps Paper amounts isolated and does not extrapolate daily results from truncated trades', () => {
  const paper = { walletId: 'sample', equity: 401, availableMargin: 367, reservedMargin: 17,
    realized: -4, positions: [], heartbeatAt: '2026-11-01T00:00:00Z', mode: 'paper' } as unknown as PaperFeed['portfolio']
  const projection = projectPositions({ view: { venue: 'paper' } } as ExecutionFeed, { portfolio: paper } as PaperFeed)
  expect(projectWallet(account, projection, paper)).toEqual({
    equity: 401, available: 367, margin: 17, pnlTotal: -4, pnl24h: null, pnlMonitor: null, pnlManual: null,
  })
  expect(projectWallet(account, { ...projection, scope: 'other' }, paper).equity).toBeNull()
})
