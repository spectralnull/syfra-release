import { useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import type { NetClose } from '../netClose'
import type { PositionObservation } from '../positions/observation'
import type { PositionNodeSource } from '../positions/visual/fieldRenderer'
import { newWalletClosures, type Closure } from './impacts'
import { WalletRenderer } from './walletRenderer'
import { Wallet } from './Wallet'

function NetPrompt({ gravity }: { gravity: NetClose }) {
  const notice = useSyncExternalStore(gravity.subscribe, gravity.snapshot, gravity.snapshot)
  const cancel = useRef<HTMLButtonElement>(null)
  useLayoutEffect(() => {
    if (notice?.phase === 'review') cancel.current?.focus({ preventScroll: true })
  }, [notice])
  if (!notice) return null
  const review = notice.phase === 'review'
  return <aside className="net-prompt" data-phase={notice.phase} role={review ? 'group' : 'status'}
    aria-label={review ? 'Confirmar fechamento Live pelo NET' : undefined} aria-live="polite">
    <strong>{notice.text}</strong>
    {notice.detail && <span>{notice.detail}</span>}
    {review && <div>
      <button type="button" ref={cancel} className="st-action" onClick={gravity.cancel}>Cancelar</button>
      <button type="button" onKeyDown={e => { if (e.repeat) e.preventDefault() }} className="st-action st-action-accent"
        onClick={gravity.confirm}>Confirmar Live</button>
    </div>}
  </aside>
}

interface Props {
  observation: PositionObservation
  active: boolean
  nodeSource: PositionNodeSource
}

/** Keyed by the shell's full account scope. Even A → B → A gets a fresh
 * generation, baseline, receipt, geometry, queue and interpolation. */
export function WalletPane({ observation, active, nodeSource }: Props) {
  const { projection, closes, baseline, seen } = observation
  const observed = useMemo(() => ({ projection, closes, baseline, seen }), [projection, closes, baseline, seen])
  const [generation] = useState(() => Symbol('wallet'))
  const prior = useRef<typeof observed | null>(null)
  const [receipt, setReceipt] = useState<Closure | null>(null)
  const [failed, setFailed] = useState(false)
  const renderer = useRef<WalletRenderer | null>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const output = useRef<HTMLOutputElement>(null)
  const stage = useRef<HTMLDivElement>(null)

  useLayoutEffect(() => {
    const element = canvas.current
    const ctx = element?.getContext('2d')
    if (!element || !ctx || !output.current || !stage.current) {
      setFailed(true)
      return
    }
    const field = new WalletRenderer(element, ctx, output.current, stage.current, nodeSource, generation)
    renderer.current = field
    return () => { field.destroy(); renderer.current = null }
  }, [generation, nodeSource])

  useLayoutEffect(() => {
    const events = newWalletClosures(prior.current, observed, generation)
    prior.current = observed
    const latest = events.at(-1)
    if (latest) setReceipt(latest)
    else if (projection.replay) setReceipt(null)
    // A live balance can be current while fill history is unavailable. If
    // attribution changed, leave the venue exposure in the constellation.
    const flight = nodeSource.gravity?.flight
    const lifted = flight?.phase === 'closing' ? flight.intent.row : null
    const unmatched = !!lifted && !projection.pendingClose && projection.positions.some(p =>
      p.status === 'open' && p.kind === 'exchange' && p.id !== lifted.id &&
      p.symbol === lifted.symbol && p.side === lifted.side)
    renderer.current?.sync({
      active, stale: (projection.sync !== 'ready' && !projection.pendingClose) || baseline === null || !!projection.replay,
      unmatched,
      equity: projection.wallet?.equity ?? null, pnl24h: projection.wallet?.pnl24h ?? null,
    }, events)
  }, [observed, projection, baseline, active, generation, nodeSource])

  return <Wallet intervention={nodeSource.gravity && <NetPrompt gravity={nodeSource.gravity} />}
    projection={projection} receipt={receipt} canvas={canvas} output={output} stage={stage} failed={failed} />
}
