import { memo, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { originLabel } from '../../../execution/allocation'
import { direction, signedPnl } from '../display'
import type { FieldPosition, PositionProjection } from '../types'
import { FieldRenderer, type PositionNodeSource } from './fieldRenderer'
import './field.css'

type Props = {
  positions: FieldPosition[]
  pendingClose?: PositionProjection['pendingClose']
  portfolioOpenPnl: number | null
  selectedId: string | null
  onSelect: (id: string) => void
  active: boolean
  stale: boolean
  nodeSource?: PositionNodeSource
}

const useCanvasLayout = typeof window === 'undefined' ? useEffect : useLayoutEffect

export const ExecutionField = memo(function ExecutionField({ positions, pendingClose, portfolioOpenPnl, selectedId, active, stale, onSelect, nodeSource }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const renderer = useRef<FieldRenderer | null>(null)
  const selectBody = useRef(onSelect)
  const [unavailable, setUnavailable] = useState(false)
  // Reproject on every React render: some data adapters reuse an array and
  // mutate its rows between polls. The renderer compares scalar snapshots.
  const bodies = positions.map(({ id, symbol, side, notional, unrealizedPnl, roiPct, origin }) => {
    // Only the canvas reuses the lifted identity. Details keep the venue row.
    const pending = pendingClose?.exchangeId === id
    return { id: pending ? pendingClose.row.id : id, symbol, side, notional, unrealizedPnl, roi: roiPct,
      origin, originLabel: pending ? 'CLOSING' : originLabel(origin).toUpperCase() }
  })

  useCanvasLayout(() => {
    selectBody.current = onSelect
  }, [onSelect])
  useCanvasLayout(() => {
    const node = canvas.current
    const ctx = node?.getContext('2d')
    if (!node || !ctx) {
      setUnavailable(true)
      return
    }
    const field = new FieldRenderer(node, ctx, (id) => selectBody.current(id), nodeSource?.gravity)
    renderer.current = field
    if (nodeSource) nodeSource.current = field
    return () => {
      if (nodeSource) nodeSource.current = null
      field.destroy()
      renderer.current = null
    }
  }, [nodeSource])
  useCanvasLayout(() => {
    renderer.current?.sync({ positions: bodies, selectedId, active, stale })
  }, [bodies, selectedId, active, stale])

  const origins = new Map<string, number>()
  for (const p of positions) {
    const label = pendingClose?.exchangeId === p.id ? 'Closing' : originLabel(p.origin)
    origins.set(label, (origins.get(label) ?? 0) + 1)
  }
  const summary = Array.from(origins).sort(([a], [b]) => a.localeCompare(b))
    .map(([name, count]) => name + ' ' + count).join(' / ')
  const selected = positions.find(p => p.id === selectedId)
  let empty: string | null = null
  if (unavailable) empty = 'Position visualization unavailable'
  else if (!positions.length) empty = stale ? 'Awaiting current positions' : 'No open positions'
  return (
    <section className="execution-field" aria-label="Position constellation">
      <div className="ef-stage">
        <canvas
          ref={canvas}
          className="ef-canvas"
          tabIndex={positions.length && !unavailable ? 0 : -1}
          role="group"
          title="Arraste ao NET · mantenha 450 ms para fechar 100% a mercado · Esc cancela"
          aria-label={'Position constellation · ' + positions.length + ' open' + (stale ? ' · stale' : '')}
          aria-description="Arraste até o NET e mantenha por 450 ms. Use as setas para selecionar. Enter leva ao NET. Após o aviso, Enter continua. Esc cancela."
          aria-keyshortcuts="ArrowLeft ArrowRight ArrowUp ArrowDown Home End Enter Escape"
        />
        {empty && <span className="ef-empty">{empty}</span>}
      </div>
      {positions.length > 0 && <div className="ef-summary">
        <span className="ef-scale">Area ∝ |notional| (USDT)</span>
        <span className="ef-selection" aria-live="polite">{selected && selected.symbol + ' ' + selected.side.toUpperCase()}</span>
        <span title={summary}>{summary}</span>
        <span>Open PnL <b data-direction={direction(portfolioOpenPnl)}>
          {signedPnl(portfolioOpenPnl)}{portfolioOpenPnl !== null && ' USDT'}
        </b></span>
      </div>}
    </section>
  )
})
