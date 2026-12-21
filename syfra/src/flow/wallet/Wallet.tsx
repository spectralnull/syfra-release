import { memo, useRef, type ReactNode, type RefObject } from 'react'
import { originLabel } from '../../execution/allocation'
import { direction, signedPnl, timestamp } from '../positions/display'
import type { PositionProjection } from '../positions/types'
import type { Closure } from './impacts'
import { unavailable, type WalletTelemetry } from './telemetry'
import { walletAmount } from './walletRenderer'
import './wallet.css'

type Props = {
  projection: PositionProjection
  receipt: Closure | null
  canvas: RefObject<HTMLCanvasElement>
  output: RefObject<HTMLOutputElement>
  stage: RefObject<HTMLDivElement>
  failed: boolean
  intervention?: ReactNode
}

const summary = [
  ['pnl24h', 'PnL 24h', 'Realized result over the last 24 hours including recorded fees and funding.'],
  ['pnlTotal', 'Cumulative PnL', 'Cumulative realized PnL reported by this account.'],
] as const
const balances = [
  ['available', 'Available', 'Available balance or available Paper margin.'],
  ['margin', 'Margin', 'Initial margin, counted once per net venue position, or reserved Paper margin.'],
  ['pnlMonitor', 'Monitor · 24h', 'Monitor fills in the last 24 hours, after recorded fees and before funding.'],
  ['pnlManual', 'Manual · 24h', 'Manual Trading fills in the last 24 hours, after recorded fees and before funding.'],
] as const

function exact(n: number | null, reported?: string | null) {
  return n === null ? 'N/A' : (reported ?? String(n)) + ' USDT'
}

function metrics(items: typeof summary | typeof balances, wallet: WalletTelemetry) {
  return items.map(([key, label, title]) => {
    const pnl = key.startsWith('pnl'), value = wallet[key]
    return <div key={key} title={title + ' ' + exact(value, key === 'margin' ? null : wallet.reported?.[key])}>
      <dt>{label}</dt>
      <dd data-direction={pnl ? direction(value) : undefined} data-missing={value === null}>
        {pnl ? signedPnl(value) : walletAmount(value)}
      </dd>
    </div>
  })
}

export const Wallet = memo(function Wallet({ projection, receipt, canvas, stage, output, failed, intervention }: Props) {
  const wallet = projection.wallet ?? unavailable
  const stale = projection.sync !== 'ready'
  const status = { ready: projection.replay ? 'Replay' : projection.mode === 'paper' ? 'Paper' : 'Live',
    stale: projection.pendingClose ? 'Closing' : projection.historyOnly ? 'History' : 'Stale',
    disconnected: 'Offline', loading: 'Syncing' }[projection.sync]
  const account = projection.account.toLowerCase().includes(projection.venue.toLowerCase())
    ? projection.account : [projection.venue, projection.account].filter(Boolean).join(' · ')
  // React owns the confirmed value in the tooltip. Canvas failures fall back
  // to plain text, independently of the visual queue.
  const initial = useRef(walletAmount(wallet.equity))
  const confirmed = receipt && projection.positions.find(p => p.id === receipt.positionId && p.status === 'closed')
  const result = confirmed ? confirmed.netPnl : receipt?.pnl ?? null
  const lastClose = receipt ? ['Closed', receipt.symbol, originLabel(receipt.origin), receipt.side.toUpperCase(),
    signedPnl(result) + (result === null ? '' : ' USDT')].join(' · ') : ''
  const statusTitle = [projection.message, projection.asOf === null ? null : timestamp(projection.asOf), lastClose]
    .filter(Boolean).join('\n')
  return <section className="wt-window" aria-label="Wallet net telemetry">
    <div className="wt-content">
      {intervention}
      <canvas ref={canvas} aria-hidden="true" />
      <header className="wt-context">
        <strong data-sync={projection.sync} title={statusTitle || undefined}>{status}</strong>
        <span className="sr-only" role="status" aria-atomic="true">{lastClose}</span>
        <span title={account}>{account}</span>
        {projection.mode === 'live' && !account.toLowerCase().includes(projection.environment.toLowerCase()) &&
          <span className="wt-environment">{projection.environment}</span>}
      </header>
      <div className="wt-body">
        <div className="wt-core">
          <div ref={stage} className="wt-stage" data-wallet-net="" role="img"
            aria-label={'Wallet NET core' + (projection.historyOnly ? ', incomplete history' : stale ? ', last known data' : '')}
            title="NET follows 24h PnL. Green indicates a gain, red a loss, blue zero and grey unavailable data. Impacts show the net result of a closed position.">
            {failed && <span>Visualization unavailable</span>}
          </div>
        </div>
        <div className="wt-equity">
          <div>Total equity</div>
          <strong><output ref={output} aria-label="Confirmed total equity in USDT" aria-live="off"
            title={exact(wallet.equity, wallet.reported?.equity)} data-length={walletAmount(wallet.equity).length > 12 ? 'long' : undefined}>
            {failed ? walletAmount(wallet.equity) : initial.current}
          </output><small>USDT</small></strong>
          <dl className="wt-summary" aria-label="Realized PnL, USDT">{metrics(summary, wallet)}</dl>
        </div>
      </div>
      <dl className="wt-metrics" aria-label="Balances and PnL by origin, USDT">{metrics(balances, wallet)}</dl>
      {stale && !projection.pendingClose && <div className="wt-warning">{projection.message || 'Awaiting account reconciliation'}</div>}
    </div>
  </section>
})
