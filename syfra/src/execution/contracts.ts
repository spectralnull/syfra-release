import type { MonitorExecution } from '../strategies/control/monitorMethods'

export type ExecutionVenue = 'bybit' | 'bingx'
export type TradeOrigin = 'manual' | 'monitor' | 'external' | 'unknown'
export type LimitValidity = 'GTC' | 'IOC' | 'FOK'
export type ManualEntryDraft = {
  symbol: string
  side: 'long' | 'short'
  marginUsdt: string
} & (
  | { orderType: 'market'; limitPrice?: never; timeInForce?: never }
  | { orderType?: never; limitPrice: string; timeInForce: LimitValidity }
)

export interface AccountAllocation {
  manualUsdt: string
  monitorUsdt: string
  manualUsedUsdt: string
  monitorUsedUsdt: string
  manualAvailableUsdt: string
  monitorAvailableUsdt: string
}

export interface ManualTicket {
  intervention?: 'NET_DRAG'
  positionOrigin?: TradeOrigin
  positionRef?: string
  chase?: { rootId: string; previousTicketId: string | null; mode: 'once' | 'continuous';
    active: boolean; boundPrice: string; current: boolean; amendPending?: boolean }
  id: string
  action: 'open' | 'close'
  symbol: string
  side: 'long' | 'short'
  notionalUsdt: string | null
  marginUsdt?: string | null
  leverage?: string | null
  limitPrice: string | null
  timeInForce?: LimitValidity | null
  quantity: string | null
  entryId: string | null
  createdMs: number
  status: 'queued' | 'submitted' | 'cancel_requested' | 'cancelled' | 'failed'
  reason: string | null
  clientId: string | null
  orderStatus: string | null
  filled: string
  spreadBps?: string | null
}

export type BingxEnvironment = 'mainnet' | 'vst'

export interface BingxCatalog {
  environment: BingxEnvironment
  status: 'ready' | 'stale' | 'unavailable'
  updatedAtMs: number | null
  expiresAtMs: number | null
  nextRefreshMs: number | null
  lastError: string | null
  bybitCount: number
  bingxCount: number
  intersectionCount: number
  commonExclusions?: Record<string, number>
  symbols: string[]
  pairs: Record<string, string>
  excluded: Record<string, string>
}

export interface PaperWallets {
  revision: number
  activeWalletId: string | null
  wallets: { id: string; initialCapitalUsdt: string; cashUsdt: string; positions: number }[]
}

export type LivePolicy = {
  budgetUsdt: string
  orderCapUsdt: string
  positionSizing?: 'margin_per_slot'
  marginPerSlotUsdt?: string
  maxPositions: number
  authorizedEntryWindowSeconds?: number
  maxSpreadBps: string
  bingxEntrySpreadCapBps?: string
  bingxEntryMode?: 'passive_gtc_chase' | 'market' | 'limit_gtc' | 'fok'
  bingxExitMode?: 'gtc_chase'
  bybitEntryMode?: 'market'
  exitMode?: 'sweep_wick_3r'
  maxBasisBps: string
  maxSlippageBps: string
  maxQuoteAgeMs: number
  splitPositionBudget?: boolean
  exactLeverage?: boolean
  requireLeverage10x?: boolean
  symbols: string[]
  universe?: 'intersection' | 'campaign'
} & ({ useVenueLeverage?: undefined; maxLeverage: string } | { useVenueLeverage: true; maxLeverage?: string })

export interface CampaignPolicy {
  source: 'algomaker'
  campaignId: string
  researchRequestId?: string
  policyRef: string
  passiveChaseRef?: string
  gtcEntryRef?: string
  fokEntryRef?: string
  marketEntryRef?: string
  marketEntryUnavailableReason?: string
  monitorExecution?: MonitorExecution
  policy: LivePolicy
  balanceCap: 'availableAtAuthorization'
}

export interface LivePosition {
  closeRef?: string | null
  origin?: TradeOrigin | 'shared'
  positionId?: string | null
  positionVersion?: string | null
  initialMargin?: string | null
  symbol: string
  side: string
  quantity: string
  avgEntryPrice?: string | null
  unrealizedPnl: string | null
  markPrice: string | null
  leverage: string | null
  exitDueMs?: number | null
  strategyId?: string | null
  strategyName?: string | null
}
export interface LiveLogicalPosition {
  closeRequestId?: string
  intervention?: 'NET_DRAG'
  closeRef?: string | null
  origin?: TradeOrigin
  closeOrigin?: 'external'
  manualEntryId?: string | null
  entryId: string
  symbol: string
  side: 'long' | 'short'
  strategyId: string
  strategyName?: string | null
  campaignId: string
  receiptId: string
  openedAt: number
  closedAt: number | null
  plannedStop?: string | null
  plannedTarget?: string | null
  exitDueMs?: number | null
  quantity: string
  entryPrice: string
  exitPrice: string | null
  fees: string | null
  realizedPnl: string | null
  funding?: string | null
  netPnl?: string | null
  notional?: string | null
  markPrice?: string | null
  unrealizedPnl?: string | null
  leverage?: string | null
  margin?: string | null
  orderIds: string[]
  fillIds: string[]
}
export interface LivePositionField {
  records: LiveLogicalPosition[]
  events: {
    entryId: string
    symbol: string
    fillId: string
    time: number
    kind: 'open' | 'adjust' | 'close'
  }[]
  divergent: boolean
}
export interface LiveOrder {
  stockRoute?: import('../research/stockUniverse').StockRoute
  roi?: import('./RoiTarget').RoiTarget
  time?: number
  orderType?: 'Market' | 'Limit'
  limitPrice?: string | null
  origin?: TradeOrigin
  timeInForce?: LimitValidity | null
  symbol: string
  clientId: string
  orderId: string | null
  status: string
  venueStatus?: string | null
  side: string
  quantity: string
  filledQty: string
  confirmedFillQty?: string
  strategyId: string | null
  receiptId: string | null
  exitDueMs: number | null
  purpose: 'entry' | 'exit'
}
export interface LiveFill {
  origin?: TradeOrigin
  id: string
  orderId: string
  symbol: string
  side: string
  qty: string
  price: string
  fee: string | null
  feeAsset: string | null
  pnl: string | null
  time: number
}
export interface ExchangeExecution {
  symbol: string
  orderId: string
  side: 'buy' | 'sell'
  filledQty: string
  avgFillPrice: string
  time: number
  fillCount: number
  origin: 'external' | 'unknown'
}
export type UnattributedOpenOrder = Pick<LiveOrder, 'symbol' | 'side' | 'status' | 'quantity' | 'filledQty'> & {
  orderId: string
  orderType?: 'LIMIT' | 'MARKET' | 'STOP_MARKET' | 'TAKE_PROFIT_MARKET'
  timeInForce?: LimitValidity
  limitPrice?: string
  reduceOnly?: boolean
  closePosition?: boolean
  stopPrice?: string
  workingType?: 'MARK_PRICE' | 'CONTRACT_PRICE'
}
export interface LiveAccount {
  registered?: boolean
  workerScope?: 'shared' | 'dedicated'
  workerHeartbeatMs?: number | null
  /** Realized cash flows captured by the local ledger over the rolling 24h of this snapshot. */
  walletDay?: { all: string | null; manual: string | null; monitor: string | null } | null
  bybitCanTrade?: boolean | null
  positionCloseSupported?: boolean
  netDragSupported?: boolean
  positionSnapshotMs?: number | null
  manualChaseSupported?: boolean
  allocation?: AccountAllocation | null
  manualTicketSupported?: boolean
  manualGtcSupported?: boolean
  bingxOrderTypes?: boolean
  manualTickets?: ManualTicket[]
  bingxSpreadWarningBps?: string | null
  positionField?: LivePositionField
  id: string
  alias: string
  venue: ExecutionVenue
  environment: 'mainnet' | 'testnet' | 'vst'
  mode: 'observe' | 'live' | 'draining'
  campaignId?: string | null
  researchRequestId?: string | null
  campaignPolicy?: CampaignPolicy | null
  campaignPolicyPreview?: CampaignPolicy | null
  campaignPolicyError?: string | null
  authorizedPolicyRef?: string | null
  observing?: boolean
  connected: boolean
  equity: string | null
  available: string | null
  realizedPnl: string | null
  unrealizedPnl: string | null
  accountTag: string | null
  lastReconciledMs: number | null
  entryHold?: 'unattributed-open-order' | 'order-pending-reconciliation' | 'fill-history-pending' | null
  pendingEntry?: { clientId: string; symbol: string; eligibleAtMs: number } | null
  lastSignalMs: number | null
  historyBackfillIssue?: { symbol: string; reason: string } | null
  fundingPendingSymbols?: string[]
  error: string | null
  policy: LivePolicy | null
  positions: LivePosition[]
  orders: LiveOrder[]
  unattributedOpenOrders?: UnattributedOpenOrder[]
  exchangeExecutions?: ExchangeExecution[]
  fills: LiveFill[]
  funding: { id: string; symbol: string; amount: string; asset: string; time: number }[]
  activity: {
    hypothetical?: boolean
    spreadBps?: string | null
    quantity?: string | null
    limitPrice?: string | null
    delayMs?: number | null
    time: number
    symbol: string | null
    reason: string
    receiptId: string | null
    strategyId: string | null
  }[]
}
export interface ExecutionStatus {
  paper: PaperWallets | null
  paperError?: string
  live: {
    revision: number
    workerHeartbeatMs: number | null
    signalVenue: 'bybit'
    catalogs?: Partial<Record<BingxEnvironment, BingxCatalog>>
    accounts: LiveAccount[]
  } | null
  liveError?: string
}
type NetIdentity = { intervention: 'NET_DRAG'; quantity: string; side: 'long' | 'short' }
export type NetPaperClose = NetIdentity & { action: 'paper-close'; walletId: string; symbol: string;
  openedMs: number; campaignId: string | null; strategyId: string | null }
export type NetLiveClose = NetIdentity & { action: 'manual-close'; accountId: string; orderType: 'market'; positionRef: string }
export type NetCloseAction = NetPaperClose | NetLiveClose

export type PaperCloseAction =
  | NetPaperClose
  | { action: 'paper-close'; walletId: string; symbol: string; openedMs: number }
  | { action: 'paper-close-all'; walletId: string }

export type ExecutionAction =
  | NetLiveClose
  | { action: 'save-allocation'; accountId: string; manualUsdt: string; monitorUsdt: string }
  | ({ action: 'manual-open'; accountId: string; expectedLeverage: string } & ManualEntryDraft)
  | { action: 'manual-close'; accountId: string; entryId: string; quantity: string }
  | ({ action: 'manual-close'; accountId: string; positionRef: string; quantity: string } &
      ({ orderType: 'market' } | { orderType: 'limit'; limitPrice: string; timeInForce?: LimitValidity }))
  | { action: 'manual-chase'; accountId: string; ticketId: string; expectedClientId: string;
      limitPrice: string; remainingQty: string; quotedAtMs: number; mode: 'once' | 'continuous'; boundPrice: string }
  | { action: 'manual-stop-chase'; accountId: string; ticketId: string }
  | { action: 'manual-cancel'; accountId: string; ticketId: string }
  | { action: 'refresh-catalog'; environment: BingxEnvironment }
  | { action: 'paper-create'; walletId: string; initialCapitalUsdt: string }
  | { action: 'paper-resume'; walletId: string }
  | PaperCloseAction
  | { action: 'connect' | 'disarm'; accountId: string }
  | { action: 'reconcile-entry'; accountId: string; clientId: string }
  | { action: 'arm' | 'watch'; accountId: string; policyRef: string }
  | { action: 'arm-research'; accountId: string; researchRequestId: string; policyRef: string }

type LegacyManualEntry = { action: 'manual-open'; accountId: string; symbol: string; side: 'long' | 'short'; notionalUsdt: string; limitPrice: string }
export type ExecutionCommand = (ExecutionAction | LegacyManualEntry) & { expectedRevision: number; requestId: string }

export type ManualOrderAction = Extract<ExecutionAction, { action: `manual-${string}` }>
export function isManualOrderAction(action: ExecutionAction['action']): action is ManualOrderAction['action'] {
  return ['manual-open', 'manual-close', 'manual-chase', 'manual-stop-chase', 'manual-cancel'].includes(action)
}
export function isPaperCloseAction(action: ExecutionAction['action']): action is PaperCloseAction['action'] {
  return action === 'paper-close' || action === 'paper-close-all'
}
export function requiresExecutionAuthorization(action: ExecutionAction['action']) {
  return isManualOrderAction(action) || ['arm', 'arm-research', 'disarm', 'save-allocation', 'reconcile-entry'].includes(action)
}
