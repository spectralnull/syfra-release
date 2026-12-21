import { nativeComposition, occPreset, sweepV6Preset, mssPreset, omexStructurePreset, smaExitMode, smaPreset } from './contract'
import { validWhatIfRule } from './contract'
import type { CampaignResearchProfile, OmexResearchProfile, OmexStudySummary, PaperExecution, ResearchLeverage,
  ResearchRequest, ResearchStatus, ResearchSubmission } from './contract'
import { isResearchTarget } from './target'
import { isResearchAgent } from './agentSettings'
import { validMarginPerSlotUsdt } from '../execution/allocation'
import { profileStockUniverse, stockUniverse } from './stockUniverse'

export const researchTextBytes = 12_000
export const researchAnswerBytes = 4_000
export function exceedsResearchLimit(text: string, answer: boolean) {
  return new TextEncoder().encode(text).length > (answer ? researchAnswerBytes : researchTextBytes)
}

const prefix = /^\s*\/pesquisa(?=\s|$)/iu
export function researchText(input: string) {
  const match = prefix.exec(input)
  return match ? input.slice(match[0].length).replace(/^[ \t]*(?:\r?\n|[ \t])?/, '') : null
}

export const statusLabel: Record<ResearchStatus, string> = {
  received: 'Pedido recebido',
  interpreting: 'Interpretando pesquisa',
  interpreted: 'Perfil interpretado · aguardando o controlador',
  clarification: 'Aguardando esclarecimento',
  unsupported: 'Regra sem suporte',
  studied: 'Estudo histórico concluído',
  blocked: 'Pesquisa bloqueada',
  failed: 'Falha no pedido',
  accepted: 'Aceito pelo controlador',
}
export function researchStatusLabel(record: ResearchRequest): string {
  if (record.profile?.intent === 'start_research') {
    if (record.status === 'interpreted') return 'Processando estudo histórico OMEX'
    if (record.status === 'accepted' && record.receipt?.omexStudy) return 'Estudo concluído'
  }
  return statusLabel[record.status]
}
export function interpreting(state?: ResearchStatus) {
  return state === 'received' || state === 'interpreting' || state === 'interpreted'
}
export function canRetryResearch(state?: ResearchStatus) {
  return state === 'unsupported' || state === 'blocked' || state === 'failed'
}
export function researchFinished(record?: ResearchRequest | null) {
  if (record?.status === 'unsupported' || record?.status === 'studied') return true
  if (record?.status !== 'accepted') return false
  return record.profile?.preset === omexStructurePreset ? Boolean(record.receipt?.omexStudy) :
    !!record.receipt?.campaignId && record.executorStart !== 'pending'
}
const uuid = /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i

export function validRequestId(value: unknown): value is string {
  return typeof value === 'string' && uuid.test(value)
}
export function validResearchLeverage(terms: ResearchLeverage) {
  const value = terms.maxLeverage
  return (terms.exactLeverage == null || typeof terms.exactLeverage === 'boolean') &&
    (value == null ? !terms.exactLeverage : typeof value === 'string' && /^[1-9]\d*(?:\.\d+)?$/.test(value))
}
export function validBybitSpread(record: Pick<ResearchRequest, 'target' | 'bybitEntrySpreadCapBps'>) {
  const cap = record.bybitEntrySpreadCapBps
  return cap == null || (record.target?.venue === 'bybit' && typeof cap === 'string' && /^\d{1,4}(?:\.\d+)?$/.test(cap))
}
export function validPositionSizing(record: Pick<ResearchRequest, 'target' | 'positionSizing' | 'marginPerSlotUsdt'>) {
  const { target, positionSizing, marginPerSlotUsdt } = record
  if (marginPerSlotUsdt !== undefined) {
    return target?.venue === 'bingx' && positionSizing === 'margin_per_slot' && validMarginPerSlotUsdt(marginPerSlotUsdt)
  }
  return positionSizing == null || (positionSizing === 'margin_per_slot' &&
    (target?.venue === 'bybit' || target?.venue === 'bingx'))
}
function validPaperExecution(p: PaperExecution) {
  const modes = ['market', 'limit_gtc', 'chase_once', 'chase_continuous']
  return p && typeof p === 'object' && modes.includes(p.entryMode) && modes.includes(p.exitMode) &&
    (p.stopMode === undefined || modes.includes(p.stopMode)) &&
    (p.leverage === undefined || (Number.isFinite(p.leverage) && p.leverage >= 1)) &&
    (p.maxSpreadBps === undefined || (Number.isFinite(p.maxSpreadBps) && p.maxSpreadBps >= 0)) &&
    (p.positionSizing === undefined || ['fixed_notional', 'margin_per_slot'].includes(p.positionSizing))
}
export function validBingxModes(record: Pick<ResearchRequest, 'target' | 'bingxEntryMode' | 'bingxExitMode' | 'bingxEntrySpreadCapBps'>) {
  const { target, bingxEntryMode, bingxExitMode, bingxEntrySpreadCapBps } = record
  return (bingxEntryMode == null || (target?.venue === 'bingx' &&
    (['market', 'passive_gtc_chase', 'limit_gtc', 'fok'].includes(bingxEntryMode)))) &&
    (bingxExitMode == null || (target?.venue === 'bingx' && bingxExitMode === 'gtc_chase')) &&
    (bingxEntrySpreadCapBps == null || (target?.venue === 'bingx' && typeof bingxEntrySpreadCapBps === 'string' &&
      /^\d{1,4}(?:\.\d+)?$/.test(bingxEntrySpreadCapBps)))
}
export function isSubmission(value: unknown): value is ResearchSubmission {
  if (!value || typeof value !== 'object') return false
  const op = value as ResearchSubmission
  return (
    validRequestId(op.requestId) &&
    (op.saved === undefined || (!!op.saved && validRequestId(op.saved.sourceId) && validRequestId(op.saved.resetId))) &&
    typeof op.text === 'string' &&
    Boolean(op.text.trim()) &&
    Number.isSafeInteger(op.expectedRevision) &&
    op.expectedRevision >= 0 &&
    (op.target === undefined || isResearchTarget(op.target)) &&
    (op.version === undefined || (Number.isSafeInteger(op.version) && op.version >= 0)) &&
    (op.answer === undefined || typeof op.answer === 'string')
  )
}
const bybitSymbol = (s: unknown) => typeof s === 'string' && /^[A-Z0-9][A-Z0-9-]{0,51}USDT$/.test(s)
const omexProfileFields = new Set<keyof OmexResearchProfile>([
  'preset', 'intent', 'venue', 'symbolUniverse', 'symbols', 'timeframe', 'entryWindowSeconds', 'oosDays', 'trainingDays',
])
function validOmexProfile(p: OmexResearchProfile) {
  const selected = p.symbolUniverse === 'selected_crypto_usdt_perpetuals'
  return Object.keys(p).every(key => omexProfileFields.has(key as keyof OmexResearchProfile)) &&
    p.intent === 'start_research' && p.venue === 'bybit_linear' && p.timeframe === '15m' &&
    p.entryWindowSeconds === 120 && p.oosDays === 30 && Number.isSafeInteger(p.trainingDays) &&
    p.trainingDays >= 1 && p.trainingDays <= 365 &&
    (selected ? Array.isArray(p.symbols) && p.symbols.length >= 1 && p.symbols.length <= 256 &&
      new Set(p.symbols).size === p.symbols.length && p.symbols.every(bybitSymbol)
      : p.symbolUniverse === 'listed_crypto_usdt_perpetuals' && p.symbols === undefined)
}

function validPreset(p: CampaignResearchProfile) {
  const stocks = profileStockUniverse(p)
  if (stocks === null) return false
  const catalog = stocks !== undefined || p.symbolUniverse === 'listed_crypto_usdt_perpetuals'
  if (p.backtestLeverage !== undefined) {
    const rule = p.backtestLeverage
    if (!rule || p.backtestSizing !== 'available_equity' || p.exitMode !== undefined ||
        !/^[a-f0-9]{64}$/.test(rule.source)) return false
    if (rule.mode === 'fixed_leverage') {
      if (!Number.isSafeInteger(rule.multiplier) || rule.multiplier < 1) return false
    } else if (rule.mode === 'venue_snapshot') {
      if (!/^[a-f0-9]{32}$/.test(rule.snapshot?.id) || !/^[a-f0-9]{64}$/.test(rule.snapshot?.sha256)) return false
    } else if (rule.mode !== 'unleveraged') return false
  }
  if (p.whatIf !== undefined && (!p.whatIf || Object.keys(p.whatIf).length !== 1 || !Array.isArray(p.whatIf.tests) ||
    !p.whatIf.tests.length || p.whatIf.tests.length > 32 || !p.whatIf.tests.every(validWhatIfRule))) return false
  if (p.intent !== 'start_research_and_paper') return false
  if (p.preset === nativeComposition) {
    const spec = p.nativeStrategy
    if (!p.mining || !spec || !Array.isArray(spec.indicators) || p.timeframe !== '15m' ||
      spec.indicators.some(i => !i || typeof i.code !== 'string' || typeof i.id !== 'string') ||
      (!spec.entry_long && !spec.entry_short) || p.paperExecution?.leverage !== 1) return false
    if (p.exitMode === 'signal_exit') {
      if (!!spec.entry_long !== !!spec.exit_long || !!spec.entry_short !== !!spec.exit_short) return false
    } else if (p.exitMode !== 'stop_and_reverse' || spec.exit_long || spec.exit_short ||
      !spec.entry_long || !spec.entry_short) return false
  } else if (p.nativeStrategy !== undefined || p.exitMode === 'signal_exit') return false
  if (p.backtestSizing !== undefined &&
    (p.backtestSizing !== 'available_equity' || p.fixedQuoteUsdt !== undefined)) return false
  if (p.preset === sweepV6Preset) {
    return catalog && p.symbols === undefined &&
      (p.timeframe ?? '15m') === '15m' && p.technicalSearch === undefined && p.riskRewardMultiple === undefined &&
      ['all', 'timed', 'T8', 'T16', '3R'].includes(p.sweepExits ?? 'all') &&
      (p.exitMode === undefined || (p.exitMode === 'sweep_wick_3r' && p.sweepExits === '3R')) &&
      (p.observeV6B === undefined || typeof p.observeV6B === 'boolean') &&
      (p.minClosedTrades === undefined || (Number.isSafeInteger(p.minClosedTrades) && p.minClosedTrades > 0))
  }
  if (p.sweepExits !== undefined || p.observeV6B !== undefined || p.minClosedTrades !== undefined) return false
  if (p.preset === occPreset) {
    const n = p.strategyParameters?.ema_period
    const periods = Array.isArray(n) ? n : [n]
    const policy = p.paperExecution
    return (p.symbolUniverse === 'selected_crypto_usdt_perpetuals'
      ? Array.isArray(p.symbols) && p.symbols.length > 0 && p.symbols.every(bybitSymbol)
        && new Set(p.symbols).size === p.symbols.length
      : catalog && p.symbols === undefined) &&
      p.timeframe === '15m' && p.backtestSizing === 'available_equity' && p.exitMode === 'stop_and_reverse' &&
      p.technicalSearch === undefined && p.riskRewardMultiple === undefined && p.requireLeverage10x === undefined &&
      policy?.entryMode === 'market' && policy.exitMode === 'market' && policy.stopMode === undefined &&
      policy.leverage === 1 && policy.positionSizing === 'margin_per_slot' &&
      Object.keys(p.strategyParameters ?? {}).length === 1 && periods.length > 0 &&
      new Set(periods).size === periods.length &&
      periods.every(v => typeof v === 'number' && Number.isInteger(v) && v >= 1 && v <= 2000) &&
      [p.feeBps, p.slippageBps].every(v => typeof v === 'number' && Number.isFinite(v) && v >= 0 && v < 10000)
  }
  if (p.preset === mssPreset) {
    const selected = p.symbolUniverse === 'selected_crypto_usdt_perpetuals'
    const parameters = p.strategyParameters
    return (selected ? Array.isArray(p.symbols) && p.symbols.length >= 1 && p.symbols.length <= 1024 &&
      new Set(p.symbols).size === p.symbols.length && p.symbols.every(bybitSymbol) :
      catalog && p.symbols === undefined) &&
      p.timeframe === '15m' && p.backtestSizing === 'available_equity' && p.initialCapitalUsdt === 100 &&
      p.entryWindowSeconds === 120 && p.maxPositions === 5 && p.fixedQuoteUsdt === undefined &&
      p.exitMode === undefined && p.technicalSearch === undefined && p.paperExecution === undefined &&
      p.riskRewardMultiple === undefined && p.requireLeverage10x === undefined && p.feeBps === undefined &&
      p.slippageBps === undefined && parameters?.mss_profile === 'Balanced' &&
      parameters.mss_confirm_with === 'Close' && parameters.require_break_quality === true &&
      parameters.mss_atr_length === 14 && parameters.event_confirmation === 'Bar Close'
  }
  if (p.preset === smaPreset) {
    const selected = p.symbolUniverse === 'selected_crypto_usdt_perpetuals'
    return (p.symbolUniverse === 'listed_crypto_usdt_perpetuals' || selected) &&
      (selected ? Array.isArray(p.symbols) && p.symbols.length > 0 &&
        p.symbols.every(bybitSymbol)
        : p.symbols === undefined) &&
      p.timeframe === '2h' && p.exitMode === smaExitMode &&
      !!p.strategyParameters && !Array.isArray(p.strategyParameters) &&
      typeof p.strategyParameters.use_breakeven === 'boolean' &&
      ['short_sma_length', 'long_sma_length', 'rsi_length', 'rsi_ma_length', 'atr_length',
        'stop_atr_mult', 'risk_reward', 'breakeven_value'].every(key => Number.isFinite(p.strategyParameters?.[key])) &&
      [p.feeBps, p.slippageBps].every(v => typeof v === 'number' && Number.isFinite(v) && v >= 0 && v < 10000)
  }
  // Future versioned producers are display-only here. The Factory owns registration and compilation.
  if (p.exitMode === 'stop_and_reverse' || p.exitMode === 'signal_exit') {
    const policy = p.paperExecution
    return /^[a-z][a-z0-9_.-]*@\d+\.\d+\.\d+$/.test(p.preset) &&
      p.backtestSizing === 'available_equity' && !!p.timeframe &&
      (p.symbolUniverse === 'selected_crypto_usdt_perpetuals'
        ? Array.isArray(p.symbols) && p.symbols.length > 0 && p.symbols.every(bybitSymbol)
          && new Set(p.symbols).size === p.symbols.length
        : catalog && p.symbols === undefined) &&
      p.technicalSearch === undefined && p.riskRewardMultiple === undefined && p.requireLeverage10x === undefined &&
      policy?.entryMode === 'market' && policy.exitMode === 'market' && policy.stopMode === undefined &&
      policy.positionSizing === 'margin_per_slot' && !!p.strategyParameters && typeof p.strategyParameters === 'object' &&
      !Array.isArray(p.strategyParameters) &&
      [p.feeBps, p.slippageBps].every(v => typeof v === 'number' && Number.isFinite(v) && v >= 0 && v < 10000)
  }
  return p.preset === 'zustmme.bybit.pivot_sweep.v5' && catalog &&
    (p.exitMode === undefined || p.exitMode === 'sweep_wick_3r')
}

function validOmexStudy(study: OmexStudySummary) {
  if (!study || typeof study !== 'object') return false
  const { trainingStart, oosStart, oosEnd, spreadLimitBps, variants, referenceVariants, symbols, cohortStatus, coverage,
    marketHistoryPerspective, positionFlowPerspective, cutoffSpreadCoverage } = study
  if (![trainingStart, oosStart, oosEnd].every(value => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}/.test(value)))
    return false
  const [training, oos, end] = [trainingStart, oosStart, oosEnd].map(Date.parse)
  const natural = (value: unknown) => typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
  return training < oos && oos < end && spreadLimitBps === 15 && natural(variants) && natural(symbols) &&
    (referenceVariants === undefined || natural(referenceVariants)) &&
    (marketHistoryPerspective === undefined || ['as_known', 'reconciled', 'mixed'].includes(marketHistoryPerspective)) &&
    (positionFlowPerspective === undefined || ['as_known', 'reconciled', 'mixed', 'unavailable'].includes(positionFlowPerspective)) &&
    (cutoffSpreadCoverage === undefined || cutoffSpreadCoverage !== null &&
      natural(cutoffSpreadCoverage.observed) && natural(cutoffSpreadCoverage.unverified)) &&
    ['complete', 'partial', 'insufficient'].includes(cohortStatus) && Array.isArray(coverage) &&
    coverage.every(row => row && typeof row === 'object' && bybitSymbol(row.symbol) &&
      natural(row.eligible) && natural(row.spreadUnverified))
}

export function isRecord(value: unknown): value is ResearchRequest {
  if (!value || typeof value !== 'object') return false
  const r = value as ResearchRequest
  if (
    !validRequestId(r.requestId) ||
    (r.agent !== undefined && !isResearchAgent(r.agent)) ||
    !validResearchLeverage(r) || !validBybitSpread(r) || !validPositionSizing(r) || !validBingxModes(r) ||
    (r.useVenueLeverage !== undefined &&
      (r.useVenueLeverage !== true || !r.target || r.target.venue === 'paper' || r.exactLeverage ||
        (r.status === 'accepted' && r.positionSizing !== 'margin_per_slot') ||
        (r.profile?.preset === mssPreset && r.maxLeverage != null))) ||
    (r.destinationReplayGap !== undefined &&
      (r.target?.venue !== 'bingx' || typeof r.destinationReplayGap !== 'string' || !r.destinationReplayGap.trim())) ||
    typeof r.text !== 'string' ||
    typeof r.status !== 'string' ||
    !Object.hasOwn(statusLabel, r.status) ||
    (r.target !== undefined && !isResearchTarget(r.target)) ||
    (r.selectedTarget !== undefined && !isResearchTarget(r.selectedTarget)) ||
    (r.periodEnd != null && typeof r.periodEnd !== 'string') ||
    !Number.isSafeInteger(r.version) ||
    r.version < 0 ||
    (r.message != null && typeof r.message !== 'string') ||
    (r.explicitFields != null &&
      (!Array.isArray(r.explicitFields) || !r.explicitFields.every((k) => typeof k === 'string')))
  )
    return false
  if (r.status === 'accepted' && !r.receipt) return false
  if (r.status === 'studied' && (!r.stockStudies || r.profile || r.target?.venue !== 'paper')) return false
  if (r.stockStudies !== undefined && (r.status === 'accepted' || r.authorization !== 'none' ||
      r.receipt || !Array.isArray(r.stockStudies) || !r.stockStudies.length ||
      !r.stockStudies.every(study => !!stockUniverse(study)))) return false
  if (r.receipt && r.receipt.stockRevision !== (
    r.profile?.intent === 'start_research_and_paper' ? r.profile.stockUniverse?.revision : undefined)) return false
  if (r.profile?.intent === 'start_research_and_paper' && r.profile.stockUniverse && r.status === 'accepted') {
    const u = r.profile.stockUniverse
    if (!r.target?.accountId || u.accountId !== r.target.accountId ||
        (r.target.venue === 'paper' ? u.mode !== 'paper'
          : u.mode !== 'live' || u.destination !== r.target.venue || u.environment !== r.target.environment)) return false
  }
  const proof = r.receipt?.whatIf
  if (proof !== undefined && (!proof || proof.version !== 'whatif@1' || proof.executor !== 'Factory.closed_net' ||
    !/^[a-f0-9]{64}$/.test(proof.sourceHash))) return false
  if (r.receipt && !!proof !== !!(r.profile && 'whatIf' in r.profile && r.profile.whatIf)) return false
  const model = r.receipt?.model
  if (
    model !== undefined &&
    (!model ||
      model.engine !== 'AlgoMaker' ||
      model.signals !== (r.profile?.preset === nativeComposition ? 'AlgoMaker' : 'QuantInsight') ||
      typeof model.version !== 'string' ||
      typeof model.ruleHash !== 'string' ||
      typeof model.modelsHash !== 'string')
  )
    return false
  if (
    r.receipt &&
    (r.receipt.requestId !== r.requestId ||
      (r.receipt.defaultBacktestLeverage !== undefined &&
        (r.receipt.defaultBacktestLeverage !== 1 || r.receipt.backtestLeverage !== undefined ||
          (r.profile?.intent !== 'start_research' && r.profile?.backtestLeverage !== undefined))) ||
      !Number.isSafeInteger(r.receipt.revision) ||
      r.receipt.revision < 0 ||
      (r.receipt.campaignId !== null && typeof r.receipt.campaignId !== 'string') ||
      (r.receipt.paperWalletId !== undefined &&
        (r.target?.venue !== 'paper' || r.target.accountId !== r.receipt.paperWalletId ||
          !/^[a-z0-9][a-z0-9_-]{0,39}$/.test(r.receipt.paperWalletId))))
  )
    return false
  const study = r.receipt?.omexStudy
  if (study !== undefined &&
      (r.status !== 'accepted' || r.profile?.preset !== omexStructurePreset || model !== undefined || !validOmexStudy(study)))
    return false
  if (r.profile?.intent === 'start_research') {
    return r.profile.preset === omexStructurePreset && validOmexProfile(r.profile) && (r.target === undefined || r.target.venue === 'paper') &&
      (r.status !== 'accepted' || study !== undefined)
  }
  if (
    r.profile &&
    (!validPreset(r.profile) ||
      (r.profile.mining !== undefined && (!r.profile.mining || r.target?.venue !== 'paper' ||
        !['backtest','optimization','robustness','full_mining'].includes(r.profile.mining.mode) ||
        !Number.isSafeInteger(r.profile.mining.folds) || !Number.isSafeInteger(r.profile.mining.seed) ||
        (r.status === 'accepted' && !model?.provenance?.mining))) ||
      (r.status === 'accepted' && (r.profile.exitMode === 'stop_and_reverse' || r.profile.exitMode === 'signal_exit') && r.profile.preset !== occPreset &&
        model?.provenance?.positionPolicy !== 'stop_and_reverse@1.1.0') ||
      (r.status === 'accepted' && r.profile.backtestSizing === 'available_equity' && r.profile.preset !== mssPreset &&
        r.target?.venue !== 'paper' && r.positionSizing !== 'margin_per_slot') ||
      (r.status === 'accepted' && r.profile.preset === sweepV6Preset &&
        (!r.target?.accountId || (r.target.venue === 'paper' ? !r.profile.paperExecution :
          r.target.venue !== 'bingx' || r.profile.livePolicyVersion !== 2 ||
          !['timed', 'T8', 'T16', '3R'].includes(r.profile.sweepExits ?? '') ||
          (r.profile.sweepExits === '3R') !== (r.profile.exitMode === 'sweep_wick_3r')))) ||
      (r.status === 'accepted' && (r.profile.preset === smaPreset || r.profile.exitMode === 'stop_and_reverse' || r.profile.exitMode === 'signal_exit') && (r.target?.venue !== 'paper' || !r.target.accountId)) ||
      (r.status === 'accepted' && r.profile.preset === mssPreset && r.target?.venue !== 'paper' && r.target?.venue !== 'bingx') ||
      (r.profile.venue !== 'bybit_linear' && !(r.profile.venue === 'bingx_linear' && r.profile.stockUniverse)) ||
      (r.profile.livePolicyVersion !== undefined && r.profile.livePolicyVersion !== 2) ||
      ![
        r.profile.initialCapitalUsdt,
        r.profile.minProfitFactorExclusive,
        r.profile.maxDrawdownPctInclusive,
      ].every(Number.isFinite) ||
      (r.profile.drawdownComparison !== undefined && !['lt', 'lte'].includes(r.profile.drawdownComparison)) ||
      (r.profile.timeframe !== undefined && !['15m', '2h'].includes(r.profile.timeframe)) ||
      (r.profile.paperExecution !== undefined &&
        (r.target?.venue !== 'paper' || !validPaperExecution(r.profile.paperExecution))) ||
      (r.profile.riskRewardMultiple !== undefined &&
        (r.target?.venue !== 'paper' || r.profile.exitMode !== 'sweep_wick_3r' ||
         !Number.isFinite(r.profile.riskRewardMultiple) || r.profile.riskRewardMultiple <= 0)) ||
      (r.profile.maxPositions !== undefined &&
        (!Number.isSafeInteger(r.profile.maxPositions) || r.profile.maxPositions < 1 || r.profile.maxPositions > 256)) ||
      (r.profile.requireLeverage10x !== undefined && typeof r.profile.requireLeverage10x !== 'boolean') ||
      (r.profile.technicalSearch !== undefined &&
        (!r.profile.technicalSearch ||
          !Array.isArray(r.profile.technicalSearch.emaPeriods) ||
          !r.profile.technicalSearch.emaPeriods.every(Number.isSafeInteger) ||
          !Array.isArray(r.profile.technicalSearch.rsiPeriods) ||
          !r.profile.technicalSearch.rsiPeriods.every(Number.isSafeInteger) ||
          !Number.isSafeInteger(r.profile.technicalSearch.trainingDays) ||
          typeof r.profile.technicalSearch.compareSweep !== 'boolean' ||
          (r.profile.technicalSearch.nativeEntries !== undefined &&
            (!Array.isArray(r.profile.technicalSearch.nativeEntries) ||
              !r.profile.technicalSearch.nativeEntries.every((e) => e && typeof e.label === 'string'))))) ||
      !Number.isSafeInteger(r.profile.factoryCpuCores) ||
      (r.profile.fixedQuoteUsdt !== undefined && !Number.isFinite(r.profile.fixedQuoteUsdt)) ||
      (r.profile.oosDays !== undefined && !Number.isSafeInteger(r.profile.oosDays)) ||
      (r.profile.entryWindowSeconds !== undefined &&
        !Number.isSafeInteger(r.profile.entryWindowSeconds)))
  )
    return false
  return true
}
export interface ResearchTicket {
  submission: Pick<ResearchSubmission, 'text' | 'requestId'> & Partial<ResearchSubmission>
  record: ResearchRequest | null
  unconfirmed: boolean
}
export function restoreTicket(raw: string | null): ResearchTicket | null {
  try {
    const item = JSON.parse(raw ?? 'null')
    if (
      item &&
      validRequestId(item.submission?.requestId) &&
      typeof item.submission.text === 'string' &&
      (item.submission.target === undefined || isResearchTarget(item.submission.target)) &&
      (item.submission.answer === undefined || typeof item.submission.answer === 'string') &&
      typeof item.unconfirmed === 'boolean' &&
      (!item.unconfirmed || isSubmission(item.submission)) &&
      (item.record === null ||
        (isRecord(item.record) &&
          item.record.requestId === item.submission.requestId &&
          item.record.text === item.submission.text))
    )
      return item
  } catch {
    /* Session storage may be unavailable or incompatible. */
  }
  return null
}
export function applyRecord(
  ticket: ResearchTicket,
  record: ResearchRequest,
  fromPost: boolean,
): ResearchTicket {
  if (
    record.requestId !== ticket.submission.requestId ||
    ((ticket.record || (ticket.unconfirmed && !ticket.submission.saved)) && record.text !== ticket.submission.text) ||
    record.version < (ticket.record?.version ?? 0)
  )
    return ticket
  // A GET can still return the previous clarification after the browser lost an answer POST.
  const confirmed =
    fromPost ||
    ticket.submission.version === undefined ||
    record.version > ticket.submission.version ||
    record.status === 'accepted'
  return {
    submission: { ...ticket.submission, text: record.text },
    record,
    unconfirmed: ticket.unconfirmed && !confirmed,
  }
}
