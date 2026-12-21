import { Fragment, useEffect, useState } from 'react'
import {
  FiActivity,
  FiArrowDownRight,
  FiArrowUpRight,
  FiChevronLeft,
  FiChevronRight,
  FiPause,
  FiPlay,
  FiRadio,
  FiSearch,
} from 'react-icons/fi'
import { ReceiptResult, SignalDetailPanel } from './SignalDetail'
import type {
  SignalDestination,
  SignalEvent,
  SignalListView,
  SignalTapeFeed,
  SignalTapeSnapshot,
} from './types'
import { useSignalTape } from './useSignalTape'
import { strategyName } from '../../strategies/data/values'
import { StockReport } from '../../research/StockReport'
import { marketTitle, routeInUniverse, stockRoute, stockVenue, type StockUniverse } from '../../research/stockUniverse'
import './signals.css'

const date = new Intl.DateTimeFormat('pt-BR', { day: '2-digit', month: '2-digit', timeZone: 'UTC' })
const views = { detected: 'Sinais detectados', evaluations: 'Avaliações' } as const

function Clock({ stamp }: { stamp: number | null }) {
  if (stamp === null) return <>—</>
  const iso = new Date(stamp).toISOString()
  return (
    <time dateTime={iso} title={iso}>
      {iso.slice(11, 19)}
      <small>{date.format(stamp)}</small>
    </time>
  )
}

function SignalRow({
  event,
  view,
  expanded,
  toggle,
}: {
  event: SignalEvent
  view: SignalListView
  expanded: boolean
  toggle: () => void
}) {
  const evaluations = view === 'evaluations'
  const stamp = evaluations ? event.barEnd : event.detectedAt
  const name = event.strategies.length ? strategyName(event.strategies[0], event.symbol) : '—'
  const extra = event.strategies.length > 1 && <small>+{event.strategies.length - 1}</small>
  const rule = event.entryRule ?? event.entryKey
  return (
    <tr className="sig-event" data-expanded={expanded}>
      <td className="sig-time-cell">
        <Clock stamp={stamp} />
      </td>
      <td className="sig-contract-cell">
        <button
          type="button"
          className="sig-contract"
          onClick={toggle}
          aria-expanded={expanded}
          aria-label={`${expanded ? 'Recolher' : 'Ver'} detalhes de ${event.symbol}, ${rule}, ${new Date(event.barEnd).toISOString()}`}
        >
          <FiChevronRight aria-hidden="true" />
          <strong>{event.symbol}</strong>
        </button>
        {evaluations ? (
          <>
            <span className="sig-rule" title={rule}>
              {rule}
            </span>
            <span className="sig-mobile-time">
              <Clock stamp={stamp} />
            </span>
          </>
        ) : (
          <small className="sig-narrow-strategy">
            {name} {extra}
          </small>
        )}
      </td>
      {evaluations ? (
        <>
          <td>
            <ReceiptResult receipt={event.long} />
          </td>
          <td>
            <ReceiptResult receipt={event.short} />
          </td>
        </>
      ) : (
        <>
          <td>
            {event.side && (
              <span className="sig-side" data-side={event.side}>
                {event.side === 'long' ? <FiArrowUpRight /> : <FiArrowDownRight />}
                {event.side.toUpperCase()}
              </span>
            )}
          </td>
          <td className="sig-strategy" title={event.strategies.join(', ')}>
            <span>{name}</span>
            {extra}
          </td>
          <td className="sig-price" title={event.referencePrice ?? undefined}>
            {event.referencePrice ?? '—'}
          </td>
        </>
      )}
    </tr>
  )
}

interface PageHistory {
  campaignId: string | null
  detected: string[]
  evaluations: string[]
}
const firstPages: PageHistory = { campaignId: null, detected: [], evaluations: [] }

export function SignalTape({
  visible = true,
  destination,
  stockCampaign,
}: {
  visible?: boolean
  destination: SignalDestination
  stockCampaign?: ViewProps['stockCampaign']
}) {
  const [view, setView] = useState<SignalListView>('detected')
  const [pages, setPages] = useState(firstPages)
  const stack = pages[view]
  const cursor = stack.at(-1) ?? null
  const feed = useSignalTape(visible, view, cursor, cursor ? pages.campaignId : null)
  const campaign = feed.snapshot?.campaignId
  const expired = Boolean(cursor && feed.snapshot?.cursorExpired)
  useEffect(() => {
    if (campaign !== undefined && (campaign !== pages.campaignId || expired))
      setPages({ ...firstPages, campaignId: campaign })
  }, [campaign, pages.campaignId, expired])
  function navigate(next: string | null) {
    setPages((old) => ({
      ...old,
      [view]: next ? [...old[view], next] : old[view].slice(0, -1),
    }))
  }
  return (
    <SignalTapeView
      key={expired ? 'expired-page' : view + ':' + (campaign === undefined ? pages.campaignId : campaign)}
      {...feed}
      visible={visible}
      destination={destination}
      stockCampaign={stockCampaign}
      view={view}
      pageNumber={stack.length + 1}
      onView={setView}
      onPage={navigate}
    />
  )
}

interface ViewProps extends SignalTapeFeed {
  stockCampaign?: { campaignId: string; universe: StockUniverse }
  visible: boolean
  destination: SignalDestination
  view: SignalListView
  pageNumber: number
  onView: (view: SignalListView) => void
  onPage: (cursor: string | null) => void
}

export function SignalTapeView({
  snapshot,
  loading,
  error,
  view,
  onView,
  pageNumber,
  onPage,
  visible,
  destination,
  stockCampaign,
}: ViewProps) {
  const [held, setHeld] = useState<SignalTapeSnapshot | null>(null)
  // Keep the inspected receipt on screen while its account outcome continues polling.
  const [inspection, setInspection] = useState<{ page: SignalTapeSnapshot; id: string } | null>(
    null,
  )
  const [term, setTerm] = useState('')
  const [side, setSide] = useState('all')
  const page = held ?? inspection?.page ?? snapshot
  const events = page?.events ?? []
  const universe = stockCampaign && stockCampaign.campaignId === page?.campaignId ? stockCampaign.universe : undefined
  function eventRoute(event: SignalEvent) {
    const route = event.stockRoute ? stockRoute(event.stockRoute) : routeInUniverse(universe, event.symbol)
    if (!route || !destination.id || route.accountId !== destination.id || route.instrument.symbol !== event.symbol ||
        (universe && (route.revision !== universe.revision || route.source !== universe.source ||
          route.destination !== universe.destination || route.assetClass !== universe.assetClass)) ||
        (destination.venue === 'paper' ? route.mode !== 'paper' : route.mode !== 'live' || route.destination !== destination.venue)) return
    return route
  }
  const first = events.length ? eventRoute(events[0]) : undefined
  const source = universe?.source ?? first?.source
  const category = universe?.marketClass ?? (first?.assetClass === 'stock_perpetuals' ? 'stock' : 'all')
  const evaluating = view === 'evaluations'
  const query = term.trim().toLowerCase()
  const shown = events.filter((event) => {
    if (!evaluating && side !== 'all' && event.side !== side) return false
    if (!query || event.symbol.toLowerCase().includes(query)) return true
    const route = eventRoute(event)
    if (route && [route.instrument.issuer, route.instrument.listingId, route.mapping?.symbol, route.mapping?.listingId]
        .join(' ').toLowerCase().includes(query)) return true
    if (evaluating && (event.entryRule ?? event.entryKey).toLowerCase().includes(query)) return true
    return event.strategies.some(
      (id) =>
        id.toLowerCase().includes(query) ||
        strategyName(id, event.symbol).toLowerCase().includes(query),
    )
  })
  const problem =
    error || (snapshot?.status === 'unavailable' ? 'Registro do Monitor indisponível.' : null)
  const frozen = !!held || !!inspection
  const beat = snapshot?.heartbeatAt ? new Date(snapshot.heartbeatAt) : null
  const late = beat !== null && Date.now() - beat.getTime() > 120_000
  let empty = evaluating
    ? 'Nenhuma avaliação registrada nesta campanha.'
    : 'Nenhum sinal detectado nesta campanha.'
  if (events.length)
    empty = evaluating
      ? 'Nenhuma avaliação corresponde aos filtros desta página.'
      : 'Nenhum sinal corresponde aos filtros desta página.'
  else if (problem) empty = problem
  else if (held) empty = 'Visualização pausada.'
  else if (loading || !snapshot) empty = 'Lendo o registro do Monitor…'
  else if (snapshot.status === 'waiting')
    empty = snapshot.campaignId ? 'Consultando o histórico…' : 'Aguardando uma campanha do Monitor.'

  function resume() {
    setHeld(null)
    setInspection(null)
  }
  function navigate(next: string | null) {
    resume()
    onPage(next)
  }

  return (
    <section className="sig-tape" aria-label="Strategy signal tape">
      <div className="sig-view-switch" role="group" aria-label="Visão da fita">
        {(['detected', 'evaluations'] as const).map((key) => (
          <button key={key} type="button" aria-pressed={key === view} onClick={() => onView(key)}>
            {views[key]}
          </button>
        ))}
      </div>
      <div className="sig-toolbar">
        <label className="sig-search">
          <FiSearch aria-hidden="true" />
          <input
            type="search"
            placeholder={evaluating ? 'Filtrar avaliações…' : 'Filtrar sinais…'}
            title={
              evaluating
                ? 'Contrato, regra ou estratégia nesta página'
                : 'Contrato ou estratégia nesta página'
            }
            aria-label="Filtrar registros desta página"
            value={term}
            onChange={(e) => {
              setTerm(e.target.value)
              setInspection(null)
            }}
          />
        </label>
        {!evaluating && (
          <select
            aria-label="Filtrar sinais por lado"
            value={side}
            onChange={(e) => {
              setSide(e.target.value)
              setInspection(null)
            }}
          >
            <option value="all">Ambos os lados</option>
            <option value="long">Long</option>
            <option value="short">Short</option>
          </select>
        )}
        <button
          type="button"
          className="sig-hold"
          disabled={!frozen && !page?.campaignId}
          data-paused={frozen}
          title={frozen ? 'Voltar a acompanhar a lista' : 'Pausar a lista nesta página'}
          onClick={() => (frozen ? resume() : setHeld(page))}
        >
          {frozen ? <FiPlay /> : <FiPause />}
          {frozen ? 'Retomar' : 'Pausar'}
        </button>
      </div>
      {problem && events.length > 0 && (
        <div className="sig-problem" role="status">
          {problem} Exibindo a última leitura.
        </div>
      )}
      <div className="sig-scroll" role="region" tabIndex={0} aria-label={views[view]}>
        <StockReport universe={universe} />
        <table className={evaluating ? 'sig-evaluations' : 'sig-detected'} aria-label={views[view]}>
          <thead>
            <tr>
              <th scope="col" className="sig-at">
                {evaluating ? 'Fech. UTC' : 'UTC'}
              </th>
              <th scope="col" className="sig-symbol">
                {evaluating ? 'Contrato / regra' : 'Contrato'}
              </th>
              {evaluating ? (
                <>
                  <th scope="col">Long</th>
                  <th scope="col">Short</th>
                </>
              ) : (
                <>
                  <th scope="col" className="sig-direction">
                    Lado
                  </th>
                  <th scope="col" className="sig-strategy">
                    Estratégia
                  </th>
                  <th scope="col" className="sig-price">
                    Ref. USDT
                  </th>
                </>
              )}
            </tr>
          </thead>
          <tbody>
            {shown.map((event) => (
              <Fragment key={event.id}>
                <SignalRow
                  view={view}
                  event={event}
                  expanded={inspection?.id === event.id}
                  toggle={() =>
                    setInspection(
                      page && inspection?.id !== event.id ? { page, id: event.id } : null,
                    )
                  }
                />
                {inspection?.id === event.id && (
                  <tr className="sig-detail">
                    <td colSpan={evaluating ? 4 : 5}>
                      <SignalDetailPanel
                        event={event.stockRoute || universe ? { ...event, stockRoute: eventRoute(event) } : event}
                        campaignId={page?.campaignId ?? null}
                        destination={destination}
                        visible={visible}
                      />
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
        {!shown.length && (
          <div className="sig-empty" role="status" data-problem={!!problem}>
            <FiRadio aria-hidden="true" />
            <p>{empty}</p>
          </div>
        )}
      </div>
      <footer className="sig-foot">
        <span className="sig-venue">{source ? stockVenue[source] + ' · ' + marketTitle[category]
          : events.some(event => event.stockRoute) ? 'Fonte sem confirmação' : 'Bybit Linear'}</span>
        {page?.campaignId && (
          <span className="sig-campaign" title={'Campanha · ' + page.campaignId}>
            {page.campaignId}
          </span>
        )}
        {page?.campaignId && (
          <span
            className="sig-heartbeat"
            data-late={late || !beat}
            title={
              beat
                ? 'Heartbeat do Monitor · ' + beat.toISOString()
                : 'Heartbeat do Monitor indisponível'
            }
          >
            <FiActivity aria-hidden="true" />
            {beat
              ? late
                ? 'Heartbeat atrasado'
                : 'Monitor ' + beat.toISOString().slice(11, 19) + 'Z'
              : 'Sem heartbeat'}
          </span>
        )}
        <div className="sig-pagination" role="group" aria-label={'Paginação · ' + views[view]}>
          <button
            type="button"
            aria-label="Página mais recente"
            disabled={pageNumber === 1}
            onClick={() => navigate(null)}
          >
            <FiChevronLeft />
          </button>
          <span>Pág. {pageNumber}</span>
          <button
            type="button"
            aria-label="Página mais antiga"
            disabled={!page?.nextCursor || !!problem}
            onClick={() => page?.nextCursor && navigate(page.nextCursor)}
          >
            <FiChevronRight />
          </button>
        </div>
      </footer>
    </section>
  )
}
