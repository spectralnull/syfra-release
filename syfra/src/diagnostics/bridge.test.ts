import type { IncomingMessage, ServerResponse } from 'node:http'
import { EventEmitter } from 'node:events'
import { expect, it, vi } from 'vitest'
import { diagnosticMiddleware } from './bridge'

async function request(query = '', origin = 'http://localhost:5173', method = 'GET', fail = false) {
  const read = vi.fn(async () => {
    if (fail) throw new Error('Private host details')
    return { entries: [] }
  })
  const res = Object.assign(new EventEmitter(), {
    statusCode: 200,
    end: vi.fn(),
    setHeader: vi.fn(),
  })
  const req = {
    method,
    url: '/api/diagnostics' + query,
    headers: { host: 'localhost:5173', origin },
    socket: { remoteAddress: '127.0.0.1' },
  }
  await diagnosticMiddleware(read)(
    req as IncomingMessage,
    res as unknown as ServerResponse,
    vi.fn(),
  )
  return { read, res, body: JSON.parse(res.end.mock.calls[0][0]) }
}

it('selects a filtered historical page only on demand and reports unavailable history without exposing a traceback', async () => {
  expect((await request()).read).toHaveBeenCalledWith(undefined, expect.any(AbortSignal))
  expect(
    (await request('?history=1&level=warning&q=sol&source=Signals')).read,
  ).toHaveBeenCalledWith({ level: 'warning', q: 'sol', source: 'Signals' }, expect.any(AbortSignal))
  expect((await request('?history=1&level=info')).read).toHaveBeenCalledWith(
    { level: 'info' },
    expect.any(AbortSignal),
  )
  const failed = await request('?history=1', undefined, 'GET', true)
  expect(failed.res.statusCode).toBe(503)
  expect(failed.body).toEqual({ error: 'Diagnostic history unavailable.' })
})

it('does not inspect the journal on cross-origin requests or mutations', async () => {
  for (const result of [
    await request('', 'https://example.org'),
    await request('', undefined, 'POST'),
  ]) {
    expect(result.read).not.toHaveBeenCalled()
    expect([403, 405]).toContain(result.res.statusCode)
  }
})

it('rejects malformed archive filters and cursors without starting a reader', async () => {
  for (const query of ['level=debug', 'before=bad', 'q=' + 'x'.repeat(257)]) {
    const answer = await request('?history=1&' + query)
    expect(answer.res.statusCode).toBe(400)
    expect(answer.read).not.toHaveBeenCalled()
  }
})
