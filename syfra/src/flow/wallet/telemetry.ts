import type { LiveAccount } from '../../execution/contracts'
import type { PaperPortfolio } from '../../strategies/data/portfolio'
import { paperVenue } from '../../research/stockUniverse'
import { metric } from '../../strategies/data/values'
import type { PositionProjection } from '../positions/types'

export interface WalletTelemetry {
  /** Preserve reported decimals for tooltips, including precision beyond a JS number. */
  reported?: Partial<Record<'equity' | 'available' | 'pnlTotal' | 'pnl24h' | 'pnlMonitor' | 'pnlManual', string | null>>
  equity: number | null
  available: number | null
  margin: number | null
  pnl24h: number | null
  pnlTotal: number | null
  pnlMonitor: number | null
  pnlManual: number | null
}

export const unavailable: WalletTelemetry = {
  equity: null, available: null, margin: null, pnl24h: null, pnlTotal: null, pnlMonitor: null, pnlManual: null,
}

/** Use the same account lifetime as Positions, including a changed venue account binding. */
export function projectWallet(account: LiveAccount | undefined, positions: PositionProjection,
  paper?: PaperPortfolio | null): WalletTelemetry {
  if (!positions.asOf) return unavailable
  if (positions.mode === 'paper') {
    if (!paper || positions.scope !== JSON.stringify(['paper', paperVenue(paper), paper.walletId ?? 'default'])) return unavailable
    // The Paper snapshot does not publish a complete rolling 24h ledger.
    return { ...unavailable, equity: metric(paper.equity), available: metric(paper.availableMargin),
      margin: metric(paper.reservedMargin), pnlTotal: metric(paper.realized) }
  }
  if (!account
    || positions.scope !== JSON.stringify(['live', account.venue, account.environment, account.id, account.accountTag ?? null])) {
    return unavailable
  }
  // The venue rows are net positions. Attributed lots or allocation reservations
  // would double-count margin for a contract shared by the two origins.
  let margin: number | null = 0
  for (const position of account.positions) {
    const value = metric(position.initialMargin)
    if (value === null || value < 0) {
      margin = null
      break
    }
    margin += value
  }
  return {
    reported: { equity: account.equity, available: account.available, pnlTotal: account.realizedPnl,
      pnl24h: account.walletDay?.all, pnlMonitor: account.walletDay?.monitor, pnlManual: account.walletDay?.manual },
    equity: metric(account.equity), available: metric(account.available), margin: metric(margin),
    pnlTotal: metric(account.realizedPnl),
    pnl24h: metric(account.walletDay?.all), pnlMonitor: metric(account.walletDay?.monitor),
    pnlManual: metric(account.walletDay?.manual),
  }
}
