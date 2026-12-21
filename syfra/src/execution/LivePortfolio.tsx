import type { ReactNode } from 'react'
import type { LiveAccount } from './contracts'
import type { ExecutionTab } from './tabs'
import type { ExecutionFeed } from './useExecution'
import { accountErrorMessage, entryHoldMessage, formatSpreadBps, fundingNotice, utcTime, venueName } from './presentation'
import { ExecutionOrders } from './ExecutionOrders'
import { EntryRecovery } from './EntryRecovery'
import { ExecutionTable } from './ExecutionTable'
import { originLabel } from './allocation'

type LedgerTab = Exclude<ExecutionTab, 'Orders'>

function activityReason(reason: string) {
  if (reason === 'Expired entry reservation released locally after empty BingX order and fill history.')
    return 'Reserva liberada após conferência na BingX. Nenhuma ordem ou execução encontrada.'
  if (reason === 'BingX POST /openApi/swap/v2/trade/order: API code 100001')
    return 'BingX recusou a assinatura da entrada (100001). Confira a versão do executor e as credenciais.'
  if (reason === 'Insufficient depth within the price bound. Waiting for liquidity within the signal window.') {
    return 'Aguardando liquidez dentro do limite de preço'
  }
  if (reason === 'Signal expired while waiting for depth within the price bound.') {
    return 'Prazo vencido durante a espera por liquidez'
  }
  return reason
}

function ledger(
  a: LiveAccount,
  tab: LedgerTab,
): { headers: string[]; rows: (string | null | undefined)[][] } {
  switch (tab) {
    case 'Fills':
      return {
        headers: [
          'Contract',
          'Origin',
          'Side',
          'Quantity',
          'Price',
          'P&L · USDT',
          'Fee',
          'Fee asset',
          'UTC',
          'Order',
          'Fill',
        ],
        rows: a.fills.map((f) => [
          f.symbol,
          originLabel(f.origin),
          f.side,
          f.qty,
          f.price,
          f.pnl,
          f.fee,
          f.feeAsset,
          utcTime(f.time),
          f.orderId,
          f.id,
        ]),
      }
    case 'Funding':
      return {
        headers: ['Contract', 'Amount', 'Asset', 'UTC', 'Posting'],
        rows: a.funding.map((f) => [f.symbol, f.amount, f.asset, utcTime(f.time), f.id]),
      }
    case 'Activity': {
      const observations = a.observing || a.activity.some((event) => event.hypothetical)
      const showLimit = a.activity.some((event) => event.hypothetical && event.limitPrice != null)
      const showSpread = a.venue === 'bingx' && a.activity.some((event) => event.spreadBps != null)
      return {
        headers: [
          'UTC',
          'Contract',
          'Result',
          ...(showSpread ? ['Spread · bps'] : []),
          'Strategy',
          'Receipt',
          ...(observations ? ['Mode', 'Estimated quantity', ...(showLimit ? ['Limit price'] : []), 'Delay · ms'] : []),
        ],
        rows: a.activity.map((event) => [
          utcTime(event.time),
          event.symbol,
          activityReason(event.reason),
          ...(showSpread ? [formatSpreadBps(event.spreadBps)] : []),
          event.strategyId,
          event.receiptId,
          ...(observations
            ? [
                event.hypothetical ? 'Hypothetical' : 'Execution',
                event.quantity,
                ...(showLimit ? [event.limitPrice] : []),
                event.delayMs != null ? String(event.delayMs) : null,
              ]
            : []),
        ]),
      }
    }
  }
}

function LedgerTable({ account, tab }: { account: LiveAccount; tab: LedgerTab }) {
  const { headers, rows } = ledger(account, tab)
  const empty = tab === 'Funding' && account.fundingPendingSymbols?.length
    ? 'Aguardando histórico de funding.'
    : account.lastReconciledMs
    ? 'No ' + tab.toLowerCase() + ' in the latest ledger.'
    : 'Awaiting account reconciliation.'
  return (
    <ExecutionTable headers={headers} empty={rows.length ? undefined : empty}>
      {rows.map((row, i) => (
        <tr key={i}>{row.map((cell, j) => <td key={j}>{cell ?? '—'}</td>)}</tr>
      ))}
    </ExecutionTable>
  )
}

export function LivePortfolio({
  execution: e,
  active,
  children,
  onSettings,
}: {
  execution: ExecutionFeed
  active: ExecutionTab
  children: ReactNode
  onSettings: () => void
}) {
  const a = e.account
  const readError = e.readError || e.status?.liveError
  if (!a)
    return (
      <div className="pp-panel">
        {children}
        <div className="pp-content">
          <p className="pp-empty" role="status">
            {readError || (!e.status
              ? 'Reading execution accounts…'
              : 'Select a live execution account in Settings.')}
          </p>
          <button type="button" className="st-action" onClick={onSettings}>
            Open Settings
          </button>
        </div>
      </div>
    )
  return (
    <div className="pp-panel">
      <div className="pp-status">
        <span data-stale={e.snapshotStale}>
          <i /> {venueName(a.venue)} · {a.environment} · {a.alias}
        </span>
        <span>
          {a.connected ? (a.observing ? 'watching signals' : a.mode) : 'disconnected'}
          {e.snapshotStale && (a.positionSnapshotMs ?? a.lastReconciledMs) ? ' · last known' : ''}
        </span>
      </div>
      {children}
      {(a.entryHold || a.error || readError) && (
        <p className="pp-error pp-content" role="status">
          {readError || entryHoldMessage(a) || accountErrorMessage(a)}
        </p>
      )}
      {fundingNotice(a) && <p className="pp-content" role="status">{fundingNotice(a)}</p>}
      <EntryRecovery execution={e} />
      {active === 'Orders'
        ? <ExecutionOrders key={[a.venue, a.environment, a.id, a.accountTag].join('/')} account={a} execution={e} />
        : <LedgerTable account={a} tab={active} />}
    </div>
  )
}
