export type SignalListView = 'detected' | 'evaluations'

export interface SignalDestination {
  venue: 'paper' | 'bybit' | 'bingx'
  id: string | null
  label: string
}

export interface SideReceipt {
  outcome: 'PASS' | 'FAIL' | 'UNAVAILABLE' | 'DISABLED' | null
  indicators?: Record<string, number>
  eventId?: string | null
  exitPolicy?: string | null
  confirmedAt?: number | null
  reasons: string[]
  zoneSource: string | null
  evaluatedAt: number | null
  validUntil: number | null
  receiptId: string | null
}

export interface SignalEvent {
  stockRoute?: import('../../research/stockUniverse').StockRoute
  id: string
  entryKey: string
  entryRule: string | null
  entryReceiptId: string | null
  paperEntries?: boolean
  symbol: string
  side: 'long' | 'short' | null
  detectedAt: number | null
  barEnd: number
  referencePrice: string | null
  strategies: string[]
  long: SideReceipt | null
  short: SideReceipt | null
}

export interface SignalTapeSnapshot {
  status: 'ready' | 'waiting' | 'unavailable'
  campaignId: string | null
  heartbeatAt: string | null
  events: SignalEvent[]
  nextCursor: string | null
  cursorExpired?: boolean
}

export const executionOutcomeStates = [
  'unavailable', 'no_record', 'no_fill', 'not_sent', 'declined', 'signals_only',
  'unpublished', 'observed', 'awaiting_quote', 'awaiting_depth', 'pending', 'cancelled', 'partial', 'opened',
] as const

export interface ReversalTrace {
  policy: string
  desired: string
  actual: string
  reason: string
  residual: string
  receivedAt: number
  decisionAt: number
  recovered: boolean
  legs: Array<{
    leg: 'close' | 'open'
    receiptId: string
    orderId: string
    side: string
    at: number
    quantity: string
    price: string
    nominal: string
    fee: string
  }>
}

export interface ExecutionOutcome {
  reversal?: ReversalTrace
  status: (typeof executionOutcomeStates)[number]
  message: string
  strategyId?: string
  quantity?: string
  orderQuantity?: string
  orderStatus?: string
  orderType?: 'Market' | 'Limit'
  timeInForce?: 'IOC' | 'GTC' | 'FOK'
  limitPrice?: string
  chaseLegs?: number
  depthNote?: string
  entryDeadlineMs?: number
  lateFillMs?: number
  chaseReason?: string
  spreadBps?: string | null
  at?: number
  symbol?: string
}

export interface SignalDetail {
  id: string
  campaignId: string
  entryReceiptId: string | null
  outcomes: ExecutionOutcome[]
}

export interface SignalTapeFeed {
  snapshot: SignalTapeSnapshot | null
  error: string | null
  loading: boolean
}
