import { amount, duration, elapsed, quantity, roiLabel, signedPnl, timestamp } from './display'
import type { FieldPosition } from './types'
import { originLabel } from '../../execution/allocation'

type Status = FieldPosition['status']
type Column =
  | 'origin'
  | 'symbol'
  | 'strategyId'
  | 'side'
  | 'quantity'
  | 'entryPrice'
  | 'exitPrice'
  | 'unrealizedPnl'
  | 'roiPct'
  | 'netPnl'
  | 'currentR'
  | 'realizedR'
  | 'duration'
  | 'closedAt'

export type Sort = { column: Column; descending: boolean }
export const columns: Record<Status, readonly Column[]> = {
  open: [
    'symbol',
    'origin',
    'strategyId',
    'side',
    'quantity',
    'entryPrice',
    'unrealizedPnl',
    'roiPct',
    'currentR',
    'duration',
  ],
  closed: [
    'symbol',
    'origin',
    'strategyId',
    'side',
    'entryPrice',
    'exitPrice',
    'netPnl',
    'realizedR',
    'closedAt',
  ],
}
export const labels: Record<Column, string> = {
  origin: 'Origin',
  symbol: 'Contract',
  strategyId: 'Strategy',
  side: 'Side',
  quantity: 'Size',
  entryPrice: 'Entry',
  exitPrice: 'Exit',
  unrealizedPnl: 'Unrealized PnL',
  roiPct: 'ROI',
  netPnl: 'Net PnL',
  currentR: 'Current R',
  realizedR: 'Realized R',
  duration: 'Duration',
  closedAt: 'Closed at',
}
export const defaultSort: Record<Status, Sort> = {
  open: { column: 'symbol', descending: false },
  closed: { column: 'closedAt', descending: true },
}

export function displayCell(row: FieldPosition, column: Column, asOf: number | null): string {
  switch (column) {
    case 'origin':
      return originLabel(row.origin)
    case 'symbol':
      return row.symbol
    case 'strategyId':
      return row.strategyName ?? row.strategyId ?? (row.kind === 'exchange' ? 'Exchange net' : 'N/A')
    case 'roiPct':
      return roiLabel(row.roiPct)
    case 'side':
      return row.side.toUpperCase()
    case 'closedAt':
      return timestamp(row.closedAt)
    case 'duration':
      return duration(elapsed(row, asOf))
    case 'currentR':
    case 'realizedR':
      return amount(row[column], 'R')
    case 'unrealizedPnl':
    case 'netPnl':
      return signedPnl(row[column])
    default:
      return quantity(row[column])
  }
}

const collator = new Intl.Collator('en-US', { numeric: true, sensitivity: 'base' })
function sortValue(row: FieldPosition, key: Column, asOf: number | null) {
  if (key === 'duration') return elapsed(row, asOf)
  if (key === 'strategyId') return row.strategyName ?? row.strategyId
  return row[key]
}

export function registryRows(
  records: FieldPosition[],
  tab: Status,
  query: string,
  sort: Sort,
  asOf: number | null,
) {
  const term = query.trim().toLowerCase()
  const result = records.filter(
    (row) =>
      row.status === tab &&
      (!term ||
        originLabel(row.origin).toLowerCase().includes(term) ||
        row.symbol.toLowerCase().includes(term) ||
        row.strategyName?.toLowerCase().includes(term) ||
        row.strategyId?.toLowerCase().includes(term)),
  )
  return result.sort((left, right) => {
    const key = sort.column
    const a = sortValue(left, key, asOf)
    const b = sortValue(right, key, asOf)
    if (a === null && b !== null) return 1
    if (b === null && a !== null) return -1
    const comparison =
      typeof a === 'number' && typeof b === 'number'
        ? a - b
        : collator.compare(String(a ?? ''), String(b ?? ''))
    return (sort.descending ? -comparison : comparison) || collator.compare(left.id, right.id)
  })
}
