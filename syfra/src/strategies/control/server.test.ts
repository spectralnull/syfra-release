import { Readable } from 'node:stream'
import type { IncomingMessage, ServerResponse } from 'node:http'
import { describe, expect, it, vi } from 'vitest'
import { campaignController, controlRequest, runtimeController } from './server'
import type { LiveStartTarget, Operation, WorkerControl } from './contract'

const host = '127.0.0.1:5173'
const body = {
  requestId: '53c01c8c-00af-4d63-a734-b58513057618',
  expectedRevision: 0,
  action: 'start',
}

async function request(
  options: {
    method?: string
    origin?: string | null
    host?: string
    peer?: string
    body?: unknown
    owner?: boolean
    period?: boolean
    raw?: string
    type?: string
  } = {},
) {
  const headers: Record<string, string> = {
    host: options.host ?? host,
    'content-type': options.type ?? 'application/json',
  }
  if (options.origin !== null) headers.origin = options.origin ?? 'http://' + host
  const req = Object.assign(Readable.from([options.raw ?? JSON.stringify(options.body ?? body)]), {
    method: options.method ?? 'POST',
    headers,
    socket: { remoteAddress: options.peer ?? '127.0.0.1' },
  }) as unknown as IncomingMessage
  const response = { statusCode: 0, setHeader: vi.fn(), end: vi.fn() }
  const run = vi.fn(async (command?: unknown) => ({
    status: command ? 202 : 200,
    body: { ok: true },
  }))
  await controlRequest(req, response as unknown as ServerResponse, run, options.period,
    options.owner === undefined ? undefined : async () => options.owner === true)
  return { status: response.statusCode, run }
}
describe('local worker command boundary', () => {
  it('forwards local reads and allowlisted requests to the controller', async () => {
    expect((await request({ method: 'GET', origin: null })).status).toBe(200)
    const accepted = await request()
    expect(accepted.status).toBe(202)
    expect(accepted.run).toHaveBeenCalledExactlyOnceWith(body)
    const reset = { ...body, action: 'reset' }
    expect((await request({ body: reset })).run).toHaveBeenCalledExactlyOnceWith(reset)
    const live = { ...body, executionTarget: { venue: 'bingx', environment: 'mainnet', accountId: 'desk' } }
    expect((await request({ body: live })).run).toHaveBeenCalledExactlyOnceWith(live)
    for (const invalid of [
      { ...live, action: 'pause' },
      { ...live, action: 'reset' },
      { ...live, executionTarget: { ...live.executionTarget, venue: 'other' } },
      { ...live, executionTarget: { ...live.executionTarget, environment: 'testnet' } },
      { ...live, executionTarget: { ...live.executionTarget, accountId: '../other' } },
      { ...live, executionTarget: { ...live.executionTarget, unit: 'other.service' } },
      { ...live, executionTarget: null },
    ]) expect((await request({ body: invalid })).status).toBe(400)
    const period = {
      requestId: 'c575fa74-835e-4e53-b567-c437bbe091d8',
      expectedRevision: 1,
      periodEnd: '2026-11-28',
    }
    expect((await request({ body: period, period: true })).run).toHaveBeenCalledExactlyOnceWith(
      period,
    )
    expect((await request({ body: period })).status).toBe(400)
    expect((await request({ body, period: true })).status).toBe(400)
    expect((await request({ period: true, method: 'GET' })).status).toBe(405)
  })
  it('binds Monitor writes to a verified operator and an explicit campaign', async () => {
    const command = { ...body, action: 'configure-monitor', campaignId: 'abc-123', monitorExecution: {
      entry: { mode: 'chase_once', expirySeconds: 15 },
      exit: { mode: 'chase_continuous', maxAttempts: 3, expirySeconds: 9 },
    } }
    expect((await request({ body: command })).status).toBe(403)
    expect((await request({ body: command, owner: false })).run).not.toHaveBeenCalled()
    expect((await request({ body: command, owner: true })).run).toHaveBeenCalledExactlyOnceWith(command)
    for (const invalid of [
      { ...command, campaignId: '' }, { ...command, action: 'pause-monitor' },
      { ...command, monitorExecution: { ...command.monitorExecution, exit: { mode: 'chase_continuous', expirySeconds: 10 } } },
      { ...command, monitorExecution: { ...command.monitorExecution, entry: { mode: 'ioc', expirySeconds: 10 } } },
      { ...command, monitorExecution: { ...command.monitorExecution, entry: { mode: 'chase_once', expirySeconds: 0 } } },
    ]) expect((await request({ body: invalid, owner: true })).status).toBe(400)
  })
  it('rejects cross-origin, cross-port, non-loopback, and missing Origin writes', async () => {
    for (const options of [
      { peer: '192.168.0.2' },
      { host: 'other.local:5173', origin: 'http://other.local:5173' },
      { origin: 'http://localhost:5173' },
      { origin: 'http://127.0.0.1:5174' },
      { origin: null },
      { host: '127.0.0.1@external.com' },
      { origin: 'null' },
      { host: '127.999.1.1' },
    ]) {
      const result = await request(options)
      expect(result.status).toBe(403)
      expect(result.run).not.toHaveBeenCalled()
    }
  })
  it('bounds and validates command bodies before contacting workers', async () => {
    for (const invalid of [
      { ...body, action: 'replay' },
      { ...body, expectedRevision: -1 },
      { ...body, expectedRevision: 0.1 },
      { ...body, requestId: '' },
      { ...body, workers: 99 },
      [],
      null,
    ]) {
      const result = await request({ raw: JSON.stringify(invalid) })
      expect(result.status).toBe(400)
      expect(result.run).not.toHaveBeenCalled()
    }
    expect((await request({ raw: 'x'.repeat(2048) })).status).toBe(413)
    expect((await request({ type: 'text/plain' })).status).toBe(415)
    expect((await request({ method: 'PUT' })).status).toBe(405)
    expect(
      (
        await request({
          period: true,
          body: { requestId: body.requestId, expectedRevision: 1, periodEnd: '2026-02-30' },
        })
      ).status,
    ).toBe(400)
  })
  it('reports unavailable control independently of a missing snapshot', async () => {
    const run = runtimeController('/nonexistent-syfra-state', '/nonexistent-syfra-runtime')
    expect(await run()).toMatchObject({ status: 200, body: { available: false } })
    expect(await run({ ...body, action: 'start' })).toMatchObject({
      status: 503,
      body: { available: false },
    })
  })
})

const liveStart = {
  ...body, action: 'start' as const,
  executionTarget: { venue: 'bingx', environment: 'mainnet', accountId: 'desk' } satisfies LiveStartTarget,
}
const running: WorkerControl = {
  available: true, revision: 0, campaignId: 'campaign', intent: 'start', lastCommand: null,
  paperEntries: false, factory: { state: 'completed' }, executor: { state: 'running', appliedRevision: 0 },
  admission: { state: 'signals_only', appliedRevision: 0 },
}
describe('Factory orchestration with a simulated live service', () => {
  it('passes BingX protection only to a current worker that advertises support', async () => {
    const controller = vi.fn().mockResolvedValue({ status: 202, body: running })
    const live = vi.fn().mockResolvedValue({ status: 200, body: { state: 'active', monitorCampaignId: 'campaign' } })
    const command: Operation = {
      ...body, campaignId: 'campaign', action: 'configure-monitor',
      monitorExecution: {
        entry: { mode: 'market' }, exit: { mode: 'chase_once', expirySeconds: 30 },
        protection: { stop: { mode: 'roi', multiple: 25 }, target: { mode: 'roi', multiple: 50 } },
      },
    }
    const run = campaignController(controller, live, 'bingx/mainnet/desk')
    expect((await run(command)).status).toBe(409)
    expect(controller).not.toHaveBeenCalled()
    live.mockResolvedValue({ status: 200, body: { state: 'active', monitorCampaignId: 'campaign', bingxProtection: true } })
    expect((await campaignController(controller, live, 'bybit/mainnet/desk')(command)).status).toBe(409)
    expect((await campaignController(controller, live)(command)).status).toBe(409)
    expect(controller).not.toHaveBeenCalled()
    expect((await run(command)).status).toBe(202)
    expect(controller).toHaveBeenCalledExactlyOnceWith(command)
  })

  it('binds Monitor changes to the capable account and preserves Bybit bracket protection', async () => {
    const controller = vi.fn(async () => ({ status: 202, body: { ...running, monitorControlSupported: true } }))
    const live = vi.fn().mockResolvedValue({ status: 200, body: {
      state: 'active', monitorCampaignId: 'other', bybitBracket: true,
    } })
    const run = campaignController(controller, live, 'bybit/mainnet/desk')
    const command = { ...body, campaignId: 'campaign', action: 'configure-monitor' as const,
      monitorExecution: { entry: { mode: 'market' as const }, exit: { mode: 'limit_gtc' as const } } }
    expect((await run(command)).status).toBe(409)
    expect(controller).not.toHaveBeenCalled()
    live.mockResolvedValue({ status: 200, body: { state: 'active', monitorCampaignId: 'campaign', bybitBracket: true } })
    expect((await run(command)).status).toBe(409)
    expect(controller).not.toHaveBeenCalled()
    live.mockResolvedValue({ status: 200, body: { state: 'active', monitorCampaignId: 'campaign', bybitBracket: false } })
    expect((await run()).body).toMatchObject({ monitorControlSupported: true })
    expect((await run(command)).status).toBe(202)
    expect(controller).toHaveBeenCalledWith(command)
    expect(live.mock.calls.every(([operation]) => operation === 'status')).toBe(true)
  })

  it('checks saved BingX protection on resume and preserves replay of accepted requests', async () => {
    const command = { ...body, campaignId: 'campaign', action: 'resume-monitor' as const }
    const monitorExecution: NonNullable<WorkerControl['monitorExecution']> = {
      entry: { mode: 'market' }, exit: { mode: 'limit_gtc' },
      protection: { stop: { mode: 'atr', multiple: 2 }, target: { mode: 'rr', multiple: 3 } },
    }
    const accepted = { ...running, revision: command.expectedRevision + 1, monitorExecution,
      lastCommand: { ...command, revision: command.expectedRevision + 1, requestedAt: '' } }
    let state: WorkerControl = { ...running, revision: command.expectedRevision, monitorPaused: true, monitorExecution }
    const controller = vi.fn(async (operation?: Operation) => operation
      ? { status: 202, body: accepted } : { status: 200, body: state })
    const live = vi.fn().mockResolvedValue({ status: 200, body: { state: 'active', monitorCampaignId: 'campaign' } })
    const run = campaignController(controller, live, 'bingx/mainnet/desk')

    expect((await run(command)).status).toBe(409)
    expect(controller).toHaveBeenCalledExactlyOnceWith()

    live.mockResolvedValue({ status: 200, body: { state: 'active', monitorCampaignId: 'campaign', bingxProtection: true } })
    expect((await run(command)).status).toBe(202)
    expect(controller).toHaveBeenLastCalledWith(command)

    state = accepted
    live.mockClear()
    expect((await run(command)).status).toBe(202)
    expect(controller).toHaveBeenLastCalledWith(command)
    expect(live).not.toHaveBeenCalled()
  })

  it('rejects a Paper Monitor action from another wallet and sends none to the live executor', async () => {
    const controller = vi.fn(async () => ({ status: 200, body: {
      ...running, paperEntries: true, paperWalletId: 'paper-a', monitorControlSupported: true,
    } }))
    const live = vi.fn()
    const run = campaignController(controller, live)
    const pause = { ...body, campaignId: 'campaign', action: 'pause-monitor' as const, paperWalletId: 'paper-b' }
    expect((await run(pause)).status).toBe(409)
    expect(controller).toHaveBeenCalledExactlyOnceWith()
    expect(live).not.toHaveBeenCalled()
  })
  it('routes a reset only to the Factory controller and rejects an old Start while waiting for research', async () => {
    const reset = { ...body, action: 'reset' as const }
    const controller = vi.fn(async () => ({ status: 202, body: { ...running,
      intent: 'pause', campaignId: null, lastCommand: { ...reset, revision: 1, requestedAt: '' },
    } }))
    const live = vi.fn()
    const run = campaignController(controller, live)
    expect((await run(reset)).status).toBe(202)
    expect(controller).toHaveBeenCalledExactlyOnceWith(reset)
    expect((await run(liveStart)).status).toBe(409)
    expect(live).not.toHaveBeenCalled()
  })
  it('requires the selected live destination before resuming a paused live campaign', async () => {
    const controller = vi.fn(async () => ({ status: 200, body: { ...running, intent: 'pause' } }))
    const live = vi.fn()
    expect(await campaignController(controller, live)(body as Operation)).toMatchObject({ status: 409 })
    expect(controller).toHaveBeenCalledExactlyOnceWith()
    expect(live).not.toHaveBeenCalled()
  })
  it('repairs the selected executor after completed research without issuing another worker command', async () => {
    const controller = vi.fn(async () => ({ status: 200, body: running }))
    const live = vi.fn(async () => ({ status: 200, body: { state: 'active' } }))
    const run = campaignController(controller, live)
    expect(await run(liveStart)).toMatchObject({ status: 202, body: { revision: 0, liveService: { state: 'active' } } })
    expect(controller).toHaveBeenCalledExactlyOnceWith()
    const check = {
      executionTarget: liveStart.executionTarget, revision: 0, campaignId: 'campaign',
      expectedRevision: 0, requestId: body.requestId,
    }
    expect(live.mock.calls).toEqual([['check', check], ['ensure', check]])
    live.mockClear()
    expect(await run(body as Operation)).toMatchObject({ status: 409 })
    const paper = vi.fn(async () => ({ status: 200, body: { ...running, paperEntries: true,
      admission: { state: 'accepting', appliedRevision: 0 } } }))
    expect(await campaignController(paper, live)(body as Operation)).toMatchObject({ status: 202 })
    expect(live).not.toHaveBeenCalled()
  })
  it('preflights a resume, forwards the strict AlgoMaker envelope, and retries only the missing part', async () => {
    const paused: WorkerControl = { ...running, intent: 'pause' }
    const accepted: WorkerControl = {
      ...running, revision: 1, executor: { state: 'warming' }, admission: { state: 'warming' },
      lastCommand: { requestId: body.requestId, action: 'start', revision: 1, requestedAt: '2026-11-29' },
    }
    let current = paused
    const controller = vi.fn(async (operation?: Operation) => {
      if (operation) current = accepted
      return { status: operation ? 202 : 200, body: current }
    })
    const failure = { status: 503, body: { error: 'Service failed to start.' } }
    const ok = { status: 200, body: { state: 'active' } }
    const live = vi.fn().mockResolvedValueOnce(ok).mockResolvedValueOnce(failure).mockResolvedValue(ok)
    const run = campaignController(controller, live)
    expect(await run(liveStart)).toEqual(failure)
    expect(controller.mock.calls).toEqual([[], [body]])
    expect(live.mock.calls[1][1].revision).toBe(1)
    expect(await run(liveStart)).toMatchObject({ status: 202, body: { revision: 1 } })
    expect(controller.mock.calls).toEqual([[], [body], []])
    current = { ...paused, revision: 2 }
    expect(await run(liveStart)).toMatchObject({ status: 409 })
    expect(live).toHaveBeenCalledTimes(4)
  })
  it('returns a confirmed receipt without starting a service that was subsequently stopped', async () => {
    const controller = vi.fn(async () => ({ status: 200, body: running }))
    const live = vi.fn().mockResolvedValue({ status: 200, body: { state: 'inactive', confirmed: true } })
    const result = await campaignController(controller, live)(liveStart)
    expect(result).toMatchObject({ status: 202, body: { liveService: { state: 'inactive' } } })
    expect(controller.mock.calls).toEqual([[]])
    expect(live.mock.calls.map(([action]) => action)).toEqual(['check'])
  })
  it('rejects invalid selection before sending any worker command and never starts on reads or pauses', async () => {
    const controller = vi.fn(async () => ({ status: 200, body: { ...running, intent: 'pause' } }))
    const live = vi.fn().mockResolvedValueOnce({ status: 409, body: { error: 'Wrong account.' } })
      .mockResolvedValue({ status: 200, body: { state: 'inactive' } })
    const run = campaignController(controller, live)
    expect(await run(liveStart)).toMatchObject({ status: 409 })
    expect(controller.mock.calls).toEqual([[]])
    expect(await run()).toMatchObject({ status: 200, body: { liveService: { state: 'inactive' } } })
    await run({ ...body, action: 'pause' })
    expect(live.mock.calls.map(([action]) => action)).toEqual(['check', 'status'])
  })
})
