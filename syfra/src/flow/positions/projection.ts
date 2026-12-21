import { currentPositionSnapshot, type ExecutionFeed } from '../../execution/useExecution'
import { accountErrorMessage, entryHoldMessage, fundingNotice } from '../../execution/presentation'
import type { LivePosition } from '../../execution/contracts'
import type { PaperFeed } from '../../strategies/data/usePaperPortfolio'
import type { PaperPortfolio, PaperFill } from '../../strategies/data/portfolio'
import { paperVenue, stockVenue } from '../../research/stockUniverse'
import { metric, strategyName } from '../../strategies/data/values'
import type { FieldPosition, PositionProjection } from './types'

const ms = (stamp: string | null | undefined) => {
  const value = Date.parse(stamp ?? '')
  return Number.isFinite(value) ? value : null
}

function notional(quantity: number | null, mark: number | null, published?: string | null) {
  const value = metric(published) ?? (quantity !== null && mark !== null ? metric(quantity * mark) : null)
  return value === null ? null : Math.abs(value)
}

function openRoi(pnl: number | null, margin: number | null) {
  return pnl === null || margin === null || margin <= 0 ? null : metric(pnl / margin * 100)
}

function venueOpenPnl(positions: LivePosition[]) {
  let sum = 0
  for (const position of positions) {
    const pnl = metric(position.unrealizedPnl)
    if (pnl === null) return null
    sum += pnl
  }
  return metric(sum)
}

function emptyPosition(id: string, symbol: string, side: FieldPosition['side']): FieldPosition {
  return {
    id,
    symbol,
    side,
    kind: 'strategy',
    status: 'open',
    origin: 'unknown',
    sharedExposure: false,
    nativeId: null,
    campaignId: null,
    strategyId: null,
    strategyName: null,
    strategyVersion: null,
    receiptId: null,
    orderIds: [],
    fillIds: [],
    openedAt: null,
    closedAt: null,
    markedAt: null,
    scheduledExitAt: null,
    quantity: null,
    entryPrice: null,
    exitPrice: null,
    markPrice: null,
    notional: null,
    margin: null,
    roiPct: null,
    leverage: null,
    unrealizedPnl: null,
    realizedPnl: null,
    netPnl: null,
    fees: null,
    funding: null,
    initialRisk: null,
    currentR: null,
    realizedR: null,
    plannedStop: null,
    plannedTarget: null,
    closeReason: null,
  }
}

function paperFillMatches(row: FieldPosition, fill: PaperFill, time: number) {
  if (
    fill.symbol !== row.symbol ||
    fill.side?.toLowerCase() !== row.side ||
    fill.strategyId !== row.strategyId ||
    fill.campaignId !== row.campaignId ||
    fill.quantity === null ||
    fill.quantity <= 0 ||
    (fill.quantity !== row.quantity && !(row.closeRequestId && fill.requestId === row.closeRequestId &&
      row.quantity !== null && fill.quantity < row.quantity && fill.action === 'close'))
  )
    return false
  if (fill.action === 'open' || fill.action === 'entry') return row.openedAt === time
  if (fill.action !== 'close' && fill.action !== 'exit') return false
  const at = row.closedAt
  // The paper Monitor publishes opened_ms but serializes closed_at to whole UTC seconds.
  return at !== null && (at === time || (at % 1000 === 0 && Math.floor(time / 1000) === at / 1000))
}

function paperPositions(p: PaperPortfolio, result: PositionProjection) {
  for (const [status, rows] of [
    ['open', p.positions],
    ['closed', p.trades],
  ] as const) {
    for (const source of rows ?? []) {
      const symbol = source.symbol,
        side = source.side?.toLowerCase()
      if (!symbol || (side !== 'long' && side !== 'short')) continue
      const opened = ms(source.openedAt)
      const origin = opened ?? ('closedAt' in source ? source.closedAt : 'current')
      if (origin === null) continue
      const id = JSON.stringify([
        result.scope,
        source.campaignId,
        source.strategyId,
        symbol,
        side,
        origin,
      ])
      const row = emptyPosition(id, symbol, side)
      row.status = status
      row.origin = source.origin ?? 'monitor'
      row.strategyId = source.strategyId
      row.strategyName = source.strategyName ?? (source.strategyId ? strategyName(source.strategyId, symbol) : null)
      row.campaignId = source.campaignId
      if (source.stockRoute) row.stockRoute = source.stockRoute
      row.strategyVersion =
        source.campaignId && p.campaignId === source.campaignId ? (p.ruleVersion ?? null) : null
      row.openedAt = opened
      row.quantity = source.quantity
      row.entryPrice = source.entryPrice
      if ('markPrice' in source) {
        if (source.quantity === null || source.quantity <= 0) continue
        row.paperOpenedMs = source.openedMs
        row.rawQuantity = source.rawQuantity
        row.markPrice = source.markPrice
        row.markedAt = ms(source.markedAt)
        row.scheduledExitAt = ms(source.exitAt)
        if (source.stockExit) row.stockExit = source.stockExit
        row.unrealizedPnl = source.pnl
        row.fees = source.fee
        row.funding = source.funding
        row.notional = notional(source.quantity, source.markPrice)
        row.margin = source.margin
        row.leverage = source.leverage
        row.roiPct = openRoi(source.pnl, source.margin)
        row.plannedStop = source.stop
        row.plannedTarget = source.target
        if (source.stop !== null && source.entryPrice !== null) {
          const risk = (source.entryPrice - source.stop) * (side === 'long' ? 1 : -1)
          if (risk > 0) {
            row.initialRisk = risk * source.quantity
            if (source.markPrice !== null)
              row.currentR = (source.markPrice - source.entryPrice) * (side === 'long' ? 1 : -1) / risk
          }
        }
      } else {
        row.exitPrice = source.exitPrice
        row.closedAt = ms(source.closedAt)
        row.realizedPnl = source.realizedPnl ?? null
        row.netPnl = source.fundingPending === true ? null : source.pnl
        row.fees = source.fees
        row.funding = source.funding
        row.closeRequestId = source.closeRequestId
        row.closeReason = row.closeRequestId ? 'USER / MARKET / NET_DRAG' : source.exitReason ?? null
      }
      result.positions.push(row)
    }
  }

  // Match against the published fills, never signals or "vanished since last poll".
  const seen = new Set<string>()
  for (const fill of p.fills ?? []) {
    const at = ms(fill.time)
    if (at === null) continue
    const matched = result.positions.filter((r) => paperFillMatches(r, fill, at))
    if (matched.length !== 1) continue
    const row = matched[0]
    const kind = fill.action === 'open' || fill.action === 'entry' ? 'open' : 'close'
    const id = JSON.stringify([row.id, kind, at])
    if (seen.has(id)) continue
    seen.add(id)
    result.events.push({ id, kind, time: at, positionId: row.id })
    // The paper ledger publishes receipt IDs but no fill/order IDs in its public snapshot.
    if (kind === 'open') row.receiptId = fill.receiptId ?? null
    if (kind === 'close') {
      if (!row.closeRequestId) row.closeReason = fill.reason ?? row.closeReason
      row.closedAt = at
    }
  }
  result.events.sort((a, b) => a.time - b.time)
  const last = result.events.at(-1)?.time
  if (last !== undefined && result.asOf !== null && last > result.asOf && last < result.asOf + 1000)
    result.asOf = last
}

function projectPaper(e: ExecutionFeed, paper: PaperFeed): PositionProjection {
  const selected = e.status?.paper?.activeWalletId
  const wallet = selected || paper.portfolio?.walletId || 'default'
  const p =
    paper.portfolio && (paper.portfolio.walletId ?? 'default') === wallet ? paper.portfolio : null
  const destination = paperVenue(p)
  const heartbeat = ms(p?.heartbeatAt)
  const manualClose = ms(p?.manualCloseAt)
  const problem = paper.error || e.status?.paperError || e.readError
  const sync = !p
    ? paper.loading && !problem
      ? 'loading'
      : 'disconnected'
    : p.stale || p.status === 'degraded' || !p.positions || problem
      ? 'stale'
      : 'ready'
  const result: PositionProjection = {
    scope: JSON.stringify(['paper', destination, wallet]),
    venue: stockVenue[destination],
    environment: 'paper',
    account: wallet,
    mode: 'paper',
    replay: p?.replayMs != null,
    sync,
    message: problem || (p?.status === 'degraded' ? 'Paper Monitor degraded.' : null),
    asOf: manualClose === null ? heartbeat : Math.max(heartbeat ?? manualClose, manualClose),
    portfolioOpenPnl: p?.unrealized ?? null,
    currentPositionSnapshot: Boolean(!problem && p?.positions && manualClose !== null),
    positions: [],
    events: [],
    closedAvailable: Array.isArray(p?.trades),
  }
  if (p) paperPositions(p, result)
  return result
}

export function projectPositions(e: ExecutionFeed, paper: PaperFeed): PositionProjection {
  if (e.view.venue === 'paper') return projectPaper(e, paper)
  // A missing or replaced account never falls back to another venue, wallet or demonstration.
  const a =
    e.account?.venue === e.view.venue && (!e.view.accountId || e.account.id === e.view.accountId)
      ? e.account
      : undefined
  const scope = JSON.stringify([
    'live',
    e.view.venue,
    a?.environment ?? null,
    a?.id ?? e.view.accountId,
    a?.accountTag ?? null,
  ])
  const field = a?.positionField
  const positionTime = a?.positionSnapshotMs ?? a?.lastReconciledMs ?? null
  const hold = entryHoldMessage(a)
  const fillHistoryPending = a?.entryHold === 'fill-history-pending'
  const archive = a?.historyBackfillIssue
  const current = currentPositionSnapshot(a, e)
  // A failed archive page does not invalidate a fresh venue balance. Keep
  // the existing stale guard for actions and fill-based animations.
  const historyOnly = !!(archive?.reason && field && !field.divergent && current &&
    !e.snapshotStale && !e.liveStale && !a?.error && !a?.entryHold)
  const historyIssue = fillHistoryPending ? null : field?.divergent
    ? 'Exchange exposure and fill-linked positions differ. Awaiting reconciliation.'
    : archive?.reason
  const issue =
    e.readError ||
    e.status?.liveError ||
    (!hold && accountErrorMessage(a)) ||
    historyIssue
  const sync =
    !e.status && !issue
      ? 'loading'
      : !a?.connected
        ? 'disconnected'
        : e.snapshotStale || !positionTime || issue
          ? 'stale'
          : 'ready'
  const result: PositionProjection = {
    scope,
    venue: e.view.venue === 'bybit' ? 'Bybit' : 'BingX',
    environment: a?.environment ?? 'unavailable',
    account: a?.alias ?? (e.view.accountId || 'Unselected'),
    mode: 'live',
    sync,
    message: historyOnly && archive
      ? `Histórico de ${archive.symbol} pendente. Posições atualizadas. ${archive.reason}`
      : issue || hold || (sync === 'ready' ? fundingNotice(a) : null),
    asOf: positionTime,
    venuePositions: a?.positions,
    portfolioOpenPnl: a && positionTime !== null ? venueOpenPnl(a.positions) : null,
    currentPositionSnapshot: current,
    historyOnly,
    positions: [],
    events: [],
    closedAvailable: Array.isArray(field?.records),
  }
  if (!a) return result
  for (const fill of a.fills ?? []) {
    if (Number.isFinite(fill.time) && (!result.latestAccountFill || fill.time > result.latestAccountFill.time)) {
      result.latestAccountFill = fill
    }
  }
  // The ledger already matched these lots to the venue quantity. A net row
  // supplies no additional exposure, PnL or margin for its constituent lots.
  const lotsBySide = new Map<string, FieldPosition[]>()
  const ids = new Map<string, string>()
  for (const r of field?.records ?? []) {
    if (ids.has(r.entryId)) continue
    const id = JSON.stringify([scope, 'entry', r.entryId])
    const row = emptyPosition(id, r.symbol, r.side)
    Object.assign(row, {
      nativeId: r.entryId,
      closeRef: r.closeRef,
      origin: r.origin ?? 'unknown',
      strategyId: r.strategyId,
      strategyName: r.strategyName ?? (r.strategyId ? strategyName(r.strategyId, r.symbol) : null),
      campaignId: r.campaignId,
      receiptId: r.receiptId,
      openedAt: r.openedAt,
      closedAt: r.closedAt,
      closeRequestId: r.intervention === 'NET_DRAG' ? r.closeRequestId : undefined,
      closeReason: r.intervention === 'NET_DRAG' ? 'USER / MARKET / NET_DRAG' : r.closeOrigin === 'external' ? 'Closed on exchange' : null,
      scheduledExitAt: r.exitDueMs ?? null,
      plannedStop: r.origin === 'monitor' ? metric(r.plannedStop) : null,
      plannedTarget: r.origin === 'monitor' ? metric(r.plannedTarget) : null,
      status: r.closedAt === null ? 'open' : 'closed',
      quantity: metric(r.quantity),
      rawQuantity: r.quantity,
      entryPrice: metric(r.entryPrice),
      exitPrice: metric(r.exitPrice),
      markPrice: metric(r.markPrice),
      realizedPnl: metric(r.realizedPnl),
      unrealizedPnl: metric(r.unrealizedPnl),
      netPnl: metric(r.netPnl),
      funding: metric(r.funding),
      fees: metric(r.fees),
      leverage: metric(r.leverage),
      notional: notional(metric(r.quantity), metric(r.markPrice), r.notional),
      margin: metric(r.margin),
      orderIds: r.orderIds,
      fillIds: r.fillIds,
    })
    if (row.status === 'open') {
      row.roiPct = openRoi(row.unrealizedPnl, row.margin)
      const key = JSON.stringify([row.symbol, row.side])
      const lots = lotsBySide.get(key)
      if (lots) lots.push(row)
      else lotsBySide.set(key, [row])
    }
    ids.set(r.entryId, id)
    result.positions.push(row)
  }
  for (const p of a.positions) {
    const side = p.side.toLowerCase(),
      quantity = metric(p.quantity)
    // A Bybit sequence version changes on updates and cannot identify a lifetime.
    const lifetime = p.positionId ?? (p.positionVersion?.startsWith('open-') ? p.positionVersion : null)
    const lots = lotsBySide.get(JSON.stringify([p.symbol, side]))
    if (lots) {
      if (lots.length === 1) lots[0].venueLifetime = lifetime
      const origins = new Set(lots.map((lot) => lot.origin))
      if (p.origin === 'shared' || (origins.has('manual') && origins.has('monitor'))) {
        for (const lot of lots) lot.sharedExposure = true
      }
      continue
    }
    if (
      quantity === null ||
      quantity <= 0 ||
      (side !== 'long' && side !== 'short')
    )
      continue
    const id = JSON.stringify([scope, 'exchange', p.symbol, side, lifetime])
    const row = emptyPosition(id, p.symbol, side)
    row.kind = 'exchange'
    row.origin = p.origin ?? 'unknown'
    row.sharedExposure = row.origin === 'shared'
    if (row.origin === 'monitor' && p.strategyId) {
      row.strategyId = p.strategyId
      row.strategyName = p.strategyName ?? strategyName(p.strategyId, p.symbol)
    }
    row.nativeId = lifetime
    row.closeRef = p.closeRef
    row.rawQuantity = p.quantity
    row.quantity = quantity
    row.entryPrice = metric(p.avgEntryPrice)
    row.markPrice = metric(p.markPrice)
    row.notional = notional(quantity, row.markPrice)
    row.leverage = metric(p.leverage)
    row.margin = metric(p.initialMargin)
    row.unrealizedPnl = metric(p.unrealizedPnl)
    row.roiPct = openRoi(row.unrealizedPnl, row.margin)
    result.positions.push(row)
  }
  for (const event of field?.events ?? []) {
    const positionId = ids.get(event.entryId)
    if (!positionId) continue
    result.events.push({
      id: JSON.stringify([scope, event.symbol, event.fillId]),
      positionId,
      kind: event.kind,
      time: event.time,
    })
  }
  return result
}
