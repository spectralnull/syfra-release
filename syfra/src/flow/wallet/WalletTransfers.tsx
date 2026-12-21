import { absorbMs } from '../netClose'
import { timing, type ImpactEvent } from './impacts'

export type Anchor = { x: number; y: number; r: number }
export type Color = readonly [number, number, number]
export type Impact = Pick<ImpactEvent, 'id' | 'positionId' | 'pnl'> & {
  from: Anchor | null
  color: Color
  start: number
  arrive: number
  power?: number
}
const ice: Color = [112, 202, 255], gray: Color = [146, 161, 175]
export function restingColor(n: number | null | undefined): Color {
  if (n == null || !Number.isFinite(n)) return gray
  return n > 0 ? [93, 218, 175] : n < 0 ? [237, 116, 115] : ice
}
function tone(n: number | null): Color {
  return n === null ? gray : n > 0 ? [69, 255, 169] : n < 0 ? [255, 76, 86] : ice
}

/** Account-scoped, bounded visual state. A remount always starts a new generation. */
export class ImpactQueue {
  readonly active: Impact[] = []
  private seen = new Set<string>()
  private lastArrival = -Infinity

  constructor(readonly generation: symbol) {}

  clear() {
    this.active.length = 0
    this.lastArrival = -Infinity
  }

  prune(now: number) {
    while (this.active.length && this.active[0].arrive + timing.hit <= now) this.active.shift()
  }

  push(event: ImpactEvent, now: number, source: Anchor | null, visible = true, reduced = false,
    equity: number | null = null, direct = false) {
    if (!event || event.generation !== this.generation || !event.id || !event.positionId ||
        event.kind !== 'full-close' || event.confirmed !== true || event.stream !== 'live-event' ||
        !Number.isFinite(event.before) || event.before <= 0 || event.after !== 0) return 'ignored'
    const key = JSON.stringify([event.positionId, event.id])
    if (this.seen.has(key)) return 'duplicate'
    this.seen.add(key)
    if (this.seen.size > 512) this.seen.delete(this.seen.values().next().value!)
    this.prune(now)
    if (!visible || reduced || this.active.length >= 4 ||
        this.active.filter(e => e.arrive > now).length >= 2) return 'instant'
    const from = source && Number.isFinite(source.x) && Number.isFinite(source.y) &&
      Number.isFinite(source.r) && source.r > 0 ? { ...source } : null
    const duration = direct ? absorbMs : from ? timing.gather + timing.flight : 0
    const arrive = Math.max(now + duration, this.lastArrival + timing.spacing)
    this.lastArrival = arrive
    const pnl = Number.isFinite(event.pnl) ? event.pnl : null
    const power = !direct ? 1 : !pnl || !equity || equity < 0 ? .24 :
      Math.min(1, .24 + 12 * Math.abs(pnl) / equity)
    this.active.push({ power, from, start: arrive - duration, arrive, id: event.id,
      positionId: event.positionId, pnl, color: tone(pnl) })
    return from ? 'flight' : 'local'
  }

  latest(now: number) {
    for (let i = this.active.length - 1; i >= 0; i--) {
      const e = this.active[i]
      if (e.arrive <= now && now < e.arrive + timing.hit) return e
    }
    return null
  }
}
