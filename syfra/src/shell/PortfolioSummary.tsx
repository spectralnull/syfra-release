import type { PaperFeed } from '../strategies/data/usePaperPortfolio'
import { metric } from '../strategies/data/values'
import type { ExecutionFeed } from '../execution/useExecution'
import { accountName, budgetSummary, entryHoldMessage, utcTime, venueName } from '../execution/presentation'
import { direction, signedPnl } from '../flow/positions/display'

const amount = new Intl.NumberFormat('en-US', {
  maximumFractionDigits: 2,
  minimumFractionDigits: 2,
})
const signed = new Intl.NumberFormat('en-US', {
  maximumFractionDigits: 2,
  minimumFractionDigits: 2,
  signDisplay: 'exceptZero',
})

function Pnl({
  id,
  label,
  value,
}: {
  id: string
  label: string
  value: string | number | null | undefined
}) {
  const pnl = metric(value)
  const formatted = pnl === null ? '—' : signedPnl(pnl)
  return (
    <span
      id={id}
      className="summary-change"
      data-direction={direction(pnl)}
      title={label + ' · ' + formatted + ' USDT'}
    >
      <small>{label}</small>
      <b>{formatted}</b>
    </span>
  )
}

export function PortfolioSummary({
  paper,
  execution: e,
  onOpen,
}: {
  paper: PaperFeed
  execution: ExecutionFeed
  onOpen: () => void
}) {
  const selection = e.status?.paper
  const active = selection?.wallets.find((row) => row.id === selection.activeWalletId)
  if (e.view.venue !== 'paper') {
    const a = e.account
    const budget = budgetSummary(a)
    const lastKnown =
      a && (e.snapshotStale || !a.connected) && (a.positionSnapshotMs != null || a.lastReconciledMs != null || a.equity != null)
    const observedAt = a?.positionSnapshotMs ?? a?.lastReconciledMs
    return (
      <button
        className="paper-summary live-summary"
        onClick={onOpen}
        aria-label="Open live portfolio"
        aria-describedby="live-source live-budget live-equity live-available realized-pnl open-pnl"
        title={
          a
            ? [
                accountName(a),
                a.environment,
                a.connected ? a.mode : 'disconnected',
                lastKnown ? 'last known' : '',
                observedAt && 'Última leitura: ' + utcTime(observedAt),
                entryHoldMessage(a),
              ]
                .filter(Boolean)
                .join(' · ')
            : 'Select an execution account in Settings'
        }
      >
        <span id="live-source" className={'paper-unit' + (lastKnown ? ' stale' : '')}>
          <b>Live · {venueName(e.view.venue)}</b>
          <small>
            {lastKnown ? 'Last known · ' : a?.entryHold ? 'Entradas suspensas · ' : ''}
            {a ? a.alias + ' · ' + a.environment : 'No account'}
          </small>
        </span>
        <span id="live-budget">
          <small>
            {budget.label}<span className="summary-unit-suffix"> · USDT</span>
          </small>
          <b>{budget.value ?? '—'}</b>
        </span>
        <span id="live-equity" className="summary-equity">
          <small>Equity · USDT</small>
          <b>{a?.equity ?? '—'}</b>
        </span>
        <span id="live-available">
          <small>
            Available<span className="summary-unit-suffix"> · USDT</span>
          </small>
          <b>{a?.available ?? '—'}</b>
        </span>
        <Pnl id="realized-pnl" label="Realized P&L" value={a?.realizedPnl} />
        <Pnl id="open-pnl" label="Open P&L" value={a?.unrealizedPnl} />
      </button>
    )
  }
  const wallet = paper.portfolio
  const initial = wallet?.initialCapital ?? (active ? Number(active.initialCapitalUsdt) : null)
  const equity = wallet?.equity
  const delta = equity != null && initial != null ? equity - initial : null
  const percent = delta != null && initial != null && initial > 0 ? (delta / initial) * 100 : null
  const stale = wallet?.stale || (wallet && paper.error)
  const time = wallet?.heartbeatAt
  const title = time
    ? 'Paper portfolio · ' +
      (stale ? 'Last known · ' : '') +
      new Date(time).toISOString().slice(0, 19).replace('T', ' ') +
      ' UTC'
    : 'Paper portfolio · Heartbeat unavailable'
  return (
    <button
      className="paper-summary"
      onClick={onOpen}
      aria-label="Open paper portfolio"
      aria-describedby="paper-source paper-initial paper-equity paper-change realized-pnl open-pnl"
      title={title}
    >
      <span id="paper-source" className={'paper-unit' + (stale ? ' stale' : '')}>
        <b>Paper · USDT</b>
        <small>
          {stale
            ? 'Last known'
            : time
              ? (active?.id ?? 'Monitor')
              : (active?.id ?? 'Awaiting data')}
        </small>
      </span>
      <span id="paper-initial">
        <small>Initial capital</small>
        <b>{initial != null ? amount.format(initial) : '—'}</b>
      </span>
      <span id="paper-equity" className="summary-equity">
        <small>Equity</small>
        <b>{equity != null ? amount.format(equity) : '—'}</b>
      </span>
      <span
        id="paper-change"
        className="summary-change"
        title="Equity change since initial paper capital"
        data-direction={delta == null || delta === 0 ? 'flat' : delta > 0 ? 'up' : 'down'}
      >
        <small>Equity change</small>
        <b>
          {delta != null ? signed.format(delta) : '—'}
          {percent != null && <em> ({signed.format(percent)}%)</em>}
        </b>
      </span>
      <Pnl id="realized-pnl" label="Realized P&L" value={wallet?.realized} />
      <Pnl id="open-pnl" label="Open P&L" value={wallet?.unrealized} />
    </button>
  )
}
