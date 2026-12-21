import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, expect, it, vi } from 'vitest'
import { DatabankResults, testDates } from './DatabankTest'
import { exportAlg, importAlg, listDatabanks, listRecords, startDatabankTest, type DatabankJob } from './databankClient'

const path = '/api/strategies/research/databanks'
const id = crypto.randomUUID()
const signal = new AbortController().signal
const record = { id: 'pole', kind: 'portfolio' as const, name: 'Pole Position', memberCount: 165, symbol: null, interval: null }
const job: DatabankJob = {
  requestId: id, name: record.name, bankId: 'b', recordId: 'pole', status: 'partial', processed: 1,
  total: 1, passed: 0, failed: 0, partial: 1, results: [{ id: 'member', name: 'Setup B', status: 'partial', interval: '1h', symbol: 'BTCUSDT',
    coverage: { partial: true, bars: 20, firstMs: 1000, lastMs: 2000 }, error: 'Histórico incompleto.',
    monitorIssues: ['Regra de saída pendente de suporte.'] }],
}

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('reads a global Databank and the requested page without selecting a trading account', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(Response.json({ banks: [{ id: 'b', name: 'B', count: 166 }], activeBankId: 'b' }))
    .mockResolvedValueOnce(Response.json({ records: [record], total: 166, offset: 50 }))
  vi.stubGlobal('fetch', fetch)
  expect((await listDatabanks(signal)).activeBankId).toBe('b')
  expect((await listRecords('b', 50, signal)).records).toEqual([record])
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([path, path + '/b/records?offset=50&limit=50'])
  expect(fetch.mock.calls[1][1].headers).toBeUndefined()
})

it('imports the original byte stream once and checks the receipt for the bank and every member', async () => {
  const file = new File(['{"id":90071992547409931234}'], 'Pole.alg')
  const hash = Buffer.from(await crypto.subtle.digest('SHA-256', await file.arrayBuffer())).toString('hex')
  const fetch = vi.fn().mockResolvedValueOnce(Response.json({ bankId: 'b', record, verifiedMembers: 165, sha256: hash }))
    .mockResolvedValueOnce(Response.json({ bankId: 'b', record, verifiedMembers: 164 }))
    .mockResolvedValueOnce(Response.json({ bankId: 'other', record, verifiedMembers: 165 }))
    .mockResolvedValueOnce(Response.json({ bankId: 'b', record, verifiedMembers: 165, sha256: 'a'.repeat(64) }))
    .mockResolvedValueOnce(Response.json({ bankId: 'b', record, verifiedMembers: 165 }))
  vi.stubGlobal('fetch', fetch)
  expect(await importAlg('b', file, id, hash, signal)).toMatchObject({ verifiedMembers: 165, sha256: hash })
  expect(fetch).toHaveBeenCalledWith(path + '/b/import', expect.objectContaining({ method: 'POST', body: file,
    headers: { 'Content-Type': 'application/octet-stream', 'X-Syfra-Request-Id': id } }))
  await expect(importAlg('b', file, id, hash, signal)).rejects.toThrow('integridade')
  await expect(importAlg('b', file, id, hash, signal)).rejects.toThrow('integridade')
  await expect(importAlg('b', file, id, hash, signal)).rejects.toThrow('SHA-256')
  await expect(importAlg('b', file, id, hash, signal)).rejects.toThrow('SHA-256')
  await expect(importAlg('b', new File(['{}'], 'syfra.json'), id, hash, signal)).rejects.toThrow('.alg')
  expect(fetch).toHaveBeenCalledTimes(5)
})

it('downloads native .alg bytes and keeps the syfra JSON separate', async () => {
  const data = '{"n":100000000000000012345}'
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(data, {
    headers: { 'Content-Type': 'application/json', 'Content-Disposition': 'attachment; filename="Pole Position.alg"' } })))
  const link = { href: '', download: '', click: vi.fn() }
  vi.stubGlobal('document', { createElement: () => link })
  vi.stubGlobal('window', { setTimeout: (fn: () => void) => fn() })
  const create = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:test')
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  await exportAlg('b', record, signal)
  expect(link.download).toBe('Pole Position.alg')
  expect(link.click).toHaveBeenCalledOnce()
  expect(await (create.mock.calls[0][0] as Blob).text()).toBe(data)
})

it('keeps original member periods by default and converts an explicit inclusive date to a UTC interval', async () => {
  const fetch = vi.fn().mockImplementation(() => Promise.resolve(Response.json(job)))
  vi.stubGlobal('fetch', fetch)
  await startDatabankTest('b', 'pole', id, testDates('', ''), signal)
  await startDatabankTest('b', 'pole', id, testDates('2026-03-05', '2026-03-05'), signal)
  expect(fetch.mock.calls.map(([url, init]) => [url, JSON.parse(init.body)])).toEqual([
    [path + '/b/records/pole/tests', { requestId: id }],
    [path + '/b/records/pole/tests', { requestId: id, startMs: Date.UTC(2026, 2, 5), endMs: Date.UTC(2026, 2, 6) }],
  ])
  expect(() => testDates('2026-03-06', '2026-03-05')).toThrow('datas UTC')
  const html = renderToStaticMarkup(<DatabankResults job={job} />)
  expect(html).toContain('Parcial')
  expect(html).toContain('Histórico incompleto.')
  expect(html).toContain('Regra de saída pendente de suporte.')
})
