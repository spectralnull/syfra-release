import type { CampaignRecording, Strategy, StrategySnapshot } from './types'

function withoutResult(strategy: Strategy): Strategy {
  return {
    ...strategy,
    profitFactor: null,
    infiniteProfitFactor: false,
    drawdownPct: null,
    trades: null,
    approvedAt: null,
    monitor: null,
  }
}

export function replayAt(recording: CampaignRecording, cursor: number): StrategySnapshot {
  const completed = recording.events.slice(0, cursor)
  const remaining = recording.events.slice(cursor)
  const pendingSymbols = new Set(remaining.map((row) => row.strategy.symbol))
  const processed = new Set(
    completed.map((row) => row.strategy.symbol).filter((symbol) => !pendingSymbols.has(symbol)),
  )
  const approved = completed
    .filter((event) => event.outcome === 'PASS')
    .reverse()
    .map(({ strategy, at }) => ({ ...strategy, approvedAt: at, monitor: null }))
  const stocks = recording.initial.stockUniverse
  return {
    ...recording.initial,
    ...(stocks && { stockUniverse: {
      ...stocks, counts: { ...stocks.counts, approved: new Set(approved.map(row => row.symbol)).size },
      coverage: Object.fromEntries(completed.flatMap(event =>
        event.stockCoverage ? [[event.strategy.symbol, event.stockCoverage]] : [])),
    } }),
    factoryStatus: remaining.length ? 'playing back' : 'completed',
    updatedAt: completed.at(-1)?.at ?? recording.initial.updatedAt,
    monitorStatus: 'not recorded',
    monitorApproved: null,
    monitorUpdatedAt: null,
    processed: processed.size,
    tested: completed.length,
    approved,
    testing: remaining.slice(0, recording.workers).map((event) => withoutResult(event.strategy)),
  }
}
