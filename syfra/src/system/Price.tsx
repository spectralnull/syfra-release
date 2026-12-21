import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { bars, read } from './data'
import { frames, type Candle, type Fill, type Source, type Trade } from './model'
import { fmt, Note, price, stamp, Table } from './ui'

type Mark = { x: number; y: number; fills: Fill[] }
type View = { start: number; end: number; step: number }
type Page = { source?: string; key: string; start: number; end: number; bars: Candle[]; events: Fill[]; issue: boolean }
const empty: Candle[] = []
const labels = { open: 'IN', add: '+', reduce: 'P', close: 'OUT' }
const palette = ['#79cbd3', '#efb779', '#baa6ee', '#91b5ef', '#e5a4c6', '#dfd885']
export function lineColor(index: number) {
  return palette[index % palette.length]
}

export interface Annotation {
  time: number
  label: string
  shadow: boolean
}
export function paint(
  canvas: HTMLCanvasElement,
  view: View,
  data: Candle[],
  events: Fill[],
  lots: Map<string, Trade>,
  colors: Map<string, string>,
  selected: string,
  notes: Annotation[] = [],
) {
  const { start, end, step } = view
  const width = canvas.clientWidth,
    height = canvas.clientHeight,
    ratio = Math.min(devicePixelRatio, 2)
  const ctx = canvas.getContext('2d')!
  if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
    canvas.width = Math.round(width * ratio)
    canvas.height = Math.round(height * ratio)
  }
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0)
  ctx.clearRect(0, 0, width, height)
  const plot = Math.max(10, width - 86),
    spacing = (plot * step) / (end - start)
  const x = (t: number) => 8 + ((Math.floor(t / step) * step - start) / step + 0.5) * spacing
  const visible = data.filter((b) => b[0] >= start && b[0] < end)
  const fills = events.filter((e) => e.time >= start && e.time < end && lots.has(e.trade))
  let low = Infinity,
    high = -Infinity
  for (const b of visible) {
    low = Math.min(low, b[3])
    high = Math.max(high, b[2])
  }
  for (const e of fills) {
    low = Math.min(low, e.price)
    high = Math.max(high, e.price)
  }
  const trade = lots.get(selected)
  const goal = Number(trade?.roi?.targetPrice)
  const visibleGoal = trade && trade.opened < end && (trade.closed ?? end) >= start && goal > 0 && Number.isFinite(goal)
  if (visibleGoal) {
    low = Math.min(low, goal)
    high = Math.max(high, goal)
  }
  const y = (p: number) => (high === low ? height / 2 : 26 + ((height - 64) * (high - p)) / (high - low))
  ctx.font = '10px "Fira Code", monospace'
  ctx.fillStyle = '#99aab7'
  ctx.fillText(stamp(start).slice(0, 16), 8, height - 5)
  ctx.fillText(stamp(end).slice(5, 16) + ' UTC', Math.max(120, width - 106), height - 5)
  let prior = -80
  for (const n of notes) {
    if (n.time < start || n.time >= end) continue
    const px = x(n.time)
    ctx.fillStyle = n.shadow ? '#baa6ee' : '#efb779'
    ctx.fillRect(px, 17, 1, height - 39)
    if (px > prior + 60) {
      ctx.fillText(n.label, px + 2, 12, 65)
      prior = px
    }
  }
  if (!Number.isFinite(low)) return []
  for (let i = 0; i < 5; i++) {
    const level = high - ((high - low) * i) / 4
    ctx.fillStyle = '#303c43'
    ctx.fillRect(8, y(level), plot, 1)
    ctx.fillStyle = '#99aab7'
    ctx.fillText(price(level), plot + 13, y(level) + 3, 70)
    if (low === high) break
  }
  const w = Math.max(1, spacing * 0.68)
  for (const [t, o, h, l, c] of visible) {
    const px = x(t)
    ctx.fillStyle = c >= o ? '#87c0c7' : '#8792ae'
    ctx.fillRect(px - 0.5, y(h), 1, Math.max(1, y(l) - y(h)))
    ctx.fillRect(px - w / 2, y(Math.max(o, c)), w, Math.max(1, Math.abs(y(c) - y(o))))
  }
  if (visibleGoal && trade) {
    const left = Math.max(8, x(trade.opened))
    const right = Math.min(plot + 8, Math.max(left + 5, x(trade.closed ?? end)))
    ctx.save()
    ctx.strokeStyle = ctx.fillStyle = '#78dbba'
    ctx.setLineDash([4, 3])
    ctx.beginPath()
    ctx.moveTo(left, y(goal))
    ctx.lineTo(right, y(goal))
    ctx.stroke()
    ctx.fillText('TP ' + price(goal), Math.max(8, Math.min(left, plot - 100)), y(goal) - 4)
    ctx.restore()
  }
  const marked = fills.filter((e) => e.trade === selected)
  const entries = marked.filter((e) => e.kind === 'open' || e.kind === 'add')
  ctx.strokeStyle = '#f1b47a'
  ctx.setLineDash([4, 3])
  ctx.beginPath()
  for (const exit of marked.filter((e) => e.kind === 'reduce' || e.kind === 'close')) {
    for (const entry of entries)
      if (entry.time <= exit.time) {
        ctx.moveTo(x(entry.time), y(entry.price))
        ctx.lineTo(x(exit.time), y(exit.price))
      }
  }
  ctx.stroke()
  ctx.setLineDash([])
  const groups = new Map<string, Mark>()
  for (const f of fills) {
    const px = x(f.time),
      py = y(f.price)
    const key = Math.floor(px / 32) + '/' + Math.floor(py / 20)
    const g = groups.get(key)
    if (g) g.fills.push(f)
    else groups.set(key, { x: px, y: py, fills: [f] })
  }
  const marks = [...groups.values()]
  for (const mark of marks) {
    const cluster = mark.fills
    const index = cluster.findIndex((e) => e.trade === selected)
    // Use the same representative for the glyph, hit test and tooltip.
    if (index > 0) {
      cluster.unshift(...cluster.splice(index, 1))
      mark.x = x(cluster[0].time)
      mark.y = y(cluster[0].price)
    }
    const { x: px, y: py } = mark
    const f = cluster[0]
    const t = lots.get(f.trade)!
    const long = t.side === 'long'
    ctx.fillStyle = colors.get(t.id) ?? '#cad3dc'
    ctx.strokeStyle = t.id === selected ? '#fff' : '#101419'
    ctx.beginPath()
    if (f.kind === 'open') {
      const d = long ? 1 : -1
      ctx.moveTo(px, py - 6 * d)
      ctx.lineTo(px - 6, py + 5 * d)
      ctx.lineTo(px + 6, py + 5 * d)
    } else if (f.kind === 'close') ctx.rect(px - 5, py - 5, 10, 10)
    else if (f.kind === 'add') ctx.arc(px, py, 5, 0, Math.PI * 2)
    else {
      ctx.moveTo(px, py - 6)
      ctx.lineTo(px - 6, py)
      ctx.lineTo(px, py + 6)
      ctx.lineTo(px + 6, py)
    }
    ctx.closePath()
    ctx.fill()
    ctx.stroke()
    ctx.fillText(
      cluster.length > 1 ? '×' + cluster.length : f.kind === 'open' ? (long ? 'L' : 'S') : labels[f.kind],
      px - 4,
      py - 9,
    )
  }
  return marks
}

function usePage(s: Source, symbol: string, view: View, version: string, active: boolean) {
  const { start, end, step } = view
  const [page, set] = useState<Page>()
  const [error, fail] = useState(false)
  const [attempt, retry] = useState(0)
  const latest = useRef(s)
  latest.current = s
  const key = JSON.stringify([symbol, step, version])
  const last = Math.floor(s.at / step) * step
  const valid = page?.key === key
  const covered = valid && page.start <= start && page.end >= end
  const [refreshing, refresh] = useState(false)
  useEffect(() => {
    if (!active) {
      refresh(true)
      return
    }
    if (!covered || (!error && !page?.issue)) return
    const timeout = window.setTimeout(() => {
      retry((n) => n + 1)
      refresh(true)
    }, 15000)
    return () => window.clearTimeout(timeout)
  }, [active, covered, error, page])
  useEffect(() => {
    if (!active || (covered && !refreshing)) return
    const controller = new AbortController()
    const margin = Math.ceil(((end - start) / step) * 0.15) * step
    const since = Math.max(0, start - margin),
      until = Math.min(last + step, end + margin)
    const signal = controller.signal
    const timer = window.setTimeout(
      async () => {
        const source = latest.current
        const fills = async () => {
          const all: Fill[] = []
          for (;;) {
            const batch = await read<{ events: Fill[]; more: boolean }>(
              source,
              { view: 'events', symbol, version, since, end: until, offset: all.length },
              signal,
            )
            all.push(...batch.events)
            if (!batch.more || !batch.events.length) return all
          }
        }
        const [series, events] = await Promise.all([
          bars(source, symbol, step / 60000, since, until, signal).catch(() => ({
            bars: empty,
            issue: true,
          })),
          fills().catch(() => null),
        ])
        if (signal.aborted) return
        refresh(false)
        fail(events === null)
        set({ key, source: "source" in series ? series.source : undefined, start: since, end: until, bars: series.bars, events: events ?? [], issue: series.issue })
      },
      valid ? 85 : 0,
    )
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [key, active, start, end, step, last, covered, version, symbol, valid, attempt, refreshing])
  return { page: valid ? page : undefined, error, pending: !covered }
}

export function Price({
  source,
  symbol,
  version,
  minutes,
  setMinutes,
  trades,
  colors,
  notes,
  selected,
  choose,
  center,
  active,
}: {
  source: Source
  symbol: string
  version: string
  minutes: number
  setMinutes: (n: number) => void
  trades: Trade[]
  colors: Map<string, string>
  notes: Annotation[]
  selected: string
  choose: (t: Trade) => void
  center: { time: number } | null
  active: boolean
}) {
  const [count, zoom] = useState(100),
    [anchor, pan] = useState<number | null>(null)
  const [inspected, inspect] = useState<Fill[]>([])
  const step = minutes * 60000,
    last = (Math.floor(source.at / step) + 1) * step
  const first = Math.floor(source.since / step) * step
  const duration = Math.min(count * step, last - first)
  const end =
    anchor == null
      ? last
      : Math.min(
          last,
          Math.max(
            first + duration,
            Math.floor(anchor / step) * step + Math.ceil(duration / step / 2) * step,
          ),
        )
  const start = end - duration
  const view = useMemo(() => ({ start, end, step }), [start, end, step])
  const lots = useMemo(() => new Map(trades.map((t) => [t.id, t])), [trades])
  const { page, error, pending } = usePage(source, symbol, view, version, active)
  const canvas = useRef<HTMLCanvasElement>(null),
    hint = useRef<HTMLDivElement>(null)
  const marks = useRef<Mark[]>([]),
    drag = useRef<{ x: number; center: number } | null>(null)
  useLayoutEffect(() => {
    pan(center?.time ?? null)
    inspect([])
  }, [center, symbol])
  useLayoutEffect(() => {
    if (!active || !canvas.current) return
    const node = canvas.current
    if (hint.current) hint.current.textContent = ''
    const draw = () => {
      marks.current = paint(
        node,
        view,
        page?.bars ?? empty,
        page?.events ?? [],
        lots,
        colors,
        selected,
        notes,
      )
    }
    const observer = new ResizeObserver(draw)
    observer.observe(node)
    return () => observer.disconnect()
  }, [page, view, lots, colors, selected, active, notes])
  const changeZoom = (factor: number) => zoom((c) => Math.min(700, Math.max(8, Math.round(c * factor))))
  useEffect(() => {
    const canvasNode = canvas.current
    if (!canvasNode || !active) return
    const wheel = (e: WheelEvent) => {
      e.preventDefault()
      changeZoom(e.deltaY > 0 ? 1.2 : 0.8)
    }
    canvasNode.addEventListener('wheel', wheel, { passive: false })
    return () => canvasNode.removeEventListener('wheel', wheel)
  }, [active])
  const move = (delta: number) => pan((start + end) / 2 + delta * duration)
  const shown = page?.bars.filter((b) => b[0] >= start && b[0] < end) ?? empty
  const expected = Math.floor((Math.min(end, source.at) - start) / step)
  const details = useMemo(() => {
    const ids = new Set(inspected)
    return (
      page?.events.filter((f) => ids.has(f) && lots.has(f.trade) && f.time >= start && f.time < end) ?? []
    )
  }, [page, lots, inspected, start, end])
  return (
    <>
      <div className="sys-tools">
        <select
          aria-label="Candle timeframe"
          value={minutes}
          onChange={(e) => setMinutes(Number(e.target.value))}
        >
          {Object.entries(frames).map(([k, v]) => (
            <option value={k} key={k}>
              {v}
            </option>
          ))}
        </select>
        <button onClick={() => move(-0.7)} disabled={start <= first}>
          ←
        </button>
        <button onClick={() => changeZoom(0.7)}>+</button>
        <button onClick={() => changeZoom(1.4)}>−</button>
        <button onClick={() => move(0.7)} disabled={end >= last}>
          →
        </button>
        <button onClick={() => pan(null)}>LATEST</button>
        <span>
          {!pending && page?.source && page.source + ' · '}{pending ? 'Loading…' : shown.length + ' / ' + expected + ' closed bars'} · ▲ L ▼ S ● add ◆ partial
          ■ exit
        </span>
      </div>
      <div className="sys-price">
        <canvas
          ref={canvas}
          aria-label={symbol + ' OHLC and confirmed fills'}
          onPointerDown={(e) => {
            drag.current = { x: e.clientX, center: (start + end) / 2 }
            e.currentTarget.setPointerCapture(e.pointerId)
          }}
          onPointerMove={(e) => {
            const { offsetX: x, offsetY: y } = e.nativeEvent
            if (drag.current && e.buttons) {
              pan(
                drag.current.center -
                  ((e.clientX - drag.current.x) * duration) / Math.max(1, e.currentTarget.clientWidth - 86),
              )
              return
            }
            const bar = shown.find(
              (b) =>
                b[0] ===
                start + Math.floor((((x - 8) / (e.currentTarget.clientWidth - 86)) * duration) / step) * step,
            )
            const marker = nearby(marks.current, x, y)[0]
            hint.current!.textContent = marker
              ? marker.fills.length + ' fills · ' + price(marker.fills[0].price) + ' · click to inspect'
              : bar
                ? stamp(bar[0]).slice(0, 16) +
                  ' UTC · O H L C ' +
                  bar
                    .slice(1)
                    .map((v) => price(v))
                    .join('  ')
                : ''
          }}
          onPointerLeave={() => {
            if (hint.current) hint.current.textContent = ''
          }}
          onPointerCancel={() => {
            drag.current = null
          }}
          onPointerUp={(e) => {
            const click = drag.current && Math.abs(e.clientX - drag.current.x) < 4
            drag.current = null
            if (!click) return
            const { offsetX: x, offsetY: y } = e.nativeEvent
            const cluster = nearby(marks.current, x, y).flatMap((m) => m.fills).filter((f) => lots.has(f.trade))
            inspect(cluster)
            if (cluster.length) choose(lots.get(cluster[0].trade)!)
          }}
        />
        <div ref={hint} key={start + '-' + end + '-' + version} />
      </div>
      {!pending && (error || page?.issue || shown.length < expected) && (
        <Note>
          {error ? 'Fill page unavailable. ' : ''}
          {page?.issue || shown.length < expected ? 'Candle coverage incomplete. ' : ''}Trades remain
          available below.
        </Note>
      )}
      {!!details.length && (
        <Table
          items={details}
          headers={['Exact UTC', 'Fill ID', 'Strategy', 'Event', 'Price', 'Qty', 'Fee', 'PnL*']}
          select={(f) => choose(lots.get(f.trade)!)}
          selected={(f) => selected === f.trade}
          cells={(f) => [
            stamp(f.time),
            f.id,
            lots.get(f.trade)?.strategy,
            f.kind,
            price(f.price),
            price(f.qty),
            fmt(f.fee),
            fmt(f.pnl),
          ]}
        />
      )}
      {!!details.length && <div>* {source.live ? 'Venue gross' : 'Paper cash after fee'} · USDT</div>}
    </>
  )
}

function nearby(marks: Mark[], x: number, y: number) {
  const distance = (m: Mark) => (m.x - x) ** 2 + (m.y - y) ** 2
  return marks.filter((m) => distance(m) < 14 ** 2).sort((a, b) => distance(a) - distance(b))
}
