import { Readable } from 'node:stream'
import type { IncomingMessage, ServerResponse } from 'node:http'
import { describe, expect, it, vi } from 'vitest'
import { executionMiddleware } from './bridge'

const requestId = 'a88af785-b3a1-4ace-976a-b55b1008ae9f'
const policyRef = '1234567890abcdef'.repeat(4)
const paper = { wallets: [], revision: 2, activeWalletId: null }
const liveStatus = { accounts: [], revision: 1, workerHeartbeatMs: null, signalVenue: 'bybit' as const }
async function request(command?: unknown, token?: string, origin = 'http://localhost:5173', query = '',
  confirmation?: { headers: Record<string, string>; owner?: boolean }, stopped = false) {
  const runner = vi.fn(async (service: 'paper' | 'live') => service === 'paper' ? paper : liveStatus)
  const verify = vi.fn(async (provided) => provided === 'owner-token')
  const read = Object.assign(Readable.from(command ? [JSON.stringify(command)] : []), {
    url: '/api/execution' + query,
    method: command ? 'POST' : 'GET',
    headers: {
      origin,
      host: 'localhost:5173',
      'content-type': 'application/json',
      ...(token === undefined ? {} : { 'x-syfra-authorization': token }),
      ...confirmation?.headers,
    },
    socket: { remoteAddress: '127.0.0.1' },
  })
  const res = { statusCode: 0, setHeader: vi.fn(), end: vi.fn() }
  const peer = vi.fn(async () => confirmation?.owner === true)
  await executionMiddleware(runner, verify, undefined, undefined, peer, undefined, async () => stopped)(
    read as unknown as IncomingMessage,
    res as unknown as ServerResponse,
    vi.fn(),
  )
  return {
    runner,
    peer,
    success: res.statusCode === 200,
    status: res.statusCode,
    body: JSON.parse(res.end.mock.calls[0][0]),
  }
}
describe('execution command bridge', () => {
  it('connects Bybit only through a local owner POST and returns just the account ID', async () => {
    const credentials = { apiKey: 'fixture-key', apiSecret: 'fixture-secret' }
    const run = vi.fn(async () => liveStatus)
    const register = vi.fn(async () => ({ accountId: 'bybit-mainnet', ...credentials }))
    async function attempt({ method = 'POST', owner = true, params = '', body = credentials as unknown,
      headers = {} as Record<string, string> } = {}) {
      const req = Object.assign(Readable.from([JSON.stringify(body)]), {
        url: '/api/execution/accounts/bybit' + params, method, socket: { remoteAddress: '127.0.0.1' },
        headers: { host: 'localhost:5173', origin: 'http://localhost:5173', 'sec-fetch-site': 'same-origin',
          'content-type': 'application/json', ...headers },
      })
      const res = { statusCode: 0, setHeader: vi.fn(), end: vi.fn() }
      await executionMiddleware(run, vi.fn(), undefined, undefined, async () => owner, register)(
        req as unknown as IncomingMessage, res as unknown as ServerResponse, vi.fn(),
      )
      expect(res.setHeader).toHaveBeenCalledWith('Cache-Control', 'no-store')
      return { status: res.statusCode, body: JSON.parse(res.end.mock.calls[0][0]) }
    }
    expect(await attempt()).toEqual({ status: 200, body: { accountId: 'bybit-mainnet' } })
    expect(register).toHaveBeenCalledExactlyOnceWith(credentials)
    register.mockClear()
    for (const [input, status] of [
      [{ method: 'GET' }, 405], [{ owner: false }, 403],
      [{ headers: { origin: 'https://different.example' } }, 403],
      [{ headers: { 'sec-fetch-site': 'same-site' } }, 403], [{ headers: { forwarded: 'for=127.0.0.1' } }, 403],
      [{ headers: { 'content-type': 'text/plain' } }, 415], [{ params: '?environment=testnet' }, 400],
      [{ body: { ...credentials, accountId: 'bingx-mainnet' } }, 400],
      [{ body: { ...credentials, apiKey: 'invalid\nkey' } }, 400],
      [{ body: { ...credentials, apiSecret: '' } }, 400], [{ body: 'x'.repeat(4100) }, 413],
    ] as const) {
      const denied = await attempt(input)
      expect(denied.status).toBe(status)
      expect(JSON.stringify(denied.body)).not.toContain(credentials.apiSecret)
    }
    expect(register).not.toHaveBeenCalled()
    expect(run).not.toHaveBeenCalled()
  })
  it('dispatches a confirmed manual operation only from the local owner and the syfra origin', async () => {
    const common = { accountId: 'desk', expectedRevision: 3, requestId }
    const margin = { ...common, action: 'manual-open', symbol: 'BTCUSDT', side: 'short', marginUsdt: '15',
      limitPrice: '58250', expectedLeverage: '10', timeInForce: 'GTC' }
    const confirmed = { headers: { 'x-syfra-confirm': requestId, 'sec-fetch-site': 'same-origin' }, owner: true }
    for (const cmd of [margin, { ...common, action: 'manual-close', positionRef: 'a'.repeat(64), orderType: 'market', quantity: '0.1' },
      { ...common, action: 'manual-close', positionRef: 'b'.repeat(64), orderType: 'market', quantity: '0.1',
        intervention: 'NET_DRAG', side: 'short' },
      { ...common, action: 'manual-cancel', ticketId: requestId }, { ...common, action: 'manual-stop-chase', ticketId: requestId },
      { ...common, action: 'manual-chase', ticketId: requestId, expectedClientId: 'sf' + 'a'.repeat(32),
        mode: 'once', limitPrice: '100', boundPrice: '100', remainingQty: '0.1', quotedAtMs: 1000 }]) {
      const accepted = await request(cmd, undefined, undefined, '?scope=live', confirmed)
      expect(accepted.peer).toHaveBeenCalledOnce()
      expect(accepted.runner.mock.calls).toEqual([['live', cmd]])
    }
    const otherHeaders: Record<string, string>[] = [
      { 'x-syfra-confirm': policyRef }, { 'sec-fetch-site': 'cross-site' }, { forwarded: 'for=localhost' },
    ]
    for (const headers of otherHeaders) {
      const denied = await request(margin, undefined, undefined, '', { owner: true, headers: { ...confirmed.headers, ...headers } })
      expect(denied.status).toBe(403)
      expect(denied.runner).not.toHaveBeenCalled()
    }
    for (const denied of [
      await request(margin, undefined, 'https://other.example', '', confirmed),
      await request(margin, undefined, undefined, '', { ...confirmed, owner: false }),
      await request({ ...common, action: 'arm', policyRef }, undefined, undefined, '', confirmed),
      await request({ ...common, action: 'save-allocation', manualUsdt: '100', monitorUsdt: '0' }, undefined, undefined, '', confirmed),
    ]) {
      expect(denied.status).toBe(403)
      expect(denied.runner).not.toHaveBeenCalled()
    }
  })
  it('routes confirmed single and bulk closes to the paper wallet', async () => {
    const base = { walletId: 'desk', expectedRevision: 2, requestId }
    const one = { ...base, action: 'paper-close', symbol: 'BTCUSDT', openedMs: 1750000000001 }
    const all = { ...base, action: 'paper-close-all' }
    const confirmation = { headers: { 'x-syfra-confirm': requestId, 'sec-fetch-site': 'same-origin' }, owner: true }
    const net = { ...one, side: 'long', intervention: 'NET_DRAG', quantity: '0.2', strategyId: 'a', campaignId: 'b' }
    for (const command of [one, all, net]) {
      const accepted = await request(command, undefined, undefined, '', confirmation)
      expect(accepted.peer).toHaveBeenCalledOnce()
      expect(accepted.runner.mock.calls).toEqual([['paper', command], ['live']])
      expect(accepted.body).toEqual({ paper, live: liveStatus })
      for (const denied of [
        await request(command),
        await request(command, 'owner-token', undefined, '', confirmation),
        await request(command, undefined, undefined, '', { ...confirmation, owner: false }),
      ]) {
        expect(denied.status).toBe(403)
        expect(denied.runner).not.toHaveBeenCalled()
      }
    }
    for (const command of [{ ...net, side: 'sell' }, { ...net, quantity: '0' }, { ...net, intervention: 'other' },
      { ...net, action: 'paper-close-all' }, { ...one, openedMs: 0 }, { ...one, symbol: 'BTC/USDT' }, { ...all, symbol: 'BTCUSDT' },
      { ...all, walletId: '../desk' }]) {
      const denied = await request(command, undefined, undefined, '', confirmation)
      expect(denied.status).toBe(400)
      expect(denied.runner).not.toHaveBeenCalled()
    }
    const liveScope = await request(all, undefined, undefined, '?scope=live', confirmation)
    expect(liveScope.status).toBe(400)
    expect(liveScope.runner).not.toHaveBeenCalled()
  })
  it('reads only the live ledger in a live view and rejects wallet commands in that scope', async () => {
    const read = await request(undefined, undefined, undefined, '?scope=live')
    expect(read.runner.mock.calls).toEqual([['live']])
    expect(read.body).toEqual({ paper: null, live: liveStatus })
    const live = { action: 'connect', expectedRevision: 0, accountId: 'desk', requestId }
    const result = await request(live, undefined, undefined, '?scope=live')
    expect(result.runner.mock.calls).toEqual([['live', live]])
    expect(result.success).toBe(true)
    const resume = { action: 'paper-resume', expectedRevision: 0, walletId: 'desk', requestId }
    for (const query of ['?scope=live', '?scope=unknown', '?scope=live&scope=live']) {
      const denied = await request(resume, undefined, undefined, query)
      expect(denied.status).toBe(400)
      expect(denied.runner).not.toHaveBeenCalled()
    }
  })
  it('never promotes a view or a paper command to a live mutation', async () => {
    const read = await request()
    expect(read.runner.mock.calls).toEqual([['paper'], ['live']])
    const create = {
      action: 'paper-create',
      walletId: 'desk',
      initialCapitalUsdt: '1500',
      expectedRevision: 0,
      requestId,
    }
    const made = await request(create)
    expect(made.runner.mock.calls).toEqual([['paper', create], ['live']])
    expect(made.success).toBe(true)
  })
  it('requires explicit local authorization before dispatching live commands', async () => {
    const cmd = { action: 'disarm', accountId: 'desk', expectedRevision: 0, requestId }
    for (const result of [
      await request(cmd),
      await request(cmd, 'wrong'),
      await request(cmd, 'owner-token', 'https://elsewhere.example'),
    ]) {
      expect(result.status).toBe(403)
      expect(result.runner).not.toHaveBeenCalled()
    }
    const accepted = await request(cmd, 'owner-token')
    expect(accepted.runner.mock.calls).toEqual([['live', cmd], ['paper']])
    expect(JSON.stringify(accepted.body)).not.toContain('owner-token')
    expect((await request({ ...cmd, apiSecret: 'unexpected' }, 'owner-token')).status).toBe(400)
  })
  it('requires local authorization and a precise reservation for entry reconciliation', async () => {
    const cmd = { action: 'reconcile-entry', accountId: 'desk', clientId: 'sf' + '1'.repeat(32), expectedRevision: 3, requestId }
    expect((await request(cmd)).status).toBe(403)
    expect((await request({ ...cmd, clientId: '' }, 'owner-token')).status).toBe(400)
    expect((await request({ ...cmd, force: true }, 'owner-token')).status).toBe(400)
    expect((await request(cmd, 'owner-token')).runner.mock.calls).toEqual([['live', cmd], ['paper']])
  })
  it('allows only authorized disarming while services are off', async () => {
    const cmd = { action: 'disarm', accountId: 'desk', expectedRevision: 0, requestId }
    const offline = (command: unknown, token?: string) => request(command, token, undefined, '', undefined, true)
    expect((await offline(cmd)).status).toBe(403)
    expect((await offline(cmd, 'owner-token')).runner.mock.calls).toEqual([['live', cmd], ['paper']])
    const result = await offline({ ...cmd, action: 'arm', policyRef }, 'owner-token')
    expect(result.status).toBe(409)
    expect(result.runner).not.toHaveBeenCalled()
  })
  it('keeps a read-only signal watch distinct from execution authorization', async () => {
    const watch = { action: 'watch', accountId: 'desk', policyRef, expectedRevision: 0, requestId }
    const accepted = await request(watch)
    expect(accepted.runner.mock.calls).toEqual([['live', watch], ['paper']])
    expect((await request({ ...watch, action: 'arm' })).status).toBe(403)
    expect((await request({ ...watch, policyRef: 'manual' })).status).toBe(400)
    for (const action of ['watch', 'arm']) {
      const manual = await request(
        { ...watch, action, policy: { budgetUsdt: '250' } },
        'owner-token',
      )
      expect(manual.status).toBe(400)
      expect(manual.runner).not.toHaveBeenCalled()
    }
  })
  it('rejects retired signal-test commands before invoking the execution worker', async () => {
    const common = { accountId: 'desk', expectedRevision: 2, requestId }
    const send = { ...common, action: 'test-signal', campaignId: 'bybit-a.b:c', receiptId: 'a'.repeat(64), policyRef }
    const cancel = { ...common, action: 'cancel-test', testId: '6b65a1e4-3a4d-47ab-9e3f-d5c37ac54af4' }
    for (const command of [send, cancel]) {
      const result = await request(command, 'owner-token', undefined, '?scope=live')
      expect(result.status).toBe(400)
      expect(result.runner).not.toHaveBeenCalled()
    }
  })
  it('binds manual entries, reductions, cancellations and account allocations to authorized local commands', async () => {
    const common = { accountId: 'desk', expectedRevision: 7, requestId }
    const open = { ...common, action: 'manual-open', symbol: 'BTCUSDT', side: 'short', notionalUsdt: '5.01', limitPrice: '20000' }
    const margin = { ...common, action: 'manual-open', symbol: 'BTCUSDT', side: 'short', marginUsdt: '10', limitPrice: '58350',
      expectedLeverage: '10', timeInForce: 'GTC' }
    const close = { ...common, action: 'manual-close', entryId: 'sf' + 'a'.repeat(32), quantity: '0.000001' }
    const cancel = { ...common, action: 'manual-cancel', ticketId: requestId }
    const allocation = { ...common, action: 'save-allocation', manualUsdt: '80', monitorUsdt: '0' }
    const atMarket = { ...common, action: 'manual-open', symbol: 'BTCUSDT', side: 'long', marginUsdt: '10',
      orderType: 'market', expectedLeverage: '10' }
    for (const command of [open, margin, atMarket, { ...margin, timeInForce: 'IOC' }, { ...margin, timeInForce: 'FOK' }, close, cancel, allocation]) {
      const accepted = await request(command, 'owner-token', undefined, '?scope=live')
      expect(accepted.runner.mock.calls).toEqual([['live', command]])
      for (const denied of [await request(command), await request(command, 'owner-token', 'https://another.example')]) {
        expect(denied.status).toBe(403)
        expect(denied.runner).not.toHaveBeenCalled()
      }
    }
    for (const invalid of [
      { ...atMarket, timeInForce: 'GTC' }, { ...atMarket, limitPrice: '50' },
      { ...open, side: 'sell' }, { ...open, symbol: 'BTCUSD' }, { ...open, notionalUsdt: '-1' },
      { ...open, limitPrice: '5e-9' }, { ...close, quantity: '0' }, { ...close, entryId: 'all' },
      { ...allocation, manualUsdt: '0.0000000000001' }, { ...allocation, monitorUsdt: null },
      { ...open, origin: 'monitor' }, { ...cancel, ticketId: 'missing' },
      { ...open, timeInForce: 'GTC' }, { ...margin, timeInForce: 'DAY' }, { ...margin, timeInForce: undefined },
      { ...margin, notionalUsdt: '50' }, { ...margin, expectedLeverage: '0.2' }, { ...margin, marginUsdt: '-10' },
      { ...close, timeInForce: 'GTC' }, { ...cancel, timeInForce: 'GTC' },
    ]) {
      const denied = await request(invalid, 'owner-token')
      expect(denied.status).toBe(400)
      expect(denied.runner).not.toHaveBeenCalled()
    }
  })
  it('authenticates position closes and bounded Chase changes and rejects mixed order terms', async () => {
    const common = { accountId: 'desk', requestId, expectedRevision: 3 }
    const market = { ...common, action: 'manual-close', positionRef: 'a'.repeat(64), orderType: 'market', quantity: '0.0016' }
    const limit = { ...market, orderType: 'limit', limitPrice: '58242.90' }
    const once = { ...common, action: 'manual-chase', ticketId: requestId, expectedClientId: 'sf' + 'a'.repeat(32),
      mode: 'once', limitPrice: '58242.9', boundPrice: '58242.9', remainingQty: '0.001', quotedAtMs: 1000 }
    const stop = { ...common, action: 'manual-stop-chase', ticketId: requestId }
    for (const cmd of [market, limit, { ...limit, timeInForce: 'FOK' }, { ...limit, timeInForce: 'IOC' }, once, { ...once, mode: 'continuous', boundPrice: '58000' }, stop]) {
      expect((await request(cmd)).status).toBe(403)
      expect((await request(cmd, 'owner-token', undefined, '?scope=live')).runner.mock.calls).toEqual([['live', cmd]])
    }
    for (const cmd of [{ ...market, timeInForce: 'FOK' }, { ...limit, timeInForce: 'DAY' }, { ...limit, limitPrice: '0' }, { ...market, limitPrice: '100' }, { ...market, positionRef: 'BTC' },
      { ...market, entryId: 'sf' + 'a'.repeat(32) }, { ...limit, quantity: '-1' }, { ...once, remainingQty: '0' },
      { ...once, mode: 'auto' }, { ...once, boundPrice: '-1' }, { ...once, expectedClientId: 'all' }, { ...stop, limitPrice: '1' }]) {
      const invalid = await request(cmd, 'owner-token')
      expect(invalid.status).toBe(400)
      expect(invalid.runner).not.toHaveBeenCalled()
    }
  })
  it('authenticates a research subscription and accepts only the request reference', async () => {
    const command = {
      action: 'arm-research',
      accountId: 'desk',
      policyRef,
      researchRequestId: '60064c2d-5aee-4752-9533-c1b68246288d',
      expectedRevision: 1,
      requestId,
    }
    for (const denied of [
      await request(command),
      await request(command, 'invalid'),
      await request(command, 'owner-token', 'https://elsewhere.example'),
    ]) {
      expect(denied.status).toBe(403)
      expect(denied.runner).not.toHaveBeenCalled()
    }
    for (const invalid of [
      { ...command, researchRequestId: 'current' },
      { ...command, campaignId: 'unverified' },
      { ...command, venue: 'bingx' },
      { ...command, bybitEntryMode: 'market' },
      { ...command, policy: { budgetUsdt: '250' } },
      { ...command, policyRef: '' },
    ]) {
      const denied = await request(invalid, 'owner-token')
      expect(denied.status).toBe(400)
      expect(denied.runner).not.toHaveBeenCalled()
    }
    const accepted = await request(command, 'owner-token')
    expect(accepted.runner.mock.calls).toEqual([['live', command], ['paper']])
  })
  it('allows local public catalog refresh only for an explicit BingX environment', async () => {
    const refresh = {
      action: 'refresh-catalog',
      environment: 'mainnet',
      expectedRevision: 0,
      requestId,
    }
    for (const environment of ['mainnet', 'vst']) {
      const cmd = { ...refresh, environment }
      const accepted = await request(cmd)
      expect(accepted.success).toBe(true)
      expect(accepted.runner.mock.calls).toEqual([['live', cmd], ['paper']])
    }
    for (const invalid of [
      { ...refresh, environment: 'testnet' },
      { ...refresh, accountId: 'desk' },
    ]) {
      const rejected = await request(invalid)
      expect(rejected.status).toBe(400)
      expect(rejected.runner).not.toHaveBeenCalled()
    }
    const foreignOrigin = await request(refresh, undefined, 'https://elsewhere.example')
    expect(foreignOrigin.status).toBe(403)
    expect(foreignOrigin.runner).not.toHaveBeenCalled()
  })
})
