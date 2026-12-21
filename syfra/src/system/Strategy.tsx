import { useState } from 'react'
import { cumulative, group, performance, ratio, type Rank } from './analytics'
import { frames, strategyKey, type Source, type Trade, type Value } from './model'
import { stockVenue } from '../research/stockUniverse'
import { fmt, Head, Metrics, money, Note, stamp, Table, Trace, zone } from './ui'

export interface Selection {
  ranks: Rank[]
  selected: string[]
  toggle: (id: string) => void
}
export const rankLabel = (r: Rank) =>
  [r.symbol, r.ref?.source && stockVenue[r.ref.source], r.name, r.ref?.version, r.campaign?.slice(-8)].filter(Boolean).join(' · ')
export const search = (r: Rank, query: string) =>
  [rankLabel(r), r.id, r.campaign].join(' ').toLowerCase().includes(query.trim().toLowerCase())

type Inspect = { health?: import('./Health').HealthReport; inspectHealth: (id: string) => void }
function Ranking({
  ranks,
  selected,
  toggle,
  open,
  health,
  inspectHealth,
}: { open: () => void } & Selection & Inspect) {
  const states = new Map(health?.items.map((m) => [
    strategyKey({ strategy: m.strategy, symbol: m.symbol, campaign: health.risk.campaign }),
    m.inactive ? 'Archived' : m.state,
  ]))
  const [query, set] = useState('')
  const [sort, order] = useState({ column: 8, sign: -1 })
  const columns: [string, (r: Rank) => string | Value][] = [
    ['Name', (r) => r.name],
    ['Version', (r) => r.ref?.version ?? null],
    ['Contract', (r) => r.symbol],
    ['TF', (r) => r.ref?.minutes ?? null],
    ['Trades', (r) => r.stats.count],
    ['Win %', (r) => r.stats.win],
    ['PF', (r) => r.stats.pf],
    ['Ref PF', (r) => r.ref?.pf ?? null],
    ['Net', (r) => r.stats.net],
    ['DD', (r) => r.stats.dd],
    ['ID', (r) => r.id],
    ['Campaign', (r) => r.campaign],
  ]
  const value = columns[sort.column][1]
  const rows = ranks
    .filter((r) => search(r, query))
    .sort((a, b) => {
      const x = value(a),
        y = value(b)
      if (x == null || y == null) return Number(x == null) - Number(y == null)
      return sort.sign * (typeof x === 'string' ? x.localeCompare(String(y)) : x - Number(y))
    })
  return (
    <>
      <div className="sys-tools">
        <input
          aria-label="Search ranking"
          placeholder="Search ID, name, contract…"
          value={query}
          onChange={(e) => set(e.target.value)}
        />
        <button className="sys-cta" onClick={open} disabled={!selected.length}>
          VIEW CHART ({selected.length})
        </button>
      </div>
      <Table
        key={query}
        headers={[
          '',
          'Health',
          ...columns.map(([name], column) => (
            <button onClick={() => order({ column, sign: sort.column === column ? -sort.sign : -1 })}>
              {name}
              {column === sort.column ? (sort.sign > 0 ? ' ↑' : ' ↓') : ''}
            </button>
          )),
        ]}
        items={rows}
        selected={(r) => selected.includes(r.key)}
        cells={(r) => [
          <input
            type="checkbox"
            checked={selected.includes(r.key)}
            aria-label={'Select ' + rankLabel(r)}
            onChange={() => toggle(r.key)}
          />,
          !health ? (
            'Awaiting'
          ) : r.campaign !== health.risk.campaign ? (
            'History'
          ) : (
            <button onClick={() => inspectHealth(r.id)}>{states.get(r.key) ?? 'Awaiting'} ↗</button>
          ),
          <span title={rankLabel(r)}>{r.name}</span>,
          r.ref?.version ?? 'N/A',
          r.ref?.source ? stockVenue[r.ref.source] + ' · ' + r.symbol : r.symbol,
          frames[r.ref?.minutes ?? 0] ?? 'N/A',
          r.stats.count,
          fmt(r.stats.win),
          fmt(r.stats.pf),
          fmt(r.ref?.pf),
          money(r.stats.net),
          fmt(r.stats.dd),
          r.id,
          r.campaign,
        ]}
      />
      <Note>
        Net / peak-to-trough DD in USDT · closed trades. Ref PF is the matching Factory OOS reference. N/A ·
        absent reference, incomplete costs or undefined ratio.
      </Note>
    </>
  )
}

export function Strategy({
  tab,
  source: s,
  trades,
  ranks,
  selected,
  toggle,
  health,
  inspectHealth,
  open,
}: { tab: number; source: Source; trades: Trade[]; open: () => void } & Selection & Inspect) {
  const [key, set] = useState('')
  const [mode, assign] = useState('Strategy')
  if (tab === 3) return <Ranking {...{ ranks, selected, toggle, open, health, inspectHealth }} />
  const closed = trades.filter((t) => t.closed != null)
  if (tab === 2) {
    const keys: Record<string, (t: Trade) => string> = {
      Strategy: (t) =>
        t.strategy
          ? [t.symbol, t.strategy, t.campaign].filter(Boolean).join(' · ')
          : t.origin === 'manual'
            ? 'Manual'
            : 'Unattributed',
      Contract: (t) => t.symbol,
      Side: (t) => t.side,
      Origin: (t) => t.origin,
      Hour: (t) => String(new Date(t.closed!).getHours()).padStart(2, '0') + ':00',
      Exit: (t) => t.reason ?? 'Unattributed',
    }
    const rows = [...group(closed, keys[mode])].map(([id, items]) => ({ id, ...performance(items) }))
    return (
      <>
        <div className="sys-tools">
          {Object.keys(keys).map((name) => (
            <button aria-pressed={mode === name} onClick={() => assign(name)}>
              {name}
            </button>
          ))}
        </div>
        <Head note={closed.length + ' closes · ' + zone}>Net attribution · USDT</Head>
        <Table
          items={rows}
          headers={[mode, 'Trades', 'Known', 'Net', 'Win %', 'PF']}
          cells={(r) => [r.id, r.count, r.known, money(r.net), fmt(r.win), fmt(r.pf)]}
        />
        <Note>N/A · unassigned funding or fees. Unlinked fills remain in account cash flows.</Note>
      </>
    )
  }
  if (tab === 1) {
    const a = performance(trades)
    return (
      <>
        <Metrics
          items={[
            ['Winners', a.gains.length, fmt(a.positive) + ' USDT'],
            ['Losers', a.losses.length, fmt(-a.negative) + ' USDT'],
            ['Known net', a.known + ' / ' + a.count, 'closed trades'],
            ['Max wins', fmt(a.wins)],
            ['Max losses', fmt(a.fails)],
            ['Expectancy', fmt(a.expectancy), 'USDT / trade'],
          ]}
        />
        <Head note="closed · known USDT">Distribution</Head>
        {a.gains.length + a.losses.length > 0 && (
          <div className="sys-mix">
            <i style={{ width: ratio(a.gains.length, a.gains.length + a.losses.length, 100) + '%' }} />
          </div>
        )}
        <Table
          items={['Gain', 'Flat', 'Loss']}
          headers={['Outcome', 'N', 'Mean', 'Min', 'Max']}
          cells={(label, i) => {
            const values =
              i === 0
                ? a.gains
                : i === 1
                  ? Array(a.known - a.losses.length - a.gains.length).fill(0)
                  : a.losses
            return [
              label,
              values.length,
              fmt(
                ratio(
                  values.reduce((x, y) => x + y, 0),
                  values.length,
                ),
              ),
              fmt(values.length ? values.reduce((x, y) => Math.min(x, y)) : null),
              fmt(values.length ? values.reduce((x, y) => Math.max(x, y)) : null),
            ]
          }}
        />
        <Note>
          MAE/MFE in R and slippage N/A · no verified excursions, initial risk or decision quote per trade.
          Streaks require all net outcomes.
        </Note>
      </>
    )
  }
  const r = ranks.find((r) => r.key === key) ?? ranks.find((r) => r.stats.count) ?? ranks[0]
  if (!r) return <Note>No attributed strategies for this account.</Note>
  const a = r.stats,
    ref = r.ref?.metadataOnly ? undefined : r.ref
  const comparable = ref && ref.start === s.since && ref.end === s.at + 1 && ref.trades === a.count
  const rows: [string, Value, Value][] = [
    ['Trades', a.count, ref?.trades ?? null],
    ['Win %', a.win, null],
    ['PF', a.pf, ref?.pf ?? null],
    ['Payoff', a.payoff, null],
    ['Expectancy · USDT', a.expectancy, ratio(ref?.result ?? null, ref?.trades ?? null)],
    ['Net · USDT', a.net, ref?.result ?? null],
    ['Return %', null, ratio(ref?.result ?? null, ref?.capital ?? null, 100)],
    ['DD · USDT', a.dd, null],
    ['DD %', null, ref?.dd ?? null],
    ['Win streak', a.wins, null],
    ['Loss streak', a.fails, null],
  ]
  return (
    <>
      <select aria-label="Adherence strategy" value={r.key} onChange={(e) => set(e.target.value)}>
        {ranks.map((item) => (
          <option key={item.key} value={item.key}>
            {rankLabel(item)}
          </option>
        ))}
      </select>
      <Head
        note={
          ref
            ? stamp(ref.start).slice(0, 10) + ' → ' + stamp(ref.end).slice(0, 10) + ' UTC'
            : 'No compatible reference'
        }
      >
        {s.live ? 'Live' : 'Paper'} × Backtest
      </Head>
      <Table
        items={rows}
        headers={['Measure', 'Observed', 'OOS ref', '|Δ|']}
        cells={([name, x, y]) => [
          name,
          fmt(x),
          fmt(y),
          fmt(comparable && x != null && y != null ? Math.abs(x - y) : null),
        ]}
      />
      <Head note={a.known + ' / ' + a.count + ' net results'}>Observed · USDT</Head>
      <Trace points={cumulative(r.rows)} />
      <Note>
        {!comparable ? 'Δ N/A · unmatched horizon or sample. ' : ''}No engine tolerances, expected band or
        strategy equity series. Missing inputs remain N/A.
      </Note>
    </>
  )
}
