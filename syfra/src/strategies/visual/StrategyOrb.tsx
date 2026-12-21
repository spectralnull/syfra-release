import { useEffect, useMemo, useRef, useState, type MutableRefObject } from 'react'
import type { Strategy } from '../data/types'
import {
  bindStrategy,
  createOrbit,
  orbitRimPoint,
  pickCandidates,
  profiles,
  progress,
  projectNode,
  type OrbitAnchor,
  type OrbitMode,
  type OrbitMotion,
  type OrbitPoint,
  type StrategyNode,
} from './orbitModel'
import { OrbitRenderer } from './orbitPaint'
import './visual.css'

export type { OrbitMode } from './orbitModel'
export type OrbitSource = (
  strategyId: string,
  target: OrbitPoint,
  anchor?: OrbitAnchor,
) => (OrbitPoint & { anchor?: OrbitAnchor }) | null

// One frame request per workspace. Project first, then measure both endpoints
// against that same displayed frame. Both consumers sleep when idle.
export class OrbitClock {
  private frame = 0
  private pending: Partial<Record<'orbit' | 'transfers', FrameRequestCallback>> = {}
  request(layer: 'orbit' | 'transfers', paint: FrameRequestCallback) {
    this.pending[layer] = paint
    if (!this.frame) this.frame = requestAnimationFrame(this.tick)
  }
  cancel(layer: 'orbit' | 'transfers') {
    delete this.pending[layer]
    if (!this.pending.orbit && !this.pending.transfers && this.frame) {
      cancelAnimationFrame(this.frame)
      this.frame = 0
    }
  }
  private tick = (now: number) => {
    this.frame = 0
    const callbacks = this.pending
    this.pending = {}
    callbacks.orbit?.(now)
    callbacks.transfers?.(now)
  }
}

type Props = {
  campaignId?: string
  mode: OrbitMode
  sourceRef: MutableRefObject<OrbitSource | null>
  clock?: OrbitClock
  motion?: OrbitMotion
  strategies?: Strategy[]
  selected?: string
  hovered?: string
  focus?: string
  onHover?: (id?: string) => void
  onPick?: (id: string, neighbors: string[]) => void
  onExit?: () => void
  onSavingChange?: (saving: boolean) => void
}
const empty: Strategy[] = []
const clampTilt = (v: number) => Math.max(-0.66, Math.min(0.46, v))

export function StrategyOrb(props: Props) {
  const {
    campaignId = 'factory',
    sourceRef,
    mode,
    motion = 'auto',
    strategies = empty,
    selected,
    hovered,
    focus,
  } = props
  const [ownClock] = useState(() => new OrbitClock())
  const clock = props.clock ?? ownClock
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const model = useMemo(() => createOrbit(campaignId), [campaignId])
  const nodes = useMemo(
    () => strategies.map((item) => bindStrategy(model, campaignId, item)),
    [model, campaignId, strategies],
  )
  const current = useRef({ ...props, nodes })
  const update = useRef<() => void>()
  useEffect(() => {
    current.current = { ...props, nodes }
  })
  useEffect(() => {
    const canvas = canvasRef.current
    const context = canvas?.getContext('2d')
    if (!canvas || !context) return
    const renderer = new OrbitRenderer(context, model)
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)')
    const off = () => reduced.matches || current.current.motion === 'off'
    const eco = () => current.current.motion === 'eco'
    const initialMode = current.current.mode
    const state = {
      yaw: 0,
      tilt: 0,
      time: 0,
      speed: 20 / profiles[initialMode].period,
      warmth: profiles[initialMode].tint,
      reveal: initialMode === 'coasting' ? 1 : 0,
    }
    let inView = false,
      dirty = true,
      lastPaint = 0
    let active: string | undefined
    let slowFrames = 0
    let lightFrames = 0
    let points: StrategyNode[] = []
    let drag: {
      id: number
      x: number
      y: number
      yaw: number
      tilt: number
      moved: boolean
      choices: string[]
    } | null = null
    function schedule() {
      if (inView && !document.hidden && renderer.w && renderer.h) clock.request('orbit', paint)
    }
    function invalidate() {
      dirty = true
      schedule()
    }
    function paint(now: number) {
      if (!inView || document.hidden || !renderer.w || !renderer.h) return
      const { mode, selected, hovered, focus } = current.current
      const elapsed = lastPaint ? now - lastPaint : 0
      const frozen = off()
      if (!frozen) schedule()
      const interval =
        renderer.moving || drag ? (eco() ? 32 : 16) : mode === 'still' ? (eco() ? 80 : 48) : eco() ? 48 : 32
      if (!dirty && lastPaint && elapsed < interval) return
      const start = performance.now()
      dirty = false
      lastPaint = frozen ? 0 : now
      points = current.current.nodes
      if (frozen) {
        state.speed = 20 / profiles[mode].period
        state.warmth = profiles[mode].tint
        state.reveal = mode === 'coasting' ? 1 : 0
        renderer.changeFocus(now, true)
      } else progress(state, Math.max(0, elapsed) / 1000, mode)
      const chosen = points.find((p) => p.id === selected)
      const pinned = mode === 'coasting' && chosen?.id === focus ? chosen : undefined
      if (active !== pinned?.id) {
        active = pinned?.id
        renderer.changeFocus(now, frozen)
      }
      const over = points.find((p) => p.id === hovered)
      renderer.paint(state, points, chosen, over, pinned, frozen ? 0 : now, eco(), renderer.w <= 560)
      if (pinned) {
        const lens = canvas!.parentElement?.querySelector<HTMLElement>('.st-lens')
        const opacity = String(renderer.hudMix)
        if (lens && lens.style.opacity !== opacity) lens.style.opacity = opacity
      } else if (over) {
        const tip = canvas!.parentElement?.querySelector<HTMLElement>('.st-orbit-tip')
        const x = Math.max(6, Math.min(renderer.w - 242, over.x + 15))
        const y = Math.max(6, Math.min(renderer.h - 64, over.y > 84 ? over.y - 68 : over.y + 18))
        if (tip) tip.style.transform = 'translate(' + x + 'px,' + y + 'px)'
      }
      if (frozen || !current.current.onSavingChange) return
      const cost = performance.now() - start
      // Require sustained headroom before restoring full resolution and effects.
      if (eco()) {
        slowFrames = 0
        lightFrames = cost < 4 ? lightFrames + 1 : 0
        if (lightFrames === 30) current.current.onSavingChange(false)
      } else {
        lightFrames = 0
        slowFrames = cost > 6 ? slowFrames + 1 : Math.max(0, slowFrames - 1)
        if (slowFrames === 6) current.current.onSavingChange(true)
      }
    }
    function visibility() {
      clock.cancel('orbit')
      lastPaint = 0
      slowFrames = lightFrames = 0
      if (document.hidden || !inView) {
        if (drag && canvas!.hasPointerCapture(drag.id)) canvas!.releasePointerCapture(drag.id)
        drag = null
        canvas!.classList.remove('is-orbit-dragging')
        current.current.onHover?.()
      }
      invalidate()
    }
    const resize = new ResizeObserver(([entry]) => {
      renderer.resize(entry.contentRect.width, entry.contentRect.height)
      invalidate()
    })
    resize.observe(canvas)
    const intersection = new IntersectionObserver(([entry]) => {
      inView = entry.isIntersecting
      visibility()
    })
    intersection.observe(canvas)
    function candidates(event: PointerEvent) {
      if (current.current.mode !== 'coasting' || !renderer.v || state.reveal < 0.12) return []
      const rect = canvas!.getBoundingClientRect()
      return pickCandidates(
        points,
        event.clientX - rect.left,
        event.clientY - rect.top,
        event.pointerType === 'touch' ? 22 : 13,
      )
    }
    function down(event: PointerEvent) {
      if (drag || event.button !== 0) return
      drag = {
        id: event.pointerId,
        x: event.clientX,
        y: event.clientY,
        yaw: state.yaw,
        tilt: state.tilt,
        moved: false,
        choices: candidates(event).map((p) => p.id),
      }
      canvas!.setPointerCapture(event.pointerId)
      canvas!.classList.add('is-orbit-dragging')
      current.current.onHover?.()
    }
    function move(event: PointerEvent) {
      if (!drag) {
        if (event.pointerType !== 'touch' && !active) current.current.onHover?.(candidates(event)[0]?.id)
        return
      }
      if (event.pointerId !== drag.id) return
      const dx = event.clientX - drag.x,
        dy = event.clientY - drag.y
      if (Math.hypot(dx, dy) > 4) drag.moved = true
      if (!drag.moved) return
      state.yaw = drag.yaw + dx * 0.008
      state.tilt = clampTilt(drag.tilt + dy * 0.005)
      invalidate()
    }
    function release(event: PointerEvent) {
      if (!drag || event.pointerId !== drag.id) return
      const press = drag
      drag = null
      canvas!.classList.remove('is-orbit-dragging')
      if (canvas!.hasPointerCapture(event.pointerId)) canvas!.releasePointerCapture(event.pointerId)
      if (
        event.type !== 'pointerup' ||
        press.moved ||
        Math.hypot(event.clientX - press.x, event.clientY - press.y) > 4
      )
        return
      if (press.choices.length) current.current.onPick?.(press.choices[0], press.choices)
      else if (active) current.current.onExit?.()
    }
    function keyDown(e: KeyboardEvent) {
      if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return
      const { mode, selected, onPick } = current.current
      if (mode === 'coasting' && onPick && points.length) {
        if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') return
        if (e.key === 'Enter' && selected) {
          e.preventDefault()
          onPick(selected, [])
          return
        }
      }
      switch (e.key) {
        case 'ArrowLeft':
          state.yaw -= 0.15
          break
        case 'ArrowRight':
          state.yaw += 0.15
          break
        case 'ArrowUp':
          state.tilt = clampTilt(state.tilt - 0.1)
          break
        case 'ArrowDown':
          state.tilt = clampTilt(state.tilt + 0.1)
          break
        case 'Home':
          state.yaw = state.tilt = 0
          current.current.onExit?.()
          break
        default:
          return
      }
      e.preventDefault()
      invalidate()
    }
    const listeners = new AbortController()
    const options = { signal: listeners.signal }
    canvas.addEventListener('pointerdown', down, options)
    canvas.addEventListener('pointermove', move, options)
    canvas.addEventListener('pointerleave', () => current.current.onHover?.(), options)
    canvas.addEventListener('pointerup', release, options)
    canvas.addEventListener('pointercancel', release, options)
    canvas.addEventListener('lostpointercapture', release, options)
    canvas.addEventListener('keydown', keyDown, options)
    document.addEventListener('visibilitychange', visibility, options)
    reduced.addEventListener('change', visibility, options)
    sourceRef.current = (id, target, anchor) => {
      const v = renderer.v
      if (!v || !inView || document.hidden || off()) return null
      const rect = canvas.getBoundingClientRect()
      if (!rect.width || !rect.height) return null
      const sx = rect.width / v.width,
        sy = rect.height / v.height
      const p = anchor
        ? projectNode({ ...anchor, anchor, x: 0, y: 0, z: 0 }, v)
        : orbitRimPoint(model, v, id, { x: (target.x - rect.left) / sx, y: (target.y - rect.top) / sy })
      if (!p || p.x < 0 || p.x >= v.width || p.y < 0 || p.y >= v.height) return null
      const x = rect.left + p.x * sx,
        y = rect.top + p.y * sy
      if (document.elementFromPoint(x, y) !== canvas) return null
      return { x, y, anchor: p.anchor }
    }
    update.current = invalidate
    return () => {
      listeners.abort()
      resize.disconnect()
      intersection.disconnect()
      clock.cancel('orbit')
      sourceRef.current = null
      update.current = undefined
      if (drag && canvas.hasPointerCapture(drag.id)) canvas.releasePointerCapture(drag.id)
      canvas.classList.remove('is-orbit-dragging')
    }
  }, [model, sourceRef, clock])
  useEffect(() => {
    update.current?.()
  }, [nodes, mode, motion, selected, hovered, focus, clock, sourceRef])
  return (
    <canvas
      className="strategy-orb"
      ref={canvasRef}
      data-orbit-mode={mode}
      data-motion={motion}
      data-points={mode === 'coasting' ? nodes.length : 0}
      data-hover={hovered}
      data-selection={focus}
      tabIndex={0}
      role="img"
      aria-label={
        props.campaignId ? 'Orbit of all strategies in campaign ' + campaignId : 'Factory strategy orbit'
      }
      aria-keyshortcuts={
        mode === 'coasting' && nodes.length
          ? 'ArrowLeft ArrowRight ArrowUp ArrowDown Home Enter Escape'
          : 'ArrowLeft ArrowRight ArrowUp ArrowDown Home'
      }
    />
  )
}
