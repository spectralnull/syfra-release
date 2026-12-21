import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { SignalTapeSnapshot } from './types'
import { applySignalSnapshot, pollSignals } from './useSignalTape'

const page: SignalTapeSnapshot = {
  campaignId: 'campaign-a',
  status: 'ready',
  heartbeatAt: null,
  nextCursor: null,
  events: [{
    id: 'receipt-a',
    entryKey: 'sweep-a',
    entryRule: 'sweep-v1',
    entryReceiptId: 'entry-a',
    symbol: 'ETHUSDT',
    side: 'long',
    detectedAt: 1_800_000_000_601,
    barEnd: 1_800_000_000_000,
    referencePrice: '2301.40',
    strategies: ['sweep-t8'],
    long: { outcome: 'PASS', reasons: [], zoneSource: 'pivot_proxy', receiptId: 'long-a', evaluatedAt: 1_800_000_000_601, validUntil: null },
    short: null,
  }],
}
const current = { snapshot: page, error: null, loading: false }

it('replaces repeated polls and clears the tape when the Monitor publishes an empty campaign', () => {
  expect(applySignalSnapshot(current, page)).toEqual(current)
  const waiting = { ...page, status: 'waiting' as const, campaignId: null, events: [] }
  expect(applySignalSnapshot(current, waiting)).toEqual({ ...current, snapshot: waiting })
})

it('retains last known events on a failed read and isolates campaigns on recovery', () => {
  const lost = applySignalSnapshot(current, null)
  expect(lost.error).toBeTruthy()
  expect(lost.snapshot).toBe(page)
  const degraded = { ...page, status: 'unavailable' as const, events: [] }
  expect(applySignalSnapshot(lost, degraded).snapshot?.events).toEqual(page.events)
  const switched = applySignalSnapshot(lost, { ...degraded, campaignId: 'campaign-b' })
  expect(switched.snapshot?.events).toEqual([])
  const recovered = { ...page, campaignId: 'campaign-b', events: [] }
  expect(applySignalSnapshot(switched, recovered)).toEqual({ ...current, snapshot: recovered })
})

describe('signal polling during workspace navigation', () => {
  const path = '/api/strategies/signals?view=detected'
  const fetchPage = vi.fn<typeof fetch>()
  beforeEach(() => {
    vi.useFakeTimers()
    vi.stubGlobal('window', { setTimeout, clearTimeout })
    vi.stubGlobal('document', Object.assign(new EventTarget(), { hidden: false }))
    vi.stubGlobal('fetch', fetchPage.mockReset())
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it('rejoins the pending GET on reentry and stops polling once the last window leaves', async () => {
    let finish!: (response: Response) => void
    fetchPage.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    const left = vi.fn()
    pollSignals(path, left)()
    const visible = vi.fn()
    const leave = pollSignals(path, visible)
    expect(fetchPage).toHaveBeenCalledTimes(1)
    expect(fetchPage.mock.calls[0][1]?.signal?.aborted).toBe(false)
    finish(Response.json(page))
    await vi.advanceTimersByTimeAsync(0)
    expect(left).not.toHaveBeenCalled()
    expect(visible).toHaveBeenCalledExactlyOnceWith({ status: 200, body: page, failure: null })
    leave()
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(9000)
    expect(fetchPage).toHaveBeenCalledTimes(1)

    // The next visit after completion reads a fresh snapshot.
    fetchPage.mockResolvedValueOnce(Response.json({ ...page, events: [] }))
    const again = vi.fn()
    const stop = pollSignals(path, again)
    await vi.advanceTimersByTimeAsync(0)
    expect(again.mock.calls[0][0].body.events).toEqual([])
    expect(fetchPage).toHaveBeenCalledTimes(2)
    stop()
  })

  it('never reuses a pending list response from another account', async () => {
    let finish!: (response: Response) => void
    fetchPage.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
      .mockResolvedValueOnce(Response.json({ ...page, campaignId: 'second' }))
    const first = vi.fn(), second = vi.fn()
    const stopA = pollSignals(path, first, 'bybit/mainnet/a')
    const stopB = pollSignals(path, second, 'bingx/mainnet/b')
    expect(fetchPage).toHaveBeenCalledTimes(2)
    expect(new Headers(fetchPage.mock.calls[1][1]?.headers).get('X-Syfra-Campaign-Scope')).toBe('bingx/mainnet/b')
    stopA()
    finish(Response.json(page))
    await vi.advanceTimersByTimeAsync(0)
    expect(first).not.toHaveBeenCalled()
    expect(second.mock.calls[0][0].body.campaignId).toBe('second')
    stopB()
  })
  it('isolates different destinations and reports errors only to the current subscription', async () => {
    let finish!: (response: Response) => void
    const detail = '/api/strategies/signals/detail?venue=bingx&account='
    fetchPage.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    const left = vi.fn()
    pollSignals(detail + 'first', left)()
    const visible = vi.fn()
    fetchPage.mockResolvedValueOnce(Response.json({ error: 'ledger unavailable' }, { status: 503 }))
    const stop = pollSignals(detail + 'second', visible)
    finish(Response.json({ account: 'first' }))
    await vi.advanceTimersByTimeAsync(0)
    expect(left).not.toHaveBeenCalled()
    expect(visible).toHaveBeenCalledExactlyOnceWith({
      status: 503, body: { error: 'ledger unavailable' }, failure: 503,
    })
    const timeout = new DOMException('Read timed out', 'TimeoutError')
    fetchPage.mockRejectedValueOnce(timeout)
    await vi.advanceTimersByTimeAsync(3000)
    expect(visible).toHaveBeenLastCalledWith({ status: 0, body: null, failure: timeout })
    stop()
  })
})
