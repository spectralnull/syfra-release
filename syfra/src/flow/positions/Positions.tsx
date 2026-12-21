import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { FiAperture, FiList } from 'react-icons/fi'
import type { PaperCloseAction } from '../../execution/contracts'
import type { ExecutionFeed } from '../../execution/useExecution'
import { timestamp } from './display'
import { PositionDetail } from './PositionDetail'
import { PositionRegistry } from './PositionRegistry'
import { defaultSort, registryRows, type Sort } from './registry'
import type { FieldPosition, PositionProjection } from './types'
import { ExecutionField } from './visual/ExecutionField'
import type { PositionNodeSource } from './visual/fieldRenderer'
import './positions.css'

type Status = FieldPosition['status']
type Selection = { tab: Status; id: string | null }
export interface PositionSelection {
  scope: string
  id: string
  request: number
}

interface Props {
  nodeSource?: PositionNodeSource
  projection: PositionProjection
  active?: boolean
  requestedSelection?: PositionSelection | null
  onSettings?: () => void
  refreshPaper: () => void
  execution: ExecutionFeed
}

const books: Status[] = ['open', 'closed']
const useBookLayout = typeof window === 'undefined' ? useEffect : useLayoutEffect
const eventLabels = { open: 'Opening fill', adjust: 'Exposure adjusted', close: 'Closing fill' }

function latestFillDescription(projection: PositionProjection) {
  const fill = projection.latestAccountFill
  if (fill) {
    return `${timestamp(fill.time)} · ${fill.symbol} · ${fill.side.toUpperCase()} ${fill.qty} @ ${fill.price} USDT`
  }
  const event = projection.events.at(-1)
  if (event) {
    const position = projection.positions.find((row) => row.id === event.positionId)
    return [timestamp(event.time), position?.symbol, eventLabels[event.kind]].filter(Boolean).join(' · ')
  }
  return projection.mode === 'live' ? 'No account fill in this snapshot' : 'No linked fill in this snapshot'
}

export function Positions(props: Props) {
  return <PositionBook key={props.projection.scope} {...props} />
}

function PositionBook({ projection, active = true, requestedSelection, onSettings, refreshPaper, execution, nodeSource }: Props) {
  const [selection, setSelection] = useState<Selection>({ tab: 'open', id: null })
  const [query, setQuery] = useState('')
  const [sorts, setSorts] = useState<Record<Status, Sort>>(defaultSort)
  const [showField, setShowField] = useState(true)
  const [paperReview, setPaperReview] = useState<'all' | FieldPosition | null>(null)
  const [paperResult, setPaperResult] = useState<'closed' | 'closed-all' | 'error' | null>(null)
  const reviewHeading = useRef<HTMLElement>(null)
  const seenRequest = useRef<number>()
  const tabs = useRef<HTMLDivElement>(null)
  const book = useRef<HTMLDivElement>(null)
  const groupId = useId()

  // A confirmed closure follows the selected position into its other book.
  const selectedRecord = projection.positions.find((p) => p.id === selection.id)
  const tab = selectedRecord?.status ?? selection.tab
  const rows = useMemo(
    () => registryRows(projection.positions, tab, query, sorts[tab], projection.asOf),
    [projection.positions, tab, query, sorts, projection.asOf],
  )
  const selectedIndex = Math.max(0, rows.findIndex((p) => p.id === selection.id))
  const selected = rows[selectedIndex] ?? null
  const id = selected?.id ?? null
  const status = selected?.status
  // Scroll the two local panes only. A refresh of the same lot must not
  // interrupt someone reading the trace or editing a reduction.
  useBookLayout(() => {
    if (showField) return
    const detail = book.current?.querySelector<HTMLElement>('.pos-detail')
    if (detail) detail.scrollTop = 0
  }, [showField, id, tab])
  useBookLayout(() => {
    if (showField) return
    const viewport = book.current?.querySelector<HTMLElement>('.pos-table-scroll')
    const row = viewport?.querySelector('tr[data-selected=true]')
    if (!viewport || !row) return
    const bounds = viewport.getBoundingClientRect()
    const top = bounds.top + (viewport.querySelector('thead')?.clientHeight ?? 0)
    const rect = row.getBoundingClientRect()
    if (rect.top < top) viewport.scrollTop += rect.top - top
    else if (rect.bottom > bounds.bottom) viewport.scrollTop += rect.bottom - bounds.bottom
    viewport.scrollLeft = 0
  }, [showField, id, tab, selectedIndex])
  const openPositions = useMemo(
    () => projection.positions.filter((row) => row.status === 'open'),
    [projection.positions],
  )
  const counts = { open: openPositions.length, closed: projection.positions.length - openPositions.length }
  const paperBook = projection.mode === 'paper' && execution.view.venue === 'paper' && tab === 'open'
  const paperWallets = execution.status?.paper
  const paperWallet = paperBook && paperWallets?.activeWalletId === projection.account
    ? paperWallets.wallets.find((wallet) => wallet.id === projection.account)
    : undefined
  const canClosePaper = Boolean(paperWallet?.positions && !execution.readError && !execution.status?.paperError)
  const selectedPaperPosition = paperBook && selected?.paperOpenedMs != null ? selected : null
  const reviewedPosition = paperReview === 'all' ? null : paperReview
  const reviewReady = canClosePaper && (paperReview === 'all' ||
    (reviewedPosition !== null && reviewedPosition.id === selectedPaperPosition?.id &&
      reviewedPosition.paperOpenedMs === selectedPaperPosition.paperOpenedMs))
  const pickBody = useCallback((id: string) => {
    if (!openPositions.some((row) => row.id === id)) return
    if (!rows.some((row) => row.id === id)) setQuery('')
    setSelection({ id, tab: 'open' })
  }, [openPositions, rows])
  useEffect(() => {
    if (selection.id !== id || selection.tab !== tab) setSelection({ id, tab })
  }, [id, tab, selection.id, selection.tab])

  useEffect(() => { if (paperReview) reviewHeading.current?.focus() }, [paperReview])

  useEffect(() => {
    if (
      requestedSelection?.scope !== projection.scope ||
      seenRequest.current === requestedSelection.request
    )
      return
    const target = projection.positions.find((p) => p.id === requestedSelection.id)
    if (!target) return
    seenRequest.current = requestedSelection.request
    setShowField(false)
    setPaperReview(null)
    setSelection({ tab: target.status, id: target.id })
    setQuery('')
  }, [projection.positions, projection.scope, requestedSelection])

  function selectTab(next: Status) {
    if (next === tab) return
    setPaperReview(null)
    setQuery('')
    setSelection({ tab: next, id: null })
  }

  function pick(row: FieldPosition) {
    if (row.id === id) return
    setSelection({ tab: row.status, id: row.id })
  }

  function reviewPaper(target: 'all' | FieldPosition) {
    setPaperReview(target)
    setPaperResult(null)
  }

  async function confirmPaperClose() {
    if (!reviewReady || execution.busy) return
    const walletId = projection.account
    let action: PaperCloseAction
    if (paperReview === 'all') action = { action: 'paper-close-all', walletId }
    else if (reviewedPosition?.paperOpenedMs != null) action = {
      action: 'paper-close', walletId, symbol: reviewedPosition.symbol, openedMs: reviewedPosition.paperOpenedMs,
    }
    else return
    const ok = await execution.submitPaperClose(action)
    if (ok) {
      refreshPaper()
      setPaperReview(null)
      setPaperResult(paperReview === 'all' ? 'closed-all' : 'closed')
    } else setPaperResult('error')
  }

  const stale = projection.sync !== 'ready'
  const staleExposure = stale && !projection.historyOnly
  const empty =
    tab === 'closed' && !projection.closedAvailable
      ? 'Closed-position history unavailable.'
      : projection.sync === 'loading'
        ? 'Awaiting position snapshot.'
        : staleExposure || (projection.historyOnly && tab === 'closed')
          ? 'No positions in the last received snapshot.'
          : tab === 'open'
            ? 'No open positions.'
            : 'No closed positions in this ledger.'

  return (
    <div
      className="pos-window"
      aria-label="Position exposure"
      data-position-status={status ?? 'idle'}
    >
      <div className="pos-contents">
        <div className="pos-toolbar">
          <div className="pos-views" role="group" aria-label="Positions view">
            <button type="button" aria-pressed={showField} aria-controls={groupId + 'field'}
              onClick={() => {
                setPaperReview(null)
                setShowField(true)
              }}>
              <FiAperture aria-hidden="true" /> Field
            </button>
            <button type="button" aria-pressed={!showField} aria-controls={groupId + 'book'}
              onClick={() => setShowField(false)}>
              <FiList aria-hidden="true" /> Details
            </button>
          </div>
          <div className="pos-books" role="tablist" aria-label="Position books" ref={tabs} hidden={showField}>
            {books.map((book, index) => {
              const count =
                book === 'closed' && !projection.closedAvailable && !counts.closed
                  ? '—'
                  : counts[book]
              return (
                <button
                  key={book}
                  id={groupId + book}
                  type="button"
                  role="tab"
                  aria-selected={tab === book}
                  tabIndex={tab === book ? 0 : -1}
                  aria-controls={groupId + 'book'}
                  onClick={() => selectTab(book)}
                  onKeyDown={(event) => {
                    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
                    if (event.altKey || event.metaKey || event.ctrlKey) return
                    event.preventDefault()
                    const next = event.key === 'Home' ? 0 : event.key === 'End' ? 1 : 1 - index
                    selectTab(books[next])
                    tabs.current?.querySelectorAll('button')[next]?.focus()
                  }}
                >
                  {book.toUpperCase()} <span>[{count}]</span>
                </button>
              )
            })}
          </div>
          <div className="pos-context">
            <span className="pos-environment" data-sync={projection.sync}>
              {projection.mode.toUpperCase()}
            </span>
            <span>
              {projection.venue}
              {projection.mode === 'live' && ' / ' + projection.environment}
            </span>
            <span className="pos-account-name" title={projection.account}>
              {projection.account}
            </span>
            {paperBook && <button type="button" hidden={showField} className="st-action pos-paper-close"
              disabled={!canClosePaper || execution.busy} onClick={() => reviewPaper('all')}>
              Fechar todas as posições
            </button>}
          </div>
        </div>
        {(stale || projection.message) && (
          <div className="pos-sync" data-sync={projection.sync} role="status">
            {stale && <strong>{projection.pendingClose ? 'CLOSING' : projection.historyOnly ? 'HISTORY' : projection.sync.toUpperCase()}</strong>}
            {projection.message && <span>{projection.message}</span>}
            {projection.asOf !== null && <span>As of {timestamp(projection.asOf)}</span>}
            {projection.sync === 'disconnected' && onSettings && (
              <button type="button" onClick={onSettings}>
                Open Settings
              </button>
            )}
          </div>
        )}
        {paperReview && <section className="pos-close-review" aria-labelledby={groupId + 'paper-review'}>
          <strong id={groupId + 'paper-review'} tabIndex={-1} ref={reviewHeading}>
            Confirmar fechamento em paper
          </strong>
          <span>{[
            projection.account,
            ...(reviewedPosition
              ? [reviewedPosition.symbol, reviewedPosition.side.toUpperCase(), reviewedPosition.strategyName ?? reviewedPosition.strategyId]
              : ['Todas as posições abertas']),
          ].filter(Boolean).join(' · ')}</span>
          {!reviewReady && <span role="status">A posição ou a carteira mudou. Revise a seleção.</span>}
          <div className="manual-buttons">
            <button type="button" className="st-action st-action-accent"
              disabled={!reviewReady || execution.busy} onClick={confirmPaperClose}>
              {execution.busy ? 'Fechando…' : 'Confirmar fechamento'}
            </button>
            <button type="button" className="st-action" disabled={execution.busy}
              onClick={() => setPaperReview(null)}>Cancelar</button>
          </div>
        </section>}
        {!showField && paperResult && <p className="pos-close-feedback" role="status" data-error={paperResult === 'error'}>
          {paperResult === 'closed-all' ? 'Todas as posições da carteira paper foram fechadas.' :
            paperResult === 'closed' ? 'Posição fechada no paper.' :
              execution.message || 'Não foi possível confirmar o fechamento em paper.'}
        </p>}
        <div className="pos-field-slot" id={groupId + 'field'} hidden={!showField}>
          <ExecutionField
            nodeSource={nodeSource}
            positions={openPositions}
            pendingClose={projection.pendingClose}
            portfolioOpenPnl={projection.portfolioOpenPnl}
            selectedId={tab === 'open' ? id : null}
            active={active && showField}
            stale={staleExposure}
            onSelect={pickBody}
          />
        </div>
        <div
          className="pos-book"
          ref={book}
          id={groupId + 'book'}
          role="tabpanel"
          aria-labelledby={groupId + tab}
          hidden={showField}
        >
          <PositionDetail position={selected} projection={projection} execution={execution}
            closeAction={selectedPaperPosition && <button type="button" className="st-action pos-paper-close"
              disabled={!canClosePaper || execution.busy} onClick={() => reviewPaper(selectedPaperPosition)}>
              Fechar posição
            </button>}
          />
          <PositionRegistry
            tab={tab}
            rows={rows}
            selected={selected}
            onPick={pick}
            query={query}
            onSearch={setQuery}
            sort={sorts[tab]}
            onSort={(sort) => setSorts({ ...sorts, [tab]: sort })}
            asOf={projection.asOf}
            empty={empty}
          />
        </div>
        <footer className="pos-latest" hidden={showField}>
          <strong>{projection.mode === 'live' ? 'Latest account fill' : 'Latest position fill'}</strong>
          <span>{latestFillDescription(projection)}</span>
        </footer>
      </div>
    </div>
  )
}
