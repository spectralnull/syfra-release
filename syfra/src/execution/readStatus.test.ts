import { afterEach, expect, it, vi } from 'vitest'
import { readExecutionStatus } from './readStatus'

const snapshot = { live: null, paper: null }

afterEach(() => vi.unstubAllGlobals())

it('recovers an interrupted read once on the same scope', async () => {
  const fetch = vi.fn().mockRejectedValueOnce(new TypeError('Failed to fetch'))
    .mockResolvedValueOnce(Response.json(snapshot))
  vi.stubGlobal('fetch', fetch)
  const retry = vi.fn()
  await expect(readExecutionStatus(false, new AbortController().signal, retry)).resolves.toEqual(snapshot)
  expect(retry).toHaveBeenCalledWith(expect.objectContaining({ diagnostic: 'execution_transport' }))
  expect(fetch).toHaveBeenCalledTimes(2)
  for (const [url, init] of fetch.mock.calls) {
    expect(url).toBe('/api/execution?scope=live')
    expect(init.method ?? 'GET').toBe('GET')
  }
})

it('preserves the HTTP status and stops after the second gateway failure', async () => {
  const fetch = vi.fn().mockImplementation(async () => new Response(null, { status: 503 }))
  vi.stubGlobal('fetch', fetch)
  await expect(readExecutionStatus(true, new AbortController().signal, vi.fn())).rejects.toMatchObject({
    diagnostic: 'execution_status', detail: 503,
  })
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(fetch.mock.calls[1][0]).toBe('/api/execution')
})

it('reports a persistent transport failure separately from HTTP and payload errors', async () => {
  const fetch = vi.fn().mockRejectedValue(new TypeError('private browser details'))
  vi.stubGlobal('fetch', fetch)
  await expect(readExecutionStatus(false, new AbortController().signal, vi.fn())).rejects.toMatchObject({
    diagnostic: 'execution_transport', detail: true,
  })
  expect(fetch).toHaveBeenCalledTimes(2)
})

it.each([
  new Response(null, { status: 403 }),
  new Response('<html/>'),
  new Response('{', { headers: { 'Content-Type': 'application/json' } }),
  Response.json({ paper: null, live: {} }),
])('rejects denied or malformed responses immediately', async (response) => {
  const fetch = vi.fn().mockResolvedValue(response)
  vi.stubGlobal('fetch', fetch)
  const retry = vi.fn()
  await expect(readExecutionStatus(false, new AbortController().signal, retry)).rejects.toMatchObject({
    diagnostic: 'execution_status',
    detail: response.ok ? 'Invalid execution status response.' : 403,
  })
  expect(retry).not.toHaveBeenCalled()
  expect(fetch).toHaveBeenCalledTimes(1)
})

it('cancels a retry when the user changes scope', async () => {
  const ctl = new AbortController()
  const fetch = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'))
  vi.stubGlobal('fetch', fetch)
  await expect(readExecutionStatus(false, ctl.signal, () => queueMicrotask(() => ctl.abort())))
    .rejects.toMatchObject({ name: 'AbortError' })
  expect(fetch).toHaveBeenCalledTimes(1)
})
