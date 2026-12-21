import type { IncomingMessage, ServerResponse } from 'node:http'
import { Readable } from 'node:stream'
import { describe, expect, it, vi } from 'vitest'
import { notificationMiddleware } from './notifications'

const endpoint = '/api/syfra/notifications'

function harness(allowed = true) {
  const run = vi.fn(async (_input?: string) => ({ status: 200, body: { configured: true } }))
  const handler = notificationMiddleware(run, async () => allowed)
  async function send(method = 'POST', body = '{}', path = endpoint, headers = {}) {
    const req = Object.assign(Readable.from(method === 'POST' ? [body] : []), {
      method, url: path, socket: { remoteAddress: '127.0.0.1' },
      headers: { host: 'localhost:5173', origin: 'http://localhost:5173', 'content-type': 'application/json', ...headers },
    })
    const res = { setHeader: vi.fn(), end: vi.fn(), statusCode: 0 }
    const next = vi.fn()
    await handler(req as unknown as IncomingMessage, res as unknown as ServerResponse, next)
    return { ...res, next }
  }
  return { run, send }
}

describe('Discord local', () => {
  it('mantém a URL fora das respostas, erros e cache', async () => {
    const { run, send } = harness()
    const read = await send('GET')
    expect(read.statusCode).toBe(200)
    expect(read.setHeader).toHaveBeenCalledWith('Cache-Control', 'no-store')
    expect(run).toHaveBeenCalledWith(undefined)
    const body = JSON.stringify({ webhook: 'segredo' })
    const saved = await send('POST', body)
    expect(run).toHaveBeenCalledWith(body)
    expect(saved.end).toHaveBeenCalledWith('{"configured":true}')
    run.mockRejectedValueOnce(Error(body))
    const failure = await send('POST', body)
    expect(failure.statusCode).toBe(503)
    expect(failure.end.mock.calls[0][0]).not.toContain('segredo')
  })

  it('restringe leitura e escrita ao operador local e rejeita payloads indevidos', async () => {
    const { run, send } = harness()
    expect((await send('POST', '{}', endpoint, { origin: 'https://example.org' })).statusCode).toBe(403)
    expect((await send('POST', '{}', endpoint, { 'content-type': 'text/plain' })).statusCode).toBe(415)
    expect((await send('GET', '', endpoint + '?q=1')).statusCode).toBe(400)
    expect((await send('DELETE')).statusCode).toBe(405)
    expect((await send('POST', 'x'.repeat(4097))).statusCode).toBe(413)
    for (const input of ['', '[]', 'null', '{']) expect((await send('POST', input)).statusCode).toBe(400)
    expect((await send('GET', '', '/api/diagnostics')).next).toHaveBeenCalledOnce()
    expect(run).not.toHaveBeenCalled()
    const other = harness(false)
    for (const method of ['GET', 'POST']) expect((await other.send(method)).statusCode).toBe(403)
    expect(other.run).not.toHaveBeenCalled()
  })
})
