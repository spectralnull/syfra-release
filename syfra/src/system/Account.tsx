import { useMemo, useState } from 'react'
import { projectWallet } from '../flow/wallet/telemetry'
import { metric } from '../strategies/data/values'
import { cumulative, drawdown, exposure, group, performance, ratio, sum } from './analytics'
import { type Book, type Capital, type Point, type Source, type Trade } from './model'
import { fmt, Head, Metrics, money, Note, price, stamp, Table, tone, Trace, zone } from './ui'

function balance(s: Source) {
  const wallet = s.projection.wallet ?? projectWallet(s.live, s.projection, s.paper)
  const equity = wallet.equity
  const principal = s.paper?.initialCapital ?? null
  const available = wallet.available
  const result =
    equity != null && principal != null
      ? equity - principal
      : wallet.pnlTotal != null && s.projection.portfolioOpenPnl != null
        ? wallet.pnlTotal + s.projection.portfolioOpenPnl
        : null
  return { equity, principal, available, result }
}

function Reconciled({ book }: { book?: Book }) {
  const segment = book?.health?.prospective
  const capital = book?.capital
  const auto = capital && 'streams' in capital ? capital.account : null
  const reviewed = segment?.account
  if (!auto && !reviewed && !capital) return null
  return (
    <>
      {capital && !auto && (
        <Note>{'issue' in capital ? capital.issue : 'Waiting for two equity samples'}</Note>
      )}
      {auto && <AccountPerformance row={auto} auto dedicated={segment?.dedicated} />}
      {reviewed && (!auto || reviewed.flow != null) && (
        <AccountPerformance row={reviewed} dedicated={segment?.dedicated} />
      )}
    </>
  )
}

function AccountPerformance({
  row: r,
  auto,
  dedicated,
}: {
  row: NonNullable<Capital['account']>
  auto?: boolean
  dedicated?: number | null
}) {
  return (
    <>
      <Head note={stamp(r.through) + ' UTC'}>
        {auto ? 'USDT-M · automatic' : 'Reconciled account'} · since {stamp(r.since)}
      </Head>
      <Metrics
        items={[
          ['Nominal equity', fmt(r.nominal), 'USDT · account'],
          ['Monitor allocation', fmt(dedicated), 'USDT · mandate'],
          ['Net transfers', price(r.flow), 'USDT · account'],
          ['Today UTC', price(r.today), 'USDT · flows'],
          ['Adjusted return', fmt(r.returnPct, '%'), 'unitized'],
          ['Adjusted peak', fmt(r.adjustedPeak), 'initial unit 1'],
          ['Current DD', fmt(r.adjustedDD, '%'), 'nominal ' + fmt(r.dd, '%')],
          ['Max DD', fmt(r.adjustedMaxDD, '%'), 'nominal ' + fmt(r.maxDD, '%')],
        ]}
      />
      {r.issue && <Note>{r.issue} · adjusted performance N/A</Note>}
      {auto && (
        <Note>
          15 min samples + latest · adjustments require complete transfers and verified flow valuations.
        </Note>
      )}
    </>
  )
}

function Movements({ capital }: { capital: Book['capital'] }) {
  if (!capital || 'issue' in capital)
    return <Note>{capital?.issue ?? 'Itemized statement unavailable for this account.'}</Note>
  const labels = {
    futures: 'USDT-M transfers',
    deposit: 'Wallet deposits',
    withdrawal: 'Wallet withdrawals',
  }
  return (
    <>
      <Table
        headers={['Source', 'Since UTC', 'Through UTC', 'Records', 'Net USDT', 'Coverage']}
        items={(['futures', 'deposit', 'withdrawal'] as const).map((k) => ({
          ...capital.streams[k],
          label: labels[k],
        }))}
        cells={(s) => [
          s.label,
          stamp(s.since),
          stamp(s.through),
          s.through ? s.count : 'N/A',
          price(s.total),
          s.issue || (s.complete ? 'Covered' : 'Partial'),
        ]}
      />
      <Note>
        Only USDT-M transfers affect futures capital. Wallet deposits and withdrawals are shown separately.
        Times refer to transfer, deposit creation or withdrawal request. Totals require coverage of the
        selected period.
      </Note>
      <Head note={capital.items.length + ' / ' + capital.count}>Latest confirmed movements</Head>
      <Table
        items={capital.items}
        headers={['Time UTC', 'Account', 'Movement', 'USDT', 'First seen UTC']}
        cells={(r) => [
          stamp(r.at),
          r.kind.startsWith('transfer-') ? 'USDT-M' : 'Wallet',
          r.kind,
          r.amount,
          stamp(r.known),
        ]}
      />
    </>
  )
}

function History({ trades }: { trades: Trade[] }) {
  const curve = useMemo(() => cumulative(trades), [trades])
  const [daily, set] = useState(false)
  const [selected, choose] = useState(-1)
  const [page, go] = useState(0)
  const buckets = useMemo(
    () =>
      [...group(trades, (t) => (daily ? String(new Date(t.closed!).setHours(0, 0, 0, 0)) : t.id))].map(
        ([, rows]) => ({ time: rows[0].closed!, rows, net: sum(rows.map((t) => t.net)) }),
      ),
    [trades, daily],
  )
  const currentPage = Math.min(page, Math.max(0, Math.ceil(buckets.length / 50) - 1))
  const start = currentPage * 50
  const points = buckets.slice(start, start + 50).map((b) => [b.time, b.net] as Point)
  const current = selected >= start && selected < start + 50 ? buckets[selected] : null
  return (
    <>
      <Head
        note={
          <button
            onClick={() => {
              set(!daily)
              choose(-1)
              go(0)
            }}
          >
            BY {daily ? 'DAY · ' + zone : 'TRADE'} ⇄
          </button>
        }
      >
        Realized · USDT
      </Head>
      {buckets.length > 50 && (
        <div className="sys-pages">
          <button disabled={!start} onClick={() => go(currentPage - 1)}>
            ‹
          </button>
          {start + 1}–{start + points.length} / {buckets.length}
          <button disabled={start + 50 >= buckets.length} onClick={() => go(currentPage + 1)}>
            ›
          </button>
        </div>
      )}
      <Trace points={points} bars active={selected - start} pick={(i) => choose(i + start)} />
      <Head note={current ? <button onClick={() => choose(-1)}>CLEAR</button> : 'Select bar or row'}>
        Closed trades
      </Head>
      <Table
        items={current?.rows ?? buckets.slice(start, start + 50).flatMap((b) => b.rows)}
        headers={['Closed UTC', 'Contract', 'Side', 'Origin', 'Entry Δ bps', 'Net']}
        select={(t) => choose(buckets.findIndex((b) => b.rows.includes(t)))}
        selected={(t) => current?.rows.includes(t) ?? false}
        cells={(t) => [stamp(t.closed), t.symbol, t.side, t.origin, fmt(t.entryGapBps), money(t.net)]}
      />
      <Note>
        Entry Δ vs signal · positive is adverse. Includes cross-venue basis. Latest 500 linked decisions.
      </Note>
      <Head note="All filtered closes · USDT">Cumulative</Head>
      <Trace points={curve} />
    </>
  )
}

export function Financial({
  source: s,
  book: b,
  tab,
  trades,
}: {
  source: Source
  book?: Book
  tab: number
  trades: Trade[]
}) {
  const { equity, principal, available, result } = balance(s)
  const closed = useMemo(() => trades.filter((t) => t.closed != null), [trades])
  const stats = useMemo(() => performance(closed), [closed])
  const history = b?.equity ?? []
  const daily = useMemo(
    () =>
      [...group(closed, (t) => String(new Date(t.closed!).setHours(0, 0, 0, 0)))].map(
        ([t, rows]) => [Number(t), sum(rows.map((r) => r.net))] as Point,
      ),
    [closed],
  )
  const rolling = s.live?.walletDay || s.projection.wallet?.reported?.pnl24h != null
    ? (s.projection.wallet ?? projectWallet(s.live, s.projection)).pnl24h
    : b?.rolling ?? null
  const netHint = !stats.count
    ? 'no closed trades'
    : stats.count === stats.known ? 'after fees & funding' : 'N/A · funding or fees unassigned'
  const accountHint =
    principal != null
      ? 'equity − principal'
      : result != null
        ? 'venue realized + open'
        : 'N/A · no cumulative result'
  if (tab === 0)
    return (
      <>
        <Metrics
          items={[
            ['Total equity', fmt(equity), 'USDT · account'],
            ['Realized today', fmt(b?.today), zone, tone(b?.today ?? null)],
            [
              'Open PnL',
              fmt(s.projection.portfolioOpenPnl),
              'mark to market',
              tone(s.projection.portfolioOpenPnl),
            ],
            [s.live ? 'Venue PnL' : 'Total result', fmt(result), accountHint, tone(result)],
          ]}
        />
        <Head note={history.length + ' observations · USDT'}>Equity history</Head>
        {b?.capital && 'issue' in b.capital && <Note>{b.capital.issue}</Note>}
        {history.length ? <Trace points={history} pulse /> : <Note>N/A · equity history unavailable</Note>}
        <Metrics
          items={[
            s.paper
              ? ['Principal', fmt(principal), 'wallet']
              : [
                  'Net transfers',
                  price(b?.capital && 'streams' in b.capital ? b.capital.streams.futures.total : null),
                  b?.capital && 'streams' in b.capital && b.capital.streams.futures.complete
                    ? 'USDT-M · selected period'
                    : 'See Capital & Costs',
                ],
            ['Available', fmt(available), 'USDT'],
            ['Rolling 24h', fmt(rolling), 'ledger cash', tone(rolling)],
            ['Closed PnL', fmt(stats.net), b ? stats.count + ' trades · ' + netHint : 'Awaiting ledger', tone(stats.net)],
          ]}
        />
        <Head note="Closed · USDT">Daily results</Head>
        <Trace points={daily.slice(-500)} bars />
        <Note>
          Cash includes posted fees, partial exits and funding. Trade results use final closes only. N/A cash
          indicates missing coverage or pending costs.
        </Note>
      </>
    )
  if (tab === 1) {
    const first = history[0]?.[1]
    const returns = history.map(([t, v]) => [t, v != null && first ? (v / first - 1) * 100 : null] as Point)
    return (
      <>
        <Metrics
          items={[
            ['Equity', fmt(equity), 'USDT'],
            ['Nominal change', fmt(returns.at(-1)?.[1], '%'), 'from first observation'],
            ['Observations', history.length],
          ]}
        />
        <Reconciled book={b} />
        <Head note="USDT">Equity</Head>
        <Trace points={history} pulse />
        <Head note="%">Nominal equity change</Head>
        <Trace points={returns} />
        <Note>
          {s.paper
            ? 'Fixed wallet capital · no subsequent cash movements published.'
            : 'Nominal changes include transfers.'}{' '}
          p5–p95 N/A · no comparable distribution from Factory.
        </Note>
      </>
    )
  }
  if (tab === 2 && !b) return null
  if (tab === 2)
    return (
      <>
        <Metrics
          items={[
            ['Closed', stats.count],
            ['Net USDT', fmt(stats.net), netHint, tone(stats.net)],
            ['Known net', stats.known + ' / ' + stats.count],
          ]}
        />
        <Head note="Closed lifetimes · USDT">Contribution by strategy</Head>
        <Table
          headers={['Contract', 'Strategy', 'Campaign', 'Closed', 'Fees', 'Funding', 'Net']}
          items={[...group(closed, (t) => JSON.stringify([t.symbol, t.campaign, t.strategy, t.origin])).values()]}
          cells={(rows) => [
            rows[0].symbol,
            rows[0].strategy ?? rows[0].origin,
            rows[0].campaign,
            rows.length,
            fmt(sum(rows.map((t) => t.fee))),
            fmt(sum(rows.map((t) => t.funding))),
            money(sum(rows.map((t) => t.net))),
          ]}
        />
        <History trades={closed} />
      </>
    )
  const costs = b?.costs ?? []
  const volume = costs.length ? sum(costs.map((c) => c.volume)) : null
  const fees = costs.length ? sum(costs.map((c) => c.fee)) : null
  const funding = costs.length ? sum(costs.map((c) => c.funding)) : null
  return (
    <>
      <Metrics
        items={[
          ['Volume', fmt(volume), 'entry + exit · USDT'],
          ['Turnover', fmt(ratio(volume, principal), '×'), 'volume / principal'],
          ['Fees', fmt(fees), 'USDT'],
          ['Fee cost', fmt(ratio(fees, volume, 10000), ' bps')],
          ['Funding', fmt(funding), 'signed · USDT'],
          [
            'All-in cost',
            fmt(ratio(fees != null && funding != null ? fees - funding : null, volume, 10000), ' bps'),
            'fees − funding',
          ],
        ]}
      />
      <Head note="USDT · booking time">Ledger cash flows</Head>
      <Table
        items={costs}
        headers={['Origin', 'Volume', 'Fees', 'Funding', 'Cash Δ']}
        cells={(c) => [c.origin, fmt(c.volume), fmt(c.fee), money(c.funding), money(c.net)]}
      />
      <Head note="USDT · selected period">Capital movements</Head>
      {s.paper ? (
        <Note>Initial wallet capital {fmt(principal)} USDT.</Note>
      ) : (
        <Movements capital={b?.capital} />
      )}
    </>
  )
}

export function Risk({ source: s, book, tab }: { source: Source; book?: Book; tab: number }) {
  const p = exposure(s),
    { equity } = balance(s)
  const d = useMemo(() => drawdown(book?.equity ?? [], s.at), [book?.equity, s.at])
  const policy = s.live?.policy
  const logical = p.logical.length
  if (tab === 0) {
    const direction = p.net == null ? '' : p.net < 0 ? 'SHORT · ' : p.net > 0 ? 'LONG · ' : 'FLAT · '
    return (
      <>
        <Metrics
          items={[
            ['Gross exposure', fmt(p.gross), 'USDT · ' + (s.live ? 'exchange' : 'paper')],
            ['Net exposure', fmt(p.net), direction + 'long − short · USDT'],
            [s.live ? 'Wallet equity' : 'Paper equity', fmt(equity), s.live ? 'USDT · Wallet NET' : 'USDT'],
            ['Account leverage', fmt(ratio(p.gross, equity), '×'), 'gross / equity'],
          ]}
        />
        <Head note={logical + ' logical · ' + fmt(p.netCount) + ' exchange'}>Long / short by contract</Head>
        <Table
          items={p.rows}
          headers={['Contract', 'Long', 'Gross mix', 'Short', 'Net exposure']}
          cells={(r) => [
            r.symbol,
            fmt(r.long),
            r.gross ? (
              <div className="sys-mix">
                <i style={{ width: (100 * r.long!) / r.gross + '%' }} />
              </div>
            ) : 'N/A',
            fmt(r.short),
            fmt(r.net),
          ]}
        />
        <Metrics
          items={[
            [s.live ? 'Initial margin' : 'Reserved margin', fmt(p.margin), 'USDT'],
            ['Top 5', fmt(p.top, '%'), 'of gross'],
            ['HHI', fmt(p.hhi), 'gross shares²'],
            ['Netting', fmt(p.netting, '%'), 'within contract'],
          ]}
        />
        <Head note={s.live ? 'excluded from exchange totals' : 'included in paper totals'}>Logical positions</Head>
        <Table
          items={p.logical}
          headers={['Contract', 'Strategy', 'Side', 'Notional · USDT', 'Gross share']}
          cells={(r) => [
            r.symbol,
            r.strategyName ?? r.origin,
            r.side,
            fmt(r.notional),
            fmt(ratio(r.notional, p.gross, 100), '%'),
          ]}
        />
        {s.paper && <Note>N/A exchange · simulation only</Note>}
      </>
    )
  }
  if (tab === 1) {
    const used = metric(s.live?.allocation?.monitorUsedUsdt)
    const budget = metric(policy?.budgetUsdt)
    return (
      <>
        <Metrics
          items={[
            ['Margin', fmt(p.margin), 'USDT'],
            ['Margin / equity', fmt(ratio(p.margin, equity, 100), '%')],
            ['Capital used', fmt(ratio(used, budget, 100), '%'), 'Monitor / budget'],
            ['Daily loss', fmt(book?.today != null ? Math.max(0, -book.today) : null), 'USDT · ' + zone],
            ['VaR 95%', fmt(d.var95, '%'), '1D · historical'],
            ['CVaR 95%', fmt(d.cvar, '%'), d.n + ' daily returns'],
          ]}
        />
        {book?.health && (
          <>
            <Head
              note={
                book.health.risk.mode +
                ' · v' +
                book.health.risk.version +
                ' · ' +
                stamp(book.health.risk.reconciled) +
                ' UTC'
              }
            >
              Portfolio limits · USDT
            </Head>
            <Table
              headers={['Rule', 'Observed', 'Limit', 'Usage']}
              items={Array.from(['gross', 'walletLoss', 'walletDD', 'dailyLoss', 'campaignLoss'] as const)}
              cells={(k) => {
                const risk = book.health!.risk
                const v =
                  k === 'campaignLoss'
                    ? risk.campaignResult == null
                      ? null
                      : Math.max(0, -risk.campaignResult)
                    : risk[k]
                return [k, fmt(v), fmt(risk.policy[k]), fmt(ratio(v, risk.policy[k], 100), '%')]
              }}
            />
            <Note>
              {book.health.risk.reasons.join(' · ') || 'No portfolio alert'} · UTC day · N/A without external
              flow coverage.
            </Note>
          </>
        )}
        <Head note="active policy">Limits & coverage</Head>
        <Table
          headers={['Measure', 'Value']}
          items={[
            ['Budget · USDT', fmt(budget)],
            ['Order cap · USDT', fmt(metric(policy?.orderCapUsdt))],
            ['Max positions', fmt(policy?.maxPositions)],
            ['Leverage ceiling', fmt(metric(policy?.maxLeverage), '×')],
            [
              'Spread / slippage · bps',
              fmt(metric(policy?.maxSpreadBps)) + ' / ' + fmt(metric(policy?.maxSlippageBps)),
            ],
            ['Planned stops', p.logical.filter((r) => r.plannedStop != null).length + ' / ' + logical],
            ['Venue stops · ledger', fmt(book?.stops) + ' / ' + logical],
            [
              'Paper stops',
              s.paper ? p.logical.filter((r) => r.plannedStop != null).length + ' / ' + logical : 'N/A',
            ],
          ]}
          cells={(r) => r}
        />
        <Note>
          Planned levels do not confirm coverage. N/A · unpublished limits or protection status. Tail metrics
          require 20 daily returns.
        </Note>
      </>
    )
  }
  return (
    <>
      <Metrics
        items={[
          ['Drawdown', fmt(d.current, '%'), 'nominal'],
          ['Maximum', fmt(d.max, '%'), 'nominal'],
          ['Underwater', fmt(d.hours, ' h')],
        ]}
      />
      <Reconciled book={book} />
      <Head note="nominal equity · %">Underwater</Head>
      <Trace points={d.trace} />
      <Metrics
        items={[
          ['Volatility', fmt(d.vol, '%')],
          ['Sharpe', fmt(d.sharpe)],
          ['Sortino', fmt(d.sortino)],
          ['Calmar', fmt(d.calmar)],
          ['Ulcer', fmt(d.ulcer, '%')],
        ]}
      />
      <Note>
        {d.n} nominal consecutive-day returns · UTC closes · annualized 365 days · zero hurdle. N/A ·
        insufficient history or undefined denominator.
      </Note>
    </>
  )
}
