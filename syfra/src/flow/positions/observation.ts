import type { PositionEvent, PositionProjection } from './types'

// Existing account/Monitor reconciliation freshness boundary.
const freshnessWindow = 120_000

export interface FlowNotice {
  event: PositionEvent
  symbol: string
  side: string
  strategy: string | null
}

export interface PositionObservation {
  projection: PositionProjection
  baseline: number | null
  seen: ReadonlyMap<string, PositionEvent>
  notices: readonly FlowNotice[]
  /** Confirmed in this reconciliation, independent of the dismissible footer queue. */
  closes: readonly PositionEvent[]
}

export function beginObservation(snapshot: PositionProjection): PositionObservation {
  return {
    projection: snapshot,
    baseline: snapshot.sync === 'ready' ? snapshot.asOf : null,
    seen: new Map(snapshot.events.map((event) => [event.id, event])),
    notices: [],
    closes: [],
  }
}

/** Compare consecutive published ledgers. No operational state is inferred from elapsed time. */
export function observePositions(
  previous: PositionObservation,
  snapshot: PositionProjection,
  pending?: PositionProjection['pendingClose'],
): PositionObservation {
  const prior = previous.projection
  if (snapshot.scope !== prior.scope) return beginObservation(snapshot)
  if (snapshot.sync !== 'ready' || snapshot.asOf === null) {
    const updated = snapshot.currentPositionSnapshot && snapshot.asOf !== null &&
      (prior.asOf === null || snapshot.asOf >= prior.asOf)
    if (updated && pending && previous.baseline !== null) {
      // Keep the last confirmed event cursor. Never consume intermediate fills
      // or promote the disputed venue row to an actionable strategy position.
      return { ...previous, closes: [], projection: { ...snapshot, pendingClose: pending,
        message: pending.row.symbol + ' · aguardando conciliação do fechamento com a corretora.' } }
    }
    const projection = updated || prior.asOf === null
      ? snapshot : { ...prior, pendingClose: undefined, historyOnly: false, sync: snapshot.sync,
        message: snapshot.historyOnly ? 'Awaiting a current position snapshot.' : snapshot.message }
    return { ...previous, projection, baseline: null, closes: [] }
  }
  if (prior.asOf !== null && snapshot.asOf < prior.asOf) return previous
  const confirmedAt = prior.pendingClose?.since ?? prior.asOf
  if (
    previous.baseline === null ||
    (confirmedAt !== null && snapshot.asOf - confirmedAt > freshnessWindow)
  )
    return { ...beginObservation(snapshot), notices: availableNotices(previous.notices, snapshot) }

  const current = new Map(snapshot.positions.map((p) => [p.id, p]))
  const priorStates = new Map(prior.positions.map((p) => [p.id, p.status]))
  if (prior.pendingClose) priorStates.set(prior.pendingClose.row.id, 'open')
  // Records can overlap or be backfilled across reconciliations. Keep IDs from the
  // current feed and recent observations, even when an intermediate response omits one.
  const retentionCutoff = snapshot.asOf - freshnessWindow
  const floor = Math.max(previous.baseline, retentionCutoff)
  const seen = new Map<string, PositionEvent>()
  const lastEvent = new Map<string, number>()
  for (const [id, event] of previous.seen) {
    if (event.time < floor) continue
    seen.set(id, event)
    lastEvent.set(event.positionId, Math.max(event.time, lastEvent.get(event.positionId) ?? 0))
  }
  const notices = availableNotices(previous.notices, snapshot)
  const closes: PositionEvent[] = []
  for (const event of [...snapshot.events].sort((a, b) => a.time - b.time)) {
    if (seen.has(event.id) || event.time < floor) continue
    const position = current.get(event.positionId)
    if (!position || (event.kind === 'close' && position.status !== 'closed')) continue
    seen.set(event.id, event)
    const before = priorStates.get(event.positionId)
    if (
      event.time < (lastEvent.get(event.positionId) ?? 0) ||
      before === 'closed' ||
      (event.kind === 'open' && before === 'open')
    )
      continue
    if (event.kind === 'close') closes.push(event)
    if (event.kind !== 'adjust')
      notices.push({
        event,
        symbol: position.symbol,
        side: position.side,
        strategy: position.strategyName ?? position.strategyId,
      })
  }

  return {
    projection: snapshot,
    // Older backfills remain available in the registry without replaying obsolete transitions.
    baseline: floor,
    seen,
    notices: notices.slice(-30),
    closes,
  }
}

function availableNotices(notices: readonly FlowNotice[], snapshot: PositionProjection) {
  const ids = new Set(snapshot.positions.map((p) => p.id))
  return notices.filter((notice) => ids.has(notice.event.positionId))
}
