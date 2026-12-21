export type Row = Record<string, unknown>

export function object(value: unknown): Row {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? (value as Row) : {}
}

export function rows(value: unknown): Row[] {
  return Array.isArray(value)
    ? value.filter((row) => row && typeof row === 'object' && !Array.isArray(row))
    : []
}

export function label(value: unknown): string | null {
  return typeof value === 'string' && value.trim().length > 0 ? value.trim() : null
}

/** Use the Factory variant's label while preserving the full strategy ID for matching. */
export function strategyName(id: string, symbol: string): string {
  const prefix = id.split(':', 1)[0]
  const variant = id.includes(':') && (prefix === symbol || prefix === symbol.replaceAll('-', ''))
    ? id.slice(prefix.length + 1)
    : id
  return variant.replaceAll('_', ' ')
}

export function metric(value: unknown): number | null {
  if (typeof value !== 'number' && !label(value)) return null
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}

export function timestamp(value: unknown): string | null {
  if (typeof value === 'number') {
    const date = new Date(value)
    return Number.isFinite(date.getTime()) ? date.toISOString() : null
  }
  const time = label(value)
  return time && Number.isFinite(Date.parse(time)) ? time : null
}

export function zoneName(value: string): string {
  return value === 'pivot_proxy' ? 'Price pivots' : value.replaceAll('_', ' ')
}
