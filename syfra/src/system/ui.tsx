import { memo, useState, type ReactNode } from 'react'
import type { Point, Value } from './model'

const formatter = new Intl.NumberFormat('en-US', { maximumFractionDigits: 4 })
const priceFormatter = new Intl.NumberFormat('en-US', { maximumSignificantDigits: 12 })
export const fmt = (n?: Value, unit = '') =>
  n == null || !Number.isFinite(n) ? 'N/A' : formatter.format(n) + unit
export const price = (n?: Value) => (n == null ? 'N/A' : priceFormatter.format(n))
export const tone = (v: Value) => (v == null || !v ? '' : v > 0 ? 'positive' : 'negative')
export const money = (v: Value) => <span className={tone(v)}>{fmt(v)}</span>
export const stamp = (ms?: Value) => (ms ? new Date(ms).toISOString().slice(0, 23).replace('T', ' ') : 'N/A')
export const zone = Intl.DateTimeFormat().resolvedOptions().timeZone
export function Metrics({ items }: { items: [string, ReactNode, string?, string?][] }) {
  return (
    <div className="sys-kpis">
      {items.map(([label, value, hint, color]) => (
        <div key={label}>
          <small>{label}</small>
          <strong className={color}>{value}</strong>
          {hint && <div>{hint}</div>}
        </div>
      ))}
    </div>
  )
}
export function Head({ children, note }: { children: ReactNode; note?: ReactNode }) {
  return (
    <div className="sys-heading">
      <b>{children}</b>
      <span>{note}</span>
    </div>
  )
}
export function Note({ children }: { children: ReactNode }) {
  return <div className="sys-note">{children}</div>
}

export function Table<T>({
  headers,
  items,
  cells,
  select,
  selected,
  limit = 20,
  page: controlled,
  setPage: onPage,
}: {
  headers: ReactNode[]
  items: T[]
  cells: (t: T, i: number) => ReactNode[]
  select?: (t: T) => void
  selected?: (t: T) => boolean
  limit?: number
  page?: number
  setPage?: (n: number) => void
}) {
  const [local, change] = useState(0)
  const max = Math.max(0, Math.ceil(items.length / limit) - 1),
    page = Math.min(max, controlled ?? local),
    setPage = onPage ?? change
  return (
    <>
      {max > 0 && (
        <div className="sys-pages">
          <button disabled={!page} onClick={() => setPage(page - 1)}>
            ‹
          </button>
          {page + 1} / {max + 1} · {items.length}
          <button disabled={page === max} onClick={() => setPage(page + 1)}>
            ›
          </button>
        </div>
      )}
      <div className="sys-table">
        <table>
          <thead>
            <tr>
              {headers.map((h, i) => (
                <th key={i}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {items.slice(page * limit, (page + 1) * limit).map((t, i) => (
              <tr
                key={i}
                aria-selected={selected?.(t)}
                onClick={select ? () => select(t) : undefined}
                tabIndex={select ? 0 : undefined}
                onKeyDown={(e) => {
                  if (select && e.key === 'Enter') select(t)
                }}
              >
                {cells(t, page * limit + i).map((v, k) => (
                  <td key={k}>{v}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!items.length && <div className="sys-empty">No records in scope</div>}
    </>
  )
}

// Keep extrema in every pixel bucket and break paths at unknown samples.
export const Trace = memo(function Trace({
  points,
  pulse = false,
  bars = false,
  pick,
  active,
}: {
  points: Point[]
  pulse?: boolean
  bars?: boolean
  pick?: (i: number) => void
  active?: number
}) {
  if (!points.length) return <div className="sys-empty">No observations</div>
  let low = Infinity, high = -Infinity
  for (const [, v] of points)
    if (v != null) {
      low = Math.min(low, v)
      high = Math.max(high, v)
    }
  if (!Number.isFinite(low)) return <Note>N/A · missing values</Note>
  if (bars) {
    low = Math.min(0, low)
    high = Math.max(0, high)
  }
  const y = (v: number) => (high === low ? 43 : 78 - (70 * (v - low)) / (high - low))
  const width = 580 / points.length
  const step = Math.max(1, Math.ceil(points.length / 500))
  let line = '',
    move = true
  for (let i = 0; !bars && i < points.length; i += step) {
    const end = Math.min(i + step, points.length)
    let min = -1, max = -1, gap = false
    for (let j = i; j < end; j++) {
      const v = points[j][1]
      if (v == null) {
        gap = true
        continue
      }
      if (min < 0 || v < points[min][1]!) min = j
      if (max < 0 || v > points[max][1]!) max = j
    }
    // Keep extrema in time order. Never interpolate through an unknown
    // value, including gaps inside a downsampled bucket.
    if (gap) move = true
    const emit = (j: number) => {
      line += (move ? 'M' : 'L') + (10 + (j + 0.5) * width) + ',' + y(points[j][1]!)
      move = gap
    }
    if (min < 0) continue
    emit(Math.min(min, max))
    if (max !== min) emit(Math.max(min, max))
    if (end === points.length && end - 1 > Math.max(min, max) && points[end - 1][1] != null) emit(end - 1)
  }
  const last = points.at(-1)!
  return (
    <div className="sys-trace">
      <svg viewBox="0 0 600 88" preserveAspectRatio="none">
        {[8, 31, 55, 78].map((n) => (
          <path key={n} d={'M10 ' + n + 'H590'} stroke="#303c43" />
        ))}
        {bars ? (
          points.slice(0, 500).map(([t, v], i) =>
            v == null ? null : (
              <rect
                key={i}
                x={10 + (i + 0.09) * width}
                y={Math.min(y(0), y(v))}
                height={Math.max(0.8, Math.abs(y(v) - y(0)))}
                width={width * 0.82}
                fill={active === i ? 'var(--orange)' : v >= 0 ? 'var(--green)' : 'var(--red)'}
                onClick={() => pick?.(i)}
              >
                <title>
                  {stamp(t)} UTC · {fmt(v)} USDT
                </title>
              </rect>
            ),
          )
        ) : (
          <>
            <path
              d={line}
              fill="none"
              stroke="var(--cyan)"
              vectorEffect="non-scaling-stroke"
              strokeWidth="1.6"
            />
            {last[1] != null && (
              <circle
                key={last.join()}
                className={pulse ? 'sys-pulse' : ''}
                cx={590 - width / 2}
                cy={y(last[1])}
                r="3"
                fill="var(--cyan)"
              />
            )}
          </>
        )}
      </svg>
      <div>
        <span>{stamp(points[0][0]).slice(5, 16)}</span>
        <span>
          {fmt(low)} … {fmt(high)}
        </span>
        <span>{stamp(last[0]).slice(5, 16)} UTC</span>
      </div>
    </div>
  )
})
