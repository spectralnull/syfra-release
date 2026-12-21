import { Readable } from 'node:stream'
import type { IncomingMessage, ServerResponse } from 'node:http'
import { describe, expect, it, vi } from 'vitest'
import { databankMiddleware, databankPath } from './databankServer'
import { maxAlgBytes } from './databankLimits'

const id = 'b074b49f-f9f1-4102-90db-314e7ae595f7'
const stored = Buffer.from('{"counter":1234567890123456789,"name":"ação"}')

async function send(path: string, method = 'GET', input = Buffer.alloc(0), headers = {}, status = 200,
  owner = true) {
  const run = vi.fn(async () => ({ status, payload: stored, filename: 'Carteira São Paulo.alg' }))
  const req = Object.assign(Readable.from([input]), {
    url: databankPath + path, method, socket: { remoteAddress: '127.0.0.1' },
    headers: { host: 'localhost:5173', origin: 'http://localhost:5173', ...headers },
  })
  const res = { statusCode: 0, setHeader: vi.fn(), end: vi.fn() }
  await databankMiddleware(run, async () => owner)(req as unknown as IncomingMessage, res as unknown as ServerResponse, vi.fn())
  return { status: res.statusCode, calls: run.mock.calls, payload: res.end.mock.calls[0]?.[0],
    headers: Object.fromEntries(res.setHeader.mock.calls) }
}

describe('AlgoMaker Databank routes', () => {
  it('reads the license status and submits the key only in the owner browser POST body', async () => {
    const input = Buffer.from(JSON.stringify({ licenseKey: 'fixture' }))
    const headers = { 'sec-fetch-site': 'same-origin', 'content-type': 'application/json' }
    expect((await send('/license')).calls).toEqual([['license-status', {}, undefined]])
    expect((await send('/license', 'POST', input, headers)).calls).toEqual([['license-activate', {}, input]])
    for (const extra of [{ origin: 'https://example.org' }, { 'sec-fetch-site': 'cross-site' }, { forwarded: 'proxy' }])
      expect(await send('/license', 'POST', input, { ...headers, ...extra })).toMatchObject({ status: 403, calls: [] })
    expect(await send('/license', 'POST', input, headers, 200, false)).toMatchObject({ status: 403, calls: [] })
    expect(await send('/license?licenseKey=fixture', 'POST', input, headers)).toMatchObject({ status: 400, calls: [] })
    expect(await send('/license', 'PUT')).toMatchObject({ status: 405, headers: { Allow: 'GET, POST' }, calls: [] })
    expect(await send('/license', 'POST', Buffer.alloc(16385), headers)).toMatchObject({ status: 413, calls: [] })
    expect(await send('/license', 'POST', input, { ...headers, 'content-type': 'text/plain' })).toMatchObject({ status: 415, calls: [] })
  })
  it('accepts native files beyond the research text limit and preserves their bytes', async () => {
    const file = Buffer.from(' '.repeat(32769) + stored.toString())
    const headers = { 'content-type': 'application/octet-stream', 'x-syfra-request-id': id }
    const response = await send('/bank_1/import', 'POST', file, headers)
    expect(response.calls).toEqual([['import', { bankId: 'bank_1', requestId: id }, file]])
    expect(await send('/bank_1/import', 'POST', file, { ...headers, 'content-length': String(maxAlgBytes + 1) }))
      .toMatchObject({ status: 413, calls: [] })
    expect(await send('/bank_1/import', 'POST', file, { ...headers, 'x-syfra-request-id': 'duplicate' }))
      .toMatchObject({ status: 400, calls: [] })
  })
  it('returns native export bytes and names only successful downloads', async () => {
    const path = '/bank/records/record-02/export'
    const result = await send(path)
    expect(result.payload).toEqual(stored)
    expect(result.headers['Content-Disposition']).toContain('filename="Carteira-Sao-Paulo.alg"')
    expect(result.headers['Content-Disposition']).toContain("filename*=UTF-8''Carteira%20S%C3%A3o%20Paulo.alg")
    expect((await send(path, 'GET', undefined, {}, 403)).headers['Content-Disposition']).toBeUndefined()
  })
  it('binds list, test and read operations to their exact resource', async () => {
    expect((await send('')).calls).toEqual([['banks', {}, undefined]])
    expect((await send('/bank/records?offset=150&limit=75')).calls)
      .toEqual([['records', { bankId: 'bank', offset: 150, limit: 75 }, undefined]])
    const body = Buffer.from(JSON.stringify({ requestId: id }))
    expect((await send('/bank/records/item/tests', 'POST', body, { 'content-type': 'application/json' })).calls)
      .toEqual([['start-test', { bankId: 'bank', recordId: 'item' }, body]])
    expect((await send('/tests/' + id)).calls).toEqual([['read-test', { requestId: id }, undefined]])
    for (const path of ['/bank/records?limit=0', '/bank/records?offset=-1', '/bank/records?limit=201'])
      expect(await send(path)).toMatchObject({ status: 400, calls: [] })
    for (const path of ['/bank/records/id/export/more', '/tests/invalid', '/%2F/import'])
      expect(await send(path)).toMatchObject({ status: 404, calls: [] })
    expect(await send('/bank/records/item/tests')).toMatchObject({ status: 405, calls: [] })
    expect(await send('/bank/records/item/tests', 'POST', body, { origin: 'https://example.org' }))
      .toMatchObject({ status: 403, calls: [] })
    expect(await send('/bank/records/item/tests', 'POST', body)).toMatchObject({ status: 415, calls: [] })
  })
})

it('passes a portfolio preview on stdin and rejects GET and excessive requests', async () => {
  const headers = {'content-type':'application/json'}
  const data = Buffer.from(JSON.stringify({op:'preview',bankId:'test',recordId:'other'}))
  expect((await send('/portfolio','POST',data,headers)).calls).toEqual([['portfolio',{},data]])
  expect((await send('/portfolio')).status).toBe(405)
  expect((await send('/portfolio','POST',Buffer.alloc(32769),headers)).status).toBe(413)
})
