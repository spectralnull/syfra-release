export interface PaperObservation {
  time: string
  side: string | null
  long: string | null
  short: string | null
}

export interface Strategy {
  id: string
  symbol: string
  name: string
  holdBars: number | null
  profitFactor: number | null
  infiniteProfitFactor?: boolean
  drawdownPct: number | null
  trades: number | null
  zoneSource: string | null
  conditions: string[]
  approvedAt: string | null
  monitor: PaperObservation | null
}

export interface StrategySnapshot {
  stockUniverse?: import('../../research/stockUniverse').StockUniverse
  timeframe?: string | null
  oosDays?: number | null
  contractResults?: {
    symbol: string
    outcome: string
    reason: string
    warmup: number | null
    requiredWarmup: number | null
    evaluated: number | null
    expected: number | null
    profitFactor: number | null
    drawdownPct: number | null
    trades: number | null
    fundingObserved: number | null
    fundingExpected: number | null
    missingDuringExposure: number | null
  }[]
  backtest?: {
    engine: string | null
    initialCapital: number | null
    referenceNotional: number | null
    backtestSizing?: 'available_equity'
    paperMarginSlots?: number | null
    feeBps: number | null
    slippageBps: number | null
    oosStart: string | null
    oosEndExclusive: string | null
  }
  recordingAvailable?: boolean
  campaignId: string
  updatedAt: string
  factoryStatus: string
  monitorStatus: string
  monitorUpdatedAt: string | null
  monitorApproved: number | null
  tested: number | null
  processed: number | null
  total: number | null
  testing: Strategy[]
  approved: Strategy[]
  conditions: string[]
  rule: string
}

export interface Evaluation {
  stockCoverage?: import('../../research/stockUniverse').StockCoverage
  strategy: Strategy
  at: string
  outcome: string
}

export interface CampaignRecording {
  initial: StrategySnapshot
  workers: number
  events: Evaluation[]
}

export interface StrategyFeed {
  /** False for initial reads, returns to Research and reconnections. */
  incremental?: boolean
  mode: 'local' | 'replay'
  session: number
  snapshot: StrategySnapshot | null
  loading: boolean
  error: string | null
  playing: boolean
  hasNextApproval: boolean
  nextApproval: () => void
  canReplay: boolean
  eventCount?: number
  finished: boolean
  play: () => void
  pause: () => void
  step: () => void
  restart: () => void
  watchLocal: () => void
  startReplay: () => void
}
