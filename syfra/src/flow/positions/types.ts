import type { LiveFill, LivePosition, TradeOrigin } from '../../execution/contracts'
import type { WalletTelemetry } from '../wallet/telemetry'

/** Read models for the operational field. Amounts are in USDT unless denominated in base quantity. */
export interface FieldPosition {
  stockRoute?: import('../../research/stockUniverse').StockRoute
  stockExit?: import('../../research/stockUniverse').StockExit
  id: string
  origin: TradeOrigin | 'shared'
  /** Distinct, fill-attributed lots share the same exchange net position. */
  sharedExposure: boolean
  /** Engine's entry ID, prior to namespacing for selection. */
  nativeId?: string | null
  /** Stable venue lifetime for a single, fill-linked lot, when the venue supplies it. */
  venueLifetime?: string | null
  closeRef?: string | null
  closeRequestId?: string
  rawQuantity?: string
  paperOpenedMs?: number | null
  status: 'open' | 'closed'
  kind: 'strategy' | 'exchange'
  symbol: string
  side: 'long' | 'short'
  strategyId: string | null
  strategyName: string | null
  strategyVersion: string | null
  campaignId: string | null
  receiptId: string | null
  orderIds: string[]
  fillIds: string[]
  openedAt: number | null
  closedAt: number | null
  scheduledExitAt?: number | null
  markedAt?: number | null
  quantity: number | null
  entryPrice: number | null
  exitPrice: number | null
  markPrice: number | null
  notional: number | null
  margin: number | null
  /** Open PnL / confirmed initial margin of this position, in percentage points. */
  roiPct: number | null
  leverage: number | null
  unrealizedPnl: number | null
  realizedPnl: number | null
  netPnl: number | null
  fees: number | null
  funding: number | null
  initialRisk: number | null
  currentR: number | null
  realizedR: number | null
  plannedStop: number | null
  plannedTarget: number | null
  closeReason: string | null
}
export interface PositionEvent {
  id: string
  positionId: string
  kind: 'open' | 'adjust' | 'close'
  time: number
}
export interface PositionProjection {
  /** Isolates accounts, environment and source; IDs are scoped too. */
  scope: string
  venue: 'Bybit' | 'BingX'
  environment: string
  account: string
  mode: 'paper' | 'live'
  replay?: boolean
  wallet?: WalletTelemetry
  /** Net rows belonging to the same accepted reconciliation as wallet and logical lots. */
  venuePositions?: readonly LivePosition[]
  sync: 'ready' | 'stale' | 'disconnected' | 'loading'
  message: string | null
  asOf: number | null
  /** PnL of the full open book, counted once per net venue position or reported by its paper wallet. */
  portfolioOpenPnl: number | null
  /** Fresh venue positions and fills can precede admission checks for new entries. */
  currentPositionSnapshot?: boolean
  /** Historical metrics are incomplete, but venue exposure has a current reconciliation. */
  historyOnly?: boolean
  /** Display continuity only. The venue rows and stale trading guard remain authoritative. */
  pendingClose?: { row: FieldPosition; exchangeId: string; requestId: string; since: number }
  positions: FieldPosition[]
  events: PositionEvent[]
  /** Latest fill in the selected live account, even for an order placed at the exchange. */
  latestAccountFill?: LiveFill
  /** False when the provider hasn't supplied its fill-linked closed history. */
  closedAvailable: boolean
}
