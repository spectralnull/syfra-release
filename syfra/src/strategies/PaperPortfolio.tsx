import type { ReactNode } from 'react'
import { FiClock } from 'react-icons/fi'
import { StockRouteDetails } from '../research/StockReport'
import type { StockRoute } from '../research/stockUniverse'
import type { ExecutionTab } from '../execution/tabs'
import { ExecutionTable } from '../execution/ExecutionTable'
import { paperActivity } from './data/paperActivity'
import { paperOrderLabel } from '../execution/paperOrderModes'
import type { PaperPortfolio, PaperSignal, SignalReceipt } from './data/portfolio'
import type { PaperFeed } from './data/usePaperPortfolio'
import { zoneName } from './data/values'
import './portfolio.css'

const number = new Intl.NumberFormat('en-US', { maximumSignificantDigits: 10 })
const preciseUtc = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'UTC',
  year: 'numeric',
  month: 'short',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  fractionalSecondDigits: 3,
  hourCycle: 'h23',
})
function when(stamp: string | null) {
  if (!stamp) return '—'
  return <time dateTime={stamp}>{preciseUtc.format(new Date(stamp))} UTC</time>
}
function value(n: number | null, unit = '') {
  return n === null ? '—' : number.format(n) + (unit && ' ' + unit)
}

function DataList({ fields }: { fields: [string, ReactNode][] }) {
  return (
    <dl className="pp-fields">
      {fields.map(([label, data]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{data ?? '—'}</dd>
        </div>
      ))}
    </dl>
  )
}

function SideReceipt({ label, receipt }: { label: string; receipt: SignalReceipt | null }) {
  return (
    <section className="pp-side">
      <h5>
        {label} <strong>{receipt?.outcome ?? '—'}</strong>
      </h5>
      {receipt && (
        <DataList
          fields={[
            ['Reason', receipt.reasons.length ? receipt.reasons.join(' · ') : '—'],
            ['Available', when(receipt.availableAt)],
            ['Valid until', when(receipt.validUntil)],
            ['Zone source', receipt.zoneSource ? zoneName(receipt.zoneSource) : null],
          ]}
        />
      )}
    </section>
  )
}

export function SignalDetail({ signal }: { signal: PaperSignal }) {
  return (
    <div className="pp-signal">
      <StockRouteDetails route={signal.stockRoute} />
      <DataList
        fields={[
          ['Observed', when(signal.time)],
          ['Bar close', when(signal.barEnd)],
          ['Signal', signal.side],
          ['Entry receipt', signal.entryReceiptId],
        ]}
      />
      <div className="pp-sides">
        <SideReceipt label="Long" receipt={signal.long} />
        <SideReceipt label="Short" receipt={signal.short} />
      </div>
    </div>
  )
}

interface LedgerRow {
  stockRoute?: StockRoute
  symbol: string | null
  side: string | null
  strategyId: string | null
  campaignId: string | null
}
function RecordRow({
  row,
  tag,
  children,
}: {
  row: LedgerRow
  tag: string | null
  children: ReactNode
}) {
  return (
    <details className="pp-entry">
      <summary>
        <strong>{row.symbol ?? '—'}</strong>
        <span>{row.strategyId ?? '—'}</span>
        <b>{tag ?? '—'}</b>
      </summary>
      <StockRouteDetails route={row.stockRoute} />
      <DataList
        fields={[
          ['Campaign', row.campaignId],
          ['Strategy', row.strategyId],
          ['Side', row.side],
        ]}
      />
      {children}
    </details>
  )
}
function PaperActivity({ p }: { p: PaperPortfolio }) {
  const rows = paperActivity(p)
  const empty = rows === null ? 'Activity unavailable.' : 'No activity in the published snapshot.'
  return (
    <>
      <ExecutionTable headers={['UTC', 'Contract', 'Result', 'Strategy', 'Order / receipt']}
        empty={rows?.length ? undefined : empty}>
        {rows?.map((row) => (
          <tr key={row.id}>
            <td>{when(row.time)}</td><td>{row.symbol ?? '—'}</td><td>{row.result}</td>
            <td>{row.strategyId ?? '—'}</td><td>{row.reference ?? '—'}</td>
          </tr>
        ))}
      </ExecutionTable>
      {!!p.trades?.length && (
        <details className="pp-trade-history">
          <summary>Closed trades · {p.trades.length}</summary>
          {p.trades.map((r) => (
            <RecordRow
              key={JSON.stringify([r.campaignId, r.strategyId, r.symbol, r.openedAt])}
              row={r}
              tag={value(r.pnl, 'USDT')}
            >
              <DataList
                fields={[
                  ['Opened', when(r.openedAt)],
                  ['Closed', when(r.closedAt)],
                  ['Quantity', value(r.quantity)],
                  ['Entry price', value(r.entryPrice, 'USDT')],
                  ['Exit price', value(r.exitPrice, 'USDT')],
                  ['Fees', value(r.fees, 'USDT')],
                  ['Funding', value(r.funding, 'USDT')],
                  [
                    'Funding pending',
                    r.fundingPending === null ? null : r.fundingPending ? 'Yes' : 'No',
                  ],
                  ['Net P&L', value(r.pnl, 'USDT')],
                ]}
              />
            </RecordRow>
          ))}
        </details>
      )}
    </>
  )
}

function Records({
  p,
  active,
}: {
  p: PaperPortfolio
  active: ExecutionTab
}) {
  if (active === 'Activity') return <PaperActivity p={p} />
  // The Monitor stores funding postings alongside simulated trade fills in its ledger.
  const fills =
    active === 'Fills' || active === 'Funding'
      ? p.fills?.filter((fill) => (fill.action === 'funding') === (active === 'Funding'))
      : undefined
  const rows = {
    Orders: p.orders,
    Fills: fills,
    Funding: fills,
  }[active]
  if (!rows?.length)
    return (
      <p className="pp-empty">
        {rows
          ? 'No ' + active.toLowerCase() + ' in the published snapshot.'
          : active + ' unavailable.'}
      </p>
    )
  switch (active) {
    case 'Orders':
      return p.orders?.map((order) => (
        <RecordRow key={order.id} row={order} tag={[order.purpose, paperOrderLabel(order.mode),
          order.status === 'suspended' ? 'Suspensa pelo stop' : order.status].filter(Boolean).join(' · ')}>
          <DataList fields={[
            ['Order ID', order.id],
            ['Created', when(order.createdAt)],
            ['Updated', when(order.updatedAt)],
            ['Quantity', value(order.quantity)],
            ...(order.filledQuantity != null ? [['Filled quantity', value(order.filledQuantity)] as [string, string]] : []),
            ['Trigger', value(order.triggerPrice, 'USDT')],
            ['Limit', value(order.limitPrice, 'USDT')],
            ['Fill', value(order.fillPrice, 'USDT')],
            ...(order.mode?.startsWith('chase_') ? [['Reajustes', value(order.amendments)] as [string, string]] : []),
            ...(order.reason ? [['Reason', order.reason] as [string, string]] : []),
          ]} />
        </RecordRow>
      ))
    case 'Fills':
    case 'Funding':
      return fills?.map((r) => (
        <RecordRow
          key={JSON.stringify([r.campaignId, r.strategyId, r.symbol, r.time, r.action])}
          row={r}
          tag={r.action}
        >
          <DataList
            fields={[
              [active === 'Funding' ? 'Posted' : 'Executed', when(r.time)],
              ['Quantity', value(r.quantity)],
              ['Price', value(r.price, 'USDT')],
              ['Fee', value(r.fee, 'USDT')],
              [r.action === 'funding' ? 'Funding' : 'P&L', value(r.pnl, 'USDT')],
              ['Reason', r.reason],
            ]}
          />
        </RecordRow>
      ))
  }
}

export function PortfolioPanel({
  paper,
  active,
  children,
}: {
  paper: PaperFeed
  active: ExecutionTab
  children: ReactNode
}) {
  const p = paper.portfolio
  if (!p)
    return (
      <div className="pp-panel">
        {children}
        <p className="st-loading" role="status">
          {paper.loading ? 'Reading paper ledger…' : (paper.error ?? 'Paper ledger unavailable.')}
        </p>
      </div>
    )
  return (
    <div className="pp-panel">
      <div className="pp-status">
        <span data-stale={p.stale}>
          <i /> Paper · {p.walletId ?? 'default'} · {p.status ?? 'unknown'}
          {p.stale ? ' · last known' : ''}
        </span>
        <span>
          <FiClock /> {when(p.heartbeatAt)}
        </span>
      </div>
      {children}
      {active === 'Orders' && (p.availableMargin !== null || p.reservedMargin !== null) &&
        <div className="pp-status">
          <span>Available · {value(p.availableMargin, 'USDT')}</span>
          <span>Committed margin · {value(p.reservedMargin, 'USDT')}</span>
        </div>}
      <div className={active === 'Activity' ? undefined : 'pp-content'}>
        {paper.error && (
          <p className="pp-error" role="status">
            {paper.error}
          </p>
        )}
        <Records key={active} p={p} active={active} />
      </div>
    </div>
  )
}
