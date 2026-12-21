import { afterEach, describe, expect, it, vi } from 'vitest'
import { campaignFetch, campaignScope } from './campaignScope'
import { submitResearch } from './submitResearch'

const saved = { sourceId: crypto.randomUUID(), resetId: crypto.randomUUID() }
const op = { requestId: crypto.randomUUID(), expectedRevision: 2, text: 'Use 3 CPUs no Factory.' }
const scope = 'bybit/mainnet/first'
const campaigns = [{ venue: 'bingx', accountId: 'second', environment: 'mainnet', cores: 1 }]
const conflict = () => Response.json({ code: 'cpu_confirmation_required', campaigns }, { status: 409 })
afterEach(() => vi.unstubAllGlobals())

describe('concurrent research confirmation', () => {
  it.each([op, { ...op, saved }])('resends precisely the reviewed operation for its account', async request => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValueOnce(conflict())
      .mockResolvedValueOnce(Response.json({ status: 'received' }, { status: 202 }))
    vi.stubGlobal('fetch', fetch)
    const confirm = vi.fn().mockResolvedValue(true)
    expect((await submitResearch(scope, request, new AbortController().signal, confirm))?.res.status).toBe(202)
    expect(confirm).toHaveBeenCalledExactlyOnceWith(campaigns)
    expect(fetch).toHaveBeenCalledTimes(2)
    const [[url, first], [retry, second]] = fetch.mock.calls
    expect(url).toBe(retry)
    expect(first?.body).toEqual(second?.body)
    expect(new Headers(first?.headers).get('X-Syfra-Confirm-Cpu')).toBeNull()
    expect(new Headers(second?.headers).get('X-Syfra-Confirm-Cpu')).toBe(op.requestId)
    for (const init of [first, second]) expect(new Headers(init?.headers).get('X-Syfra-Campaign-Scope')).toBe(scope)
  })
  it.each(['cancel', 'switch'])('never submits the confirmation on %s', async action => {
    const fetch = vi.fn().mockResolvedValueOnce(conflict())
    vi.stubGlobal('fetch', fetch)
    const ctl = new AbortController()
    const confirm = async () => {
      if (action === 'switch') ctl.abort()
      return action === 'switch'
    }
    expect(await submitResearch(scope, op, ctl.signal, confirm)).toBeNull()
    expect(fetch).toHaveBeenCalledOnce()
  })
  it('does not warn an account when the server accepts the first submission', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(Response.json({ status: 'received' })))
    const confirm = vi.fn()
    await submitResearch(scope, op, new AbortController().signal, confirm)
    expect(confirm).not.toHaveBeenCalled()
  })
  it('does not send an incomplete live selection as paper', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const selection = campaignScope({ venue: 'bybit', accountId: 'first', environment: null })
    await expect(campaignFetch(selection, '/api/strategies/control', { method: 'POST' })).rejects.toThrow('Selecione')
    expect(fetch).not.toHaveBeenCalled()
  })
})
