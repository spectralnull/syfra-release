import { RoiDetails } from '../execution/RoiTarget'
import { useEffect, useMemo, useState } from 'react'
import { cumulative, performance, ratio, type Rank } from './analytics'
import { executionSymbol, frames, type Book, type Source, type Trade } from './model'
import { SignalMarket } from './Market'
import { StockRouteDetails } from '../research/StockReport'
import { routeInUniverse } from '../research/stockUniverse'
import { Price, lineColor } from './Price'
import { rankLabel, search, type Selection } from './Strategy'
import { fmt, Head, Metrics, money, Note, price, stamp, Table, Trace } from './ui'

export function Chart({
  source,
  book,
  ranks,
  selected,
  toggle,
  active,
}: { source: Source; book: Book; active: boolean } & Selection) {
  const [actual, showActual] = useState(true)
  const [shadow, showShadow] = useState(false)
  const [query, setQuery] = useState('')
  const [contract, change] = useState('')
  const [hidden, hide] = useState<string[]>([])
  const [frame, setFrame] = useState<Record<string, number>>({})
  const [focus, choose] = useState('')
  const [center, move] = useState<{ time: number } | null>(null)
  const [page, go] = useState(0)
  const selection = useMemo(
    () => selected.map((id) => ranks.find((r) => r.key === id)).filter((r): r is Rank => !!r),
    [ranks, selected],
  )
  useEffect(() => {
    hide((previous) => previous.some((key) => !selected.includes(key))
      ? previous.filter((key) => selected.includes(key))
      : previous)
  }, [selected])
  const symbols = [...new Set(selection.map((r) => r.symbol))]
  const symbol = symbols.includes(contract) ? contract : symbols[0]
  const primary = selection.find((r) => r.symbol === symbol && !hidden.includes(r.key))
  const tf = primary?.ref?.minutes
  const minutes = frame[symbol] ?? (tf && frames[tf] ? tf : 15)
  const { shown, trades, colors, points, rows, stats } = useMemo(() => {
    const shown = selection.filter((r) => r.symbol === symbol && !hidden.includes(r.key))
    const colors = new Map<string, string>()
    for (const r of shown) for (const t of r.rows) colors.set(t.id, lineColor(selected.indexOf(r.key)))
    const trades = shown
      .flatMap((r) => r.rows)
      .sort((a, b) => (a.closed ?? Infinity) - (b.closed ?? Infinity) || a.opened - b.opened)
    return {
      shown,
      trades,
      colors,
      points: cumulative(trades),
      rows: [...trades].reverse(),
      stats: performance(trades),
    }
  }, [selection, hidden, symbol, selected])
  const members = useMemo(() => {
    const health = book.health
    if (!health) return []
    const ids = new Set(shown.filter((r) => r.campaign === health.risk.campaign).map((r) => r.id))
    return health.items.filter((m) => m.symbol === symbol && ids.has(m.strategy))
  }, [shown, symbol, book.health])
  const notes = useMemo(() => {
    const health = book.health
    if (!health) return []
    const identities = new Map(members.map((m) => [m.strategy, m.id]))
    const matches = (e: { strategy: string; identity?: string }) =>
      !!e.identity && identities.get(e.strategy) === e.identity
    const changes = health.events
      .filter((e) => matches(e) && e.state && e.state !== e.previous)
      .map((e) => ({ time: e.time, label: e.previous ? e.state : 'Start', shadow: false }))
    const sims = shadow
      ? health.signals
          .filter((e) => e.proposed && matches(e) && e.time <= source.at)
          .flatMap((e) => [
            { time: e.time, label: 'Shadow', shadow: true },
            ...(e.exitAt ? [{ time: e.exitAt, label: 'Sim exit', shadow: true }] : []),
          ])
      : []
    return changes.concat(sims)
      .filter((e) => e.time >= source.since && e.time <= source.at)
      .sort((a, b) => a.time - b.time)
  }, [members, book.health, shadow, source.since, source.at])
  const target = focus ? trades.find((t) => t.id === focus) : undefined
  function pick(t: Trade, centerPrice = false) {
    choose(t.id)
    go(Math.floor(rows.indexOf(t) / 15))
    if (centerPrice) move({ time: t.closed ?? t.opened })
  }
  return (
    <>
      <div className="sys-tools">
        <input
          aria-label="Find strategy"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Add strategy…"
        />
        <select
          aria-label="Add strategy"
          value=""
          onChange={(e) => {
            if (e.target.value) {
              toggle(e.target.value)
              setQuery('')
            }
          }}
        >
          <option value="">+ ADD STRATEGY</option>
          {ranks
            .filter((r) => !selected.includes(r.key) && search(r, query))
            .map((r) => (
              <option key={r.key} value={r.key}>
                {rankLabel(r)}
              </option>
            ))}
        </select>
        {!!symbol && (
          <select
            aria-label="Chart instrument"
            value={symbol}
            onChange={(e) => {
              change(e.target.value)
              move(null)
              choose('')
              go(0)
            }}
          >
            {symbols.map((v) => (
              <option key={v}>{v}</option>
            ))}
          </select>
        )}
      </div>
      <div className="sys-legend">
        {selection.map((r, i) => (
          <span key={r.key} title={rankLabel(r)}>
            <button
              style={{ color: lineColor(i) }}
              aria-pressed={!hidden.includes(r.key)}
              onClick={() =>
                hide((prev) => (prev.includes(r.key) ? prev.filter((k) => k !== r.key) : [...prev, r.key]))
              }
            >
              {r.symbol} · {r.name}
            </button>
            <button aria-label={'Remove ' + rankLabel(r)} onClick={() => toggle(r.key)}>
              ×
            </button>
          </span>
        ))}
      </div>
      {!symbol ? (
        <Note>Choose a strategy here or in Strategy → Ranking.</Note>
      ) : (
        <>
          {(!tf || !frames[tf]) && <Note>Native timeframe unavailable · select the display interval.</Note>}
          {(book.health || !actual) && (
            <div className="sys-tools">
              <button aria-pressed={actual} onClick={() => showActual(!actual)}>
                {source.live ? 'Real' : 'Paper'} fills {actual ? '✓' : '–'}
              </button>
              {book.health && (
                <>
                  <button aria-pressed={shadow} onClick={() => showShadow(!shadow)}>
                    Shadow {shadow ? '✓' : '–'}
                  </button>
                  Health · {book.health.risk.mode} · v{book.health.risk.version}{' '}
                  {shadow ? '· hypothetical signals only' : ''}
                </>
              )}
            </div>
          )}
          {source.paper?.stockUniverse
            ? <StockRouteDetails route={routeInUniverse(source.paper.stockUniverse, symbol)} />
            : <SignalMarket data={book.context} symbols={new Set(members.map((m) => m.ref.source))} />}
          {!executionSymbol(source, symbol) ? (
            <Note>{symbol}{source.paper?.stockUniverse ? ' · fora do catálogo da fonte. Candles indisponíveis.' :
              ' · no mapped execution contract. Execution candles unavailable.'}</Note>
          ) : (
            <Price
              source={source}
              symbol={symbol}
              minutes={minutes}
              version={book.version}
              active={active}
              setMinutes={(value) => setFrame({ ...frame, [symbol]: value })}
              trades={actual ? trades : []}
              notes={notes}
              colors={colors}
              selected={actual ? target?.id ?? '' : ''}
              choose={pick}
              center={center}
            />
          )}
          {target && (
            <div className="sys-detail">
              {target.roi && <RoiDetails goal={target.roi} due={target.exitDueMs} closed={target.closed != null} />}
              <b>
                {target.strategy} · {target.side} ·{' '}
                {target.reason ?? (target.closed ? 'exit reason N/A' : 'open')}
              </b>
              <div>
                <button onClick={() => move({ time: target.opened })}>IN {stamp(target.opened)}</button> @{' '}
                {price(target.entry)}
                {target.closed && (
                  <>
                    {' '}
                    →{' '}
                    <button onClick={() => move({ time: target.closed! })}>
                      OUT {stamp(target.closed)}
                    </button>{' '}
                    @ {price(target.exit)}
                  </>
                )}{' '}
                UTC
              </div>
              <Metrics
                items={[
                  ['Qty', price(target.qty)],
                  ['Duration', fmt(((target.closed ?? source.at) - target.opened) / 60000, ' min')],
                  ['Realized gross', fmt(target.gross), 'includes reductions'],
                  ['Fees', fmt(target.fee)],
                  ['Funding', fmt(target.funding)],
                  ['Net', money(target.net)],
                  ['R', fmt(ratio(target.net, target.risk)), 'initial risk required'],
                ]}
              />
            </div>
          )}
          <Head
            note={symbol + ' · visible strategies · ' + stats.count + ' closed · ' + fmt(stats.net) + ' USDT'}
          >
            Realized cumulative
          </Head>
          <Trace points={points} />
          <Table
            items={shown}
            headers={['Strategy', 'Closed', 'Win %', 'Net USDT', 'Open USDT']}
            cells={(r) => [r.name, r.stats.count, fmt(r.stats.win), money(r.stats.net), money(r.open)]}
          />
          <Head note="UTC · select to center · prices are VWAP">Trade history</Head>
          <Table
            items={rows}
            limit={15}
            page={page}
            setPage={go}
            headers={[
              'Strategy',
              'Side',
              'Entry',
              'Exit',
              'Qty',
              'In',
              'Out',
              'Reason',
              'Fees',
              'Funding',
              'Net',
            ]}
            selected={(t) => t.id === focus}
            select={(t) => pick(t, true)}
            cells={(t) => [
              <span style={{ color: colors.get(t.id) }}>{t.strategy}</span>,
              t.side,
              stamp(t.opened),
              t.closed ? stamp(t.closed) : 'OPEN',
              price(t.qty),
              price(t.entry),
              price(t.exit),
              t.reason ?? 'N/A',
              fmt(t.fee),
              fmt(t.funding),
              money(t.net),
            ]}
          />
          <Note>
            Closed lifetimes only · partial exits included at final close. N/A · missing costs, exit metadata
            or shared position PnL. Markers require confirmed links.
          </Note>
        </>
      )}
    </>
  )
}
