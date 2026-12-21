import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { LiveAccount } from '../execution/contracts'
import type { ExecutionFeed } from '../execution/useExecution'
import { normalizePortfolio } from '../strategies/data/portfolio'
import { PortfolioSummary } from './PortfolioSummary'

const paper = {
  portfolio: normalizePortfolio({
    mode: 'paper',
    initial_balance_usdt: 1000,
    equity_usdt: 1080,
    realized_pnl_usdt: 15.5,
    unrealized_pnl_usdt: -1.2,
  }),
  error: null,
  loading: false,
}

function render(execution: Partial<ExecutionFeed>) {
  return renderToStaticMarkup(
    <PortfolioSummary paper={paper} execution={execution as ExecutionFeed} onOpen={() => {}} />,
  )
}

describe('global P&L', () => {
  it('displays both paper ledger amounts independently of the equity change', () => {
    const header = render({ view: { venue: 'paper', accountId: '' } })
    expect(header).toContain('<small>Realized P&amp;L</small><b>+15.50</b>')
    expect(header).toContain('<small>Open P&amp;L</small><b>-1.20</b>')
  })

  it('preserves zero and missing values on the selected live account and marks stale data', () => {
    const account = {
      id: 'live',
      alias: 'Selected',
      environment: 'mainnet',
      equity: '110',
      realizedPnl: '0.0000',
      unrealizedPnl: null,
    } as LiveAccount
    const header = render({ view: { venue: 'bingx', accountId: 'live' }, account, liveStale: true, snapshotStale: true })
    expect(header).toContain('Last known · Selected · mainnet')
    expect(header).toContain('<small>Realized P&amp;L</small><b>0.00</b>')
    expect(header).toContain('<small>Open P&amp;L</small><b>—</b>')
  })

  it('keeps current venue balances visible and identifies the suspension of entries', () => {
    const account = {
      id: 'live', alias: 'Selected', environment: 'mainnet', connected: true, mode: 'live',
      equity: '120.12', positionSnapshotMs: Date.UTC(2026, 11, 1, 13, 43, 30),
      entryHold: 'unattributed-open-order',
    } as LiveAccount
    const header = render({ view: { venue: 'bingx', accountId: 'live' }, account, liveStale: true, snapshotStale: false })
    expect(header).toContain('Entradas suspensas · Selected')
    expect(header).toContain('2026-12-01 13:43:30 UTC')
    expect(header).toContain('120.12')
    expect(header).not.toContain('Last known')
  })
})
