export interface ResearchTarget {
  venue: 'paper' | 'bybit' | 'bingx'
  accountId: string | null
  environment?: 'mainnet' | 'vst' | 'testnet' | null
}

export type PaperOrderMode = 'market' | 'limit_gtc' | 'chase_once' | 'chase_continuous'

export interface PaperExecution {
  entryMode: PaperOrderMode
  exitMode: PaperOrderMode
  stopMode?: PaperOrderMode
  leverage?: number
  maxSpreadBps?: number
  positionSizing?: 'fixed_notional' | 'margin_per_slot'
}

export const sweepV6Preset = 'zustmme.bybit.pivot_sweep.v6'
export const smaPreset = 'sma_crossover_long_rsima@1.0.0'
export const smaExitMode = 'sma_atr_delayed_v1'
export const occPreset = 'open_close_cross_ema_15m@1.0.0'
export const nativeComposition = 'algomaker.native@1.0.0'
export const mssPreset = 'market_structure_shift@1.0.0'
export const omexStructurePreset = 'omex_heatmap_position_flow_mss@1.0.0'

export interface WhatIfRule {
  mode: 'eliminatory' | 'informative'
  removeCount?: number
  removePct?: number
  minProfitFactor?: number
  comparison?: 'gt' | 'gte'
}

export function validWhatIfRule(r: WhatIfRule) {
  return !!r && ['eliminatory','informative'].includes(r.mode) &&
    Object.keys(r).every(k => ['mode','removeCount','removePct','minProfitFactor','comparison'].includes(k)) &&
    (r.removeCount === undefined ? Number.isFinite(r.removePct) && r.removePct! > 0 && r.removePct! <= 100
      : r.removePct === undefined && Number.isSafeInteger(r.removeCount) && r.removeCount > 0) &&
    (r.minProfitFactor === undefined ? r.mode === 'informative' && r.comparison === undefined
      : Number.isFinite(r.minProfitFactor) && r.minProfitFactor >= 0 &&
        (r.comparison === undefined || r.comparison === 'gte' || r.comparison === 'gt'))
}

interface RoiExit {
  takeProfit?: { enabled: boolean; roiPct?: number; triggerPrice?: 'last' | 'mark' }
  timeExit?: { enabled: boolean; bars?: number }
}

type CryptoUniverse = 'listed_crypto_usdt_perpetuals' | 'selected_crypto_usdt_perpetuals'

export type CampaignResearchProfile = CampaignTerms & (
  | { venue: 'bybit_linear'; symbolUniverse: CryptoUniverse; symbols?: string[]; stockUniverse?: never }
  | { venue: 'bybit_linear' | 'bingx_linear'; symbolUniverse: import('./stockUniverse').StockAsset | 'crypto_and_stock_perpetuals'
      stockUniverse: import('./stockUniverse').StockUniverse; symbols?: never }
)

interface CampaignTerms {
  exitPolicy?: RoiExit & { variants?: Record<string, RoiExit>; history?: { mode: string } }
  whatIf?: { tests: WhatIfRule[] }
  timeframe?: '15m' | '2h'
  intent: 'start_research_and_paper'
  preset: 'zustmme.bybit.pivot_sweep.v5' | typeof sweepV6Preset | typeof smaPreset | typeof mssPreset | typeof occPreset
    | typeof nativeComposition | (string & { readonly registeredReversal: unique symbol })
  nativeStrategy?: {
    indicators: Array<{ id: string; code: string; params?: Record<string, number | string> }>
    warmupBars?: number
    entry_long?: Record<string, unknown>
    entry_short?: Record<string, unknown>
    exit_long?: Record<string, unknown>
    exit_short?: Record<string, unknown>
  }
  mining?: {
    mode: 'backtest' | 'optimization' | 'robustness' | 'full_mining'
    trainDays: number; validationDays: number; folds: number; seed: number; simulations: number
    blockDays: number; minTrades: number; minPositive: number; minTrainTrades: number
    maxContracts: number; feeStressBps: number; slippageStressBps: number; delayBars: number
    requireStress: boolean; maxMcDrawdownPct: number
  }
  strategyParameters?: Record<string, number | number[] | boolean | string>
  feeBps?: number
  slippageBps?: number
  livePolicyVersion?: 2
  initialCapitalUsdt: number
  fixedQuoteUsdt?: number
  backtestSizing?: 'available_equity'
  backtestLeverage?: { source: string } & (
    | { mode: 'unleveraged' }
    | { mode: 'fixed_leverage'; multiplier: number }
    | { mode: 'venue_snapshot'; snapshot: { id: string; sha256: string } }
  )
  minProfitFactorExclusive: number
  maxDrawdownPctInclusive: number
  sweepExits?: 'all' | 'timed' | 'T8' | 'T16' | '3R'
  observeV6B?: boolean
  minClosedTrades?: number
  drawdownComparison?: 'lt' | 'lte'
  exitMode?: 'sweep_wick_3r' | 'stop_and_reverse' | 'signal_exit' | typeof smaExitMode
  riskRewardMultiple?: number
  paperExecution?: PaperExecution
  requireLeverage10x?: boolean
  maxPositions?: number
  technicalSearch?: {
    emaPeriods: number[]
    rsiPeriods: number[]
    trainingDays: number
    compareSweep: boolean
    nativeEntries?: Array<{
      label: string
      indicators: Record<string, unknown>[]
      entry_long: Record<string, unknown>
      entry_short: Record<string, unknown>
    }>
  }
  factoryCpuCores: number
  oosDays?: number
  entryWindowSeconds?: number
}

export interface OmexResearchProfile {
  timeframe: '15m'
  intent: 'start_research'
  preset: typeof omexStructurePreset
  venue: 'bybit_linear'
  symbolUniverse: CryptoUniverse
  symbols?: string[]
  oosDays: 30
  trainingDays: number
  entryWindowSeconds: 120
}

export type ResearchProfile = CampaignResearchProfile | OmexResearchProfile
export type ResearchStatus =
  | 'received'
  | 'interpreting'
  | 'interpreted'
  | 'clarification'
  | 'unsupported'
  | 'studied'
  | 'blocked'
  | 'failed'
  | 'accepted'

export interface ResearchLeverage {
  maxLeverage?: string | null
  exactLeverage?: boolean | null
}

export interface ResearchAgent {
  provider: 'codex' | 'claude'
  model: string
  mcpMode: 'official' | 'none' | 'custom'
}

export interface ResearchAgentConfig extends ResearchAgent {
  mcpUrl: string
  mcpTools: string[]
}

export interface ResearchAgentSettings {
  config: ResearchAgentConfig
  availability: Record<ResearchAgent['provider'], { installed: boolean; authenticated: boolean }>
}

export type OmexMarketHistoryPerspective = 'as_known' | 'reconciled' | 'mixed'
export type OmexPositionFlowPerspective = OmexMarketHistoryPerspective | 'unavailable'

export interface OmexStudySummary {
  trainingStart: string
  oosStart: string
  oosEnd: string
  spreadLimitBps: 15
  variants: number
  referenceVariants?: number
  marketHistoryPerspective?: OmexMarketHistoryPerspective
  positionFlowPerspective?: OmexPositionFlowPerspective
  cutoffSpreadCoverage?: { observed: number; unverified: number }
  symbols: number
  cohortStatus: 'complete' | 'partial' | 'insufficient'
  coverage: { symbol: string; eligible: number; spreadUnverified: number }[]
}

export interface ResearchRequest extends ResearchLeverage {
  stockStudies?: import('./stockUniverse').StockUniverse[]
  authorization?: 'none'
  agent?: ResearchAgent
  positionSizing?: 'margin_per_slot'
  marginPerSlotUsdt?: string
  bybitEntrySpreadCapBps?: string | null
  bingxEntrySpreadCapBps?: string | null
  useVenueLeverage?: true
  bingxEntryMode?: 'market' | 'passive_gtc_chase' | 'limit_gtc' | 'fok' | null
  bingxExitMode?: 'gtc_chase' | null
  requestId: string
  text: string
  version: number
  status: ResearchStatus
  message?: string
  executorStart?: 'pending' | 'active' | 'blocked'
  profile?: ResearchProfile
  explicitFields?: string[]
  periodEnd?: string
  target?: ResearchTarget
  system?: { received: number; defaultMode: 'observe'; authorization: 'none' }
  selectedTarget?: ResearchTarget
  destinationReference?: { id: string; sha256: string }
  destinationCoverage?: string
  destinationReplayGap?: string
  receipt?: {
    stockRevision?: string
    backtestLeverage?: CampaignResearchProfile['backtestLeverage']
    defaultBacktestLeverage?: 1
    requestId: string
    revision: number
    campaignId: string | null
    paperWalletId?: string
    whatIf?: { version: string; executor: string; sourceHash: string }
    omexStudy?: OmexStudySummary
    model?: {
      engine: 'AlgoMaker'
      version: string
      signals: 'QuantInsight' | 'AlgoMaker'
      ruleHash: string
      modelsHash: string
      provenance?: Record<string, unknown>
    }
  }
}

export interface ResearchSubmission {
  requestId: string
  text: string
  expectedRevision: number
  version?: number
  answer?: string
  target?: ResearchTarget
  saved?: { sourceId: string; resetId: string }
}

export interface SavedCampaign extends ResearchLeverage {
  stockUniverse?: Pick<import('./stockUniverse').StockUniverse,
    'assetClass' | 'source' | 'destination' | 'filter' | 'environment' | 'revision' | 'symbols' | 'counts'>
    & Partial<Pick<import('./stockUniverse').StockUniverse, 'marketClass' | 'aliases'>>
  imported?: {
    revision: string
    setups: number
    walletRevision: number
    cashUsdt: string | null
    sizing: 'original' | 'proportional'
  }
  useVenueLeverage?: true
  name: string | null
  positionSizing?: 'margin_per_slot'
  marginPerSlotUsdt?: string
  active: boolean
  bybitEntrySpreadCapBps?: string | null
  bingxEntrySpreadCapBps?: string | null
  bingxEntryMode?: 'market' | 'passive_gtc_chase' | 'limit_gtc' | 'fok' | null
  bingxExitMode?: 'gtc_chase' | null
  bybitEntryMode?: 'market' | null
  sourceId: string
  campaignId: string | null
  periodEnd: string
  title: string
  days: number
  cores: number
  minProfitFactor?: number
  maxDrawdown?: number
  strictDrawdown?: boolean
  target: ResearchTarget
}
