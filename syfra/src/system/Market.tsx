import { useEffect, useMemo, useRef, useState } from 'react'
import { StockReport } from '../research/StockReport'
import { stockMarket } from '../research/stockUniverse'
import { exposure as portfolioExposure, group, indicators, ratio, sum } from './analytics'
import { read, useDaily } from './data'
import type { HealthReport } from './Health'
import { day, executionSymbol, signalVenue, type SignalContext, type Source, type Value } from './model'
import { fmt, Head, Metrics, Note, price, stamp, Table, tone } from './ui'

export function correlation(a: number[], b: number[]) {
  if (a.length !== 30 || b.length !== 30) return null
  if (!a.every(Number.isFinite) || !b.every(Number.isFinite)) return null
  const mean = (x: number[]) => x.reduce((s, v) => s + v, 0) / x.length
  const x = mean(a),
    y = mean(b)
  let xx = 0,
    yy = 0,
    xy = 0
  for (let i = 0; i < a.length; i++) {
    const u = a[i] - x,
      v = b[i] - y
    xx += u * u
    yy += v * v
    xy += u * v
  }
  return ratio(xy, Math.sqrt(xx * yy))
}

type Roster = { campaign: string; at: number; expires: number; symbols: string[] }

// The worker checkpoint can be ahead of the account snapshot. Bridge that
// gap only for instrument names, never for decisions, prices or exposure.
function marketRoster(health: HealthReport): Roster | undefined {
  const { campaign, reconciled, policy } = health.risk
  if (!reconciled || !Number.isFinite(policy.maxAgeMs)) return
  return {
    campaign,
    at: reconciled,
    expires: reconciled + policy.maxAgeMs,
    symbols: [...new Set(health.items.filter((m) => !m.inactive).map((member) => member.symbol))],
  }
}

export function marketSymbols(source: Source, current: string[], previous?: Roster) {
  const campaign = source.live?.campaignId ?? source.paper?.campaignId
  const btc = signalVenue(source) === 'bingx' ? 'BTC-USDT' : 'BTCUSDT'
  const contracts = new Set(current.filter((symbol) => executionSymbol(source, symbol)))
  contracts.delete(btc)
  const count = contracts.size
  if (
    previous &&
    !source.replay &&
    previous.campaign === campaign &&
    source.at >= previous.at &&
    source.at <= previous.expires
  ) {
    for (const symbol of previous.symbols)
      if (symbol !== btc && executionSymbol(source, symbol)) contracts.add(symbol)
  }
  return { symbols: [btc, ...[...contracts].sort()], retained: contracts.size - count }
}

export function Market({ source, tab, symbols: current, health, context }: {
  source: Source
  tab: number
  symbols: string[]
  health?: HealthReport
  context?: SignalContext
}) {
  const previous = useRef<Roster>()
  useEffect(() => {
    if (health) previous.current = marketRoster(health)
  }, [health])
  const { symbols, retained } = useMemo(
    () => marketSymbols(source, current, health ? undefined : previous.current),
    [current, health, source.at, source.live?.venue, source.live?.campaignId, source.paper?.campaignId,
      source.paper?.stockUniverse?.revision, source.replay],
  )
  const { state, quotes, error } = useDaily(source, symbols)
  const [requested, go] = useState(0)
  const page = Math.min(requested, Math.ceil(symbols.length / 20) - 1)
  const [interest, setInterest] = useState<Record<string, Value>>({})
  const instruments = JSON.stringify(symbols.slice(page * 20, page * 20 + 20))
  useEffect(() => {
    if (tab !== 2 || signalVenue(source) !== 'bingx' || source.replay) return
    const controller = new AbortController()
    const queue: string[] = JSON.parse(instruments)
    async function poll() {
      for (const symbol of queue) {
        const value = await read<Value>(source, { view: 'oi', symbol }, controller.signal).catch(() => null)
        if (controller.signal.aborted) return
        setInterest((old) => ({ ...old, [symbol]: value }))
      }
    }
    setInterest({})
    void poll()
    return () => controller.abort()
  }, [tab, instruments, quotes])
  const end = Math.floor(source.at / day) * day
  const rows = useMemo(
    () =>
      symbols.map((symbol) => {
        const data = state[symbol] ?? indicators([])
        const [funding, oi, spread] = quotes[symbol] ?? [null, null]
        return { symbol, ...data, spread, funding: funding != null ? funding * 100 : null, oi }
      }),
    [state, symbols, quotes],
  )
  const covered = rows.filter((r) => r.n > 0)
  const groups = useMemo(() => {
    if (tab !== 1) return []
    const moves = new Map(rows.map((r) => [r.symbol, r.returns30]))
    const { rows: positions, gross } = portfolioExposure(source)
    const buckets = group(positions, (p) => {
      const rho = correlation(rows[0]?.returns30 ?? [], moves.get(p.symbol) ?? [])
      return rho == null ? 'N/A' : rho >= 0.7 ? 'ρ ≥ 0.70' : rho <= -0.7 ? 'ρ ≤ −0.70' : '|ρ| < 0.70'
    })
    return [...buckets].map(([band, positions]) => {
      const total = sum(positions.map((p) => p.gross))
      return {
        band,
        total,
        share: ratio(total, gross, 100),
        net: sum(positions.map((p) => p.net)),
        count: positions.length,
      }
    })
  }, [tab, rows, source])
  const stocks = source.paper?.stockUniverse
  if (tab === 4) return stocks ? <StockReport universe={stocks} preview /> : <SignalMarket data={context} />
  const unmapped = current.filter((symbol) => symbol !== symbols[0] && !executionSymbol(source, symbol))
  const breadth = (key: 'sma50' | 'sma200') => {
    const known = covered.filter((r) => r[key] != null)
    const above = known.filter((r) => r.last! > r[key]!).length
    return { above, count: known.length, percent: ratio(above, known.length, 100) }
  }
  const sma = breadth('sma50'),
    slow = breadth('sma200')
  const done = symbols.reduce((count, symbol) => count + Number(!!state[symbol]), 0)
  const median = (values: Value[]) => {
    const nums = values.filter((n): n is number => n != null).sort((a, b) => a - b)
    return nums.length
      ? (nums[Math.floor(nums.length / 2)] + nums[Math.floor((nums.length - 1) / 2)]) / 2
      : null
  }
  const bias = source.live
    ? 'Paper reference excluded in Live.'
    : 'Engine trend and positioning weights unavailable.'
  const scanner = tab === 2
  const exposure = source.projection.positions.filter((p) => p.status === 'open')
  const positions = (symbol: string) =>
    ['long', 'short']
      .map((side) => exposure.filter((p) => p.symbol === symbol && p.side === side).length)
      .join(' × ')
  const trend = (fast: Value, slow: Value) =>
    fast == null || slow == null ? 'N/A' : fast > slow ? 'Up' : fast < slow ? 'Down' : 'Flat'
  return (
    <>
      <Head
        note={stamp(end).slice(0, 10) + ' UTC · ' + covered.length + '/' + rows.length + ' covered' +
          (retained ? ' · ' + retained + ' from last Health roster' : '')}
      >
        {stocks ? stockMarket[stocks.source] + ' · contratos da fonte + BTC · 1D' : 'Account instruments + BTC · 1D'}
      </Head>
      {done < symbols.length && (
        <div>
          Loading {done} / {symbols.length}
        </div>
      )}
      {done > covered.length && (
        <Note>Partial coverage · missing latest daily close on {done - covered.length} instruments.</Note>
      )}
      {unmapped.length > 0 && (
        <Note>{stocks ? 'Fora do catálogo da fonte · ' + unmapped.join(', ') :
          'Excluded · no execution contract mapped for ' + unmapped.join(', ') + '. See Signal Context.'}</Note>
      )}
      {tab === 0 && (
        <>
          <Metrics
            items={[
              ['Above SMA50', fmt(sma.percent, '%'), sma.above + ' / ' + sma.count],
              ['Above SMA200', fmt(slow.percent, '%'), slow.above + ' / ' + slow.count],
              ['ADX 14', fmt(median(covered.map((r) => r.adx))), 'median'],
              ['Funding', fmt(median(rows.map((r) => r.funding)), '%'), 'median · current'],
            ]}
          />
          <Head note="last close vs SMA50">Market breadth</Head>
          <div className="sys-breadth">
            {rows.map((r) => (
              <i
                key={r.symbol}
                title={r.symbol + ' · ' + fmt(r.last)}
                className={r.sma50 == null ? '' : r.last! > r.sma50 ? 'up' : 'down'}
              />
            ))}
          </div>
        </>
      )}
      {tab === 1 && (
        <>
          <Metrics
            items={[
              ['Aggregate bias', 'N/A'],
              ['BTC bias', 'N/A'],
              ['BTC 20D', fmt(rows[0]?.r20, '%')],
            ]}
          />
          <Note>{bias} Composite bias N/A · no substitute weights.</Note>
          <Head note="30 aligned returns · descriptive only">Open exposure by BTC correlation</Head>
          <Table
            headers={['BTC band', 'Contracts', 'Gross USDT', 'Share', 'Net USDT']}
            items={groups}
            cells={(g) => [g.band, g.count, fmt(g.total), fmt(g.share, '%'), fmt(g.net)]}
          />
        </>
      )}
      {scanner && (
        <Note>
          Exhaustion score & direction N/A · Algomaker does not expose calibrated historical percentiles or
          weights.
        </Note>
      )}
      {tab === 3 ? (
        <>
          <Table
            headers={['Group', 'Cases', 'Reversal', 'Base', 'Mean ATR', 'Horizon']}
            items={['Exhaustion', 'RSI', 'ADX', 'Direction']}
            cells={(v) => [v, 'N/A', 'N/A', 'N/A', 'N/A', 'N/A']}
          />
          <Note>No validated bins, reversal definition or forecast horizon published for this universe.</Note>
        </>
      ) : (
        <Table
          items={rows}
          page={page}
          setPage={go}
          headers={
            scanner
              ? [
                  'Contract',
                  'Score',
                  '5D %',
                  '20D %',
                  'RSI14',
                  'Δ SMA20 / ATR14',
                  'Streak',
                  'ADX14',
                  'Funding %',
                  'OI',
                  'Days',
                ]
              : [
                  'Contract',
                  tab === 1 ? 'Bias' : 'Close',
                  tab === 1 ? 'Open L × S' : 'SMA50',
                  tab === 1 ? '50 vs 200' : 'SMA200',
                  '20D %',
                  'ADX14',
                  'Vol %',
                  'BTC ρ 30D',
                  'Spread bps',
                  'Funding %',
                  'Days',
                ]
          }
          cells={(r) =>
            scanner
              ? [
                  r.symbol,
                  'N/A',
                  fmt(r.r5),
                  fmt(r.r20),
                  fmt(r.rsi),
                  fmt(r.atr),
                  fmt(r.streak),
                  fmt(r.adx),
                  fmt(r.funding),
                  fmt(r.oi ?? interest[r.symbol]),
                  r.n,
                ]
              : [
                  r.symbol,
                  tab === 1 ? 'N/A' : price(r.last),
                  tab === 1 ? positions(r.symbol) : price(r.sma50),
                  tab === 1 ? trend(r.sma50, r.sma200) : price(r.sma200),
                  <span className={tone(r.r20)}>{fmt(r.r20)}</span>,
                  fmt(r.adx),
                  fmt(r.vol),
                  fmt(correlation(rows[0].returns30, r.returns30)),
                  fmt(r.spread),
                  fmt(r.funding),
                  r.n,
                ]
          }
        />
      )}
      <Note>
        Closed daily bars · consecutive history only. Volatility 20D × √365. N/A · insufficient history or
        missing quote fields.{error ? ' Quote feed unavailable.' : ''}
      </Note>
    </>
  )
}


function returns(prices: number[]) {
  return prices.slice(1).map((p, i) => prices[i] / p - 1)
}

export function SignalMarket({ data, symbols }: { data?: SignalContext; symbols?: Set<string> }) {
  if (!data || !data.total || data.state === 'unconfigured')
    return symbols ? null : <Note>Signal context unavailable · no configured feed or current roster.</Note>
  const rows = symbols ? data.rows.filter((r) => symbols.has(r.symbol)) : data.rows
  if (symbols && !rows.length) return null
  const total = symbols?.size ?? data.total
  const daily = rows.filter((r) => r.closes.length).length
  const funding = rows.filter((r) => r.funding != null).length
  const state = data.state === 'partial' || data.state === 'ready'
    ? daily === total && funding === total ? 'ready' : 'partial'
    : data.state
  const coverage = state + ' · ' + daily + '/' + total + ' daily · ' + funding + '/' + total + ' settled funding'
  const btc = returns(data.btc ?? [])
  const content = (
    <>
      <Note>
        Reconciled public data · UTC · catalog {stamp(data.catalog)} · funding per settlement.
        Execution, wallet costs and Health decisions use their own records.
      </Note>
      <Table
        items={rows}
        headers={['Signal', 'Last 1D', 'Close UTC', '30D %', 'BTC ρ 30D', 'Funding %', 'Settlement UTC', 'Read UTC']}
        cells={(r) => [
          r.symbol, price(r.closes[0]), stamp(r.through).slice(0, 10),
          fmt(r.closes.length === 31 ? 100 * (r.closes[0] / r.closes[30] - 1) : null),
          fmt(correlation(returns(r.closes), btc)),
          price(r.funding == null ? null : 100 * r.funding), stamp(r.event), stamp(r.received),
        ]}
      />
    </>
  )
  return symbols ? (
    <details className="sys-context">
      <summary>Selected signals · OMEX · Bybit mainnet · {coverage}</summary>
      {content}
    </details>
  ) : (
    <>
      <Head note={coverage}>OMEX · Bybit mainnet</Head>
      {content}
    </>
  )
}
