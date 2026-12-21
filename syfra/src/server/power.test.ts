import type { IncomingMessage, ServerResponse } from 'node:http'
import { Readable } from 'node:stream'
import { EventEmitter } from 'node:events'
import { describe, expect, it, vi } from 'vitest'
import { powerMiddleware } from './power'

const action = { action: 'stop', revision: 'a'.repeat(64), confirmed: true }
const endpoint = '/api/syfra/power'
function harness(owner = true, stopped = false) {
  const run = vi.fn(async (_?: unknown) => ({ status: 200, body: { on: false } }))
  const verify = vi.fn(async () => owner)
  const handle = powerMiddleware(run, async () => stopped, verify)
  async function send(body: unknown = action, method = 'POST', path = endpoint,
    headers: Record<string, string> = {}) {
    const req = Object.assign(Readable.from(method === 'GET' ? [] : [JSON.stringify(body)]), {
      method, url: path, socket: { remoteAddress: '127.0.0.1' },
      headers: { 'content-type': 'application/json', origin: 'http://localhost:5173', host: 'localhost:5173', ...headers },
    })
    const res = Object.assign(new EventEmitter(), { setHeader: vi.fn(), end: vi.fn(), statusCode: 0 })
    const next = vi.fn()
    await handle(req as unknown as IncomingMessage, res as unknown as ServerResponse, next)
    return { res, status: res.statusCode, next }
  }
  return { send, run, verify }
}

describe('controle geral do Syfra', () => {
  it('consulta o estado sem comandos e aceita somente a confirmação local completa', async () => {
    const { send, run, verify } = harness()
    const { res } = await send(null, 'GET')
    expect(run).toHaveBeenCalledWith(undefined)
    expect(res.setHeader).toHaveBeenCalledWith('Cache-Control', 'no-store')
    expect(verify).not.toHaveBeenCalled()
    for (const name of ['start', 'stop', 'restart']) {
      const command = { ...action, action: name }
      expect((await send(command)).status).toBe(200)
      expect(run).toHaveBeenLastCalledWith(command)
    }
    expect(verify).toHaveBeenCalledTimes(3)
  })
  it('nega sem confirmação, com escopo adulterado, origem externa ou usuário incorreto', async () => {
    const { send, run } = harness()
    for (const command of [null, {}, { ...action, confirmed: false }, { ...action, revision: '' },
      { ...action, action: 'reset' }, { ...action, unit: 'some.service' }]) {
      expect((await send(command)).status).toBe(400)
    }
    expect((await send(action, 'PUT')).status).toBe(405)
    expect((await send('x'.repeat(600))).status).toBe(413)
    expect((await send(action, 'POST', endpoint + '?all')).status).toBe(400)
    expect((await send(action, 'POST', endpoint, { origin: 'http://other.site' })).status).toBe(403)
    expect((await send(action, 'POST', endpoint, { 'content-type': 'text/plain' })).status).toBe(415)
    const other = harness(false)
    expect((await other.send()).status).toBe(403)
    expect(other.run).not.toHaveBeenCalled()
    expect(run).not.toHaveBeenCalled()
  })
  it('bloqueia novas partidas e recuperação automática enquanto desligado, preservando leituras', async () => {
    const { send } = harness(true, true)
    expect((await send(action, 'POST', '/api/strategies/control')).status).toBe(409)
    expect((await send(action, 'POST', '/api/strategies/research')).status).toBe(409)
    expect((await send(action, 'POST', '/api/strategies/research/campaigns/start')).status).toBe(409)
    expect((await send(action, 'POST', '/api/strategies/research/databanks/a/records/b/tests')).status).toBe(409)
    expect((await send(action, 'PATCH', '/api/strategies/research/settings')).next).toHaveBeenCalled()
    expect((await send(null, 'GET', '/api/strategies/research/a88af785-b3a1-4ace-976a-b55b1008ae9f')).status).toBe(409)
    for (const path of ['/api/execution','/api/strategies/control','/api/strategies/status','/api/diagnostics'])
      expect((await send(null,'GET',path)).next).toHaveBeenCalled()
  })
  it('serializa comandos com a partida de campanha e rejeita cliques concorrentes', async () => {
    const { run, send } = harness()
    const ongoing = await send({}, 'POST', '/api/strategies/control')
    expect(ongoing.next).toHaveBeenCalled()
    expect((await send()).status).toBe(409)
    ongoing.res.emit('finish')
    let release!: () => void
    const wait = new Promise<void>(resolve => { release = resolve })
    run.mockImplementationOnce(async () => { await wait; return { status: 200, body: { on: false } } })
    const first = send()
    await vi.waitFor(() => expect(run).toHaveBeenCalledTimes(1))
    expect((await send(action, 'POST', '/api/execution')).status).toBe(409)
    expect((await send()).status).toBe(409)
    expect((await send(action, 'POST', '/api/strategies/control')).status).toBe(409)
    release()
    expect((await first).status).toBe(200)
    expect(run).toHaveBeenCalledTimes(1)
  })
})
