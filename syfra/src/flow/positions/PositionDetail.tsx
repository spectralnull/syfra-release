import type { ReactNode } from 'react'
import { FiSliders } from 'react-icons/fi'
import { originLabel } from '../../execution/allocation'
import { currentPositionSnapshot, type ExecutionFeed } from '../../execution/useExecution'
import { PositionReduction } from './PositionReduction'
import { StockRouteDetails } from '../../research/StockReport'
import {
  amount,
  direction,
  duration,
  elapsed,
  quantity,
  roiLabel,
  signedPnl,
  timestamp,
  unavailable,
} from './display'
import type { FieldPosition, PositionProjection } from './types'

type Item = [string, string | null]
function Fields({ items }: { items: Item[] }) {
  return (
    <dl className="pos-fields">
      {items.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value ?? unavailable}</dd>
        </div>
      ))}
    </dl>
  )
}

export function PositionDetail({
  position: p,
  projection,
  execution,
  closeAction,
}: {
  position: FieldPosition | null
  projection: PositionProjection
  execution: ExecutionFeed
  closeAction?: ReactNode
}) {
  const open = p?.status === 'open'
  const pnl = p ? (open ? p.unrealizedPnl : p.netPnl) : null
  const account = execution.account
  const fillHistoryPending = account?.entryHold === 'fill-history-pending'
  const manual = open && projection.mode === 'live' && p.kind === 'strategy' && p.origin === 'manual'
    ? account?.positionField?.records.find((row) => row.entryId === p.nativeId && row.manualEntryId === row.entryId
      && row.origin === 'manual' && row.closedAt === null)
    : undefined
  const selected = open && p.closeRef && projection.mode === 'live' && account?.positionCloseSupported && !fillHistoryPending
    ? (p.kind === 'strategy' ? account.positionField?.records : account.positions)
      ?.find(row => row.closeRef === p.closeRef && row.symbol === p.symbol && row.side === p.side)
    : undefined
  const legacy = !fillHistoryPending && !account?.positionCloseSupported && manual
  return (
    <section className="pos-detail" aria-label="Position detail">
      <div className="pos-detail-heading">
        <h3>
          <FiSliders aria-hidden="true" /> Position detail
        </h3>
        {closeAction}
      </div>
      {p ? (
        <>
          <div className="pos-result">
            <div>
              <strong>{p.symbol}</strong>
              <span className="pos-side">{p.side.toUpperCase()}</span>
              <span className="pos-side pos-origin" data-origin={p.origin}>{originLabel(p.origin)}</span>
              <small>
                {p.strategyName ?? p.strategyId ??
                  (p.kind === 'exchange' ? 'Exchange net position' : 'Strategy unavailable')}
              </small>
              {p.sharedExposure && <small>Shared exchange exposure</small>}
            </div>
            <div className="pos-pnl">
              <span>
                {open
                  ? projection.mode === 'paper'
                    ? 'Open PnL · net'
                    : 'Unrealized PnL'
                  : 'Net realized PnL'}
              </span>
              <b data-direction={direction(pnl)}>
                {signedPnl(pnl)} {pnl !== null && <small>USDT</small>}
              </b>
            </div>
          </div>
          <StockRouteDetails route={p.stockRoute} />
          {open && p.stockExit?.bars != null && <p className="pos-message">
            Prazo · {p.stockExit.observed ?? '—'} / {p.stockExit.bars} candles negociáveis na fonte
            {p.stockExit.pending && ' · Saída pendente de sessão e preço disponíveis no destino'}
            {p.stockExit.nextOpenMs && p.stockExit.nextOpenMs <= 8.64e15
              ? ' · Próxima abertura ' + new Date(p.stockExit.nextOpenMs).toISOString() : ''}
          </p>}
          <Fields
            items={
              open
                ? [
                    ['Position ROI', roiLabel(p.roiPct)],
                    ['Notional', amount(p.notional, 'USDT')],
                    ['Avg entry', amount(p.entryPrice, 'USDT')],
                    ['Mark price', amount(p.markPrice, 'USDT')],
                    ['Quantity', quantity(p.quantity)],
                    ['Duration', duration(elapsed(p, projection.asOf))],
                    ['Initial risk', amount(p.initialRisk, 'USDT')],
                    ['Current R', amount(p.currentR, 'R')],
                  ]
                : [
                    ['Avg entry', amount(p.entryPrice, 'USDT')],
                    ['Avg exit', amount(p.exitPrice, 'USDT')],
                    ['Duration', duration(elapsed(p, projection.asOf))],
                    ['Realized R', amount(p.realizedR, 'R')],
                    ['Fees', amount(p.fees, 'USDT')],
                    ['Funding posted', amount(p.funding, 'USDT')],
                  ]
            }
          />
          {account && (selected || legacy) && <PositionReduction
            key={JSON.stringify([account.id, account.accountTag, account.bingxOrderTypes, p.id, selected?.closeRef ?? manual?.entryId])}
            symbol={p.symbol} side={p.side} available={selected?.quantity ?? manual!.quantity}
            positionRef={selected?.closeRef ?? undefined} legacyEntryId={legacy ? legacy.entryId : undefined}
            account={account} execution={execution} ready={selected
              ? currentPositionSnapshot(account, execution)
              : !execution.liveStale && projection.sync === 'ready' && account.manualTicketSupported === true} />}
          {open && projection.mode === 'live' && account?.connected && account.positionCloseSupported === false
            && !fillHistoryPending && !legacy && p.origin !== 'unknown' && <p className="pos-message">
              Fechamento pelo syfra disponível após a atualização do executor.
            </p>}
          {open && projection.mode === 'live' && account?.positionCloseSupported && !selected && !fillHistoryPending && <p className="pos-message">
            {account.unattributedOpenOrders?.some(order => order.symbol === p.symbol)
              ? 'Há uma ordem sem vínculo confirmado neste contrato. Consulte Executions → Orders antes de solicitar outro fechamento.'
              : account.orders.some(order => order.symbol === p.symbol && ['open', 'partial'].includes(order.status))
              ? 'Há uma ordem pendente neste contrato. Acompanhe-a em Executions → Orders.'
              : 'Aguardando a identificação e a conciliação da posição para habilitar o fechamento.'}
          </p>}
          <details className="pos-extra" key={p.status}>
            <summary>{open ? 'Exposure & planned levels' : 'Settlement details'}</summary>
            <Fields
              items={
                open
                  ? [
                      ['Opened at', timestamp(p.openedAt)],
                    ['Scheduled exit', timestamp(p.scheduledExitAt ?? null)],
                    ['Mark time', timestamp(p.markedAt ?? null)],
                      ['Leverage', amount(p.leverage, '×')],
                      ['Margin used', amount(p.margin, 'USDT')],
                      ['Realized on partial exits', amount(p.realizedPnl, 'USDT')],
                    ['Fees posted', amount(p.fees, 'USDT')],
                    ['Funding posted', amount(p.funding, 'USDT')],
                      ['Planned stop', amount(p.plannedStop, 'USDT')],
                      ['Planned target', amount(p.plannedTarget, 'USDT')],
                    ]
                  : [
                      ['Opened at', timestamp(p.openedAt)],
                      ['Closed at', timestamp(p.closedAt)],
                      ['Realized PnL', amount(p.realizedPnl, 'USDT')],
                      ['Net PnL', amount(p.netPnl, 'USDT')],
                      ['Initial risk', amount(p.initialRisk, 'USDT')],
                      ['Close reason', p.closeReason],
                    ]
              }
            />
          </details>
          <details className="pos-extra">
            <summary>Position identity & execution trace</summary>
            <Fields
              items={[
                projection.mode === 'paper'
                  ? [
                      'Paper position key',
                      [p.campaignId, p.strategyId, p.symbol, p.side, timestamp(p.openedAt)]
                        .map((part) => part ?? unavailable)
                        .join(' / '),
                    ]
                  : ['Position ID', p.nativeId ?? null],
                ['Exposure', p.kind === 'exchange' ? 'Exchange net' : 'Fill-linked position'],
                ['Venue', projection.venue],
                ['Account', projection.account],
                ['Environment', projection.environment],
                ['Strategy ID', p.strategyId],
                ['Strategy version', p.strategyVersion],
                ['Campaign', p.campaignId],
                ['Signal receipt', p.receiptId],
                ['Order IDs', p.orderIds.join(', ') || null],
                ['Fill IDs', p.fillIds.join(', ') || null],
              ]}
            />
          </details>
        </>
      ) : (
        <p className="pos-detail-empty">No position selected</p>
      )}
    </section>
  )
}
