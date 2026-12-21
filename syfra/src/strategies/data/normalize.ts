import type { Evaluation, PaperObservation, Strategy, StrategySnapshot } from './types'
import { occPreset, sweepV6Preset, mssPreset, smaExitMode, smaPreset } from '../../research/contract'

import { object, rows, label, metric, timestamp, zoneName, type Row } from './values'
import { factoryUniverse, matchesFactoryRoute, stockCoverage } from '../../research/stockUniverse'

function campaignCount(value: unknown) {
  const n = metric(value)
  return n !== null && Number.isSafeInteger(n) && n >= 0 ? n : null
}

function state(status: unknown, time: string | null, now: number) {
  const value = label(status) ?? 'unavailable'
  if (
    ['running', 'pausing', 'waiting_approval', 'starting', 'degraded'].includes(value) &&
    time &&
    now - Date.parse(time) > 120_000
  )
    return 'stale'
  return value
}

function campaignConditions(profile: Row) {
  const pf = metric(profile.profit_factor_strictly_above)
  const dd = metric(profile.max_drawdown_pct)
  const oos = metric(profile.oos_days)
  const conditions: string[] = []
  if (pf !== null) conditions.push('Net PF > ' + pf.toFixed(2))
  if (dd !== null) conditions.push('Max drawdown ' + (object(profile.research_profile).drawdownComparison === 'lt' ? '< ' : '≤ ') + dd + '%')
  if (oos !== null) conditions.push('Out-of-sample window · ' + oos + ' days')
  return conditions
}

function candidate(row: Row, profile: Row, conditions: string[]): Strategy | null {
  const id = label(row.strategy_id)
  const symbol = label(row.symbol)
  if (!id || !symbol) return null
  const holdBars = metric(row.hold_bars)
  const mss = object(profile.research_profile).preset === mssPreset
  const minutes = mss ? 15 : metric(profile.sweep_minutes)
  const source = label(row.zone_source)
  const name = profile.imported_revision && label(row.name)
    ? [label(row.name), label(row.interval)].filter(Boolean).join(' · ')
    : id.startsWith(symbol + ':') ? id.slice(symbol.length + 1) : id
  const roi = object(row.roi_exit)
  const tp = object(roi.takeProfit)
  const timed = object(roi.timeExit).enabled !== false
  const suffix = tp.enabled ? ' · TP ' + tp.roiPct + '% ROI' : ''
  const description = [...conditions]
  if (row.backtest_leverage) {
    const levels = object(row.leverage_by_side)
    description.push('Factory · LONG ' + (metric(levels.long) ?? '—') + '× · SHORT ' + (metric(levels.short) ?? '—') + '×',
      'Liquidações simuladas · ' + (metric(row.liquidations) ?? '—') + ' · AlgoMaker LAST')
  }
  if (tp.enabled) {
    const stats = object(row.roi_statistics)
    description.push('ROI bruto sobre margem inicial · ' + tp.roiPct + '% · ' + String(tp.triggerPrice).toUpperCase(),
      timed ? 'Primeiro entre TP e prazo' : 'TP sem prazo',
      'TP ' + (stats.takeProfits ?? '—') + ' · Temporais ' + (stats.timers ?? '—'),
      row.roi_history === 'destination_distance' ? 'Distância equivalente ao destino' : 'Margem simulada')
  }
  if (mss) description.push('Market Structure Shift · Balanced · bar close')
  if (row.exit_mode === 'stop_and_reverse' || row.exit_mode === 'signal_exit') {
    if (row.rule_version === occPreset || object(profile.research_profile).preset === occPreset)
      description.push('OCC EMA ' + metric(object(row.strategy_parameters).ema_period) + ' · LAST 15m · LONG / SHORT')
    if (row.native_strategy) description.push('AlgoMaker · ' + JSON.stringify(row.strategy_parameters))
    description.push((row.exit_mode === 'signal_exit' ? 'Saída por sinal' : label(row.position_policy) ?? 'Stop and Reverse') + ' · Factory · Paper')
    if (row.paper_eligible === false) description.push('Research only')
  } else if (row.exit_mode === smaExitMode) {
    description.push('Long only · SMA50/100 + RSI14 / SMA200(RSI)',
      'Stop 2 ATR · Target 3R · Breakeven 1R · First bracket at the next 2h close')
  } else if (row.exit_mode === 'sweep_wick_3r' || row.exit_mode === 'sweep_wick_rr') {
    const multiple = row.exit_mode === 'sweep_wick_3r' ? 3 : metric(row.risk_multiple)
    if (multiple !== null) description.push('Exit · Sweep candle stop and fixed ' + multiple + 'R target')
  }
  else if (timed && holdBars !== null)
    description.push('Exit · ' + holdBars + ' bars' + (minutes ? ' × ' + minutes + 'm' : ''))
  const baseline = object(row.sweep_baseline)
  if (Object.keys(baseline).length) {
    description.push('Sweep isolado · PF ' + (metric(baseline.profit_factor) ?? '—') +
      ' · DD ' + (metric(baseline.max_drawdown_pct) ?? '—') + '% · trades ' + (metric(baseline.trades) ?? '—'))
  }
  if (source) description.push('Zone source · ' + zoneName(source))
  return {
    id,
    symbol,
    name: name + suffix,
    holdBars: timed ? holdBars : null,
    profitFactor: metric(row.profit_factor),
    ...(/^(?:\+?inf(?:inity)?|∞)$/i.test(String(row.profit_factor)) ? { infiniteProfitFactor: true } : {}),
    drawdownPct: metric(row.max_drawdown_pct),
    trades: metric(row.trades),
    zoneSource: source,
    conditions: description,
    approvedAt: null,
    monitor: null,
  }
}

function observations(monitor: Row, campaignId: string) {
  const byStrategy = new Map<string, PaperObservation>()
  for (const row of rows(monitor.observations)) {
    const id = label(row.strategy_id)
    const time = timestamp(row.time)
    if (!id || !time || row.campaign_id !== campaignId) continue
    const prior = byStrategy.get(id)
    if (prior && Date.parse(prior.time) >= Date.parse(time)) continue
    const receipts = object(row.receipts)
    byStrategy.set(id, {
      time,
      side: label(row.side),
      long: label(object(receipts.long).outcome),
      short: label(object(receipts.short).outcome),
    })
  }
  return byStrategy
}

// The v5 worker schedules a symbol, then evaluates both predeclared holding variants.
function activeVariants(factory: Row, profile: Row, conditions: string[]) {
  const active = Array.isArray(factory.active_symbols) ? factory.active_symbols : []
  const holdings = (Array.isArray(profile.holdings_bars) ? profile.holdings_bars : [])
    .filter(hold => typeof hold === 'number' && Number.isInteger(hold) && hold > 0)
  return active.flatMap((value) => {
    const symbol = label(value)
    if (!symbol) return []
    const source = label(object(profile.zone_sources).all)
    const research = object(profile.research_profile)
    if (research.nativeStrategy) return []
    if (research.preset === sweepV6Preset && Array.isArray(profile.exits)) {
      return profile.exits.map(exit => {
        const hold = exit === 'T8' ? 8 : exit === 'T16' ? 16 : null
        return candidate({ strategy_id: symbol + ':wick_sweep_v6a_' + (hold ? 't' + hold : '3r'),
          symbol, hold_bars: hold, exit_mode: hold ? undefined : 'sweep_wick_3r', zone_source: source }, profile, conditions)!
      })
    }
    if (research.preset === occPreset) {
      const n = object(research.strategyParameters).ema_period
      return (Array.isArray(n) ? n : [n]).map((period, i) => candidate({
        strategy_id: symbol + ':occ_ema_v1_0_0_n' + period, symbol, exit_mode: 'stop_and_reverse',
        strategy_parameters: { ema_period: period }, paper_eligible: !research.mining && i === 0,
      }, profile, conditions)!)
    }
    if (research.preset === smaPreset) {
      return [candidate({ strategy_id: symbol + ':' + smaPreset, symbol, exit_mode: smaExitMode }, profile, conditions)!]
    }
    if (research.preset === mssPreset && holdings.length) {
      return holdings.map(hold => candidate({ strategy_id: symbol + ':market_structure_shift_v1_0_0_t' + hold,
        symbol, hold_bars: hold }, profile, conditions)!)
    }
    if (research.exitMode === 'sweep_wick_3r') {
      const multiple = metric(research.riskRewardMultiple) ?? 3
      const suffix = multiple.toLocaleString('en-US', { useGrouping: false, maximumSignificantDigits: 17 }).replace('.', 'p')
      return [candidate({ strategy_id: symbol + ':wick_sweep_' + suffix + 'r', symbol,
        exit_mode: research.paperExecution ? 'sweep_wick_rr' : 'sweep_wick_3r', risk_multiple: multiple,
        zone_source: source }, profile, conditions)!]
    }
    const variants =
      profile.rule_version === 'zustmme.bybit.pivot_sweep.v5' && !research.technicalSearch
        ? holdings
        : []
    if (!variants.length) {
      const entry = candidate(
        { strategy_id: symbol, symbol, zone_source: source },
        profile,
        conditions,
      )!
      return [entry]
    }
    return variants.map((hold) =>
      candidate(
        {
          strategy_id: symbol + ':wick_sweep_t' + hold,
          symbol,
          hold_bars: hold,
          zone_source: source,
        },
        profile,
        conditions,
      )!,
    )
  })
}

export function normalizeSnapshot(
  rawFactory: unknown,
  rawMonitor: unknown,
  now = Date.now(),
): StrategySnapshot {
  const f = object(rawFactory)
  const campaignId = label(f.campaign_id)
  const updatedAt = timestamp(f.updated_at)
  if (!campaignId || !updatedAt || !Array.isArray(f.approved))
    throw Error('Invalid Factory snapshot')
  const profile = object(f.profile)
  const research = object(profile.research_profile)
  const stocks = factoryUniverse(research, profile.stockCoverage)
  const compounds = research.backtestSizing === 'available_equity'
  const paperMarginSlots = object(research.paperExecution).positionSizing === 'margin_per_slot'
    ? metric(research.maxPositions) ?? 1 : null
  const conditions = campaignConditions(profile)
  const m = object(rawMonitor)
  const hasMonitor = m.campaign_id === campaignId && m.mode === 'paper'
  const monitorUpdatedAt = hasMonitor ? timestamp(m.heartbeat_at) : null
  const receipts = hasMonitor ? observations(m, campaignId) : new Map<string, PaperObservation>()
  const knownDates = new Map<string, string>()
  for (const result of rows(f.recent)) {
    const at = timestamp(result.processed_at)
    if (!at || result.campaign_id !== campaignId) continue
    for (const row of rows(result.strategies)) {
      const id = label(row.strategy_id)
      if (id && row.campaign_id === campaignId && row.outcome === 'PASS' && matchesFactoryRoute(stocks, row)) knownDates.set(id, at)
    }
  }
  const approved = new Map<string, Strategy>()
  for (const row of rows(f.approved)) {
    if (row.campaign_id !== campaignId || row.outcome !== 'PASS' || !matchesFactoryRoute(stocks, row)) continue
    const item = candidate(row, profile, conditions)
    if (!item) continue
    item.approvedAt = knownDates.get(item.id) ?? null
    item.monitor = receipts.get(item.id) ?? null
    approved.set(item.id, item)
  }
  if (stocks) stocks.counts.approved = new Set([...approved.values()].map(item => item.symbol)).size
  const status = state(f.status, updatedAt, now)
  const minutes = campaignCount(profile.sweep_minutes)
  return {
    campaignId,
    ...(stocks && { stockUniverse: stocks }),
    timeframe: label(research.timeframe) ?? (minutes ? (minutes % 60 ? minutes + 'm' : minutes / 60 + 'h')
      : research.preset === mssPreset ? '15m' : research.preset === smaPreset ? '2h' : null),
    oosDays: campaignCount(profile.oos_days),
    updatedAt,
    factoryStatus: status,
    ...(research.preset === smaPreset ? { contractResults: rows(f.contract_results).flatMap(row => {
      const symbol = label(row.symbol)
      if (!symbol) return []
      const history = object(row.history_coverage)
      const funding = object(row.funding_coverage)
      return [{
        symbol, outcome: label(row.outcome) ?? label(row.status) ?? '—',
        reason: [label(row.reason), ...(Array.isArray(row.reasons) ? row.reasons.map(label) : [])].filter(Boolean).join(' · '),
        warmup: campaignCount(history.warmup_bars), requiredWarmup: campaignCount(history.required_warmup_bars),
        evaluated: campaignCount(history.evaluated_bars), expected: campaignCount(history.expected_bars),
        profitFactor: metric(row.profit_factor), drawdownPct: metric(row.max_drawdown_pct), trades: campaignCount(row.trades),
        fundingObserved: campaignCount(funding.observed_events), fundingExpected: campaignCount(funding.expected_events),
        missingDuringExposure: campaignCount(funding.missing_during_exposure),
      }]
    }) } : {}),
    backtest: {
      engine: label(profile.source),
      initialCapital: metric(profile.initial_equity),
      referenceNotional: paperMarginSlots === null && !compounds ? metric(profile.fixed_quote_usdt) : null,
      ...(compounds ? { backtestSizing: 'available_equity' as const } : {}),
      paperMarginSlots,
      feeBps: metric(profile.fee_bps),
      slippageBps: metric(profile.slippage_bps),
      oosStart: timestamp(profile.oos_start),
      oosEndExclusive: profile.imported_revision ? null : timestamp(profile.oos_end_exclusive),
    },
    monitorStatus: hasMonitor ? state(m.status, monitorUpdatedAt, now) : 'unavailable',
    monitorUpdatedAt,
    monitorApproved: hasMonitor ? campaignCount(m.approved_count) : null,
    tested: campaignCount(f.candidates_tested),
    processed: campaignCount(f.completed),
    total: campaignCount(f.universe_total),
    testing: status === 'running' ? activeVariants(f, profile, conditions) : [],
    approved: [...approved.values()].sort(
      (a, b) =>
        (b.approvedAt ? Date.parse(b.approvedAt) : 0) -
        (a.approvedAt ? Date.parse(a.approvedAt) : 0),
    ),
    conditions,
    rule: label(profile.entry_rule_description) ?? '',
  }
}

export function archivedEvaluations(
  raw: unknown,
  rawFactory: unknown,
  snapshot: StrategySnapshot,
): Evaluation[] {
  const result = object(raw)
  const at = timestamp(result.processed_at)
  if (result.campaign_id !== snapshot.campaignId || !at) return []
  return rows(result.strategies).flatMap((row) => {
    if (row.campaign_id !== snapshot.campaignId || !matchesFactoryRoute(snapshot.stockUniverse, row)) return []
    const strategy = candidate(row, object(object(rawFactory).profile), snapshot.conditions)
    const outcome = label(row.outcome)
    if (!strategy || !outcome) return []
    const coverage = snapshot.stockUniverse && stockCoverage(row.stockCoverage ?? result.stockCoverage)
    return [{ at, outcome, strategy, ...(coverage && { stockCoverage: coverage }) }]
  })
}
