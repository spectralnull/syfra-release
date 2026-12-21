import { useLayoutEffect, useRef, useState } from 'react'
import type { CSSProperties, PointerEvent as ReactPointerEvent, ReactNode } from 'react'
import { FiCommand, FiGrid, FiRotateCcw } from 'react-icons/fi'
import type { WindowLayout } from './useWindowLayout'
import { type Rectangle, clamp, fitRectangle, floatingBounds, gap, normalize, tileGeometry } from './geometry'
import { usePointerDrag } from './usePointerDrag'
import './windows.css'

type SplitAxis = 'splitX' | 'splitY'
export type WindowFramePlacement = {
  style: CSSProperties
  dragState?: 'moving' | 'target'
  onDrag: (event: ReactPointerEvent<HTMLElement>) => void
  onResize: (event: ReactPointerEvent<HTMLElement>) => void
}

type Props<Id extends string> = {
  workspace: WindowLayout<Id>
  onLauncher: () => void
  label?: string
  children: (id: Id, placement: WindowFramePlacement) => ReactNode
}

export function WindowSurface<Id extends string>({
  workspace: ws,
  onLauncher,
  label = 'Tool windows',
  children,
}: Props<Id>) {
  const { state } = ws
  const viewport = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLDivElement>(null)
  const { lastFocusRequest } = ws
  const [size, setSize] = useState({ width: 1, height: 1 })
  const [dragged, setDragged] = useState<{ id: Id; target?: Id } | null>(null)
  const [preview, setPreview] = useState<{ id: Id; rect: Rectangle } | null>(null)
  const [splitPreview, setSplitPreview] = useState<{ axis: SplitAxis; value: number } | null>(null)
  const startDrag = usePointerDrag()
  useLayoutEffect(() => {
    const node = viewport.current
    if (!node) return
    const measure = (width: number, height: number) => {
      setSize((old) => (old.width === width && old.height === height ? old : { width, height }))
    }
    measure(node.clientWidth, node.clientHeight)
    const observer = new ResizeObserver(([entry]) => {
      measure(entry.contentRect.width, entry.contentRect.height)
    })
    observer.observe(node)
    return () => observer.disconnect()
  }, [])

  const { width, height } = size
  const visible = state.order.filter((id) => state.windows[id].open)
  const tiled = visible.filter((id) => !state.windows[id].floating)
  const splitX = splitPreview?.axis === 'splitX' ? splitPreview.value : state.splitX
  const splitY = splitPreview?.axis === 'splitY' ? splitPreview.value : state.splitY
  const layout = tileGeometry(tiled, width, height, splitX, splitY)
  // Only stacked tiles can extend the scrollable surface beyond the viewport.
  const stackHeight =
    !state.focus && layout.stacked && layout.canvasHeight > height ? layout.canvasHeight : undefined

  function bounds(id: Id): Rectangle {
    if (state.focus === id) return { x: 0, y: 0, width, height }
    if (preview?.id === id) return preview.rect
    return layout.tiles[id] ?? floatingBounds(state.windows[id].rect, width, height)
  }
  // In a narrow layout, keyboard/launcher activation also reveals the selected tile.
  const activeRect = state.active ? bounds(state.active) : null
  const activeTop = activeRect?.y
  useLayoutEffect(() => {
    if (!state.active || !viewport.current) return
    if (ws.focusRequest !== lastFocusRequest.current) {
      lastFocusRequest.current = ws.focusRequest
      const frame = canvas.current?.querySelector<HTMLElement>('[data-tool="' + state.active + '"]')
      frame?.focus({ preventScroll: true })
    }
    if (!layout.stacked || activeTop == null) return
    const node = viewport.current
    if (activeTop < node.scrollTop || activeTop >= node.scrollTop + node.clientHeight - 45) {
      node.scrollTop = activeTop
    }
  }, [state.active, state.focus, ws.focusRequest, layout.stacked, activeTop, lastFocusRequest])

  function dragWindow(id: Id, event: ReactPointerEvent<HTMLElement>, resize = false) {
    if (state.focus) return
    const startX = event.clientX
    const startY = event.clientY
    const origin = bounds(id)
    let moved = false
    const floating = state.windows[id].floating
    function targetAt(e: PointerEvent) {
      const area = canvas.current?.getBoundingClientRect()
      if (!area) return undefined
      const x = e.clientX - area.left
      const y = e.clientY - area.top
      return tiled.find((other) => {
        const rect = layout.tiles[other]!
        return (
          other !== id &&
          x >= rect.x &&
          y >= rect.y &&
          x < rect.x + rect.width &&
          y < rect.y + rect.height
        )
      })
    }
    function newRect(e: PointerEvent) {
      const dx = e.clientX - startX
      const dy = e.clientY - startY
      return fitRectangle(
        resize
          ? {
              ...origin,
              width: Math.min(width - origin.x, origin.width + dx),
              height: Math.min(height - origin.y, origin.height + dy),
            }
          : { ...origin, x: origin.x + dx, y: origin.y + dy },
        width,
        height,
      )
    }
    startDrag(
      event,
      (e) => {
        if (!moved && Math.hypot(e.clientX - startX, e.clientY - startY) < 4) return
        moved = true
        if (floating) setPreview({ id, rect: newRect(e) })
        else setDragged({ id, target: targetAt(e) })
      },
      (e, cancelled) => {
        if (moved && !cancelled) {
          if (floating) ws.setRect(id, normalize(newRect(e), width, height))
          else {
            const target = targetAt(e)
            if (target) ws.swap(id, target)
          }
        }
        setPreview(null)
        setDragged(null)
      },
    )
  }

  function divider(axis: SplitAxis) {
    const horizontalMove = axis === 'splitX'
    const value = horizontalMove ? splitX : splitY
    const label = horizontalMove ? 'Resize tiled columns' : 'Resize tiled rows'
    const length = horizontalMove ? width : height
    const style = horizontalMove
      ? { left: layout.splitWidth, top: 0, width: gap, height: tiled.length > 4 ? layout.splitHeight : height }
      : {
          left: tiled.length >= 4 ? 0 : layout.splitWidth + gap,
          top: layout.splitHeight,
          width: tiled.length >= 4 ? width : width - layout.splitWidth - gap,
          height: gap,
        }
    function pointerDown(event: ReactPointerEvent<HTMLElement>) {
      const start = horizontalMove ? event.clientX : event.clientY
      const startSize = horizontalMove ? layout.splitWidth : layout.splitHeight
      const position = (e: PointerEvent) => (horizontalMove ? e.clientX : e.clientY)
      const fraction = (e: PointerEvent) =>
        clamp((startSize + position(e) - start) / (length - gap), 0.2, 0.8)
      startDrag(
        event,
        (e) => setSplitPreview({ axis, value: fraction(e) }),
        (e, cancelled) => {
          if (!cancelled) ws.setSplit(axis, fraction(e))
          setSplitPreview(null)
        },
      )
    }
    return (
      <div
        role="separator"
        tabIndex={0}
        title={label}
        aria-label={label}
        aria-orientation={horizontalMove ? 'vertical' : 'horizontal'}
        aria-valuenow={Math.round(value * 100)}
        aria-valuemin={20}
        aria-valuemax={80}
        onPointerDown={pointerDown}
        onKeyDown={(event) => {
          if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
          const increase = horizontalMove ? 'ArrowRight' : 'ArrowDown'
          const decrease = horizontalMove ? 'ArrowLeft' : 'ArrowUp'
          if (event.key !== decrease && event.key !== increase) return
          event.preventDefault()
          ws.setSplit(axis, value + (event.key === increase ? 0.025 : -0.025))
        }}
        className={'sy-divider ' + (horizontalMove ? 'sy-divider-x' : 'sy-divider-y')}
        style={style}
      />
    )
  }

  return (
    <div className="sy-window-area" ref={viewport} aria-label={label}>
      <div className="sy-window-canvas" ref={canvas} style={{ minHeight: stackHeight }}>
        {!visible.length && (
          <div className="sy-empty-workspace">
            <FiGrid size={27} />
            <h2>Workspace is empty</h2>
            <p>Open a tool or restore the default layout.</p>
            <div>
              <button type="button" onClick={onLauncher}>
                <FiCommand /> Open launcher
              </button>
              <button type="button" onClick={ws.reset}>
                <FiRotateCcw /> Reset workspace
              </button>
            </div>
          </div>
        )}
        {visible.map((id) => {
          const rect = bounds(id)
          const zIndex =
            state.focus === id ? 20 : state.windows[id].floating ? 5 + state.zOrder.indexOf(id) : 1
          return children(id, {
            style: { left: rect.x, top: rect.y, width: rect.width, height: rect.height, zIndex },
            dragState:
              dragged?.id === id ? 'moving' : dragged?.target === id ? 'target' : undefined,
            onDrag: (event) => dragWindow(id, event),
            onResize: (event) => dragWindow(id, event, true),
          })
        })}
        {!state.focus && !layout.stacked && tiled.length > 1 && divider('splitX')}
        {!state.focus && !layout.stacked && tiled.length > 2 && divider('splitY')}
      </div>
    </div>
  )
}
