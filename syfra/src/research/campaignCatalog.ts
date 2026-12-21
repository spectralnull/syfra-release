import { campaignFetch } from './campaignScope'
import type { SavedCampaign } from './contract'
import { validBingxModes, validBybitSpread, validPositionSizing, validRequestId, validResearchLeverage } from './session'
import { isResearchTarget } from './target'
import { marketClass, stockFilter, stockVenue } from './stockUniverse'

const path = '/api/strategies/research/campaigns'

type CatalogEdit =
  | { action: 'rename'; sourceId: string; name: string }
  | { action: 'delete'; sourceId: string }

function isCampaign(value: unknown): value is SavedCampaign {
  if (!value || typeof value !== 'object') return false
  const c = value as SavedCampaign
  const u = c.stockUniverse
  return validRequestId(c.sourceId) && typeof c.active === 'boolean' &&
    (u === undefined || (!!u && !!marketClass(u.assetClass, u.marketClass) && Object.hasOwn(stockVenue, u.source) &&
      Object.hasOwn(stockVenue, u.destination) && Object.hasOwn(stockFilter, u.filter) &&
      (u.aliases === undefined || (!!u.aliases && typeof u.aliases === 'object' && !Array.isArray(u.aliases) &&
        Object.values(u.aliases).every(native => typeof native === 'string'))) &&
      typeof u.revision === 'string' && typeof u.environment === 'string' &&
      Array.isArray(u.symbols) && u.symbols.every(symbol => typeof symbol === 'string'))) &&
    (c.name === null || typeof c.name === 'string') && typeof c.title === 'string' &&
    typeof c.periodEnd === 'string' && (c.campaignId === null || typeof c.campaignId === 'string') &&
    (c.bingxEntrySpreadCapBps == null || typeof c.bingxEntrySpreadCapBps === 'string') &&
    validBingxModes(c) &&
    (c.bybitEntryMode == null || (c.bybitEntryMode === 'market' && c.target?.venue === 'bybit')) &&
    validResearchLeverage(c) && validBybitSpread(c) && validPositionSizing(c) &&
    Number.isSafeInteger(c.days) && Number.isSafeInteger(c.cores) && isResearchTarget(c.target) &&
    (c.imported === undefined
      ? Number.isFinite(c.minProfitFactor) && Number.isFinite(c.maxDrawdown) && typeof c.strictDrawdown === 'boolean'
      : !!c.imported && c.target.venue === 'paper' && /^[0-9a-f]{64}$/.test(c.imported.revision) &&
        Number.isSafeInteger(c.imported.setups) && c.imported.setups > 0 &&
        Number.isSafeInteger(c.imported.walletRevision) && ['original', 'proportional'].includes(c.imported.sizing) &&
        (c.imported.cashUsdt === null || typeof c.imported.cashUsdt === 'string' && Number.isFinite(Number(c.imported.cashUsdt))))
}

async function request(scope: string | null, url: string, init: RequestInit) {
  const response = await campaignFetch(scope, url, { cache: 'no-store', credentials: 'same-origin', ...init })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new Error(typeof body?.error === 'string' ? body.error : 'O serviço de campanhas está indisponível.')
  }
  return response
}

export async function campaignCatalog(signal: AbortSignal, edit?: CatalogEdit, scope: string | null = 'paper'): Promise<SavedCampaign[]> {
  const url = edit ? path + '/' + encodeURIComponent(edit.sourceId) : path
  const options = edit?.action === 'rename'
    ? { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: edit.name }) }
    : { method: edit ? 'DELETE' : 'GET' }
  const response = await request(scope, url, { ...options, signal })
  const data = await response.json()
  if (!Array.isArray(data?.campaigns) || !data.campaigns.every(isCampaign))
    throw new Error('O catálogo de campanhas recebido é inválido.')
  return data.campaigns
}

export async function downloadCampaign(campaign: SavedCampaign, signal: AbortSignal, scope: string | null = 'paper') {
  const response = await request(scope, path + '/' + encodeURIComponent(campaign.sourceId) + '/export', { signal })
  const blob = await response.blob()
  if (!blob.size || blob.type.split(';')[0] !== 'application/json')
    throw new Error('O arquivo de campanha recebido é inválido.')
  signal.throwIfAborted()
  const name = campaign.name?.normalize('NFKD').replace(/\p{M}/gu, '')
    .replace(/[^a-zA-Z0-9_-]+/g, '-').replace(/^-+|-+$/g, '').toLowerCase()
  downloadResearchFile(blob, `syfra-${name || 'campanha'}-${campaign.sourceId}.json`)
}

export function downloadResearchFile(blob: Blob, filename: string) {
  const href = URL.createObjectURL(blob)
  try {
    const link = document.createElement('a')
    link.href = href
    link.download = filename
    link.click()
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(href), 1000)
  }
}

export async function startImported(item: SavedCampaign, scope: string | null, walletId: string | null,
  expectedRevision: number, signal: AbortSignal) {
  if (!item.imported || scope !== 'paper' || !walletId || item.target.venue !== 'paper' || walletId !== item.target.accountId)
    throw new Error('A carteira Paper mudou. Atualize a lista de campanhas.')
  const requestId = crypto.randomUUID()
  const response = await request(scope, path + '/start', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, signal,
    body: JSON.stringify({ requestId, expectedRevision, sourceId: item.sourceId, walletId,
      walletRevision: item.imported.walletRevision, importedRevision: item.imported.revision }),
  })
  const receipt = await response.json()
  if (receipt?.requestId !== requestId || receipt.campaignId !== item.campaignId ||
      receipt.walletId !== walletId || receipt.revision !== expectedRevision + 1)
    throw new Error('Recibo divergente. Confira o Monitor antes de repetir o comando.')
}
