import { useEffect, useMemo, useState } from 'react'
import type { ExecutionFeed } from '../execution/useExecution'
import type { PositionProjection } from '../flow/positions/types'
import type { PaperFeed } from '../strategies/data/usePaperPortfolio'
import { useCampaignScope } from '../research/campaignScope'
import { StockReport } from '../research/StockReport'
import { selectedStockCampaign, stockVenue } from '../research/stockUniverse'
import { EvidenceReader } from '../validation/Evidence'
import { WindowShell } from '../workspace/WindowShell'
import { WindowSurface } from '../workspace/WindowSurface'
import { Financial, Risk } from './Account'
import { Strategy, rankLabel } from './Strategy'
import { Health, modeName } from './Health'
import { Market } from './Market'
import { Chart } from './Chart'
import { systemTools, type Panel, type useSystemLayout } from './layout'
import { day, emptyFilter, matches, signalVenue, type Filter, type Source } from './model'
import { ranking, openResults } from './analytics'
import { useBook } from './data'
import { Note, stamp } from './ui'
import './system.css'

const tabs: Record<Panel, string[]> = {
  financial: ['Overview', 'Equity History', 'Trading History', 'Capital & Costs'],
  risk: ['Exposure', 'Limits', 'Drawdown'],
  strategy: ['Adherence', 'Quality', 'Attribution', 'Ranking', 'Health'],
  regime: ['Regime', 'Bias', 'Exhaustion', 'Validation', 'Signal Context'],
  'strategy-chart': [],
}
type Props = {
  healthTarget?: string
  layout: ReturnType<typeof useSystemLayout>
  execution: ExecutionFeed
  paper: PaperFeed
  projection: PositionProjection
  onLauncher: () => void
}

export function SystemWindows(props: Props) {
  const { execution: e, paper, projection: p } = props
  const scope = useCampaignScope()
  const wallet = e.status?.paper?.activeWalletId
  const simulated = e.view.venue === 'paper'
  const portfolio = simulated && wallet && wallet === paper.portfolio?.walletId ? paper.portfolio : undefined
  const stocks = selectedStockCampaign(portfolio ?? null, e)?.universe
  const live = simulated ? undefined : e.account
  const key = JSON.stringify([
    scope,
    p.scope,
    simulated ? wallet : null,
    live?.campaignId ?? portfolio?.campaignId,
    live?.researchRequestId,
    stocks?.revision,
    portfolio?.replayMs != null,
  ])
  const at = portfolio?.replayMs ?? p.asOf
  const source: Source | undefined =
    scope &&
    at &&
    (simulated ? portfolio : live && scope === [live.venue, live.environment, live.id].join('/'))
      ? {
          scope,
          wallet: simulated ? wallet! : '',
          at,
          since: 0,
          replay: portfolio?.replayMs != null,
          projection: p,
          paper: portfolio,
          live,
          label: simulated
            ? (portfolio?.replayMs != null ? 'PAPER REPLAY · ' : 'PAPER · ') + wallet +
              (stocks ? ' · ' + stockVenue[stocks.source] + ' → ' + stockVenue[stocks.destination] : '')
            : 'LIVE · ' + p.venue + ' · ' + p.environment + ' · ' + p.account,
        }
      : undefined
  return <Desk key={key} {...props} source={source} />
}

function Desk({
  layout,
  onLauncher,
  projection: p,
  source: input,
  healthTarget,
  execution,
  paper,
}: Props & { source?: Source }) {
  const [period, setPeriod] = useState(30)
  const [tab, setTab] = useState<Record<Panel, number>>({
    financial: 0,
    risk: 0,
    strategy: healthTarget != null ? 4 : 0,
    regime: 0,
    'strategy-chart': 0,
  })
  const [healthFilter, setHealthFilter] = useState(healthTarget ?? '')
  const [selected, select] = useState<string[]>([])
  const [filter, restrict] = useState<Filter>(emptyFilter)
  const [foreground, show] = useState(!document.hidden)
  useEffect(() => {
    const change = () => show(!document.hidden)
    document.addEventListener('visibilitychange', change)
    return () => document.removeEventListener('visibilitychange', change)
  }, [])
  const source = useMemo(
    () => input && { ...input, since: period ? Math.max(0, input.at - day * period) : 0 },
    [input, period],
  )
  const active = foreground && layout.openCount > 0
  const { book, error } = useBook(source, active && !!source, period)
  const results = source ? openResults(source) : '[]'
  const ranks = useMemo(() => (book ? ranking(book, results) : []), [book?.trades, book?.refs, results])
  const trades = useMemo(() => book?.trades.filter((t) => matches(t, filter)) ?? [], [book?.trades, filter])
  const activeSymbols = JSON.stringify(p.positions.filter((r) => r.status === 'open').map((r) => r.symbol))
  const venue = source && signalVenue(source)
  const symbols = useMemo(
    () => [
      ...new Set([
        venue === 'bingx' ? 'BTC-USDT' : 'BTCUSDT',
        ...(JSON.parse(activeSymbols) as string[]),
        ...ranks.map((r) => r.symbol),
        ...(book?.trades ?? []).map((t) => t.symbol),
      ]),
    ],
    [activeSymbols, ranks, book?.trades, venue],
  )
  const chosen = useMemo(() => selected.filter((k) => ranks.some((r) => r.key === k)), [selected, ranks])
  const toggle = (key: string) =>
    select((items) => (items.includes(key) ? items.filter((v) => v !== key) : [...items, key]))
  const selection = { ranks, selected: chosen, toggle }
  const waiting = !execution.status || (execution.view.venue === 'paper' && paper.loading)
  const status =
    error ??
    (!source
      ? waiting
        ? 'Loading…'
        : 'Unavailable · select account or refresh worker'
      : !book
        ? 'Loading ledger…'
        : p.sync)
  function filters() {
    return (
      <div className="sys-tools">
        <select
          aria-label="Trade origin"
          value={filter.origin}
          onChange={(e) => restrict({ ...filter, origin: e.target.value })}
        >
          <option value="">All origins</option>
          {['monitor', 'manual', 'unknown', 'external'].map((o) => (
            <option key={o}>{o}</option>
          ))}
        </select>
        <select
          aria-label="Trade instrument"
          value={filter.symbol}
          onChange={(e) => restrict({ ...filter, symbol: e.target.value })}
        >
          <option value="">All contracts</option>
          {symbols.map((o) => (
            <option key={o}>{o}</option>
          ))}
        </select>
        <select
          aria-label="Trade strategy"
          value={filter.key}
          onChange={(e) => restrict({ ...filter, key: e.target.value })}
        >
          <option value="">All strategies</option>
          {ranks.map((r) => (
            <option key={r.key} value={r.key}>
              {rankLabel(r)}
            </option>
          ))}
        </select>
        <button onClick={() => restrict(emptyFilter)}>Clear</button>
      </div>
    )
  }
  return (
    <WindowSurface workspace={layout} onLauncher={onLauncher} label="System intelligence">
      {(id, placement) => {
        const { name, description, Icon } = systemTools.find((t) => t.id === id)!
        const visible = active && (!layout.state.focus || layout.state.focus === id)
        const index = tab[id]
        const filtered =
          (id === 'financial' && index === 2) || (id === 'strategy' && (index === 1 || index === 2))
        return (
          <WindowShell
            key={id}
            id={id}
            title={name}
            workspace={layout}
            caption={description}
            icon={<Icon size={15} />}
            {...placement}
          >
            <div className="sys-panel">
              <div className="sys-tabs">
                {tabs[id].map((label, i) => (
                  <button
                    key={label}
                    aria-pressed={i === index}
                    onClick={() => setTab((old) => ({ ...old, [id]: i }))}
                  >
                    {label}
                  </button>
                ))}
                {id === 'strategy' && <EvidenceReader />}
                {id === 'strategy-chart' && <b>CONFIRMED FILLS · UTC</b>}
                {id !== 'regime' && !(id === 'strategy' && index === 4) && (
                  <select
                    aria-label="System history period"
                    value={period}
                    onChange={(e) => {
                      setPeriod(Number(e.target.value))
                      restrict(emptyFilter)
                    }}
                  >
                    <option value="1">24H</option>
                    <option value="7">7D</option>
                    <option value="30">30D</option>
                    <option value="90">90D</option>
                    <option value="0">ALL</option>
                  </select>
                )}
              </div>
              <div className="sys-scroll" key={id === 'financial' ? index : id}>
                {filtered && filters()}
                {!source ? (
                  <Note>{p.message || status}</Note>
                ) : visible || id === 'strategy-chart' ? (
                  <>
                    {id === 'strategy' && <StockReport universe={selectedStockCampaign(paper.portfolio, execution)?.universe} />}
                    {id === 'financial' && (
                      <Financial
                        key={filtered ? JSON.stringify(filter) : index}
                        source={source}
                        book={book}
                        trades={filtered ? trades : (book?.trades ?? [])}
                        tab={index}
                      />
                    )}
                    {id === 'risk' && <Risk source={source} book={book} tab={index} />}
                    {id === 'strategy' && book && index === 4 && (
                      <Health
                        source={source}
                        health={book.health}
                        ranks={ranks}
                        initial={healthFilter}
                        stale={!!error || p.sync === 'stale'}
                        inspect={(key) => {
                          if (!chosen.includes(key)) toggle(key)
                          layout.open('strategy-chart')
                        }}
                      />
                    )}
                    {id === 'strategy' && book && index !== 4 && (
                      <Strategy
                        {...selection}
                        health={book.health}
                        inspectHealth={(id) => {
                          setHealthFilter(id)
                          setTab((t) => ({ ...t, strategy: 4 }))
                        }}
                        trades={trades}
                        tab={index}
                        source={source}
                        open={() => layout.open('strategy-chart')}
                      />
                    )}
                    {id === 'regime' && visible && (
                      <Market source={source} tab={index} symbols={symbols} health={book?.health} context={book?.context} />
                    )}
                    {id === 'strategy-chart' && book && (
                      <Chart {...selection} source={source} book={book} active={visible} />
                    )}
                    {!book && id !== 'regime' && <Note>{status}</Note>}
                    {book && book.missing > 0 && id !== 'regime' && (
                      <Note>
                        {book.missing} account fills without a verified trade link. Excluded from markers and
                        strategy attribution.
                      </Note>
                    )}
                    {book?.divergent && !p.message && (
                      <Note>
                        Logical positions differ from the exchange snapshot. Unconfirmed lots excluded.
                      </Note>
                    )}
                    {p.message && <Note>{p.message}</Note>}
                  </>
                ) : null}
              </div>
              <footer>
                <span title={source?.label}>
                  {source?.label ?? 'No context'} · {stamp(source?.at ?? p.asOf).slice(0, 19)} UTC
                  {book?.health &&
                    ' · ' +
                      modeName(book.health.risk.mode) +
                      ' v' +
                      book.health.risk.version +
                      ' · ' +
                      book.health.risk.campaign}
                </span>
                <b className={status === 'ready' ? 'positive' : ''}>{status}</b>
              </footer>
            </div>
          </WindowShell>
        )
      }}
    </WindowSurface>
  )
}
