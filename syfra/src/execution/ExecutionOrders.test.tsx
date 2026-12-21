import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import type { ExchangeExecution, LiveAccount, LiveOrder, ManualTicket, UnattributedOpenOrder } from './contracts'
import { validateChaseQuote } from './ChaseOrder'
import { units } from './allocation'
import { accountFreshness, accountSnapshotCurrent, needsStatusFollowUp } from './accountFreshness'
import { ExecutionOrders } from './ExecutionOrders'
import type { ExecutionFeed } from './useExecution'

const cancelled: LiveOrder = {
  symbol: 'BTC-USDT', orderId: 'venue-gtc', clientId: 'client-gtc', time: 1,
  origin: 'manual', purpose: 'entry', status: 'cancelled', side: 'sell', timeInForce: 'GTC',
  quantity: '0.0016', filledQty: '0.0000', strategyId: 'manual', receiptId: 'manual:order', exitDueMs: null,
}
const confirmed: ExchangeExecution = {
  symbol: 'BTC-USDT', orderId: 'venue-short', side: 'sell', origin: 'external', time: 2,
  filledQty: '0.0016', avgFillPrice: '58242.9', fillCount: 2,
}

const ticket: ManualTicket = {
  id: 'ticket', clientId: 'client-gtc', action: 'open', side: 'short', status: 'submitted',
  symbol: 'BTCUSDT', notionalUsdt: '100', timeInForce: 'GTC', limitPrice: '58490', orderStatus: 'partial',
  quantity: '0.0016', filled: '0.0001', entryId: null, createdMs: 1, reason: null,
}

it('follows pending market closes without treating submission as a fill or a stream change as fresh', () => {
  const closing = { ...ticket, action: 'close' as const, limitPrice: null, orderStatus: 'open', filled: '0' }
  const account: LiveAccount = {
    id: 'desk', alias: 'Desk', venue: 'bingx', environment: 'vst', connected: true, mode: 'live',
    lastReconciledMs: 1000, lastSignalMs: null, error: null, policy: null, equity: '100', available: '90',
    realizedPnl: null, unrealizedPnl: null, manualTickets: [closing], orders: [], activity: [], funding: [],
    accountTag: 'desk-tag', fills: [], positions: [],
  }
  const render = () => renderToStaticMarkup(<ExecutionOrders account={account} execution={{} as ExecutionFeed} />)
  expect(render()).toContain('Aguardando confirmação da saída')
  expect(needsStatusFollowUp(account)).toBe(true)
  for (const orderStatus of ['filled', 'cancelled', 'rejected']) {
    account.manualTickets = [{ ...closing, orderStatus }]
    expect(needsStatusFollowUp(account)).toBe(false)
    expect(render()).not.toContain('Aguardando confirmação da saída')
  }
  expect(needsStatusFollowUp({ ...account, manualTickets: [ticket] })).toBe(false)
  expect(needsStatusFollowUp({ ...account, manualTickets: [{ ...closing, limitPrice: '100' }] })).toBe(false)
  account.error = 'BingX private stream changed during reconciliation. A fresh account read is required.'
  expect(needsStatusFollowUp(account)).toBe(true)
  expect(accountFreshness(1000, account, 1000)).toBe('account-error')
  expect(accountSnapshotCurrent(1000, account, 1000)).toBe(false)
  expect(needsStatusFollowUp({ ...account, connected: false })).toBe(false)
  expect(needsStatusFollowUp({ ...account, error: 'Account identity changed' })).toBe(false)
})

it.each(['bybit', 'bingx'] as const)('offers Chase only on eligible manual GTC orders on %s', venue => {
  function table(changes: Partial<ManualTicket> = {}, live: Partial<LiveAccount> = {}) {
    const account = { venue, connected: true, accountTag: 'a', manualChaseSupported: true,
      orders: [], manualTickets: [{ ...ticket, ...changes }], ...live } as LiveAccount
    return renderToStaticMarkup(<ExecutionOrders account={account} execution={{} as ExecutionFeed} />)
  }
  const idle = table()
  expect(idle).toContain('>Revisar Chase</button>')
  expect(idle).not.toMatch(/Chase ativo|Parar Chase|Confirmar Chase/)
  expect(table({}, { manualChaseSupported: undefined })).toMatch(/disabled="" title="Disponível após a atualização do executor">Revisar Chase/)
  for (const change of [{ timeInForce: 'IOC' }, { action: 'close', timeInForce: null }, { clientId: null }, { orderStatus: 'filled' },
    { filled: '0.0016' }, { status: 'cancel_requested' }] as Partial<ManualTicket>[])
    expect(table(change)).not.toContain('>Revisar Chase</button>')
  expect(table({ action: 'close' })).toContain('<td>Limit GTC</td>')
  expect(table({ action: 'close' })).toContain('>Revisar Chase</button>')
  expect(table({}, { orders: [{ ...cancelled, status: 'awaiting-fills', venueStatus: 'Cancelled' }] }))
    .not.toContain('Cancelar saldo pendente')
  const chase = { rootId: 'start', previousTicketId: 'parent', active: true, current: true,
    mode: 'continuous' as const, boundPrice: '58000' }
  const running = table({ chase })
  for (const text of ['Chase ativo', 'Parar Chase', 'Cancelar saldo pendente', 'Ticket anterior', '58000']) expect(running).toContain(text)
  expect(running).not.toContain('>Revisar Chase</button>')
  expect(table({ chase: { ...chase, current: false } })).not.toMatch(/Parar Chase|Cancelar saldo pendente|>Revisar Chase</)
  expect(table({ status: 'queued', orderStatus: null, clientId: null, quantity: null,
    chase: { ...chase, mode: 'once', active: false } })).toContain('Cancelar saldo pendente')
  if (venue === 'bybit') {
    const pending = table({ action: 'close', chase: { ...chase, mode: 'once', active: false, amendPending: true } })
    expect(pending).toContain('Aguardando reajuste da Bybit')
    expect(pending).not.toContain('Revisar Chase')
    expect(pending).toContain('Cancelar saldo pendente')
  }
})

it.each(['bybit', 'bingx'] as const)('binds a %s quote to the venue, account, order, remaining size and timestamp', venue => {
  const expected = { accountId: 'a', accountTag: 'tag', venue, environment: 'mainnet' as const, ticketId: 'ticket', side: 'sell' as const,
    clientId: 'client', symbol: 'BTCUSDT', orderId: 'venue', previousPrice: '58490', remainingUnits: units('0.0015')! }
  const q = { accountId: 'a', accountTag: 'tag', environment: 'mainnet', venue, ticketId: 'ticket', side: 'sell',
    clientId: 'client', symbol: 'BTC-USDT', orderId: 'venue', previousPrice: '58490.0', remainingQty: '0.0015',
    limitPrice: '58300.3', asOfMs: 100000 }
  expect(validateChaseQuote(q, expected, 120000)).toEqual(q)
  for (const patch of [{ accountTag: 'old' }, { accountId: 'b' }, { environment: 'testnet' }, { venue: venue === 'bybit' ? 'bingx' : 'bybit' },
    { clientId: '' }, { orderId: 'other' }, { ticketId: 'sibling' }, { symbol: 'ETH-USDT' }, { side: 'buy' },
    { remainingQty: '0.001' }, { previousPrice: '58491' }, { limitPrice: '0' }, { asOfMs: 50000 }, { asOfMs: 122000 }])
    expect(() => validateChaseQuote({ ...q, ...patch }, expected, 120000)).toThrow()
})

function render(orders: LiveOrder[], exchangeExecutions: ExchangeExecution[] = [], unattributedOpenOrders?: UnattributedOpenOrder[]) {
  const account = { orders, exchangeExecutions, unattributedOpenOrders, positionSnapshotMs: 5_000 } as LiveAccount
  const html = renderToStaticMarkup(<ExecutionOrders account={account} execution={{} as ExecutionFeed} />)
  return html.split('<tbody>')[1].split('</tbody>')[0].match(/<tr>.*?<\/tr>/g) ?? []
}

it('shows a Monitor GTC at its recorded price without presenting manual order actions', () => {
  const [row] = render([{ ...cancelled, origin: 'monitor', status: 'open', filledQty: '0',
    strategyId: 'sweep', receiptId: 'signal', limitPrice: '0.03412' }])
  expect(row).toContain('<td>Monitor</td><td>sell</td><td>Limit GTC</td>')
  expect(row).toContain('<td>0.03412</td>')
  expect(row).not.toContain('Revisar Chase')
})

it('distinguishes a Bybit market entry from a limit IOC on the order that was actually sent', () => {
  const common = { ...cancelled, origin: 'monitor' as const, timeInForce: 'IOC' as const }
  const [market] = render([{ ...common, orderType: 'Market', limitPrice: null }])
  expect(market).toContain('<td>Monitor</td><td>sell</td><td>Market</td>')
  expect(market).not.toMatch(/Revisar Chase|Limit IOC/)
  const [limit] = render([{ ...common, orderType: 'Limit', limitPrice: '58200' }])
  expect(limit).toContain('<td>Limit IOC</td>')
  const [legacy] = render([{ ...common, timeInForce: undefined, limitPrice: '58200' }])
  expect(legacy).toContain('<td>Limit IOC</td>')
})

it.each([['unknown', 'Aguardando confirmação da corretora'], ['awaiting-fills', 'Aguardando confirmação dos fills']])(
  'identifies an unresolved Monitor order (%s) without assigning a terminal outcome', (status, label) => {
    const [row] = render([{ ...cancelled, origin: 'monitor', status }])
    expect(row).toContain(label)
    expect(row).not.toMatch(/Cancelada|Execução confirmada|Cancelar saldo/)
  },
)

it('shows a confirmed venue execution beside a cancelled local sell of the same size and contract', () => {
  const rows = render([cancelled], [confirmed])
  expect(rows).toHaveLength(2)
  expect(rows[0]).toContain('Execução confirmada')
  expect(rows[0]).toContain('<td>Exchange</td><td>sell</td><td>—</td>')
  expect(rows[0]).toContain('<td>—</td><td>0.0016</td><td>—</td><td>—</td>')
  expect(rows[0]).toContain('58242.9')
  expect(rows[0]).toContain('Fills confirmados</dt><dd>2')
  expect(rows[0]).toContain('venue-short')
  expect(rows[0]).not.toMatch(/GTC|IOC|Cancelar saldo|venue-gtc/)
  expect(rows[1]).toContain('Cancelada sem execução')
  expect(rows[1]).toContain('<td>Manual</td>')
  expect(rows[1]).toContain('venue-gtc')
})

it.each([
  ['cancelled', 'Cancelled', 'Cancelada sem execução'],
  ['cancelled', 'Deactivated', 'Desativada sem execução'],
  ['rejected', 'Rejected', 'Rejeitada pela corretora'],
  ['awaiting-fills', 'Cancelled', 'Aguardando confirmação dos fills'],
])('keeps the confirmed Bybit status %s/%s visible in Orders', (status, venueStatus, label) => {
  const [row] = render([{ ...cancelled, status, venueStatus }])
  expect(row).toContain('<td>' + label + '</td>')
  expect(row).toContain('Status na corretora</dt><dd>' + venueStatus + '</dd>')
})

it('deduplicates exchange order IDs per contract within the selected account', () => {
  const duplicate = { ...confirmed, orderId: cancelled.orderId! }
  const other = { ...confirmed, symbol: 'ETH-USDT', origin: 'unknown' as const }
  const rows = render([cancelled], [duplicate, confirmed, confirmed, other])
  expect(rows).toHaveLength(3)
  expect(rows.filter(row => row.includes('Execução confirmada'))).toHaveLength(2)
  expect(rows.find(row => row.includes('ETH-USDT'))).toContain('Unattributed')
})

it('shows an unattributed open venue order with unreported size as read-only', () => {
  const open = { symbol: 'PIXEL-USDT', orderId: 'pixel-open', side: 'buy', quantity: '0.00', filledQty: '0', status: 'open' }
  const [row] = render([], [], [open])
  expect(row).toContain('<td>PIXEL-USDT</td><td>Unattributed</td><td>buy</td>')
  expect(row).toContain('<td>Aberta na última leitura</td><td></td><td>—</td><td>0</td>')
  expect(row).toContain('1970-01-01 00:00:05 UTC')
  expect(row).toContain('pixel-open')
  expect(row).not.toMatch(/<button|Cancelada|Execução confirmada|Fills confirmados|Chase/)
})

it('shows an exchange take profit for the entire position without offering control of it', () => {
  const [row] = render([], [], [{ symbol: 'BTC-USDT', orderId: 'external', side: 'buy', quantity: '0.000',
    filledQty: '0', status: 'open', orderType: 'TAKE_PROFIT_MARKET', closePosition: true, reduceOnly: true,
    workingType: 'MARK_PRICE', stopPrice: '95.25' }])
  expect(row).toContain('Posição inteira')
  expect(row).toContain('Gatilho · USDT</dt><dd>95.25')
  expect(row).toContain('Preço de marca')
  expect(row).not.toMatch(/<button|Chase/)
})

it('shows exchange terms without implying ownership of a native GTC', () => {
  const [row] = render([], [], [{ symbol: 'BTC-USDT', orderId: 'native', side: 'sell', quantity: '1', filledQty: '0',
    status: 'open', orderType: 'LIMIT', timeInForce: 'GTC', limitPrice: '103.25', reduceOnly: true }])
  expect(row).toContain('Limit GTC')
  expect(row).toContain('<td>103.25</td><td>reduce-only</td>')
  expect(row).not.toMatch(/<button|Chase/)
})

it('combines matching venue fills with the open order while keeping contracts distinct', () => {
  const open = { ...confirmed, status: 'partial', quantity: '0.003', filledQty: '0.0010' }
  const other = { ...confirmed, symbol: 'ETH-USDT' }
  const rows = render([], [confirmed, other], [open, open])
  expect(rows).toHaveLength(2)
  const pending = rows.find(row => row.includes('BTC-USDT'))!
  expect(pending).toContain('Aberta · execução parcial')
  expect(pending).toContain('<td>0.003</td><td>0.0016</td>')
  expect(pending).toContain('Fills confirmados</dt><dd>2')
  expect(pending).not.toContain('<button')
  expect(rows.find(row => row.includes('ETH-USDT'))).toContain('Execução confirmada')
})

it.each([
  ['0.0003', '0.0000', 'Execução parcial · restante cancelado', '0.0003'],
  ['0.0003', '0.0008', 'Execução parcial · restante cancelado', '0.0008'],
  ['0.0016', '0.0000', 'Execução integral confirmada', '0.0016'],
  ['0.0017', '0.0000', 'Quantidade executada divergente', '0.0017'],
])('uses the reconciled quantity of the same order (%s confirmed, %s reported)', (confirmedFillQty, filledQty, label, qty) => {
  const [row] = render([{ ...cancelled, filledQty, confirmedFillQty }])
  expect(row).toContain('<td>' + label + '</td>')
  expect(row).toContain('<td>0.0016</td><td>' + qty + '</td>')
  expect(row).not.toContain('Cancelada sem execução')
})
