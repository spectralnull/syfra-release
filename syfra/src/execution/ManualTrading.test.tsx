import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { AllocationSettings } from './AllocationSettings'
import { ManualTrading } from './ManualTrading'
import { manualDestination } from './presentation'
import { ExecutionOrders } from './ExecutionOrders'
import { fillNotice, validateEntryQuote } from './ManualEntryReview'
import type { LiveAccount, ManualEntryDraft, ManualTicket } from './contracts'
import type { ExecutionFeed } from './useExecution'

const account: LiveAccount = {
  id: 'desk', alias: 'Desk', venue: 'bingx', environment: 'vst', connected: true, mode: 'observe',
  lastReconciledMs: Date.UTC(2026, 10, 30, 18, 29, 59), error: null, lastSignalMs: null,
  realizedPnl: null, unrealizedPnl: null, available: '120', equity: '120', policy: null,
  accountTag: 'desk-tag', activity: [], funding: [], fills: [], positions: [], manualTicketSupported: true, manualGtcSupported: true,
  orders: [{
    symbol: 'BTC-USDT', clientId: 'client', orderId: 'native', purpose: 'entry', side: 'sell',
    quantity: '0.0001', filledQty: '0', status: 'open', receiptId: 'manual:ticket', origin: 'manual',
    strategyId: 'manual', exitDueMs: null,
  }],
  allocation: {
    manualUsdt: '20', monitorUsdt: '100', manualUsedUsdt: '5.854849', manualAvailableUsdt: '14.145151',
    monitorUsedUsdt: '0', monitorAvailableUsdt: '100',
  },
}

it('explains immediately marketable limits using the opposite side of the reviewed book', () => {
  const book = { bid: '58142.90', ask: '58143.20', timeInForce: 'GTC' as const }
  expect(fillNotice({ ...book, side: 'short', limitPrice: '58142.90' })).toContain('A venda pode executar')
  expect(fillNotice({ ...book, side: 'long', limitPrice: '58143.20' })).toContain('A compra pode executar')
  for (const side of ['short', 'long'] as const)
    expect(fillNotice({ ...book, side, limitPrice: '58143' })).toContain('no livro ao preço limite')
})

function render(liveStale: boolean) {
  const a = account
  const execution = { account: a, liveStale, snapshotStale: liveStale, view: { venue: a.venue, accountId: a.id } } as ExecutionFeed
  return {
    ticket: renderToStaticMarkup(<ManualTrading execution={execution} onOrders={() => {}} />),
    settings: renderToStaticMarkup(<AllocationSettings execution={execution} account={a} />),
  }
}

it('marks retained balances and reservations until the next confirmed reconciliation', () => {
  for (const panel of Object.values(render(true))) {
    expect(panel).toContain('Saldo aguardando atualização')
    expect(panel).toContain('2026-11-30 18:29:59 UTC')
    expect(panel).toContain('A reserva será ajustada')
    expect(panel).toContain('14.145151')
  }
  for (const panel of Object.values(render(false))) expect(panel).not.toContain('Saldo aguardando atualização')
})

const ticket: ManualTicket = {
  id: 'ticket', entryId: null, clientId: 'client', action: 'open', symbol: 'BTCUSDT', side: 'short',
  notionalUsdt: '6', limitPrice: '58000', quantity: '0.0001', filled: '0.0000', createdMs: 10000,
  orderStatus: 'open', status: 'submitted', reason: null, timeInForce: 'GTC',
}

function renderOrders(tickets: ManualTicket[], orders = account.orders) {
  const a = { ...account, orders, manualTickets: tickets }
  return renderToStaticMarkup(<ExecutionOrders account={a} execution={{ account: a } as ExecutionFeed} />)
}

it('keeps GTC order entry in Manual trading with positions and order history in their own windows', () => {
  const a = { ...account, manualTickets: [ticket] }
  const execution = { account: a, view: { venue: a.venue, accountId: a.id } } as ExecutionFeed
  const form = renderToStaticMarkup(<ManualTrading execution={execution} onOrders={() => {}} />)
  expect(form).toContain('<option value="GTC" selected="">')
  expect(form).not.toMatch(/Posições manuais|Reduzir posição|Revisar redução|Tickets manuais|Cancelar saldo pendente|native|manual:ticket|Configurações de execução|Abrir Settings/)
  const joined = renderOrders([{ ...ticket, marginUsdt: '10', leverage: '10', notionalUsdt: '93.36' }])
  expect(joined.match(/<tr>/g)).toHaveLength(2) // header and one reconciled order
  for (const value of ['GTC', 'Margem máxima', 'Nominal estimado', '93.36', 'native', 'manual:ticket', 'Cancelar saldo pendente'])
    expect(joined).toContain(value)
})

it('shows Market separately from the three BingX limit validities when the worker supports them', () => {
  const a = { ...account, bingxOrderTypes: true }
  const execution = { account: a, view: { venue: a.venue, accountId: a.id } } as ExecutionFeed
  const form = renderToStaticMarkup(<ManualTrading execution={execution} onOrders={() => {}} />)
  for (const value of ['Order Type', 'Time in Force', 'market', 'limit', 'IOC', 'GTC', 'FOK', 'Chase'])
    expect(form).toContain(value)
  expect(render(false).ticket).not.toContain('value="FOK"')
})

it('names the selected manual destination and distinguishes test environments', () => {
  const mainnet = { ...account, environment: 'mainnet' as const, alias: 'BingX Mainnet' }
  expect(manualDestination('bingx', mainnet)).toBe('BingX Mainnet Live')
  expect(manualDestination('bybit', { ...mainnet, venue: 'bybit', alias: 'Desk 2' })).toBe('Bybit Mainnet Live · Desk 2')
  expect(manualDestination('bingx', account)).toBe('BingX VST · Desk')
  expect(manualDestination('paper', mainnet)).toBe('Paper')
  expect(manualDestination('bybit', mainnet)).toBe('Bybit')
})

it('tracks queued and long-lived active requests even when outside the native order window', () => {
  const queued = { ...ticket, id: 'waiting', clientId: null, orderStatus: null, status: 'queued' as const }
  const orders = renderOrders([queued, { ...ticket, id: 'old', orderStatus: 'partial', filled: '0.00004' }], [])
  expect(orders).toContain('manual:waiting')
  expect(orders).toContain('manual:old')
  expect(orders).toContain('queued')
  expect(orders).toContain('partial')
  expect(orders.match(/Cancelar saldo pendente/g)).toHaveLength(2)
  expect(renderOrders([{ ...ticket, orderStatus: 'unknown' }], [])).toContain('Cancelar saldo pendente')
  expect(renderOrders([{ ...queued, status: 'failed', reason: 'worker rejected order' }], []))
    .toContain('worker rejected order')
})

it('distinguishes cancellations, partial fills, and pending cancellation without offering a second cancellation', () => {
  const cancelled = { ...ticket, timeInForce: 'IOC' as const, orderStatus: 'cancelled', status: 'cancelled' as const }
  expect(renderOrders([cancelled], [])).toContain('Cancelada sem execução')
  expect(renderOrders([{ ...cancelled, filled: '0.00004' }], [])).toContain('Execução parcial · restante cancelado')
  expect(renderOrders([{ ...ticket, status: 'cancel_requested' }])).toContain('Cancelamento solicitado')
  for (const status of ['filled', 'awaiting-fills', 'rejected', 'cancelled'])
    expect(renderOrders([ticket], [{ ...account.orders[0], status }])).not.toContain('Cancelar saldo pendente')
  expect(renderOrders([{ ...ticket, status: 'cancel_requested' }])).not.toContain('Cancelar saldo pendente')
})

it('uses a fresh venue quote for the exact account, order, contract and side under review', () => {
  const draft: ManualEntryDraft = { side: 'short', symbol: 'BTCUSDT', timeInForce: 'GTC', marginUsdt: '10', limitPrice: '58350' }
  const quote = { ...draft, limitPrice: '58350.00', accountTag: account.accountTag, venue: account.venue, accountId: account.id,
    environment: account.environment, base: 'BTC', leverage: '10', quantity: '0.0016', notionalUsdt: '93.36',
    reservedUsdt: '9.42936', ask: '58312.30', bid: '58312.20', asOfMs: 100000 }
  expect(validateEntryQuote(quote, draft, account, 101000)).toEqual(quote)
  const market = { side: draft.side, symbol: draft.symbol, marginUsdt: draft.marginUsdt, orderType: 'market' as const }
  const { limitPrice: _price, timeInForce: _tif, ...terms } = quote
  const marketQuote = { ...terms, ...market }
  expect(fillNotice(validateEntryQuote(marketQuote, market, account, 101000))).toContain('Market')
  for (const change of [{ timeInForce: 'IOC' }, { limitPrice: '58350' }, { orderType: 'limit' }])
    expect(() => validateEntryQuote({ ...marketQuote, ...change }, market, account, 101000)).toThrow()
  expect(fillNotice({ ...quote, timeInForce: 'FOK' })).toContain('por inteiro')
  for (const change of [{ accountId: 'other' }, { accountTag: null }, { venue: 'bybit' }, { environment: 'mainnet' },
    { side: 'long' }, { symbol: 'ALTUSDT' }, { timeInForce: 'IOC' }, { marginUsdt: '100' }, { limitPrice: '10000' },
    { leverage: '0.5' }, { quantity: '0' }, { bid: null }, { reservedUsdt: '10.01' }, { asOfMs: 40000 }]) {
    expect(() => validateEntryQuote({ ...quote, ...change }, draft, account, 101000)).toThrow()
  }
})
