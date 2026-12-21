import { Readable } from 'node:stream'
import type { IncomingMessage, ServerResponse } from 'node:http'
import { it, expect, vi } from 'vitest'
import { executionMiddleware } from './bridge'

const input = new URLSearchParams({
  accountId: 'desk', symbol: 'BTCUSDT', side: 'short', marginUsdt: '10', limitPrice: '58350', timeInForce: 'GTC',
})
async function quote(query: string, method = 'GET', origin = 'http://localhost:5173') {
  const read = vi.fn(async () => ({ leverage: '10' }))
  const commands = vi.fn()
  const req = Object.assign(Readable.from([]), {
    method, url: '/api/execution/manual-quote?' + query,
    socket: { remoteAddress: '127.0.0.1' }, headers: { host: 'localhost:5173', origin },
  })
  const res = { setHeader: vi.fn(), end: vi.fn(), statusCode: 0 }
  await executionMiddleware(commands, vi.fn(), read)(req as unknown as IncomingMessage, res as unknown as ServerResponse, vi.fn())
  expect(commands).not.toHaveBeenCalled()
  return { read, res }
}
it('routes the local order review only to its read-only worker', async () => {
  const { read, res } = await quote(input.toString())
  expect(read).toHaveBeenCalledWith(Object.fromEntries(input))
  expect(res.statusCode).toBe(200)
})
it('keeps Market clear of limit terms and forwards FOK unchanged', async () => {
  const market = 'accountId=desk&symbol=BTCUSDT&side=short&marginUsdt=10&orderType=market'
  const fok = input.toString().replace('GTC', 'FOK')
  for (const query of [market, fok]) {
    const { read, res } = await quote(query)
    expect(res.statusCode).toBe(200)
    expect(read).toHaveBeenCalledWith(Object.fromEntries(new URLSearchParams(query)))
  }
  for (const query of [market + '&timeInForce=IOC', market + '&limitPrice=100', fok + '&timeInForce=GTC']) {
    const { read, res } = await quote(query)
    expect(read).not.toHaveBeenCalled()
    expect(res.statusCode).toBe(400)
  }
})

it('rejects writes, cross-origin reads, duplicate inputs and unsupported sizes before the worker', async () => {
  for (const [query, method, origin, code] of [
    [input.toString(), 'POST', undefined, 405],
    [input.toString(), 'GET', 'https://elsewhere.example', 403],
    [input + '&marginUsdt=20', 'GET', undefined, 400],
    [input.toString().replace('marginUsdt=10', 'marginUsdt=-10'), 'GET', undefined, 400],
  ] as const) {
    const { read, res } = await quote(query, method, origin)
    expect(read).not.toHaveBeenCalled()
    expect(res.statusCode).toBe(code)
  }
})

it('reads Chase quotes only for the selected ticket via the dedicated reader', async () => {
  const ticketId = '6b65a1e4-3a4d-47ab-9e3f-d5c37ac54af4'
  const query = '?accountId=desk&ticketId=' + ticketId
  for (const [search, method, code] of [
    [query, 'GET', 200], [query, 'POST', 405], [query + '&ticketId=' + ticketId, 'GET', 400],
    ['?accountId=desk&ticketId=all', 'GET', 400],
  ] as const) {
    const submit = vi.fn(), entry = vi.fn(), readChase = vi.fn(async () => ({}))
    const req = Object.assign(Readable.from([]), { method, url: '/api/execution/manual-chase-quote' + search,
      socket: { remoteAddress: '127.0.0.1' }, headers: { host: 'localhost:5173', origin: 'http://localhost:5173' } })
    const res = { setHeader: vi.fn(), end: vi.fn(), statusCode: 0 }
    await executionMiddleware(submit, vi.fn(), entry, readChase)(req as unknown as IncomingMessage,
      res as unknown as ServerResponse, vi.fn())
    expect(res.statusCode).toBe(code)
    expect(submit).not.toHaveBeenCalled()
    expect(entry).not.toHaveBeenCalled()
    expect(readChase.mock.calls).toEqual(code === 200 ? [[{ accountId: 'desk', ticketId }]] : [])
  }
})
