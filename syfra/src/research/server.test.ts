import { Readable } from 'node:stream'
import type { IncomingMessage, ServerResponse } from 'node:http'
import { describe, expect, it, vi } from 'vitest'
import { researchMiddleware, researchOutputLimit } from './server'

const route = '/api/strategies/research'
const id = '3a30ebd2-e994-4983-aea2-c53d75b19075'

async function send(method: string, url: string, body = '', origin = 'http://localhost:5173',
  responseStatus = 202, contentType = 'application/json') {
  const run = vi.fn(async () => ({ status: responseStatus, body: { status: 'received' } }))
  const req = Object.assign(Readable.from([Buffer.from(body)]), {
    url,
    method,
    socket: { remoteAddress: '127.0.0.1' },
    headers: { origin, host: 'localhost:5173', 'content-type': contentType, 'content-length': String(Buffer.byteLength(body)) },
  })
  const res = { statusCode: 0, end: vi.fn(), setHeader: vi.fn() }
  await researchMiddleware(run)(
    req as unknown as IncomingMessage,
    res as unknown as ServerResponse,
    vi.fn(),
  )
  return { status: res.statusCode, calls: run.mock.calls, headers: Object.fromEntries(res.setHeader.mock.calls) }
}

describe('local research bridge', () => {
  it('fits two full native catalogs only on profile responses and keeps settings bounded', () => {
    for (const op of ['submit', 'read', 'restore', 'export'] as const)
      expect(researchOutputLimit(op)).toBeGreaterThan(2 * 3_799_084)
    for (const op of ['settings', 'save-settings'] as const)
      expect(researchOutputLimit(op)).toBe(96 * 1024)
    expect(researchOutputLimit('campaigns')).toBe(4 * 1024 * 1024)
    expect(researchOutputLimit('study-report')).toBe(32 * 1024 * 1024)
  })

  it('passes the raw Portuguese request and looks up its UUID on the read-only route', async () => {
    const body = JSON.stringify({ text: 'PF > 1,2\nDD =< 20%', requestId: id, expectedRevision: 2 })
    expect(await send('POST', route, body)).toMatchObject({
      status: 202,
      calls: [['submit', undefined, body]],
    })
    expect((await send('GET', route + '/' + id)).calls).toEqual([['read', id, undefined]])
    expect((await send('GET', route + '/campaigns')).calls).toEqual([['campaigns', undefined, undefined]])
    expect((await send('POST', route + '/campaigns/start', body)).calls).toEqual([['restore', undefined, body]])
    expect((await send('GET', route + '/campaigns/start')).status).toBe(405)
  })
  it('rejects cross-origin writes, unexpected paths, verbs and oversized input before spawning', async () => {
    expect(await send('POST', route, '{}', 'https://example.org')).toMatchObject({
      status: 403,
      calls: [],
    })
    expect(await send('POST', route + '/' + id)).toMatchObject({ status: 405, calls: [] })
    expect(await send('GET', route + '/bad')).toMatchObject({ status: 404, calls: [] })
    expect(await send('POST', route, 'x'.repeat(32769))).toMatchObject({ status: 413, calls: [] })
  })
  it('reads and updates research settings only from the local origin', async () => {
    const settings = route + '/settings'
    const body = JSON.stringify({ provider: 'claude', model: 'sonnet', mcpMode: 'custom',
      mcpUrl: 'https://research.example/mcp', mcpTools: ['lookup'] })
    expect((await send('GET', settings)).calls).toEqual([['settings', undefined, undefined]])
    expect((await send('PATCH', settings, body)).calls).toEqual([['save-settings', undefined, body]])
    for (const verb of ['GET', 'PATCH'])
      expect(await send(verb, settings, '', 'https://example.org')).toMatchObject({ status: 403, calls: [] })
    expect(await send('POST', settings)).toMatchObject({ status: 405, calls: [], headers: { Allow: 'GET, PATCH' } })
    expect(await send('PATCH', settings, body, undefined, 200, 'text/plain')).toMatchObject({ status: 415, calls: [] })
    expect(await send('PATCH', settings, 'é'.repeat(16385))).toMatchObject({ status: 413, calls: [] })
  })
  it('uses the selected campaign for catalog mutations and successful file downloads', async () => {
    const item = route + '/campaigns/' + id
    const change = JSON.stringify({ name: 'Pivôs · manhã' })
    expect((await send('PATCH', item, change)).calls).toEqual([['rename', id, change]])
    expect((await send('DELETE', item)).calls).toEqual([['delete', id, undefined]])
    expect(await send('DELETE', item, '{"force":true}')).toMatchObject({ status: 400, calls: [] })
    expect(await send('GET', item + '/export', '', undefined, 200)).toMatchObject({
      calls: [['export', id, undefined]],
      headers: { 'Content-Disposition': `attachment; filename="syfra-campaign-${id}.json"` },
    })
    expect((await send('GET', item + '/export', '', undefined, 404)).headers['Content-Disposition']).toBeUndefined()
    expect((await send('POST', item)).headers.Allow).toBe('PATCH, DELETE')
    for (const invalid of [route + '/campaigns/not-an-id', item + '/export/other'])
      expect(await send('GET', invalid)).toMatchObject({ status: 404, calls: [] })
  })
  it('applies same-origin checks to both mutations and bounds the rename body', async () => {
    const item = route + '/campaigns/' + id
    for (const method of ['PATCH', 'DELETE'])
      expect(await send(method, item, '{}', 'https://example.org')).toMatchObject({ status: 403, calls: [] })
    expect(await send('PATCH', item, '{}', undefined, 200, 'text/plain')).toMatchObject({ status: 415, calls: [] })
    expect(await send('PATCH', item, 'é'.repeat(16385))).toMatchObject({ status: 413, calls: [] })
  })
  it('downloads the OMEX study report only through its local GET route', async () => {
    const report = route + '/' + id + '/report'
    expect(await send('GET', report, '', undefined, 200)).toMatchObject({
      calls: [['study-report', id, undefined]],
      headers: { 'Content-Disposition': `attachment; filename="syfra-omex-study-${id}.json"` },
    })
    expect((await send('GET', report, '', undefined, 404)).headers['Content-Disposition']).toBeUndefined()
    expect(await send('POST', report)).toMatchObject({ status: 405, calls: [], headers: { Allow: 'GET' } })
    expect(await send('GET', report, '', 'https://example.org')).toMatchObject({ status: 403, calls: [] })
    expect(await send('GET', route + '/bad/report')).toMatchObject({ status: 404, calls: [] })
  })
})
