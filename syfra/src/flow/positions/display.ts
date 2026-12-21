import type { FieldPosition } from './types'

const numbers = new Intl.NumberFormat('en-US', { maximumSignificantDigits: 10 })
const pnlAmounts = new Intl.NumberFormat('en-US', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 6,
  signDisplay: 'exceptZero',
})
const dateTime = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'UTC',
  year: 'numeric',
  month: 'short',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hourCycle: 'h23',
})

export const unavailable = 'N/A'
export const quantity = (n: number | null) => (n === null ? unavailable : numbers.format(n))
export function amount(n: number | null, unit: string) {
  return n === null ? unavailable : numbers.format(n) + ' ' + unit
}

export function signedPnl(n: number | null) {
  if (n === null) return unavailable
  // Keep the sign and significance of sub-micro-USDT amounts.
  if (n !== 0 && Math.abs(n) < 0.000001) return (n > 0 ? '+' : '') + numbers.format(n)
  return pnlAmounts.format(n)
}
export const roiLabel = (n: number | null) => n === null ? unavailable : signedPnl(n) + '%'
export const direction = (n: number | null) =>
  n === null || n === 0 ? undefined : n > 0 ? 'up' : 'down'
export const timestamp = (ms: number | null) =>
  ms === null ? unavailable : dateTime.format(ms) + ' UTC'

export function elapsed(row: FieldPosition, asOf: number | null) {
  const end = row.status === 'closed' ? row.closedAt : asOf
  return end === null || row.openedAt === null || end < row.openedAt ? null : end - row.openedAt
}

export function duration(ms: number | null) {
  if (ms === null) return unavailable
  const seconds = Math.floor(ms / 1000)
  const minutes = Math.floor(seconds / 60)
  const hours = Math.floor(minutes / 60)
  if (hours >= 24) return Math.floor(hours / 24) + 'd ' + (hours % 24) + 'h'
  if (hours) return hours + 'h ' + (minutes % 60) + 'm'
  if (minutes) return minutes + 'm ' + (seconds % 60) + 's'
  return seconds + 's'
}
