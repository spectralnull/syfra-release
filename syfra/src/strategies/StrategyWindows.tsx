import {
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent,
  type ReactNode,
} from 'react'
import {
  FiActivity,
  FiGrid,
  FiLayers,
  FiMaximize,
  FiMinimize,
  FiCopy,
  FiTerminal,
  FiSliders,
  FiX,
} from 'react-icons/fi'
import { clamp, fitRectangle, floatingBounds, normalize } from '../workspace/geometry'
import { usePointerDrag } from '../workspace/usePointerDrag'
import { panelIds, type StrategyLayout, type StrategyPanel } from './strategyLayout'

import { tileGrid, registryGrid } from './tileGrid'

const names = {
  factory: 'Factory',
  monitor: 'Monitor',
  actions: 'Actions',
  setup: 'Setup',
}
const captions = {
  factory: 'strategy testing',
  monitor: 'approved strategies',
  actions: 'campaign',
  setup: 'selected strategy',
}
const icons = {
  factory: FiLayers,
  monitor: FiActivity,
  actions: FiTerminal,
  setup: FiSliders,
}
type Props = { layout: StrategyLayout; children: Record<StrategyPanel, ReactNode> }

export function StrategyWindows({ layout, children }: Props) {
  const host = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLDivElement>(null)
  const { lastReveal } = layout
  const [size, setSize] = useState({ width: 1, height: 1 })
  const drag = usePointerDrag()
  useLayoutEffect(() => {
    const node = host.current
    if (!node) return
    const measure = (width: number, height: number) =>
      setSize((old) => (old.width === width && old.height === height ? old : { width, height }))
    measure(node.clientWidth, node.clientHeight)
    const observer = new ResizeObserver(([entry]) =>
      measure(entry.contentRect.width, entry.contentRect.height),
    )
    observer.observe(node)
    return () => observer.disconnect()
  }, [])
  useLayoutEffect(() => {
    if (layout.reveal === lastReveal.current || !host.current) return
    const selected = host.current.querySelector<HTMLElement>(
      '[data-strategy-window="' + layout.active + '"]',
    )
    if (selected) {
      selected.focus({ preventScroll: true })
      selected.scrollIntoView({ block: 'nearest', inline: 'nearest' })
      lastReveal.current = layout.reveal
    }
  }, [layout.active, layout.reveal, lastReveal])
  const { state } = layout
  const narrow = size.width < 735
  const order = narrow
    ? [state.order[2], state.order[0], state.order[1], ...state.order.slice(3)]
    : state.order
  const tiled = state.focus
    ? [state.focus]
    : order.filter((id) => layout.visible[id] && !state.panels[id].floating)
  const stacked = narrow && tiled.length > 1
  const paired = stacked ? null : registryGrid(tiled, order, state.split, state.rowSplit)
  const splitView =
    !stacked && (paired ? paired.twoColumns : tiled.filter((id) => id !== 'actions').length > 1)
  const screenStyle = paired?.style ?? tileGrid(tiled, stacked, state.split)

  function move(event: PointerEvent<HTMLElement>, id: StrategyPanel, resize = false) {
    if (state.focus || !canvas.current) return
    const panel = state.panels[id]
    const x = event.clientX,
      y = event.clientY
    if (!panel.floating) {
      if (tiled.length < 2) return
      const frame = event.currentTarget.closest<HTMLElement>('.strategy-frame')!
      drag(
        event,
        (e) => {
          if (Math.hypot(e.clientX - x, e.clientY - y) > 6) frame.classList.add('moving')
        },
        (e, cancelled) => {
          frame.classList.remove('moving')
          if (cancelled || Math.hypot(e.clientX - x, e.clientY - y) < 6) return
          const target = document
            .elementFromPoint(e.clientX, e.clientY)
            ?.closest<HTMLElement>('[data-strategy-window]')
          if (!target || !canvas.current?.contains(target)) return
          const other = tiled.find((panel) => panel === target.dataset.strategyWindow)
          if (other && other !== id) layout.swap(id, other)
        },
      )
      return
    }
    const node = event.currentTarget.closest<HTMLElement>('.strategy-frame')!
    const start = floatingBounds(panel.rect, size.width, size.height)
    const getRect = (e: globalThis.PointerEvent) => {
      const dx = e.clientX - x,
        dy = e.clientY - y
      return fitRectangle(
        resize
          ? {
              ...start,
              width: Math.min(size.width - start.x, start.width + dx),
              height: Math.min(size.height - start.y, start.height + dy),
            }
          : { ...start, x: start.x + dx, y: start.y + dy },
        size.width,
        size.height,
      )
    }
    drag(
      event,
      (e) => {
        const rect = getRect(e)
        Object.assign(node.style, {
          left: rect.x + 'px',
          top: rect.y + 'px',
          width: rect.width + 'px',
          height: rect.height + 'px',
        })
      },
      (e, cancelled) => {
        if (cancelled)
          Object.assign(node.style, {
            left: start.x + 'px',
            top: start.y + 'px',
            width: start.width + 'px',
            height: start.height + 'px',
          })
        else layout.setRect(id, normalize(getRect(e), size.width, size.height))
      },
    )
  }

  function resizeSplit(e: PointerEvent<HTMLElement>, rows = false) {
    const node = canvas.current
    if (!node) return
    const origin = node.getBoundingClientRect()
    const fraction = (event: globalThis.PointerEvent) =>
      rows
        ? clamp((event.clientY - origin.top) / origin.height, 0.3, 0.7)
        : clamp((event.clientX - origin.left - 6) / (origin.width - 12), 0.3, 0.7)
    drag(
      e,
      (event) => {
        const ratio = fraction(event)
        if (rows)
          node.style.gridTemplateRows = registryGrid(
            tiled,
            order,
            state.split,
            ratio,
          )!.style.gridTemplateRows
        else
          node.style.gridTemplateColumns =
            'minmax(0,' + ratio + 'fr) 12px minmax(0,' + (1 - ratio) + 'fr)'
      },
      (event, cancelled) => {
        if (cancelled) {
          node.style.gridTemplateRows = String(screenStyle.gridTemplateRows)
          node.style.gridTemplateColumns = String(screenStyle.gridTemplateColumns)
        } else if (rows) layout.setRowSplit(fraction(event))
        else layout.setSplit(fraction(event))
      },
    )
  }

  return (
    <div className="strategy-screen" ref={host}>
      <div className="strategy-grid" ref={canvas} style={screenStyle} data-stacked={stacked}>
        {order.map((id) => {
          if (!layout.visible[id]) return null
          const focused = state.focus === id
          const floating = !focused && state.panels[id].floating
          const rect = floatingBounds(state.panels[id].rect, size.width, size.height)
          const style: CSSProperties = floating
            ? {
                position: 'absolute',
                left: rect.x,
                top: rect.y,
                width: rect.width,
                height: rect.height,
                zIndex: layout.active === id ? 4 : 3,
              }
            : { gridArea: id }
          const Icon = icons[id]
          return (
            <section
              key={id}
              data-strategy-window={id}
              data-compact={id === 'actions' && !floating && tiled.length > 1}
              tabIndex={-1}
              aria-label={names[id] + ' window'}
              hidden={!!state.focus && !focused}
              className={
                'sy-window strategy-frame' +
                (layout.active === id ? ' sy-active' : '') +
                (floating ? ' sy-floating' : '')
              }
              style={style}
              onFocusCapture={() => layout.activate(id)}
              onPointerDownCapture={() => layout.activate(id)}
            >
              <header
                className="sy-window-chrome"
                onDoubleClick={(e) => {
                  if (!(e.target as Element).closest('button')) layout.toggleFocus(id)
                }}
                onPointerDown={(e) => {
                  if (e.button !== 0 || (e.target as Element).closest('button')) return
                  e.currentTarget
                    .closest<HTMLElement>('[data-strategy-window]')
                    ?.focus({ preventScroll: true })
                  move(e, id)
                }}
              >
                <span className={'sy-tool-icon sy-icon-' + id}>
                  <Icon size={15} />
                </span>
                <h2>{names[id]}</h2>
                <span className="sy-window-symbol">:: {captions[id]}</span>
                <span className="sy-window-spacer" />
                <div className="sy-tool-actions">
                  <button
                    type="button"
                    title={(floating ? 'Dock ' : 'Float ') + names[id]}
                    aria-label={(floating ? 'Dock ' : 'Float ') + names[id]}
                    onClick={() => layout.toggleFloating(id)}
                  >
                    {floating ? <FiGrid /> : <FiCopy />}
                  </button>
                  <button
                    type="button"
                    title={(focused ? 'Restore ' : 'Focus ') + names[id]}
                    aria-label={(focused ? 'Restore ' : 'Focus ') + names[id]}
                    onClick={() => layout.toggleFocus(id)}
                  >
                    {focused ? <FiMinimize /> : <FiMaximize />}
                  </button>
                  <button
                    type="button"
                    title={'Close ' + names[id]}
                    aria-label={'Close ' + names[id]}
                    onClick={() => layout.close(id)}
                  >
                    <FiX />
                  </button>
                </div>
              </header>
              <div className="strategy-window-body">{children[id]}</div>
              {floating && (
                <div
                  className="sy-resize-handle strategy-resize"
                  title={'Resize ' + names[id]}
                  onPointerDown={(e) => move(e, id, true)}
                >
                  ◢
                </div>
              )}
            </section>
          )
        })}
        {splitView && (
          <div
            className="strategy-divider"
            role="separator"
            aria-label="Resize strategy terminals"
            aria-orientation="vertical"
            tabIndex={0}
            aria-valuenow={Math.round(state.split * 100)}
            aria-valuemin={30}
            aria-valuemax={70}
            onPointerDown={resizeSplit}
            onKeyDown={(e) => {
              if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return
              if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
                e.preventDefault()
                layout.setSplit(state.split + (e.key === 'ArrowRight' ? 0.025 : -0.025))
              }
            }}
          />
        )}
        {paired && (
          <div
            className="strategy-row-divider"
            style={{ gridArea: paired.anchor }}
            role="separator"
            aria-label="Resize registry and setup"
            aria-orientation="horizontal"
            tabIndex={0}
            aria-valuenow={Math.round(state.rowSplit * 100)}
            aria-valuemin={30}
            aria-valuemax={70}
            onPointerDown={(event) => resizeSplit(event, true)}
            onKeyDown={(event) => {
              if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
              if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
                event.preventDefault()
                layout.setRowSplit(state.rowSplit + (event.key === 'ArrowUp' ? -0.025 : 0.025))
              }
            }}
          />
        )}
        {!layout.openCount && (
          <div className="sy-empty-workspace">
            <FiGrid size={26} />
            <h2>No strategy terminals open</h2>
            <div>
              {panelIds.map((id) => (
                <button key={id} onClick={() => layout.open(id)}>
                  Open {names[id]}
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
