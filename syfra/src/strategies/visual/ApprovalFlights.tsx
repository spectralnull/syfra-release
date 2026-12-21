import { useId, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { OrbitClock, type OrbitSource } from './StrategyOrb'
import type { OrbitAnchor, OrbitMotion } from './orbitModel'
import { drawDischarge, duration, envelope, hitAt, makeDischarge, pulseTime } from './discharge'
import './visual.css'

export type ApprovalFlight = { eventId: string; strategyId: string; profitFactor: number | null }
export type ApprovalFlightsProps = {
  clock?: OrbitClock
  motion?: OrbitMotion
  flights: readonly ApprovalFlight[]
  getSource: OrbitSource
  getTarget: (strategyId: string) => HTMLElement | null
  onArrive: (flight: ApprovalFlight) => void
  onImpact?: (flight: ApprovalFlight) => void
}
type Flight = {
  data: ApprovalFlight
  slot: number
  start: number
  hit: boolean
  anchor?: OrbitAnchor
  row?: HTMLElement
  bolt?: ReturnType<typeof makeDischarge>
  progress: number
}

function measure(f: Flight, { getTarget, getSource }: ApprovalFlightsProps) {
  const id = f.data.strategyId,
    row = getTarget(id)
  if (!row?.isConnected || row.dataset.strategyId !== id) return
  const box = row.getBoundingClientRect()
  if (!box.width || !box.height) return
  const y = box.top + box.height / 2
  const source = getSource(id, { x: box.left + box.width / 2, y }, f.anchor)
  if (!source) return
  const right = source.x > box.left + box.width / 2
  const x = right ? box.right - 2 : box.left + 2
  if (!row.contains(document.elementFromPoint(x, y))) return
  const panel = row.closest<HTMLElement>('.st-monitor')
  const center = panel ? y - panel.getBoundingClientRect().top : 0
  return { row, panel, center, right, source, x, y }
}

function clearRow(row?: HTMLElement) {
  if (!row) return
  delete row.dataset.landing
  row.style.removeProperty('--arrival')
  row.style.removeProperty('--travel')
}

// The registry owns the data. These four slots only consume already confirmed,
// visible arrivals. A cancellation releases its slot through the same callback.
export function ApprovalFlights(props: ApprovalFlightsProps) {
  const gradient = useId()
  const [ownClock] = useState(() => new OrbitClock())
  const clock = props.clock ?? ownClock
  const svg = useRef<SVGSVGElement>(null)
  const current = useRef(props)
  const sync = useRef<() => void>()
  useLayoutEffect(() => {
    current.current = props
  })
  useLayoutEffect(() => {
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)')
    const slots = Array.from(svg.current!.querySelectorAll<SVGGElement>('.approval-flight'))
    const live = new Map<string, Flight>()
    let last = -Infinity
    let warm: HTMLElement | null = null
    const disabled = () => document.hidden || reduced.matches || current.current.motion === 'off'
    function finish(f: Flight, notify = true) {
      if (!live.delete(f.data.eventId)) return
      const el = slots[f.slot]
      el.setAttribute('visibility', 'hidden')
      delete el.dataset.approvalFlight
      clearRow(f.row)
      if (notify) current.current.onArrive(f.data)
    }
    function cool() {
      warm?.style.removeProperty('--heat')
      warm?.style.removeProperty('--epicenter')
      warm = null
    }
    function cancel() {
      clock.cancel('transfers')
      for (const f of live.values()) finish(f)
      last = -Infinity
      cool()
    }
    function tick(now: number) {
      if (disabled()) return cancel()
      // Complete all hit tests and layout reads before touching the SVG or rows.
      const measured = Array.from(live.values(), (f) => ({ f, geo: measure(f, current.current) }))
      let heat = 0,
        epicenter = '',
        panel: HTMLElement | null = null
      for (const { f, geo } of measured) {
        const ms = now - f.start
        if (!geo || ms >= duration) {
          finish(f)
          continue
        }
        if (ms < 0) continue
        const { source, row, right, x, y } = geo
        f.anchor ??= source.anchor
        const eco = current.current.motion === 'eco'
        if (!f.bolt || (f.bolt.cols === 32) !== eco) {
          f.bolt = makeDischarge(
            f.data.eventId,
            Math.max(1, Math.hypot(x - source.x, y - source.y)),
            f.slot % 2 ? 1 : -1,
            eco,
          )
          f.progress = -1
        }
        f.progress = drawDischarge(slots[f.slot], f.bolt, source, geo, ms, f.progress)
        if (ms < hitAt) continue
        if (!f.hit) {
          f.hit = true
          current.current.onImpact?.(f.data)
        }
        if (row !== f.row) {
          clearRow(f.row)
          f.row = row
        }
        const { land, fill } = envelope(ms)
        row.dataset.landing = right ? 'right' : 'left'
        row.style.setProperty('--arrival', String(land))
        row.style.setProperty('--travel', String(fill))
        if (land > heat) {
          panel = geo.panel
          heat = land
          epicenter = (right ? '100% ' : '0% ') + geo.center + 'px'
        }
      }
      if (panel !== warm) cool()
      warm = panel
      warm?.style.setProperty('--epicenter', epicenter)
      warm?.style.setProperty('--heat', String(heat * 0.137))
      if (live.size) clock.request('transfers', tick)
    }
    sync.current = () => {
      const { flights, onArrive } = current.current
      const ids = new Set(flights.map((f) => f.eventId))
      for (const f of live.values()) if (!ids.has(f.data.eventId)) finish(f, false)
      if (!live.size) cool()
      for (const data of flights) {
        if (live.has(data.eventId)) continue
        const slot = slots.findIndex((el) => !el.dataset.approvalFlight)
        if (disabled() || slot < 0) {
          onArrive(data)
          continue
        }
        last = Math.max(performance.now(), last + pulseTime.spacing)
        slots[slot].dataset.approvalFlight = data.eventId
        live.set(data.eventId, { data, slot, start: last, hit: false, progress: -1 })
      }
      if (disabled()) cancel()
      else if (live.size) clock.request('transfers', tick)
    }
    document.addEventListener('visibilitychange', cancel)
    reduced.addEventListener('change', cancel)
    return () => {
      document.removeEventListener('visibilitychange', cancel)
      reduced.removeEventListener('change', cancel)
      sync.current = undefined
      clock.cancel('transfers')
      for (const f of live.values()) finish(f, false)
      cool()
    }
  }, [clock])
  useLayoutEffect(() => {
    sync.current?.()
  }, [props.flights, props.motion, clock])
  return createPortal(
    <svg ref={svg} aria-hidden="true" className="approval-flights">
      <defs>
        <radialGradient id={gradient}>
          <stop stopColor="#fff0cd" />
          <stop offset=".075" stopColor="#ffc7a4" stopOpacity=".89" />
          <stop offset=".24" stopColor="#ff6953" stopOpacity=".5" />
          <stop offset=".56" stopColor="#ff5547" stopOpacity=".18" />
          <stop offset="1" stopColor="#ef5847" stopOpacity="0" />
        </radialGradient>
      </defs>
      {[0, 1, 2, 3].map((i) => (
        <g key={i} className="approval-flight" visibility="hidden">
          <ellipse fill={'url(#' + gradient + ')'} rx="38" ry="32" />
          <g strokeLinejoin="round" strokeLinecap="round" fill="none">
            <path strokeWidth="16" stroke="#ff3529" opacity=".063" />
            <path strokeWidth="7" stroke="#ff3728" opacity=".18" />
            <path strokeWidth="3.4" stroke="#ff5342" opacity=".60" />
            <path strokeWidth="1.55" stroke="#ff7660" opacity=".99" />
            <path strokeWidth=".77" stroke="#ffe3c0" opacity=".98" />
            <path strokeWidth=".82" stroke="#fc715a" opacity=".84" />
          </g>
          <ellipse rx="60" ry="38" fill={'url(#' + gradient + ')'} />
        </g>
      ))}
    </svg>,
    document.body,
  )
}
