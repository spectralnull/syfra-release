import { afterEach, describe, expect, it, vi } from 'vitest'
import { campaignCatalog, downloadCampaign, startImported } from './campaignCatalog'
import type { SavedCampaign } from './contract'

const campaign: SavedCampaign = {
  sourceId: '9ae01259-d731-4c07-aa57-167e2eb9a371', campaignId: 'fixture-campaign', title: 'Liquidity Sweep',
  name: 'ETH / Estratégia', active: false, periodEnd: '2026-12-01', days: 30, cores: 3, minProfitFactor: 1.2,
  maxDrawdown: 15, strictDrawdown: true, target: { venue: 'paper', accountId: null },
}
const signal = new AbortController().signal
const resource = '/api/strategies/research/campaigns/' + campaign.sourceId
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('saved campaign management', () => {
  it('renames and deletes the selected receipt and receives the updated list', async () => {
    const fetch = vi.fn().mockResolvedValueOnce(Response.json({ campaigns: [campaign] }))
      .mockResolvedValueOnce(Response.json({ campaigns: [] }))
    vi.stubGlobal('fetch', fetch)
    expect(await campaignCatalog(signal, { action: 'rename', sourceId: campaign.sourceId, name: campaign.name! }))
      .toEqual([campaign])
    expect(fetch).toHaveBeenNthCalledWith(1, resource, expect.objectContaining({
      method: 'PATCH', body: JSON.stringify({ name: campaign.name }),
    }))
    expect(await campaignCatalog(signal, { action: 'delete', sourceId: campaign.sourceId })).toEqual([])
    expect(fetch).toHaveBeenNthCalledWith(2, resource, expect.objectContaining({ method: 'DELETE' }))
  })
  it('reports a rejected mutation and refuses lists with unknown active status', async () => {
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(Response.json({ error: 'Esta campanha está em uso.' }, { status: 409 }))
      .mockResolvedValueOnce(Response.json({ campaigns: [{ ...campaign, active: undefined }] })))
    await expect(campaignCatalog(signal, { action: 'delete', sourceId: campaign.sourceId })).rejects.toThrow('em uso')
    await expect(campaignCatalog(signal)).rejects.toThrow('catálogo')
  })
  it('downloads the original JSON bytes with a filesystem-safe name', async () => {
    const json = '{"kind":"syfra.campaign","schemaVersion":1,"config":{"id":9007199254740993}}'
    const fetch = vi.fn().mockResolvedValue(new Response(json, { headers: { 'Content-Type': 'application/json; charset=utf-8' } }))
    const link = { href: '', download: '', click: vi.fn() }
    vi.stubGlobal('fetch', fetch)
    vi.stubGlobal('document', { createElement: () => link })
    vi.stubGlobal('window', { setTimeout: (done: () => void) => done() })
    const create = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:fixture')
    const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    await downloadCampaign(campaign, signal)
    expect(fetch).toHaveBeenCalledWith(resource + '/export', expect.objectContaining({ signal }))
    const attachment = create.mock.calls[0][0]
    if (!(attachment instanceof Blob)) throw new Error('Expected a downloadable file.')
    expect(await attachment.text()).toBe(json)
    expect(link.download).toBe('syfra-eth-estrategia-' + campaign.sourceId + '.json')
    expect(link.click).toHaveBeenCalledOnce()
    expect(revoke).toHaveBeenCalledWith(link.href)
  })
})

it('binds imported setups to the current Paper wallet with no client capital or live route', async () => {
  const imported: SavedCampaign = { ...campaign, target: { venue: 'paper', accountId: 'selected' },
    minProfitFactor: undefined, maxDrawdown: undefined, strictDrawdown: undefined,
    imported: { revision: 'a'.repeat(64), setups: 165, cashUsdt: '23100', sizing: 'original', walletRevision: 4 } }
  const fetch = vi.fn().mockResolvedValueOnce(Response.json({ campaigns: [campaign, imported] }))
    .mockImplementationOnce(async (_url, init) => {
      const cmd = JSON.parse(init.body)
      expect(cmd.walletId).toBe('selected')
      expect(cmd.walletRevision).toBe(4)
      expect(cmd.importedRevision).toBe(imported.imported!.revision)
      expect(cmd.capital).toBeUndefined()
      return Response.json({ requestId: cmd.requestId, campaignId: campaign.campaignId, walletId: 'selected', revision: 7 })
    })
  vi.stubGlobal('fetch', fetch)
  const list = await campaignCatalog(signal)
  await expect(startImported(list[1], 'paper', 'changed', 6, signal)).rejects.toThrow('carteira')
  await expect(startImported(list[1], 'bingx/mainnet/test', 'selected', 6, signal)).rejects.toThrow('carteira')
  expect(fetch).toHaveBeenCalledOnce()
  await startImported(list[1], 'paper', 'selected', 6, signal)
  expect(fetch).toHaveBeenLastCalledWith('/api/strategies/research/campaigns/start',
    expect.objectContaining({ method: 'POST' }))
})
