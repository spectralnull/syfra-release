import { afterEach, expect, it, vi } from 'vitest'
import { setDiagnosticCondition } from './client'
import { readJournalPage } from './useRuntimeDiagnostics'

vi.mock('./client', () => ({ setDiagnosticCondition: vi.fn() }))
afterEach(() => {
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

const path = '/api/diagnostics'

it('accepts a readable journal when an individual source is unavailable', async () => {
  const page = { entries: [], unavailableSources: ['Signals'] }
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(page)))
  await expect(readJournalPage(path, false, new AbortController().signal)).resolves.toEqual(page)
  expect(vi.mocked(setDiagnosticCondition).mock.calls).toEqual([
    ['diagnostics_transport', null],
    ['diagnostics_service', null],
    ['diagnostics_collector', null],
  ])
})

it('tracks an unavailable collector separately from service failures and clears it on recovery', async () => {
  vi.stubGlobal(
    'fetch',
    vi
      .fn()
      .mockResolvedValueOnce(new Response(null, { status: 503 }))
      .mockResolvedValueOnce(
        Response.json({ entries: [], unavailableSources: ['Diagnostics collector'] }),
      )
      .mockResolvedValueOnce(Response.json({ entries: [] })),
  )
  const signal = new AbortController().signal
  await expect(readJournalPage(path, false, signal)).rejects.toThrow()
  await readJournalPage(path, false, signal)
  await readJournalPage(path, false, signal)
  expect(vi.mocked(setDiagnosticCondition).mock.calls).toEqual([
    ['diagnostics_transport', null],
    ['diagnostics_service', 503],
    ['diagnostics_transport', null],
    ['diagnostics_service', null],
    ['diagnostics_collector', true],
    ['diagnostics_transport', null],
    ['diagnostics_service', null],
    ['diagnostics_collector', null],
  ])
})

it('reports an invalid historical page and ignores intentional cancellations', async () => {
  vi.stubGlobal(
    'fetch',
    vi
      .fn()
      .mockResolvedValueOnce(Response.json({ entries: [], hasOlder: true }))
      .mockRejectedValueOnce(new DOMException('Cancelled', 'AbortError')),
  )
  const controller = new AbortController()
  await expect(readJournalPage(path + '?history=1', true, controller.signal)).rejects.toThrow(
    'Invalid',
  )
  controller.abort()
  await expect(readJournalPage(path, false, controller.signal)).rejects.toThrow()
  expect(setDiagnosticCondition).toHaveBeenCalledTimes(2)
  expect(setDiagnosticCondition).toHaveBeenCalledWith('diagnostics_service', expect.any(Error))
})

it('separates no HTTP response from HTTP or journal-format failures, and accepts informational receipts', async () => {
  const page = {
    entries: [{
      id: 'one',
      timestamp: '2026-11-28T21:30:00Z',
      source: 'Signals',
      level: 'info',
      message: 'Liquidity zones changed during the candle.',
    }],
  }
  vi.stubGlobal(
    'fetch',
    vi.fn().mockRejectedValueOnce(new TypeError('fetch failed')).mockResolvedValueOnce(Response.json(page)),
  )
  const signal = new AbortController().signal
  await expect(readJournalPage(path, false, signal)).rejects.toThrow()
  expect(setDiagnosticCondition).toHaveBeenCalledExactlyOnceWith('diagnostics_transport', true)
  await expect(readJournalPage(path, false, signal)).resolves.toEqual(page)
  expect(setDiagnosticCondition).toHaveBeenCalledWith('diagnostics_transport', null)
})
