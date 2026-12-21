import { renderToStaticMarkup as render } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { FlowPanel } from '../execution/FlowPanel'
import type { ExecutionFeed } from '../execution/useExecution'
import { projectPositions } from '../flow/positions/projection'
import { projectWallet } from '../flow/wallet/telemetry'
import { SignalDetailPanel } from '../flow/signals/SignalDetail'
import { SignalTapeView } from '../flow/signals/SignalTape'
import { archivedEvaluations, normalizeSnapshot } from '../strategies/data/normalize'
import { normalizePortfolio } from '../strategies/data/portfolio'
import { replayAt } from '../strategies/data/replay'
import { marketSymbols } from '../system/Market'
import type { Source } from '../system/model'
import { read } from '../system/data'
import { references, systemReader } from '../system/server'
import { sweepV6Preset } from './contract'
import { stockPaperExample, tradfiPaperExample } from './example'
import { ResearchProfileDetails } from './ResearchReceipt'
import { applyRecord, isRecord, restoreTicket } from './session'
import { researchTabKey, storeResearchTicket } from './storage'
import { StockFields, withStockUniverse } from './StockFields'
import { StockReport, StockRouteDetails, StockStudies } from './StockReport'
import { marketTitle, matchesFactoryRoute, routeInUniverse, selectedStockCampaign, stockRoute, stockUniverse, type MarketClass } from './stockUniverse'
import { researchCanAuthorize } from './target'
import mixedPaperExample from '../../docs/exemplos/paper-bybit-v6a-cripto-acoes-2000-usdt.txt?raw'

const requestId = '9ae01259-d731-4c07-aa57-167e2eb9a371'
const target = { venue: 'paper', accountId: 'wallet' } as const
const at = Date.UTC(2026, 11, 17, 16, 11)
const nvda = {
  exchange: 'bybit', environment: 'mainnet', symbol: 'NVDAUSDT', listingId: '2626',
  underlyingId: 'example:XNAS:NVDA', issuer: 'NVIDIA', shareClass: 'common', referenceMarket: 'XNAS',
  unitsPerContract: '1', priceFactor: '1', revision: 'ref', validFromMs: at - 1, validUntilMs: null,
  observedAtMs: at, availableAtMs: at, canOpen: true, canClose: true, simulated: true,
  session: { state: 'open', nextOpenMs: null }, privateInput: 'do-not-project',
}
const ant = { ...nvda, symbol: 'ANTUSDT', listingId: '2755', issuer: 'Anthropic', underlyingId: 'example:XNAS:ANT' }
const paired = { ...nvda, exchange: 'bingx', listingId: '101963', symbol: 'NCSKNVDA2USD-USDT',
  session: { state: 'closed', nextOpenMs: Date.UTC(2026, 11, 18, 9) } }
const raw = {
  schema: 1, assetClass: 'stock_perpetuals', source: 'bybit', destination: 'bingx', environment: 'mainnet',
  mode: 'paper', accountId: target.accountId, filter: 'list', symbols: [ant.symbol, nvda.symbol],
  revision: 'selection', sourceRevision: 'b20a80817a254572', asOfMs: at,
  instruments: { ANTUSDT: ant, NVDAUSDT: nvda }, mappings: { NVDAUSDT: paired },
  exclusions: { SPYUSDT: 'ETF' }, unmapped: { ANTUSDT: 'Revisão de identidade pendente' },
  counts: { listed: 6, classified: 4, eligible: 2, mapped: 1, executable: 0, approved: null },
  replayGap: 'Profundidade do destino pendente',
}
const universe = stockUniverse(raw)!
const route = routeInUniverse(universe, 'NVDAUSDT')!
const record = {
  requestId, text: stockPaperExample, status: 'accepted', version: 1, message: 'ok', target,
  receipt: { requestId, revision: 1, campaignId: 'study', stockRevision: raw.revision },
  profile: { preset: sweepV6Preset, intent: 'start_research_and_paper', venue: 'bybit_linear',
    symbolUniverse: 'stock_perpetuals', stockUniverse: universe, initialCapitalUsdt: 200, backtestSizing: 'available_equity',
    minProfitFactorExclusive: 1.2, maxDrawdownPctInclusive: 20, factoryCpuCores: 1, entryWindowSeconds: 30,
    oosDays: 180, livePolicyVersion: 2, maxPositions: 1, observeV6B: false, sweepExits: 'timed',
    paperExecution: { entryMode: 'market', exitMode: 'market', leverage: 1, maxSpreadBps: 15, positionSizing: 'margin_per_slot' },
    exitPolicy: { history: { mode: 'simulated_margin' }, variants: {
      t8: { takeProfit: { enabled: true, roiPct: 15, triggerPrice: 'last' }, timeExit: { enabled: true, bars: 8 } },
    } } },
} as const
const paper = { view: { venue: 'paper' }, status: { paper: { activeWalletId: 'wallet' } } } as ExecutionFeed
const entry = { symbol: 'NVDAUSDT', stockRoute: route, campaign_id: 'study', strategy_id: 'T8', side: 'long', quantity: '1' }
const monitor = { mode: 'paper', wallet_id: 'wallet', campaign_id: 'study', stockUniverse: raw, heartbeat_at: at,
  orders: [{ ...entry, order_id: 'simulated-order' }], positions: [{ ...entry, opened_ms: at, stockExitPending: true,
    stockTimer: { bars: 8, observedBars: 8 }, stockSession: paired.session }] }
const portfolio = normalizePortfolio(monitor, at)

// Deliberately fictitious listings. Only the server can resolve a user alias to a native API name.
const amd = { ...paired, marketClass: 'stock', symbol: 'SIMAMD-USDT', listingId: 'fixture-1',
  underlyingId: 'example:AMD', issuer: 'AMD', session: { state: 'unknown', nextOpenMs: null } }
const gold = { ...paired, marketClass: 'commodity', symbol: 'SIMXAU-USDT', listingId: 'fixture-2',
  underlyingId: 'example:XAU', issuer: 'Ouro', shareClass: null }
const oil = { ...gold, symbol: 'SIMCL-USDT', listingId: 'fixture-3', underlyingId: 'example:CL', issuer: 'Petróleo' }
const instruments = { [amd.symbol]: amd, [gold.symbol]: gold, [oil.symbol]: oil }
const tradfi = {
  ...raw, source: 'bingx', assetClass: 'tradfi_perpetuals', marketClass: 'all', revision: 'a'.repeat(64),
  symbols: Object.keys(instruments), instruments, mappings: instruments, unmapped: {},
  exclusions: { NONUNIQUEUSDT: 'ambiguous_native_alias' }, classCounts: { stock: 1, commodity: 2, etf: 1 },
  aliases: { AMDUSDT: amd.symbol, XAUUSDT: gold.symbol, CLUSDT: oil.symbol }, replayGap: null,
  counts: { listed: 7, classified: 4, eligible: 3, mapped: 3, executable: null, approved: null },
}
const native = stockUniverse(tradfi)!
const nativeProfile = { ...record.profile, venue: 'bingx_linear', symbolUniverse: 'tradfi_perpetuals',
  stockUniverse: native } as const
const nativeEntry = { ...entry, symbol: amd.symbol, stockRoute: routeInUniverse(native, amd.symbol)! }
const nativePortfolio = normalizePortfolio({ ...monitor, stockUniverse: tradfi, equity_usdt: '250',
  positions: [{ ...nativeEntry, opened_ms: at }], orders: [{ ...nativeEntry, order_id: 'native-sim-order' }] }, at)

describe('native TradFi perpetuals', () => {
  it('recovers the original request by ID when a full catalog exceeds per-tab storage', () => {
    let saved: string | null = null
    const tab = { setItem(key: string, raw: string) {
      expect(key).toBe(researchTabKey('paper'))
      if (raw.length > 1024) throw new DOMException('Full', 'QuotaExceededError')
      saved = raw
    } } as Storage
    const submission = { text: tradfiPaperExample, requestId, expectedRevision: 1, target }
    const preview = { ...record, profile: nativeProfile, status: 'clarification', text: submission.text, receipt: undefined } as const
    storeResearchTicket(tab, researchTabKey('paper'), { submission, record: preview, unconfirmed: false })
    const reopened = restoreTicket(saved)!
    expect(reopened).toEqual({ submission, record: null, unconfirmed: false })
    expect(applyRecord(reopened, preview, false).record).toEqual(preview)
  })

  it('round trips every category and both native sources without changing adjacent text', () => {
    const sample = render(<StockFields target={target} draft={tradfiPaperExample} apply={vi.fn()} />)
    expect(sample).toContain('AMDUSDT, XAUUSDT, CLUSDT')
    expect(sample).toContain('BingX USDT-M')
    expect(sample).not.toContain('replay pendente')
    for (const marketClass of Object.keys(marketTitle) as MarketClass[]) {
      for (const source of ['bybit', 'bingx'] as const) {
        const text = withStockUniverse(tradfiPaperExample, target, { marketClass, source,
          filter: 'all', symbols: '', paperVenue: source })!
        if (marketClass === 'mixed' && source !== 'bybit') {
          expect(text).toBeNull()
          continue
        }
        const name = source === 'bybit' ? 'Bybit' : 'BingX'
        expect(text.endsWith(marketTitle[marketClass] + '. Fonte ' + name + '. Destino Paper ' + name +
          '. Todos os elegíveis da fonte.')).toBe(true)
        expect(withStockUniverse(text, target)).toBe(withStockUniverse(tradfiPaperExample, target))
        expect(text).not.toContain('AMDUSDT')
        expect(render(<StockFields target={target} draft={text} apply={vi.fn()} />))
          .toContain('value="' + marketClass + '" selected')
      }
    }
  })

  it('binds the Paper Bybit stock and crypto rows to one campaign with independent listing IDs', () => {
    expect(render(<StockFields draft={mixedPaperExample} target={target} apply={vi.fn()} />))
      .toContain('value="mixed" selected')
    expect(withStockUniverse(mixedPaperExample, target)).not.toContain('perpétuos de ações')
    expect(withStockUniverse('', { venue: 'bybit', accountId: 'live' }, {
      marketClass: 'mixed', source: 'bybit', filter: 'all', paperVenue: 'bybit', symbols: '',
    })).toBeNull()
    const combined = { ...raw, destination: 'bybit', marketClass: 'mixed', symbols: [...raw.symbols, 'BTCUSDT'],
      mappings: raw.instruments, unmapped: {}, cryptoRevision: 'crypto-cut', replayGap: null,
      crypto: { BTCUSDT: { listingId: 5, launchTimeMs: at, revision: 'btc' } } }
    const u = stockUniverse(combined)!
    const profile = { ...record.profile, symbolUniverse: 'crypto_and_stock_perpetuals', stockUniverse: u }
    expect(isRecord({ ...record, profile })).toBe(true)
    expect(isRecord({ ...record, profile: { ...profile, symbolUniverse: 'stock_perpetuals' } })).toBe(false)
    expect(stockUniverse({ ...combined, destination: 'bingx' })).toBeUndefined()
    expect(stockUniverse({ ...combined, mode: 'live' })).toBeUndefined()
    const btc = { symbol: 'BTCUSDT', cryptoRevision: 'crypto-cut', listing_version: [5, at] }
    expect(matchesFactoryRoute(u, btc)).toBe(true)
    expect(matchesFactoryRoute(u, { ...btc, listing_version: [7, at] })).toBe(false)
    expect(matchesFactoryRoute(u, { ...btc, stockRoute: route })).toBe(false)
    expect(matchesFactoryRoute(u, { ...entry, stockRoute: routeInUniverse(u, nvda.symbol) })).toBe(true)
    const html = render(<StockReport universe={u} preview />)
    expect(html).toContain('1 cripto · 2 ações individuais')
    expect(html).toContain('Paper Bybit · BTCUSDT')
    const source = { paper: { stockUniverse: u } } as Source
    expect(marketSymbols(source, [...combined.symbols, 'ETHUSDT']).symbols).toEqual(['BTCUSDT', 'ANTUSDT', 'NVDAUSDT'])
  })

  it('displays only the declared category, accepted aliases and origin from the native receipt', () => {
    const preview = { ...record, profile: nativeProfile, status: 'clarification', text: tradfiPaperExample, receipt: undefined } as const
    expect(isRecord(preview)).toBe(true)
    expect(isRecord({ ...record, profile: nativeProfile, receipt: { ...record.receipt, stockRevision: tradfi.revision } })).toBe(true)
    const html = render(<ResearchProfileDetails record={preview} />)
    for (const expected of ['BingX USDT-M', 'Perpétuos TradFi · BingX → Paper BingX', 'Calendário sem confirmação',
      'AMDUSDT → SIMAMD-USDT', 'XAUUSDT → SIMXAU-USDT', 'CLUSDT → SIMCL-USDT', 'Commodity',
      'Classes no catálogo · Ação individual 1 · Commodity 2 · ETF 1', 'Símbolo ambíguo no catálogo da fonte',
      'Cobertura pendente']) expect(html).toContain(expected)
    expect(html).not.toContain('Bybit')
    expect(routeInUniverse(native, 'AMDUSDT')).toBeUndefined()
    expect(stockUniverse({ ...tradfi, marketClass: 'stock' })).toBeUndefined()
    expect(stockUniverse({ ...tradfi, marketClass: 'commodity' })).toBeUndefined()
    expect(stockUniverse({ ...tradfi, marketClass: undefined })).toBeUndefined()
    expect(stockUniverse({ ...tradfi, assetClass: 'stock_perpetuals' })).toBeUndefined()
    const unclear = { ...amd, marketClass: 'stock_unclassified' }
    const mixed = stockUniverse({ ...tradfi, instruments: { ...instruments, [amd.symbol]: unclear },
      mappings: { ...instruments, [amd.symbol]: unclear } })
    expect(render(<StockReport universe={mixed} preview />)).toContain('Categoria de ações · tipo pendente')
    expect(stockUniverse({ ...mixed, marketClass: 'stock' })).toBeUndefined()
    for (const patch of [{ symbolUniverse: 'stock_perpetuals' }, { venue: 'bybit_linear' }, { symbols: ['AMDUSDT'] }])
      expect(isRecord({ ...preview, profile: { ...nativeProfile, ...patch } })).toBe(false)
    expect(isRecord({ ...preview, profile: { ...record.profile, venue: 'bingx_linear',
      stockUniverse: undefined, symbolUniverse: 'listed_crypto_usdt_perpetuals' } })).toBe(false)
  })

  it('keeps prices, positions, telemetry and orders scoped to the native signal and wallet', () => {
    const feed = { portfolio: nativePortfolio, loading: false, error: null }
    const projection = projectPositions(paper, feed)
    expect(projection.venue).toBe('BingX')
    expect(projection.positions[0].stockRoute?.source).toBe('bingx')
    expect(projectWallet(undefined, projection, nativePortfolio).equity).toBe(250)
    expect(projectWallet(undefined, projection, { ...nativePortfolio, walletId: 'other' }).equity).toBeNull()
    const html = render(<FlowPanel tab="Orders" onTabChange={vi.fn()} execution={paper} paper={feed} onSettings={vi.fn()} />)
    expect(html).toContain('BingX · SIMAMD-USDT · ID fixture-1')
    const signal = render(<SignalDetailPanel campaignId="study" visible={false}
      destination={{ venue: 'paper', id: 'wallet', label: 'Paper' }}
      event={{ id: 'sim', symbol: amd.symbol, entryKey: 'rule', entryRule: null, entryReceiptId: null, side: null,
        stockRoute: nativeEntry.stockRoute, barEnd: at, detectedAt: null, referencePrice: '123', long: null,
        short: null, strategies: [] }} />)
    expect(signal).toContain('Preço BingX')
    expect(signal + html).not.toContain('Bybit')
  })

  it('limits System references to the campaign wallet and withholds cross-market performance', () => {
    const context = { scope: 'paper', wallet: 'wallet' }
    const factory = { campaign_id: 'study', status: 'completed', updated_at: at,
      profile: { venue: 'BingX Linear', research_profile: nativeProfile },
      approved: [{ ...nativeEntry, outcome: 'PASS', profit_factor: 1.8 }] }
    expect(references(factory, context)[0]).toMatchObject({ source: 'bingx', symbol: amd.symbol, pf: 1.8 })
    expect(references(factory, { ...context, wallet: 'other' })).toEqual([])
    expect(references({ ...factory, profile: { ...factory.profile, venue: 'Bybit Linear' } }, context)).toEqual([])
    expect(references({ ...factory, profile: { venue: 'Bybit Linear', research_profile: record.profile },
      approved: [{ ...entry, outcome: 'PASS', profit_factor: 2 }] }, context)[0]).toMatchObject(
      { metadataOnly: true, source: 'bybit', pf: null })
  })

  it('uses the archived signal source only for the wallet named in the receipt', () => {
    const tape = (id: string) => render(<SignalTapeView visible view="detected" pageNumber={1}
      destination={{ venue: 'paper', id, label: 'Paper' }} loading={false} error={null}
      snapshot={{ status: 'ready', campaignId: 'archive', heartbeatAt: null, nextCursor: null, events: [
        { id: 'sim', symbol: amd.symbol, entryKey: 'rule', entryRule: null, entryReceiptId: null, side: 'long',
          stockRoute: nativeEntry.stockRoute, barEnd: at, detectedAt: at, referencePrice: '123', long: null,
          short: null, strategies: [] },
      ] }} onView={vi.fn()} onPage={vi.fn()} />)
    expect(tape('wallet')).toContain('BingX · Perpétuos TradFi')
    const other = tape('other')
    expect(other).toContain('Fonte sem confirmação')
    expect(other).not.toMatch(/Bybit|BingX/)
  })

  it('pins every System market request to one catalog and omits the binding for legacy Paper', async () => {
    const source = { scope: 'paper', wallet: 'wallet', paper: nativePortfolio, at, replay: false } as Source
    expect(marketSymbols(source, [amd.symbol, 'AMDUSDT']).symbols).toEqual(['BTC-USDT', amd.symbol])
    const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => Response.json({}))
    const controller = new AbortController()
    try {
      for (const view of ['bars', 'quotes', 'oi', 'book']) {
        await read(source, { view }, controller.signal)
        const params = new URL(String(fetch.mock.calls.at(-1)?.[0]), 'http://localhost').searchParams
        expect(params.get('source')).toBe(view === 'book' ? null : 'bingx')
        expect(params.get('stockRevision')).toBe(view === 'book' ? null : tradfi.revision)
      }
      await expect(read({ ...source, wallet: 'other' }, { view: 'bars' }, controller.signal)).rejects.toThrow(/carteira/)
      await read({ ...source, paper: { ...nativePortfolio, stockUniverse: undefined } }, { view: 'bars' }, controller.signal)
      expect(String(fetch.mock.calls.at(-1)?.[0])).not.toContain('stockRevision=')
      const server = systemReader('', '', 'paper')
      for (const query of ['source=bingx', 'stockRevision=' + tradfi.revision, 'source=bingx&stockRevision=bad']) {
        const params = new URLSearchParams('wallet=wallet&view=quotes&at=123&' + query)
        expect((await server(params, controller.signal)).status).toBe(400)
      }
    } finally {
      fetch.mockRestore()
    }
  })
})

describe('explicit stock selection', () => {
  it('keeps the thesis intact and replaces only the operator-applied clause', () => {
    const choice = { source: 'bybit', filter: 'list', symbols: 'antusdt, nvdausdt', paperVenue: 'bingx' } as const
    const text = withStockUniverse('T8', target, choice)!
    expect(text).toEqual('T8\nPerpétuos de ações. Fonte Bybit. Destino Paper BingX. Símbolos ANTUSDT, NVDAUSDT.')
    expect(withStockUniverse(text, target, { ...choice, source: 'both', filter: 'all' })).toBe(
      'T8\nPerpétuos de ações. Fontes Bybit e BingX. Destino Paper BingX. Todos os elegíveis da fonte.')
    const live = { venue: 'bybit', accountId: 'desk', environment: 'mainnet' } as const
    const revised = withStockUniverse(text, live, { ...choice, filter: 'intersection', source: 'bingx' })!
    expect(revised).toBe('T8\nPerpétuos de ações. Fonte BingX. Destino Live Bybit. Somente a interseção verificada com o destino.')
    expect(withStockUniverse(revised, live)).toBe('T8')
    for (const symbols of ['', 'NVDA', 'ANTUS(ANTHROPIC)', 'ANTUSDT antusdt', '1000USDT', 'NVDAUSDT, 1000USDT']) {
      expect(withStockUniverse('T8', target, { ...choice, symbols })).toBeNull()
    }
    const fields = render(<StockFields target={target} draft={stockPaperExample} apply={vi.fn()} />)
    expect(fields).toContain('ANTUSDT, NVDAUSDT')
    expect(fields).toContain('Homologação pendente')
    expect(render(<StockFields target={live} draft={revised} apply={vi.fn()} />)).toContain('Live Bybit')
  })

  it('restores only confirmed revisions and keeps ambiguous studies separate from receipts', () => {
    const ticket = (item: unknown) => restoreTicket(JSON.stringify({
      record: item, submission: { requestId, text: record.text, target }, unconfirmed: false,
    }))
    expect(ticket(record)?.record?.receipt?.stockRevision).toBe(raw.revision)
    expect(ticket({ ...record, receipt: { ...record.receipt, stockRevision: 'obsolete' } })).toBeNull()
    expect(ticket({ ...record, target: { ...target, accountId: 'other' } })).toBeNull()
    for (const invalid of [{ source: 'spot' }, { schema: 2 }, { assetClass: 'tradfi' }]) {
      expect(isRecord({ ...record, profile: { ...record.profile, stockUniverse: { ...raw, ...invalid } } })).toBe(false)
    }
    const bingx = stockUniverse({ ...raw, source: 'bingx', revision: 'own', symbols: [paired.symbol],
      instruments: { [paired.symbol]: paired }, mappings: { [paired.symbol]: paired } })!
    const blocked = { ...record, status: 'blocked', authorization: 'none',
      profile: undefined, stockStudies: [universe, bingx], receipt: undefined }
    expect(ticket(blocked)?.record?.stockStudies).toHaveLength(2)
    expect(ticket({ ...blocked, status: 'studied' })?.record?.stockStudies).toHaveLength(2)
    expect(isRecord({ ...blocked, status: 'studied', stockStudies: undefined })).toBe(false)
    expect(isRecord({ ...blocked, authorization: 'live' })).toBe(false)
    expect(isRecord({ ...record, stockStudies: blocked.stockStudies })).toBe(false)
    const html = render(<StockStudies studies={blocked.stockStudies} />)
    expect(html).toContain('Bybit → Paper BingX')
    expect(html).toContain('BingX → Paper BingX')
    expect(researchCanAuthorize(record, 'study', paper)).toBe(false)
  })

  it('shows identities, durations, mapped and excluded instruments, without inferring a match', () => {
    const preview = { ...record, status: 'clarification', receipt: undefined } as const
    expect(isRecord(preview)).toBe(true)
    const html = render(<ResearchProfileDetails record={preview} />)
    for (const fragment of ['Perpétuos de ações', 'Bybit · ANTUSDT · ID 2755', 'Anthropic', 'NVIDIA',
      'Revisão de identidade pendente', 'BingX · NCSKNVDA2USD-USDT · ID 101963', 'Identidade simulada',
      'Sessão fechada', 'Próxima abertura · 2026-12-18 09:00:00 UTC', 'SPYUSDT', 'ETF',
      'Listados 6 · Elegíveis 2 · Aprovados —', 'Com par 1 · Executáveis 0', 'Profundidade do destino pendente',
      'Candles negociáveis fechados na fonte', 'Homologação operacional pendente']) expect(html).toContain(fragment)
    expect(html).not.toContain('cripto')
    expect(JSON.stringify(universe)).not.toContain('do-not-project')
    expect(stockRoute({ ...route, source: 'bingx' })).toBeUndefined()
    expect(stockRoute({ ...route, mapping: { ...paired, underlyingId: ant.underlyingId } })).toBeUndefined()
    expect(stockUniverse({ ...raw, symbols: ['ANTUSDT'] })).toBeUndefined()
    expect(routeInUniverse(universe, 'ANTAUSDT')).toBeUndefined()
    expect(render(<StockRouteDetails route={routeInUniverse(universe, 'ANTUSDT')} />)).not.toContain('NCSK')
  })

  it('requires the compiled asset class and its pinned selection together in previews and Factory', () => {
    for (const patch of [{ stockUniverse: undefined }, { symbolUniverse: undefined },
      { symbolUniverse: 'listed_crypto_usdt_perpetuals' }, { symbolUniverse: 'selected_crypto_usdt_perpetuals' },
      { symbols: ['NVDAUSDT'] }, { timeframe: '2h' }]) {
      const profile = { ...record.profile, ...patch }
      expect(isRecord({ ...record, profile, status: 'clarification', receipt: undefined })).toBe(false)
      expect(() => normalizeSnapshot({ campaign_id: 'study', status: 'running', updated_at: at,
        profile: { research_profile: profile }, approved: [] }, {})).toThrow(/stock/)
    }
  })
})

describe('Factory and account views', () => {
  it('distinguishes insufficient coverage from zero approvals and deduplicates successful variants', () => {
    const snapshot = normalizeSnapshot({ campaign_id: 'study', status: 'completed', updated_at: at,
      profile: { research_profile: record.profile, stockCoverage: { ANTUSDT: { status: 'insufficient_sample',
        reason: 'stock_missing_funding', requestedDays: 180, regularStartMs: at - 1, expectedBars: 12,
        validBars: 11, sessions: 2, warmupBars: 4, gapOpenMs: [at] } } },
      approved: [entry, { ...entry, strategy_id: 'T16' }, { ...entry, campaign_id: 'elsewhere', symbol: 'ANTUSDT' },
        { ...entry, strategy_id: 'foreign', stockRoute: { ...route, accountId: 'other' } },
        { ...entry, strategy_id: 'stale', stockRoute: { ...route, revision: 'stale' } }]
        .map(row => ({ ...row, outcome: 'PASS' })) }, {}, at)
    expect(snapshot.stockUniverse?.counts.approved).toBe(1)
    expect(snapshot.approved).toHaveLength(2)
    const html = render(<StockReport universe={snapshot.stockUniverse} preview />)
    for (const fragment of ['Amostra insuficiente · 180 dias solicitados', 'stock_missing_funding',
      '11 / 12 barras · 2 sessões', 'Aquecimento · 4 barras · Lacunas · 1', 'Cobertura pendente']) expect(html).toContain(fragment)
    expect(() => normalizeSnapshot({ campaign_id: 'study', status: 'running', updated_at: at,
      profile: { research_profile: { stockUniverse: { schema: 9 } } }, approved: [] }, {})).toThrow(/stock/)
  })

  it('reveals coverage only after the matching receipt in a recording', () => {
    const factory = { campaign_id: 'study', status: 'running', updated_at: at, approved: [],
      profile: { research_profile: record.profile } }
    const initial = normalizeSnapshot(factory, {}, at)
    const events = archivedEvaluations({ campaign_id: 'study', processed_at: at,
      strategies: [{ ...entry, outcome: 'PASS', stockCoverage: { validBars: 22 } },
        { ...entry, outcome: 'PASS', stockRoute: { ...route, instrument: { ...nvda, listingId: 'wrong' } } }] },
    factory, initial)
    expect(events).toHaveLength(1)
    const recording = { events, initial, workers: 1 }
    expect(replayAt(recording, 0).stockUniverse?.coverage).toEqual({})
    expect(replayAt(recording, 1).stockUniverse?.coverage.NVDAUSDT.validBars).toBe(22)
    expect(replayAt(recording, 1).stockUniverse?.counts.approved).toBe(1)
  })

  it('scopes monitor data to wallet or live account, environment and campaign', () => {
    expect(selectedStockCampaign(portfolio, paper)?.campaignId).toBe('study')
    expect(selectedStockCampaign({ ...portfolio, walletId: 'other' }, paper)).toBeUndefined()
    expect(selectedStockCampaign({ ...portfolio, stockUniverse: undefined }, paper)).toBeUndefined()
    const live = { view: { venue: 'bingx', accountId: 'wallet' }, account: {
      id: 'wallet', venue: 'bingx', campaignId: 'study', environment: 'mainnet' } } as ExecutionFeed
    const feed = { ...portfolio, stockUniverse: { ...universe, mode: 'live' } }
    expect(selectedStockCampaign(portfolio, live)).toBeUndefined()
    expect(selectedStockCampaign(feed, live)?.universe.revision).toBe('selection')
    expect(selectedStockCampaign({ ...feed, campaignId: 'other' }, live)).toBeUndefined()
    expect(selectedStockCampaign({ ...feed, stockUniverse: { ...feed.stockUniverse, environment: 'vst' } }, live)).toBeUndefined()
    const tape = (campaignId: string) => render(<SignalTapeView visible view="detected" pageNumber={1}
      destination={{ venue: 'paper', id: 'wallet', label: 'Paper' }} loading={false} error={null}
      snapshot={{ status: 'ready', campaignId, heartbeatAt: null, events: [], nextCursor: null }}
      stockCampaign={selectedStockCampaign(portfolio, paper)} onView={vi.fn()} onPage={vi.fn()} />)
    expect(tape('study')).toContain('Bybit · Perpétuos de ações')
    expect(tape('other')).not.toContain('Perpétuos de ações')
  })

  it('retains the receipt and pending exit in orders and positions without sending commands', () => {
    const feed = { portfolio, loading: false, error: null }
    const html = render(<FlowPanel tab="Orders" onTabChange={vi.fn()} execution={paper} paper={feed} onSettings={vi.fn()} />)
    expect(html).toContain('simulated-order')
    expect(html).toContain('BingX · NCSKNVDA2USD-USDT · ID 101963')
    const [position] = projectPositions(paper, feed).positions
    expect(position.stockRoute?.instrument.listingId).toBe('2626')
    expect(position.stockExit).toEqual({ pending: true, bars: 8, observed: 8, nextOpenMs: paired.session.nextOpenMs })
  })
})
