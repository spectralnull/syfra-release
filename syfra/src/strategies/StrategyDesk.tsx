import { campaignFetch, useCampaignScope } from '../research/campaignScope'
import { useEffect, useCallback, useLayoutEffect, useRef, useState, type MutableRefObject } from 'react'
import { FiCheck, FiChevronLeft, FiChevronRight, FiGitBranch, FiSearch } from 'react-icons/fi'
import type { Strategy, StrategyFeed, StrategySnapshot } from './data'
import { ApprovalFlights, StrategyOrb, type ApprovalFlight, type OrbitSource } from './visual'
import { OrbitClock } from './visual/StrategyOrb'
import { factorWeight, type OrbitMotion } from './visual/orbitModel'
import {
  ApprovalHistory,
  campaignMotion,
  useRegistry,
  type Registry,
  oosWindow,
  pfText,
  prettyName,
  shortSample,
  tradeText,
} from './visual/registry'
import type { ResearchSession, WorkerControls } from '../research/useResearch'
import { CampaignActions } from './control/CampaignActions'
import { StrategyWindows } from './StrategyWindows'
import { type StrategyLayout } from './strategyLayout'
import type { ExecutionFeed } from '../execution/useExecution'
import type { BingxCatalog } from '../execution/contracts'
import { contractListing, researchCoverage, type ResearchCoverage } from './contractCoverage'
import { SignalDetail } from './PaperPortfolio'
import { StockReport, StockRouteDetails } from '../research/StockReport'
import { routeInUniverse } from '../research/stockUniverse'
import type { PaperSignal } from './data/portfolio'
import type { PaperFeed } from './data/usePaperPortfolio'
import './strategies.css'
export { useStrategyLayout, type StrategyLayout, type StrategyPanel } from './strategyLayout'

const count = new Intl.NumberFormat('en-US')
const ratio = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2, minimumFractionDigits: 2 })
const utc = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'UTC',
  day: '2-digit',
  month: 'short',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: false,
})
const prettyState = (value: string) => value.replaceAll('_', ' ')
const displayTime = (value: string) =>
  Number.isFinite(Date.parse(value)) ? utc.format(new Date(value)) + ' UTC' : '—'
const metric = (value: number | null, suffix = '') => (value === null ? '—' : ratio.format(value) + suffix)

function Metrics({ item }: { item: Strategy }) {
  return (
    <dl className="st-record-stats">
      <div>
        <dt>Net PF</dt>
        <dd data-neutral={factorWeight(item.profitFactor) === null}>{pfText(item)}</dd>
      </div>
      <div>
        <dt>Trades</dt>
        <dd>{tradeText(item)}</dd>
      </div>
      <div>
        <dt>Max DD</dt>
        <dd>{metric(item.drawdownPct, '%')}</dd>
      </div>
    </dl>
  )
}

function Sample({ snapshot, item }: { snapshot: StrategySnapshot; item: Strategy }) {
  return (
    <div className="st-sample">
      <span>
        {snapshot.timeframe ?? 'N/D'} · OOS {oosWindow(snapshot)}
      </span>
      {shortSample(item) && <strong>Amostra curta</strong>}
    </div>
  )
}

function Lens({ registry: r, snapshot }: { registry: Registry; snapshot: StrategySnapshot }) {
  const { item, neighbors } = r
  const at = neighbors.indexOf(item.id)
  return (
    <section className="st-lens" aria-label="Inspeção de estratégia">
      <div className="st-section-line">
        <span className="st-kicker">Inspeção · OOS</span>
        <button type="button" aria-label="Voltar à órbita" onClick={r.exit}>
          Esc ×
        </button>
      </div>
      <h3>{item.symbol}</h3>
      <div className="st-variant">{prettyName(item)}</div>
      <Metrics item={item} />
      <Sample snapshot={snapshot} item={item} />
      {neighbors.length > 1 && (
        <button
          type="button"
          className="st-neighbors"
          onClick={() => r.pick(neighbors[(at + 1) % neighbors.length], neighbors)}
        >
          Próxima no ponto · {at + 1}/{neighbors.length}
        </button>
      )}
    </section>
  )
}

function FactoryPanel({
  feed,
  sourceRef,
  registry: r,
  clock,
  motion,
  onSavingChange,
}: {
  feed: StrategyFeed
  sourceRef: MutableRefObject<OrbitSource | null>
  registry: Registry
  clock: OrbitClock
  motion: OrbitMotion
  onSavingChange: (saving: boolean) => void
}) {
  const contracts = feed.snapshot?.contractResults
  const [results, setResults] = useState(false)
  useLayoutEffect(() => {
    if (r.focus || !contracts) setResults(false)
  }, [r.focus, contracts])
  return (
    <div className="st-stage">
      {results && contracts ? (
        <div className="st-factory-results">
          {contracts.length ? (
            <table aria-label="Resultados por contrato">
              <thead>
                <tr>
                  {[
                    'Contrato',
                    'Aquecimento',
                    'Candles OOS',
                    'Funding obs./prev.',
                    'Ausentes em posição',
                    'PF líquido',
                    'DD máx.',
                    'Trades',
                    'Resultado',
                    'Motivo',
                  ].map((label) => (
                    <th key={label}>{label}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {contracts.map((row) => (
                  <tr key={row.symbol}>
                    <th>{row.symbol}</th>
                    <td>
                      {row.warmup ?? '—'}/{row.requiredWarmup ?? '—'}
                    </td>
                    <td>
                      {row.evaluated ?? '—'}/{row.expected ?? '—'}
                    </td>
                    <td>
                      {row.fundingObserved ?? '—'}/{row.fundingExpected ?? '—'}
                    </td>
                    <td>{row.missingDuringExposure ?? '—'}</td>
                    <td>{metric(row.profitFactor)}</td>
                    <td>{metric(row.drawdownPct, '%')}</td>
                    <td>{row.trades ?? '—'}</td>
                    <td>{row.outcome}</td>
                    <td>{prettyState(row.reason) || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p>Aguardando o primeiro contrato avaliado.</p>
          )}
        </div>
      ) : (
        <>
          <div className="st-orbit-view">
            <StrategyOrb
              campaignId={feed.snapshot?.campaignId}
              mode={r.mode}
              sourceRef={sourceRef}
              clock={clock}
              motion={motion}
              onSavingChange={onSavingChange}
              strategies={r.filtered}
              selected={r.item?.id}
              hovered={r.over?.id}
              focus={r.focus}
              onHover={r.hover}
              onPick={r.pick}
              onExit={r.exit}
            />
            <div className="st-orbit-status" data-mode={r.mode}>
              <strong>{r.mode === 'mining' ? 'Factory' : r.mode === 'coasting' ? 'Monitor' : 'Repouso'}</strong>
              {r.mode === 'coasting' && <span>{r.filtered.length} estratégias</span>}
            </div>
            {r.over && (
              <div role="tooltip" className="st-orbit-tip">
                <b>
                  {r.over.symbol} · PF {pfText(r.over)}
                </b>
                {prettyName(r.over)} · {tradeText(r.over)} trades {shortSample(r.over) && ' · Amostra curta'}
              </div>
            )}
            {r.focus && feed.snapshot && <Lens registry={r} snapshot={feed.snapshot} />}
          </div>
          {r.mode === 'coasting' && (
            <div className="st-orbit-footer">
              <span title="O brilho e o tamanho indicam o PF líquido fora da amostra, com teto visual em 4">
                <i />
                <i />
                <i /> PF líquido · OOS
              </span>
              <small>{r.focus ? '← → Estratégia · Esc Voltar' : 'Clique para ampliar'}</small>
            </div>
          )}
        </>
      )}
      {contracts && (
        <button
          type="button"
          className="st-factory-toggle"
          aria-pressed={results}
          onClick={() => {
            r.exit()
            setResults((show) => !show)
          }}
        >
          {results ? 'Voltar à animação' : 'Resultados por contrato · ' + contracts.length}
        </button>
      )}
    </div>
  )
}

function StrategyDetails({
  item,
  registry,
  inspect,
  snapshot,
  signal,
  coverage,
}: {
  item: Strategy
  registry: Registry
  inspect: () => void
  snapshot: StrategySnapshot
  signal: PaperSignal | undefined
  coverage: ResearchCoverage | null
}) {
  const conditions = item.conditions.length ? item.conditions : snapshot.conditions
  const listing = coverage?.catalog && contractListing(coverage.catalog, item.symbol)
  return (
    <div className="st-record-details" data-selected-id={item.id}>
      <div className="st-section-line">
        <span className="st-kicker">
          <FiGitBranch /> Strategy detail
        </span>
        {registry.mode === 'coasting' && (
          <div className="st-inspect">
            <button type="button" aria-label="Estratégia anterior" onClick={() => registry.step(-1)}>
              <FiChevronLeft />
            </button>
            <button type="button" onClick={inspect}>
              {registry.focus ? 'Voltar' : 'Ampliar'}
            </button>
            <button type="button" aria-label="Próxima estratégia" onClick={() => registry.step(1)}>
              <FiChevronRight />
            </button>
          </div>
        )}
        <span className="st-pass">
          <FiCheck /> Factory PASS
        </span>
      </div>
      <h3>
        {item.symbol} <span>/ {prettyName(item)}</span>
      </h3>
      <StockRouteDetails route={routeInUniverse(snapshot.stockUniverse, item.symbol)} />
      {coverage && (
        <div className="st-coverage-detail">
          <span>Contrato · {coverage.label}</span>
          <b data-coverage={listing?.state}>{listing?.detail ?? coverage.notice}</b>
        </div>
      )}
      <Metrics item={item} />
      <Sample item={item} snapshot={snapshot} />
      <h4 className="st-kicker">Approval conditions &amp; configuration</h4>
      {conditions.length ? (
        <ul className="st-conditions">
          {conditions.map((condition) => (
            <li key={condition}>
              <i />
              {condition}
            </li>
          ))}
        </ul>
      ) : (
        <p className="st-muted">No conditions published.</p>
      )}
      {snapshot.rule && (
        <details key={'rule/' + item.id} className="st-rule">
          <summary>Entry rule</summary>
          <p>{snapshot.rule}</p>
        </details>
      )}
      {snapshot.backtest && (
        <details key={'backtest/' + item.id} className="st-rule">
          <summary>Backtest parameters</summary>
          <dl className="pp-fields">
            {[
              ['Engine', snapshot.backtest.engine],
              ['Capital per backtest', metric(snapshot.backtest.initialCapital, ' USDT')],
              snapshot.backtest.backtestSizing === 'available_equity'
                ? ['Backtest sizing', '100% of available equity per entry, compounded']
                : snapshot.backtest.paperMarginSlots
                  ? ['Margin per position', '1 / ' + snapshot.backtest.paperMarginSlots + ' of paper capital']
                  : ['Reference notional', metric(snapshot.backtest.referenceNotional, ' USDT')],
              ['Fee per fill', metric(snapshot.backtest.feeBps, ' bps')],
              ['Slippage per fill', metric(snapshot.backtest.slippageBps, ' bps')],
              ['OOS start', snapshot.backtest.oosStart && displayTime(snapshot.backtest.oosStart)],
              [
                'OOS end (exclusive)',
                snapshot.backtest.oosEndExclusive && displayTime(snapshot.backtest.oosEndExclusive),
              ],
            ].map(([key, val]) => (
              <div key={key}>
                <dt>{key}</dt>
                <dd>{val ?? '—'}</dd>
              </div>
            ))}
          </dl>
        </details>
      )}
      {item.approvedAt && (
        <div className="st-dated">
          <span>Approved</span>
          <time dateTime={item.approvedAt}>{displayTime(item.approvedAt)}</time>
        </div>
      )}
      {signal && (
        <details key={'receipt/' + item.id} className="st-rule">
          <summary>Latest paper receipt · {displayTime(signal.time)}</summary>
          <SignalDetail signal={signal} />
        </details>
      )}
      {!signal && item.monitor && (
        <div className="st-observation">
          <div className="st-section-line">
            <span className="st-kicker">Paper observation</span>
            <time>{displayTime(item.monitor.time)}</time>
          </div>
          <dl>
            {[
              ['Signal', item.monitor.side],
              ['Long', item.monitor.long],
              ['Short', item.monitor.short],
            ].map(([key, value]) => (
              <div key={key}>
                <dt>{key}</dt>
                <dd>{value ? prettyState(value) : '—'}</dd>
              </div>
            ))}
          </dl>
        </div>
      )}
    </div>
  )
}

type MonitorHealth = {
  campaign: string; mode: string; at: number; maxAge: number
  states: Record<string, {state: string; blocked: boolean; proposed: boolean; reason: string}>
}

function HealthLink({ wallet, campaign, selected, open }: {
  wallet?: string; campaign: string | null; selected?: string; open: (id: string) => void
}) {
  const scope = useCampaignScope()
  const [report, setReport] = useState<MonitorHealth>()
  useEffect(() => {
    setReport(undefined)
    if (!scope || !campaign || (scope === 'paper' && !wallet)) return
    const c = new AbortController()
    let timer: number
    async function refresh() {
      try {
        const q = new URLSearchParams({ view: 'health', wallet: scope === 'paper' ? wallet! : '', at: String(Date.now()) })
        const res = await campaignFetch(scope, '/api/strategies/system?' + q, { signal: c.signal, cache: 'no-store' })
        const data = res.ok ? await res.json() as MonitorHealth : null
        if (!c.signal.aborted) setReport(data?.campaign === campaign && data?.states ? data : undefined)
      } catch {
        if (!c.signal.aborted) setReport(undefined)
      } finally {
        if (!c.signal.aborted) timer = window.setTimeout(refresh, 15000)
      }
    }
    void refresh()
    return () => { c.abort(); window.clearTimeout(timer) }
  }, [wallet, scope, campaign])
  const states = Object.values(report?.states ?? {})
  const current = selected && report?.states[selected]
  return <button type="button" className="st-paper" onClick={() => open(selected ?? '')}
    title={current ? current.state + ' · ' + current.reason : 'Strategy Health in System'}>
    Health ↗ {report && report.at && Date.now() - report.at <= report.maxAge
      ? report.mode + ' · ' + states.filter(m => !m.proposed && m.state === 'Healthy').length + ' healthy · ' +
        states.filter(m => m.state === 'Warming up').length + ' warming · ' + states.filter(m => m.proposed).length +
        ' holds · ' + states.filter(m => m.blocked).length + ' blocked'
      : '· awaiting data'}
  </button>
}

function ApprovedPanel({
  feed,
  coverage,
  rowsRef,
  registry: r,
  onPick,
  openPortfolio,
  wallet, onOpenHealth,
  receipt,
}: {
  feed: StrategyFeed
  coverage: ResearchCoverage | null
  rowsRef: MutableRefObject<Map<string, HTMLElement>>
  registry: Registry
  onPick: (id: string) => void
  wallet?: string
  onOpenHealth: (id: string) => void
  openPortfolio: () => void
  receipt?: string
}) {
  const snapshot = feed.snapshot!
  const listRef = useRef<HTMLDivElement>(null)
  const catalog = coverage?.catalog
  const {
    search,
    setSearch,
    activeFilter,
    setCoverageFilter,
    sort,
    setSort,
    setPageSize,
    currentPage,
    lastPage,
    offset,
    entries,
    filtered,
    item,
  } = r
  useLayoutEffect(() => {
    const head = listRef.current
    const body = head?.closest<HTMLElement>('.strategy-window-body')
    if (!head || !body) return
    const measure = () => {
      if (!body.clientHeight) return
      const heading = body.querySelector<HTMLElement>('.st-list-heading')?.offsetHeight ?? 23
      const pager = body.querySelector<HTMLElement>('.st-pagination')?.offsetHeight ?? 26
      const row = body.querySelector<HTMLElement>('.st-ledger-row')?.offsetHeight || 26
      setPageSize(Math.max(1, Math.floor((body.clientHeight - head.offsetHeight - heading - pager) / row)))
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(body)
    observer.observe(head)
    return () => observer.disconnect()
  }, [])

  function registerRow(id: string, el: HTMLElement | null) {
    if (el) rowsRef.current.set(id, el)
    else rowsRef.current.delete(id)
  }
  return (
    <div className="st-monitor">
      <div className="st-ledger-head" ref={listRef}>
        <StockReport universe={snapshot.stockUniverse} />
        <div className="st-section-line">
          <span className="st-kicker" role="status">
            {receipt ? <strong className="st-receipt">✓ Aprovada · {receipt}</strong> : 'Approved strategies'}
          </span>
          {feed.mode === 'local' && <HealthLink key={wallet} wallet={wallet} campaign={snapshot.campaignId} selected={item?.id} open={onOpenHealth} />}
          <button
            type="button"
            onClick={openPortfolio}
            aria-label="Open positions in Flow"
            className="st-paper"
            data-status={snapshot.monitorStatus}
            title={
              snapshot.monitorUpdatedAt
                ? 'Open Flow · Monitor heartbeat ' + displayTime(snapshot.monitorUpdatedAt)
                : 'Open positions in Flow'
            }
          >
            <i /> {feed.mode === 'local' ? 'Monitor · ' + prettyState(snapshot.monitorStatus) : 'Flow'} ↗
          </button>
        </div>
        <dl className="st-ledger-count" aria-label="Campaign counts">
          <div className="st-registry-total">
            <dt>in registry</dt>
            <dd>
              <strong>{count.format(snapshot.approved.length)}</strong>
            </dd>
          </div>
          <div>
            <dt>Strategies tested</dt>
            <dd>{snapshot.tested == null ? '—' : count.format(snapshot.tested)}</dd>
          </div>
          <div>
            <dt>Contracts processed</dt>
            <dd>
              {snapshot.processed == null ? '—' : count.format(snapshot.processed)}
              {snapshot.total != null && ' / ' + count.format(snapshot.total)}
            </dd>
          </div>
          {snapshot.monitorApproved != null && (
            <div className="st-watchlist-count" title="Approved count reported by the paper Monitor">
              <dt>Paper watchlist</dt>
              <dd>{count.format(snapshot.monitorApproved)}</dd>
            </div>
          )}
        </dl>
        <div className="st-registry-filters">
          <label className="st-filter">
            <FiSearch />
            <input
              type="search"
              aria-label="Filter approved strategies"
              placeholder="Filter by contract or strategy…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </label>
          {coverage &&
            (catalog ? (
              <select
                aria-label={'Cobertura de contratos · ' + coverage.label}
                value={activeFilter}
                onChange={(e) => setCoverageFilter(e.target.value)}
              >
                <option value="all">{coverage.label} · Todos</option>
                <option value="paired">Com par BingX</option>
                <option value="excluded">Excluídos na BingX</option>
              </select>
            ) : (
              <span className="st-coverage-notice">
                {coverage.label} · {coverage.notice}
              </span>
            ))}
        </div>
      </div>
      <div
        className="st-list"
        role="group"
        aria-label="Approved strategy registry"
        data-coverage-column={!!catalog}
      >
        <div className="st-list-cols st-list-heading">
          <span>Contract</span>
          <span>Strategy</span>
          {catalog && <span title={'Cobertura de contratos · ' + coverage?.label}>BingX</span>}
          <span>Trades</span>
          <button
            type="button"
            aria-label="Ordenar por PF líquido"
            onClick={() => setSort(sort === 0 ? -1 : sort === -1 ? 1 : 0)}
          >
            PF {sort === 0 ? '↕' : sort === 1 ? '↑' : '↓'}
          </button>
        </div>
        {entries.map((row) => (
          <button
            className={
              'st-list-cols st-ledger-row' +
              (item?.id === row.id ? ' selected' : '') +
              (r.over?.id === row.id ? ' over' : '')
            }
            key={row.id}
            data-strategy-id={row.id}
            ref={(el) => registerRow(row.id, el)}
            title={
              row.id +
              ' · PF ' +
              pfText(row) +
              ' · ' +
              tradeText(row) +
              ' trades' +
              (shortSample(row) ? ' · Amostra curta' : '')
            }
            onPointerEnter={(e) => {
              if (r.mode === 'coasting' && !r.focus && e.pointerType !== 'touch') r.hover(row.id)
            }}
            onPointerLeave={() => r.hover(undefined)}
            aria-label={'Inspect ' + row.id}
            aria-description={[
              'PF ' + pfText(row),
              tradeText(row) + ' trades',
              shortSample(row) && 'Amostra curta',
              catalog && contractListing(catalog, row.symbol).detail,
            ]
              .filter(Boolean)
              .join(' · ')}
            aria-pressed={item?.id === row.id}
            onClick={() => onPick(row.id)}
          >
            <span>{row.symbol}</span>
            <span>{prettyName(row)}</span>
            {catalog && <CoverageCell catalog={catalog} symbol={row.symbol} />}
            <span className="st-trades" data-short={shortSample(row)}>
              {tradeText(row)}
            </span>
            <span className="st-pf" data-neutral={factorWeight(row.profitFactor) === null}>
              {pfText(row)}
            </span>
          </button>
        ))}
        {!entries.length && (
          <p className="st-empty-ledger">
            {search || activeFilter !== 'all'
              ? 'No matches for this filter.'
              : 'Awaiting the first approved strategy.'}
          </p>
        )}
      </div>
      {filtered.length > 0 && (
        <div className="st-pagination">
          <span>
            {offset + 1}–{offset + entries.length} of {count.format(filtered.length)}
          </span>
          <div>
            <button
              disabled={!currentPage}
              onClick={() => r.setPage(currentPage - 1)}
              aria-label="Previous approved strategies"
            >
              <FiChevronLeft />
            </button>
            <button
              disabled={currentPage >= lastPage}
              onClick={() => r.setPage(currentPage + 1)}
              aria-label="Next approved strategies"
            >
              <FiChevronRight />
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

function CoverageCell({ catalog, symbol }: { catalog: BingxCatalog; symbol: string }) {
  const listing = contractListing(catalog, symbol)
  return (
    <span title={listing.detail} data-coverage={listing.state}>
      {listing.label}
    </span>
  )
}

export default function StrategyDesk({
  execution,
  onOpenPositions,
  onOpenHealth,
  feed,
  layout,
  paper,
  research,
  workers,
}: {
  research: ResearchSession
  workers: WorkerControls
  feed: StrategyFeed
  layout: StrategyLayout
  paper: PaperFeed
  execution: ExecutionFeed
  onOpenPositions: () => void
  onOpenHealth: (id: string) => void
}) {
  const controller = feed.mode === 'local' ? workers.displayStatus : null
  const reset = controller?.lastCommand?.action === 'reset' || controller?.factory.state === 'resetting'
  const awaitingSnapshot =
    !!controller?.lastResetRevision &&
    (!controller.campaignId || controller.campaignId !== feed.snapshot?.campaignId)
  const campaignWait = reset
    ? 'Aguardando nova pesquisa.'
    : awaitingSnapshot
      ? 'Aguardando a nova campanha.'
      : feed.mode === 'local' && !controller && !workers.readError
        ? 'Consultando a campanha…'
        : null
  const visibleFeed = campaignWait ? { ...feed, snapshot: null, canReplay: false } : feed
  const { snapshot } = visibleFeed
  const coverage = snapshot?.stockUniverse ? null : researchCoverage(
    feed.mode,
    execution.view.venue,
    execution.account,
    execution.status?.live?.catalogs,
    Boolean(execution.readError || execution.status?.liveError),
  )
  const sessionKey = [feed.mode, feed.session, snapshot?.campaignId].join('/')

  const mode = campaignMotion(
    visibleFeed,
    !!controller?.monitorPaused && controller.campaignId === snapshot?.campaignId,
  )
  const registry = useRegistry(snapshot, coverage, mode, sessionKey)
  const preview = registry.item
  const [saving, setSaving] = useState(false)
  const motion = saving ? 'eco' : 'auto'
  const [clock] = useState(() => new OrbitClock())
  const [history] = useState(() => new ApprovalHistory())
  const [flights, setFlights] = useState<ApprovalFlight[]>([])
  const [receipt, setReceipt] = useState<ApprovalFlight>()
  const orbitSource = useRef<OrbitSource | null>(null)
  const rows = useRef(new Map<string, HTMLElement>())
  const followRow = useRef(false)
  useLayoutEffect(() => {
    if (followRow.current && preview) rows.current.get(preview.id)?.focus({ preventScroll: true })
    followRow.current = false
  })
  const getSource = useCallback<OrbitSource>(
    (id, target, anchor) => orbitSource.current?.(id, target, anchor) ?? null,
    [],
  )
  const getTarget = useCallback((id: string) => rows.current.get(id) ?? null, [])
  const arrive = useCallback((event: ApprovalFlight) => {
    setFlights((old) => old.filter((f) => f.eventId !== event.eventId))
    setReceipt((old) => (old?.eventId === event.eventId ? undefined : old))
  }, [])
  const eligible =
    !!snapshot &&
    !feed.loading &&
    !feed.error &&
    layout.visible.factory &&
    layout.visible.monitor &&
    !layout.focus
  useLayoutEffect(() => {
    setFlights([])
    setReceipt(undefined)
  }, [sessionKey])
  useLayoutEffect(() => {
    const events = history.read(sessionKey, snapshot, !!feed.incremental, feed.mode === 'local')
    if (!eligible || document.hidden || window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      setFlights((old) => (old.length ? [] : old))
      setReceipt(undefined)
      return
    }
    const visible = events.filter((event) => rows.current.has(event.strategyId))
    if (visible.length) setFlights((old) => [...old, ...visible].slice(0, 4))
  }, [sessionKey, snapshot, feed.mode, feed.incremental, eligible, history])
  const signal =
    feed.mode === 'local'
      ? paper.portfolio?.signals?.find(
          (row) => row.campaignId === snapshot?.campaignId && row.strategyId === preview?.id,
        )
      : undefined
  function pick(id: string) {
    registry.pick(id)
    const narrow = window.matchMedia('(max-width: 750px)').matches
    if (mode === 'coasting' && (!layout.visible.factory || layout.focus === 'monitor' || narrow)) {
      layout.open('factory')
      return
    }
    if (!layout.visible.setup || layout.focus === 'monitor' || narrow) layout.open('setup')
  }
  const waiting = (
    <div className="st-loading" role="status">
      {campaignWait ?? (feed.loading
        ? feed.mode === 'replay' ? 'Reading campaign recording…' : 'Reading local snapshot…'
        : 'Strategy data unavailable.')}
    </div>
  )
  return (
    <div
      className="st-desk"
      onKeyDown={(event) => {
        const target = event.target as HTMLElement
        if (
          event.defaultPrevented ||
          event.altKey ||
          event.metaKey ||
          event.ctrlKey ||
          event.shiftKey ||
          target.closest('input,textarea,select,[contenteditable]')
        )
          return
        if (event.key === 'Escape' && registry.focus) {
          event.preventDefault()
          event.stopPropagation()
          registry.exit()
        } else if (
          mode === 'coasting' &&
          target.closest(
            '.strategy-orb,.st-lens,.st-ledger-row,.st-inspect,[data-strategy-window="factory"]:focus',
          ) &&
          ['ArrowLeft', 'ArrowRight'].includes(event.key)
        ) {
          event.preventDefault()
          followRow.current = !!target.closest('.st-ledger-row')
          registry.step(event.key === 'ArrowRight' ? 1 : -1)
        }
      }}
    >
      <StrategyWindows layout={layout}>
        {{
          actions: (
            <CampaignActions
              feed={visibleFeed}
              workers={workers}
              research={research}
              paper={paper.portfolio}
              wallets={execution.status?.paper}
            />
          ),
          setup: !snapshot ? (
            waiting
          ) : preview ? (
            <StrategyDetails
              registry={registry}
              inspect={() => {
                if (registry.focus) registry.exit()
                else {
                  registry.pick(preview.id)
                  if (!layout.visible.factory || layout.focus || window.matchMedia('(max-width: 750px)').matches)
                    layout.open('factory')
                }
              }}
              item={preview}
              snapshot={snapshot}
              signal={signal}
              coverage={coverage}
            />
          ) : (
            <div className="st-record-details st-pending-rules">
              <p className="st-muted">
                {snapshot.approved.length
                  ? 'Select an approved strategy to inspect its setup.'
                  : 'Awaiting the first approved strategy.'}
              </p>
              {!snapshot.approved.length && !!snapshot.conditions.length && (
                <>
                  <h4 className="st-kicker">Campaign approval conditions</h4>
                  <ul className="st-conditions">
                    {snapshot.conditions.map((condition) => (
                      <li key={condition}>
                        <i />
                        {condition}
                      </li>
                    ))}
                  </ul>
                  {snapshot.rule && (
                    <details className="st-rule">
                      <summary>Entry rule</summary>
                      <p>{snapshot.rule}</p>
                    </details>
                  )}
                </>
              )}
            </div>
          ),
          factory: (
            <FactoryPanel
              feed={visibleFeed}
              sourceRef={orbitSource}
              registry={registry}
              clock={clock}
              motion={motion}
              onSavingChange={setSaving}
            />
          ),
          monitor: snapshot ? (
            <ApprovedPanel
              key={sessionKey}
              feed={visibleFeed}
              coverage={coverage}
              registry={registry}
              rowsRef={rows}
              onPick={pick}
              receipt={receipt && snapshot.approved.find((row) => row.id === receipt.strategyId)?.symbol}
              openPortfolio={onOpenPositions}
              onOpenHealth={onOpenHealth} wallet={execution.status?.paper?.activeWalletId ?? undefined}
            />
          ) : (
            waiting
          ),
        }}
      </StrategyWindows>
      <ApprovalFlights
        flights={flights}
        getSource={getSource}
        getTarget={getTarget}
        clock={clock}
        motion={motion}
        onImpact={setReceipt}
        onArrive={arrive}
      />
    </div>
  )
}
