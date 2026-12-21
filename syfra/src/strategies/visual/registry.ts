import { useState, useMemo, useLayoutEffect } from 'react'
import { contractListing, type ResearchCoverage } from '../contractCoverage'
import type { Strategy, StrategyFeed, StrategySnapshot } from '../data/types'
import type { OrbitMode } from './orbitModel'
import type { ApprovalFlight } from './ApprovalFlights'

export function campaignMotion(
  feed: Pick<StrategyFeed, 'snapshot' | 'loading' | 'error' | 'mode' | 'playing' | 'finished'>,
  paused = false,
): OrbitMode {
  const snapshot = feed.snapshot
  if (!snapshot || feed.loading || feed.error) return 'still'
  if (feed.mode !== 'local') return feed.finished ? 'coasting' : feed.playing ? 'mining' : 'still'
  if (['running', 'pausing'].includes(snapshot.factoryStatus)) return 'mining'
  return !paused && ['running', 'degraded', 'waiting_approval'].includes(snapshot.monitorStatus)
    ? 'coasting'
    : 'still'
}

export const prettyName = (item: Strategy) => item.name.replaceAll('_', ' ')
export function pfText(item: Strategy) {
  const pf = item.profitFactor
  if (item.infiniteProfitFactor || pf === Infinity) return '∞'
  return pf !== null && Number.isFinite(pf) && pf >= 0 ? pf.toFixed(2) : 'N/D'
}
export const shortSample = (item: Strategy) => item.trades !== null && item.trades >= 0 && item.trades < 10
export const tradeText = (item: Strategy) =>
  item.trades !== null && Number.isSafeInteger(item.trades) && item.trades >= 0 ? String(item.trades) : 'N/D'
export function oosWindow(snapshot: StrategySnapshot) {
  const { oosStart: start, oosEndExclusive: end } = snapshot.backtest ?? {}
  if (start && end) return start.slice(0, 10) + ' → ' + end.slice(0, 10)
  return snapshot.oosDays ? snapshot.oosDays + ' dias' : 'N/D'
}
export function orderByPF(rows: Strategy[], direction: number) {
  if (!direction) return rows
  const valid = (n: number | null): n is number => n !== null && Number.isFinite(n) && n >= 0
  return [...rows].sort(({ profitFactor: a }, { profitFactor: b }) =>
    valid(a) && valid(b) ? direction * (a - b) : Number(valid(b)) - Number(valid(a)),
  )
}

// The Factory publishes one PASS per campaign + full strategy ID. Only recent
// evaluations carry a processed_at. Never infer an event from list order or a count.
export class ApprovalHistory {
  private seen = new Set<string>()
  private latest = -Infinity
  private tested = 0
  private key?: string
  read(key: string, snapshot: StrategySnapshot | null, incremental: boolean, local: boolean) {
    const events: ApprovalFlight[] = []
    if (this.key !== key || !snapshot) {
      this.seen.clear()
      this.latest = -Infinity
      this.tested = 0
      this.key = key
    }
    if (!snapshot) return events
    const now = Date.parse(snapshot.updatedAt)
    const tested = snapshot.tested ?? 0
    const advances =
      incremental && Number.isFinite(this.latest) && tested > this.tested && (!local || now >= this.latest)
    for (const row of snapshot.approved) {
      if (this.seen.has(row.id)) continue
      this.seen.add(row.id)
      if (!advances || !row.approvedAt) continue
      const time = Date.parse(row.approvedAt)
      if (!Number.isFinite(time) || (local && (time < this.latest || time > now))) continue
      events.push({
        eventId: JSON.stringify([snapshot.campaignId, row.id]),
        strategyId: row.id,
        profitFactor: row.profitFactor,
      })
    }
    if (Number.isFinite(now)) this.latest = Math.max(this.latest, now)
    this.tested = Math.max(this.tested, tested)
    return events
  }
}

type Selection = { id?: string; zoom?: boolean; neighbors?: string[] }

export function useRegistry(
  snapshot: StrategySnapshot | null,
  coverage: ResearchCoverage | null,
  mode: OrbitMode,
  session: string,
) {
  const catalog = coverage?.catalog
  const [search, setSearch] = useState('')
  const [coverageFilter, setCoverageFilter] = useState('all')
  const activeFilter = catalog ? coverageFilter : 'all'
  const [sort, setSort] = useState(0)
  const [pageSize, setPageSize] = useState(5)
  const [page, setPage] = useState(0)
  const [choice, select] = useState<Selection>({})
  const [hovered, hover] = useState<string>()
  const approved = snapshot?.approved
  const filtered = useMemo(() => {
    const query = search.trim().toLowerCase()
    return orderByPF(
      (approved ?? []).filter((item) => {
        if (catalog && activeFilter !== 'all' && contractListing(catalog, item.symbol).state !== activeFilter)
          return false
        return (
          !query || [item.id, prettyName(item), item.symbol].some((value) => value.toLowerCase().includes(query))
        )
      }),
      sort,
    )
  }, [approved, search, activeFilter, catalog, sort])
  const index = filtered.findIndex((item) => item.id === choice.id)
  const item = filtered[Math.max(0, index)]
  const focus = mode === 'coasting' && choice.zoom && index >= 0 ? item.id : undefined
  const over = mode === 'coasting' && !focus ? filtered.find((item) => item.id === hovered) : undefined
  const neighbors = focus ? (choice.neighbors?.filter((id) => filtered.some((row) => row.id === id)) ?? []) : []
  const lastPage = Math.max(0, Math.ceil(filtered.length / pageSize) - 1)
  const currentPage = Math.min(lastPage, page)
  const offset = currentPage * pageSize
  const entries = filtered.slice(offset, offset + pageSize)
  function pick(id: string, neighbors: string[] = [], zoom = true) {
    const next = filtered.findIndex((row) => row.id === id)
    if (next < 0) return
    hover(undefined)
    select({ id, zoom: zoom && mode === 'coasting', neighbors })
    setPage(Math.floor(next / pageSize))
  }
  function exit() {
    hover(undefined)
    select({ id: item?.id })
  }
  function step(by: number) {
    if (filtered.length)
      pick(filtered[(Math.max(0, index) + by + filtered.length) % filtered.length].id, [], !!focus)
  }
  useLayoutEffect(() => {
    setSearch('')
    setCoverageFilter('all')
    setSort(0)
    setPage(0)
    select({})
    hover(undefined)
  }, [session])
  useLayoutEffect(() => {
    if (index < 0 && item?.id !== choice.id) select({ id: item?.id })
    else if (choice.zoom && mode !== 'coasting') select({ id: item?.id })
    if (hovered && !over) hover(undefined)
  }, [item?.id, choice.id, choice.zoom, index, mode, hovered, over])
  // Only an explicit user action or resizing during inspection follows the ID.
  // New records at the head of the registry must not turn the page.
  useLayoutEffect(() => {
    setPage(Math.floor(Math.max(0, index) / pageSize))
    hover(undefined)
  }, [search, activeFilter, sort])
  useLayoutEffect(() => {
    if (focus) setPage(Math.floor(index / pageSize))
  }, [pageSize])
  useLayoutEffect(() => {
    if (page > lastPage) setPage(lastPage)
  }, [lastPage, page])
  return {
    search,
    setSearch,
    activeFilter,
    setCoverageFilter,
    sort,
    setSort,
    setPageSize,
    currentPage,
    lastPage,
    offset,
    entries,
    filtered,
    item,
    focus,
    over,
    hover,
    neighbors,
    pick,
    step,
    exit,
    setPage,
    mode,
  }
}
export type Registry = ReturnType<typeof useRegistry>
