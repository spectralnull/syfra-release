import { RoiDetails } from './RoiTarget'
import { StockRouteDetails } from '../research/StockReport'
import { stockRoute } from '../research/stockUniverse'
import { useEffect, useRef, useState } from 'react'
import { decimalText, originLabel, units } from './allocation'
import { canReviewChase, ChaseOrder } from './ChaseOrder'
import type { ExchangeExecution, LiveAccount, LiveOrder, ManualTicket, UnattributedOpenOrder } from './contracts'
import { accountName, formatSpreadBps, utcTime } from './presentation'
import type { ExecutionFeed } from './useExecution'

type OrderRow = {
  order?: LiveOrder; ticket?: ManualTicket; exchange?: ExchangeExecution; unattributed?: UnattributedOpenOrder; time?: number
}
const terminalStatuses = new Set(['filled', 'cancelled', 'rejected', 'awaiting-fills'])

function exchangeKey(symbol: string, id: string) {
  return JSON.stringify([symbol, id])
}

function accountOrders(account: LiveAccount): OrderRow[] {
  const native = new Map(account.orders.map(order => [order.clientId, order]))
  const rows: OrderRow[] = (account.manualTickets ?? []).map(ticket => {
    const order = ticket.clientId ? native.get(ticket.clientId) : undefined
    if (order) native.delete(order.clientId)
    return { ticket, order, time: order?.time ?? ticket.createdMs }
  })
  for (const order of native.values()) rows.push({ order, time: order.time })
  const seen = new Set(account.orders.flatMap(order => order.orderId ? [exchangeKey(order.symbol, order.orderId)] : []))
  const pending = new Map<string, OrderRow>()
  for (const order of account.unattributedOpenOrders ?? []) {
    const key = exchangeKey(order.symbol, order.orderId)
    if (pending.has(key)) continue
    const row = { unattributed: order, time: account.positionSnapshotMs ?? undefined }
    pending.set(key, row)
    rows.push(row)
  }
  for (const exchange of account.exchangeExecutions ?? []) {
    const key = exchangeKey(exchange.symbol, exchange.orderId)
    if (seen.has(key)) continue
    seen.add(key)
    const openRow = pending.get(key)
    if (openRow?.unattributed?.side === exchange.side) openRow.exchange = exchange
    else rows.push({ exchange, time: exchange.time })
  }
  return rows.sort((a, b) => (b.time ?? 0) - (a.time ?? 0))
}

function filledQuantity({ order, ticket }: OrderRow) {
  const reported = order?.filledQty ?? ticket?.filled
  const confirmed = order?.confirmedFillQty
  const quantity = units(confirmed)
  return quantity !== null && quantity > (units(reported) ?? -1n) ? confirmed : reported
}

function canCancel(row: OrderRow) {
  const { order, ticket } = row
  if (order?.status === 'awaiting-fills' && order.venueStatus) return false
  if (ticket?.chase?.current === false) return false
  if (ticket?.chase?.active && ticket.status !== 'cancel_requested') return true
  const filled = units(filledQuantity(row))
  const requested = units(order?.quantity ?? ticket?.quantity)
  return ticket && (ticket.status === 'queued' || ticket.status === 'submitted')
    && (filled === null || requested === null || filled < requested)
    && !terminalStatuses.has(order?.status ?? ticket.orderStatus ?? '')
}

function remainingUnits(row: OrderRow) {
  const quantity = units(row.order?.quantity ?? row.ticket?.quantity)
  const filled = units(filledQuantity(row))
  return quantity !== null && filled !== null ? quantity - filled : 0n
}

function orderTerms(order: LiveOrder | undefined, ticket: ManualTicket | undefined) {
  if (order?.orderType === 'Market' || order?.limitPrice === null || (!order && ticket?.limitPrice === null))
    return 'Market'
  const tif = order?.timeInForce ?? ticket?.timeInForce
  if (tif) return 'Limit ' + tif
  if (order?.purpose === 'entry' || ticket?.action === 'open') return 'Limit IOC'
  return order?.orderType === 'Limit' || order?.limitPrice || ticket?.limitPrice ? 'Limit' : '—'
}

function chaseCandidate(row: OrderRow) {
  const { order, ticket } = row
  return !!ticket && ticket.status === 'submitted' &&
    ticket.chase?.current !== false && !ticket.chase?.active && !ticket.chase?.amendPending && !!ticket.clientId && !!ticket.limitPrice &&
    (order?.timeInForce ?? ticket.timeInForce) === 'GTC' &&
    ['open', 'partial'].includes(order?.status ?? ticket.orderStatus ?? '') && remainingUnits(row) > 0n
}

function orderStatus(row: OrderRow) {
  const { order, ticket } = row
  const status = order?.status ?? ticket?.orderStatus
  const filled = units(filledQuantity(row))
  const requested = units(order?.quantity ?? ticket?.quantity)
  if (filled !== null && requested !== null && filled > requested) return 'Quantidade executada divergente'
  if (status === 'cancelled') {
    const deactivated = order?.venueStatus === 'Deactivated'
    if (filled === 0n) return deactivated ? 'Desativada sem execução' : 'Cancelada sem execução'
    if (filled !== null && requested !== null && filled > 0n) {
      if (filled === requested) return 'Execução integral confirmada'
      return deactivated ? 'Execução parcial · restante desativado' : 'Execução parcial · restante cancelado'
    }
  }
  if (status === 'rejected' && order?.venueStatus === 'Rejected') return 'Rejeitada pela corretora'
  if (ticket?.status === 'cancel_requested' && !terminalStatuses.has(status ?? ''))
    return 'Cancelamento solicitado'
  if (status === 'unknown') return 'Aguardando confirmação da corretora'
  if (status === 'awaiting-fills') return 'Aguardando confirmação dos fills'
  if (status === 'open' && ticket?.action === 'close' && orderTerms(order, ticket) === 'Market')
    return 'Aguardando confirmação da saída'
  return status ?? ticket?.status ?? '—'
}

function ExchangeOrderRow({ record, fills, snapshotTime }: {
  record: UnattributedOpenOrder | ExchangeExecution; fills?: ExchangeExecution; snapshotTime?: number | null
}) {
  const open = 'quantity' in record ? record : undefined
  const quantity = open?.closePosition ? 'Posição inteira' : open && (units(open.quantity) ?? 0n) > 0n ? open.quantity : '—'
  const filled = (units(fills?.filledQty) ?? -1n) > (units(open?.filledQty) ?? -1n) ? fills?.filledQty : open?.filledQty
  const status = open ? (open.status === 'partial' ? 'Aberta · execução parcial' : 'Aberta na última leitura') : 'Execução confirmada'
  return <tr>
    <td>{record.symbol}</td><td>{originLabel(open ? 'unknown' : fills?.origin)}</td><td>{record.side}</td>
    <td>{open?.orderType === 'LIMIT' ? ['Limit', open.timeInForce].filter(Boolean).join(' ')
      : open?.orderType === 'MARKET' ? 'Market' : open?.orderType ?? '—'}</td><td>{status}</td><td></td>
    <td>{quantity}</td><td>{filled ?? '—'}</td><td>{open?.limitPrice ?? '—'}</td><td>{open?.reduceOnly ? 'reduce-only' : '—'}</td>
    <td><details className="order-details"><summary>Detalhes</summary><dl>
      {open && <><dt>Consulta da conta · UTC</dt><dd>{utcTime(snapshotTime)}</dd></>}
      {open?.stopPrice && Number(open.stopPrice) > 0 && <>
        <dt>Gatilho · USDT</dt><dd>{open.stopPrice}</dd>
        <dt>Referência</dt><dd>{open.workingType === 'MARK_PRICE' ? 'Preço de marca'
          : open.workingType === 'CONTRACT_PRICE' ? 'Preço do contrato' : '—'}</dd>
      </>}
      {fills && <>
        <dt>Último fill · UTC</dt><dd>{utcTime(fills.time)}</dd>
        <dt>Preço médio de execução · USDT</dt><dd>{fills.avgFillPrice}</dd>
        <dt>Fills confirmados</dt><dd>{fills.fillCount}</dd>
      </>}
      <dt>Exchange ID</dt><dd>{record.orderId}</dd>
    </dl></details></td>
  </tr>
}

function CancelOrder({ account, ticket, filled, execution, stopChase, onBack, onConfirmed }: {
  account: LiveAccount; ticket: ManualTicket; filled: string; execution: ExecutionFeed
  stopChase: boolean; onBack: () => void; onConfirmed: () => void
}) {
  const [failed, setFailed] = useState(false)
  const heading = useRef<HTMLElement>(null)
  useEffect(() => { heading.current?.focus() }, [])
  async function confirm() {
    if (execution.busy) return
    const ok = await execution.submitManual({ action: stopChase ? 'manual-stop-chase' : 'manual-cancel',
      accountId: account.id, ticketId: ticket.id })
    if (ok) onConfirmed()
    else setFailed(true)
  }
  return <section className="order-cancel" aria-label={stopChase ? 'Confirmação de parada do Chase' : 'Confirmação do cancelamento'}>
    <strong tabIndex={-1} ref={heading}>{stopChase ? 'Parar Chase' : 'Cancelar saldo da ordem'} · {ticket.symbol} · {ticket.side.toUpperCase()}</strong>
    <span>{accountName(account)} · {account.environment} · Executada {filled} · ID {ticket.id}</span>
    {stopChase ? <span>A GTC permanece no livro. Um reajuste já enviado pode ser concluído.</span> :
      ticket.chase?.active && <span>O cancelamento encerra o Chase e cancela o saldo pendente.</span>}
    <div className="manual-buttons">
      <button type="button" className="st-action st-action-accent" disabled={execution.busy} onClick={confirm}>
        {stopChase ? 'Confirmar parada' : 'Confirmar cancelamento'}
      </button>
      <button type="button" className="st-action" disabled={execution.busy} onClick={onBack}>Voltar</button>
    </div>
    {failed && <p role="status">{execution.message || 'O executor não confirmou a solicitação.'}</p>}
  </section>
}

export function ExecutionOrders({ account, execution }: { account: LiveAccount; execution: ExecutionFeed }) {
  const [review, setReview] = useState<{ id: string; type: 'cancel' | 'chase' | 'stop' } | null>(null)
  const [notice, setNotice] = useState('')
  const rows = accountOrders(account)
  const selected = review ? rows.find(row => row.ticket?.id === review.id && (
    review.type === 'chase' ? canReviewChase(account, row.ticket.action, execution) && chaseCandidate(row) :
    review.type === 'stop' ? row.ticket.chase?.active && row.ticket.chase.current : canCancel(row))) : undefined
  const available = Boolean(selected)
  useEffect(() => {
    if (review && !available) {
      setReview(null)
      setNotice('A ordem mudou durante a revisão.')
    }
  }, [review, available])
  function show(id: string, type: 'cancel' | 'chase' | 'stop') {
    setNotice('')
    setReview({ id, type })
  }
  function complete(message: string) {
    setReview(null)
    setNotice(message)
  }
  return <div className="execution-table">
    {selected?.ticket && (review?.type === 'chase'
      ? <ChaseOrder key={[account.venue, account.environment, account.id, account.accountTag, selected.ticket.id, selected.ticket.clientId, selected.order?.orderId,
          selected.ticket.symbol, selected.ticket.side, selected.ticket.action, selected.ticket.limitPrice, remainingUnits(selected)].join('/')}
        account={account} execution={execution} ticket={selected.ticket}
        remainingUnits={remainingUnits(selected)} orderId={selected.order?.orderId ?? null}
        onBack={() => setReview(null)} onConfirmed={() => complete('Solicitação de Chase registrada.')} />
      : <CancelOrder key={selected.ticket.id + '/' + review?.type} account={account} ticket={selected.ticket}
        stopChase={review?.type === 'stop'} filled={filledQuantity(selected) ?? '—'} execution={execution}
        onBack={() => setReview(null)} onConfirmed={() => complete(review?.type === 'stop'
          ? 'Solicitação de parada do Chase registrada.' : 'Solicitação de cancelamento registrada.')} />)}
    {notice && <p className="pp-content" role="status">{notice}</p>}
    {!rows.length ? <p className="pp-empty">{account.lastReconciledMs
      ? 'No orders in the latest ledger.' : 'Awaiting account reconciliation.'}</p> :
    <table>
      <thead><tr>{['Contract', 'Origin', 'Side', 'Type / TIF', 'Status', 'Action', 'Quantity', 'Filled', 'Limit · USDT',
        'Purpose', 'Details'].map(header => <th key={header}>{header}</th>)}</tr></thead>
      <tbody>{rows.map(row => {
        const venueOrder = row.unattributed ?? row.exchange
        if (venueOrder) return <ExchangeOrderRow key={(row.unattributed ? 'open:' : 'exchange:') + exchangeKey(venueOrder.symbol, venueOrder.orderId)}
          record={venueOrder} fills={row.exchange} snapshotTime={account.positionSnapshotMs} />
        const { order, ticket } = row
        const chaseReady = ticket && canReviewChase(account, ticket.action, execution)
        const purpose = order?.purpose ?? (ticket?.action === 'open' ? 'entry' : 'exit')
        const side = order?.side ?? ((ticket?.side === 'long') === (purpose === 'entry') ? 'buy' : 'sell')
        return <tr key={ticket ? 'manual:' + ticket.id : 'order:' + order!.clientId}>
          <td>{order?.symbol ?? ticket?.symbol}</td>
          <td>{ticket ? 'Manual' : originLabel(order?.origin)}</td><td>{side}</td>
          <td>{orderTerms(order, ticket)}</td>
          <td>{orderStatus(row)}{ticket?.chase?.active && ticket.chase.current && ' · Chase ativo'}
            {ticket?.chase?.amendPending && ' · Aguardando reajuste da Bybit'}</td>
          <td>{ticket && <div className="order-actions">
            {chaseCandidate(row) &&
              <button className="st-action" disabled={execution.busy || !chaseReady}
                title={!account.manualChaseSupported ? 'Disponível após a atualização do executor' :
                  !chaseReady ? 'Aguardando conciliação da conta' : 'Revisar a cotação e escolher o modo de Chase'}
                onClick={() => show(ticket.id, 'chase')}>Revisar Chase</button>}
            {ticket.chase?.active && ticket.chase.current && <button className="st-action"
              disabled={execution.busy} onClick={() => show(ticket.id, 'stop')}>Parar Chase</button>}
            {canCancel(row) && <button className="st-action" disabled={execution.busy}
              onClick={() => show(ticket.id, 'cancel')}>Cancelar saldo pendente</button>}
          </div>}</td>
          <td>{order?.quantity ?? ticket?.quantity ?? '—'}</td><td>{filledQuantity(row) ?? '—'}</td>
          <td>{order?.limitPrice ?? ticket?.limitPrice ?? '—'}</td><td>{purpose}</td>
          <td><details className="order-details"><summary>Detalhes</summary><dl>
            <dt>UTC</dt><dd>{utcTime(row.time)}</dd>
            {order?.stockRoute && <><dt>Perpétuo TradFi</dt><dd><StockRouteDetails route={stockRoute(order.stockRoute)} /></dd></>}
            {order?.venueStatus && <><dt>Status na corretora</dt><dd>{order.venueStatus}</dd></>}
            {ticket?.marginUsdt && <><dt>Margem máxima · USDT</dt><dd>{ticket.marginUsdt}</dd></>}
            {ticket?.leverage && <><dt>Alavancagem</dt><dd>{ticket.leverage}×</dd></>}
            {ticket?.notionalUsdt && <><dt>{ticket.marginUsdt ? 'Nominal estimado' : 'Teto nominal'} · USDT</dt><dd>{decimalText(ticket.notionalUsdt)}</dd></>}
            {ticket?.spreadBps != null && <><dt>Spread · bps</dt><dd>{formatSpreadBps(ticket.spreadBps)}</dd></>}
            {ticket?.reason && <><dt>Motivo</dt><dd>{ticket.reason}</dd></>}
            {ticket?.chase && <>
              <dt>Chase</dt><dd>{ticket.chase.mode === 'once' ? 'Uma vez' : 'Contínuo'}</dd>
              <dt>{side === 'buy' ? 'Preço máximo' : 'Preço mínimo'} · USDT</dt><dd>{ticket.chase.boundPrice}</dd>
              <dt>Ticket inicial</dt><dd>{ticket.chase.rootId}</dd>
              {ticket.chase.previousTicketId && <><dt>Ticket anterior</dt><dd>{ticket.chase.previousTicketId}</dd></>}
            </>}
            <dt>Strategy</dt><dd>{order?.strategyId ?? '—'}</dd>
            <dt>Client ID</dt><dd>{order?.clientId ?? ticket?.clientId ?? '—'}</dd>
            <dt>Exchange ID</dt><dd>{order?.orderId ?? '—'}</dd>
            <dt>Receipt</dt><dd>{order?.receiptId ?? (ticket ? 'manual:' + ticket.id : '—')}</dd>
            {order?.roi && <><dt>ROI</dt><dd><RoiDetails goal={order.roi} due={order.exitDueMs} closed={order.roi.state === 'closed'}/></dd></>}
            {order?.exitDueMs != null && <><dt>Exit UTC</dt><dd>{utcTime(order.exitDueMs)}</dd></>}
          </dl></details></td>
        </tr>
      })}</tbody>
    </table>}
  </div>
}
