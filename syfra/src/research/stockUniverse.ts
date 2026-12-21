import { label, object, type Row } from '../strategies/data/values'
import type { PaperPortfolio } from '../strategies/data/portfolio'
import type { ExecutionFeed } from '../execution/useExecution'

export type StockVenue = 'bybit' | 'bingx'
export type StockFilter = 'all' | 'list' | 'intersection'
export type StockAsset = 'stock_perpetuals' | 'tradfi_perpetuals'
export const stockVenue = { bybit: 'Bybit', bingx: 'BingX' } as const
export const stockMarket = { bybit: 'Bybit Linear', bingx: 'BingX USDT-M' } as const
export const marketTitle = {
  mixed: 'Cripto e perpétuos de ações',
  all: 'Perpétuos TradFi', stock: 'Perpétuos de ações', commodity: 'Perpétuos de commodities',
  index: 'Perpétuos de índices', forex: 'Perpétuos de forex', etf: 'Perpétuos de ETFs',
}
export type MarketClass = keyof typeof marketTitle
export const instrumentClass = {
  stock: 'Ação individual', commodity: 'Commodity', index: 'Índice', forex: 'Forex', etf: 'ETF',
  stock_unclassified: 'Categoria de ações · tipo pendente',
}
type InstrumentClass = keyof typeof instrumentClass

function stockAsset(value: unknown): value is StockAsset {
  return value === 'stock_perpetuals' || value === 'tradfi_perpetuals'
}

export function marketClass(asset: unknown, category: unknown): MarketClass | undefined {
  if (category === 'mixed') return asset === 'stock_perpetuals' ? 'mixed' : undefined
  if (asset === 'stock_perpetuals') return category === undefined || category === 'stock' ? 'stock' : undefined
  if (asset === 'tradfi_perpetuals' && typeof category === 'string' && Object.hasOwn(marketTitle, category))
    return category as MarketClass
}

export const stockFilter = {
  all: 'Todos os elegíveis da fonte',
  list: 'Lista de símbolos',
  intersection: 'Somente a interseção verificada com o destino',
}

const venue = (value: unknown): value is StockVenue => value === 'bybit' || value === 'bingx'
const count = (n: unknown) => typeof n === 'number' && Number.isSafeInteger(n) && n >= 0 ? n : null
const size = (n: unknown) => Array.isArray(n) ? n.length : count(n)
const permission = (n: unknown) => typeof n === 'boolean' ? n : null

// A display projection of the engine's decisions. Never infer a match from either ticker.
function listing(raw: unknown, exchange: StockVenue, asset: StockAsset) {
  const row = object(raw)
  const symbol = label(row.symbol), listingId = label(row.listingId)
  const session = object(row.session)
  // The original individual-share schema predates marketClass. Never infer a
  // broader TradFi category or an API symbol from a name or ticker.
  const category = asset === 'stock_perpetuals' ? marketClass(asset, row.marketClass) : row.marketClass
  if (row.exchange !== exchange || !symbol || !listingId ||
      typeof category !== 'string' || !Object.hasOwn(instrumentClass, category)) return
  return {
    exchange, symbol, listingId, environment: label(row.environment), marketClass: category as InstrumentClass,
    underlyingId: label(row.underlyingId), issuer: label(row.issuer),
    shareClass: label(row.shareClass), referenceMarket: label(row.referenceMarket),
    unitsPerContract: label(row.unitsPerContract), priceFactor: label(row.priceFactor),
    revision: label(row.revision), observedAtMs: count(row.observedAtMs), availableAtMs: count(row.availableAtMs),
    canOpen: permission(row.canOpen), canClose: permission(row.canClose),
    simulated: row.simulated === true, validFromMs: count(row.validFromMs), validUntilMs: count(row.validUntilMs),
    session: {
      state: session.state === 'open' ? 'open' : session.state === 'closed' ? 'closed' : 'unknown',
      nextOpenMs: count(session.nextOpenMs), reason: label(session.reason),
    },
  }
}
export type StockListing = NonNullable<ReturnType<typeof listing>>

export function stockRoute(raw: unknown) {
  const { assetClass, source, destination, revision, instrument, mapping, unmapped, accountId, mode, environment } = object(raw)
  if (!stockAsset(assetClass) || !venue(source) || !venue(destination)) return
  const signal = listing(instrument, source, assetClass)
  const pair = listing(mapping, destination, assetClass)
  if (!signal || (mapping != null && (!pair || !signal.underlyingId ||
      signal.underlyingId !== pair.underlyingId || signal.marketClass !== pair.marketClass || pair.environment !== environment))) return
  return {
    assetClass, source, destination, revision: label(revision),
    instrument: signal, mapping: pair, unmapped: label(unmapped),
    accountId: label(accountId), mode: label(mode), environment: label(environment),
  }
}
export type StockRoute = NonNullable<ReturnType<typeof stockRoute>>

export function stockExit(raw: Row) {
  if (!raw.stockRoute) return
  const timer = object(raw.stockTimer), session = object(raw.stockSession)
  return {
    bars: count(timer.bars), observed: count(timer.observedBars),
    pending: raw.stockExitPending === true, nextOpenMs: count(session.nextOpenMs),
  }
}
export type StockExit = NonNullable<ReturnType<typeof stockExit>>

export function stockCoverage(raw: unknown) {
  const c = object(raw)
  if (!Object.keys(c).length) return
  return {
    status: label(c.status), reason: label(c.reason),
    requestedDays: count(c.requestedDays), regularStartMs: count(c.regularStartMs),
    sessions: size(c.sessions), expectedBars: count(c.expectedBars), validBars: count(c.validBars),
    warmupBars: count(c.warmupBars), gaps: size(c.gapOpenMs) ?? count(c.gaps),
  }
}
export type StockCoverage = NonNullable<ReturnType<typeof stockCoverage>>

function project<T>(value: unknown, read: (raw: unknown, key: string) => T | null | undefined): Record<string, T> {
  return Object.fromEntries(Object.entries(object(value)).flatMap(([key, raw]) => {
    const result = read(raw, key)
    return result == null ? [] : [[key, result]]
  }))
}

export function stockUniverse(raw: unknown) {
  const u = object(raw)
  const { assetClass, source, destination, filter } = u
  const category = marketClass(assetClass, u.marketClass)
  if (u.schema !== 1 || !stockAsset(assetClass) || !category || !venue(source) || !venue(destination) ||
      (u.mode !== 'paper' && u.mode !== 'live') || !label(u.revision) ||
      (filter !== 'all' && filter !== 'list' && filter !== 'intersection')) return
  const counts = object(u.counts)
  const instruments = project(u.instruments, (raw, key) => {
    const item = listing(raw, source, assetClass)
    return item?.symbol === key && (category === 'all' || item.marketClass === (category === 'mixed' ? 'stock' : category))
      ? item : undefined
  })
  const crypto = project(u.crypto, (raw, key) => {
    const row = object(raw)
    const launchTimeMs = count(row.launchTimeMs), revision = label(row.revision)
    if (Object.hasOwn(instruments, key) || !launchTimeMs || !revision ||
        (row.listingId !== null && !count(row.listingId))) return
    return { listingId: count(row.listingId), launchTimeMs, revision }
  })
  const cryptoRevision = label(u.cryptoRevision)
  if (category === 'mixed') {
    if (source !== 'bybit' || destination !== 'bybit' || u.mode !== 'paper' || u.environment !== 'mainnet' ||
        !cryptoRevision || !Object.keys(instruments).length || !Object.keys(crypto).length ||
        Object.keys(crypto).length !== Object.keys(object(u.crypto)).length) return
  } else if (u.crypto !== undefined || u.cryptoRevision !== undefined) return
  const symbols = u.symbols
  if (!Array.isArray(symbols) || !symbols.every((s): s is string => typeof s === 'string' &&
      (Object.hasOwn(instruments, s) || Object.hasOwn(crypto, s))) ||
      new Set(symbols).size !== symbols.length || Object.keys(instruments).length + Object.keys(crypto).length !== symbols.length ||
      Object.keys(object(u.instruments)).length !== Object.keys(instruments).length) return
  const mappings = project(u.mappings, raw => listing(raw, destination, assetClass))
  if (Object.keys(mappings).length !== Object.keys(object(u.mappings)).length ||
      Object.entries(mappings).some(([key, pair]) => !Object.hasOwn(instruments, key) ||
        !pair.underlyingId || pair.underlyingId !== instruments[key].underlyingId ||
        pair.marketClass !== instruments[key].marketClass || pair.environment !== u.environment)) return
  return {
    schema: 1, assetClass, marketClass: category, source, destination, filter: filter as StockFilter,
    revision: label(u.revision), environment: label(u.environment),
    mode: u.mode, accountId: label(u.accountId), asOfMs: count(u.asOfMs),
    sourceRevision: label(u.sourceRevision), replayGap: label(u.replayGap),
    symbols, instruments, mappings, aliases: project(u.aliases, label),
    ...(category === 'mixed' && { crypto, cryptoRevision }),
    classCounts: project(u.classCounts, (raw, key) => Object.hasOwn(instrumentClass, key) ? count(raw) : null),
    unmapped: project(u.unmapped, label), exclusions: project(u.exclusions, label),
    coverage: project(u.coverage, stockCoverage),
    counts: {
      listed: count(counts.listed), classified: count(counts.classified), eligible: count(counts.eligible), mapped: count(counts.mapped),
      approved: count(counts.approved), executable: count(counts.executable),
    },
  }
}
export type StockUniverse = NonNullable<ReturnType<typeof stockUniverse>>

export function routeInUniverse(u: StockUniverse | undefined, symbol: string): StockRoute | undefined {
  if (!u || !Object.hasOwn(u.instruments, symbol)) return
  return {
    assetClass: u.assetClass, source: u.source, destination: u.destination, revision: u.revision,
    mode: u.mode, accountId: u.accountId, environment: u.environment,
    instrument: u.instruments[symbol], mapping: u.mappings[symbol], unmapped: u.unmapped[symbol] ?? null,
  }
}

export function selectedStockCampaign(p: PaperPortfolio | null, execution: ExecutionFeed) {
  if (!p?.campaignId || !p.stockUniverse) return
  const { account, view } = execution
  if (view.venue === 'paper') {
    if (p.stockUniverse.mode !== 'paper' || !p.walletId || execution.status?.paper?.activeWalletId !== p.walletId ||
        p.stockUniverse.accountId !== p.walletId) return
  } else if (p.stockUniverse.mode !== 'live' || !account || account.id !== view.accountId ||
      p.stockUniverse.accountId !== account.id || account.campaignId !== p.campaignId ||
      account.venue !== view.venue || view.venue !== p.stockUniverse.destination ||
      account.environment !== p.stockUniverse.environment) return
  return { campaignId: p.campaignId, universe: p.stockUniverse }
}

export function paperVenue(p?: PaperPortfolio | null): StockVenue {
  const u = p?.stockUniverse
  return u?.mode === 'paper' && p?.walletId && p.walletId === u.accountId ? u.destination : 'bybit'
}

// A compiled campaign owns one resolved list from the selected source.
export function profileStockUniverse(profile: {
  symbolUniverse?: unknown; stockUniverse?: unknown; symbols?: unknown; timeframe?: unknown; venue?: unknown
}) {
  const mixed = profile.symbolUniverse === 'crypto_and_stock_perpetuals'
  if (!stockAsset(profile.symbolUniverse) && !mixed) return profile.stockUniverse === undefined ? undefined : null
  const selection = stockUniverse(profile.stockUniverse)
  return selection && mixed === (selection.marketClass === 'mixed') &&
    (mixed || selection.assetClass === profile.symbolUniverse) && profile.venue === selection.source + '_linear' && profile.symbols === undefined &&
    (profile.timeframe ?? '15m') === '15m' ? selection : null
}

export function factoryUniverse(profile: Row, coverage: unknown) {
  const universe = profileStockUniverse(profile)
  if (universe === null) throw Error('Invalid stock selection')
  if (!universe) return
  universe.coverage = project(coverage, (raw, symbol) =>
    Object.hasOwn(universe.instruments, symbol) ? stockCoverage(raw) : undefined)
  return universe
}

export function matchesFactoryRoute(universe: StockUniverse | undefined, row: Row) {
  if (!universe) return row.stockRoute == null && row.cryptoRevision == null
  const crypto = universe.crypto?.[label(row.symbol) ?? '']
  if (crypto) {
    return row.stockRoute == null && row.stockCoverage == null && row.cryptoRevision === universe.cryptoRevision &&
      Array.isArray(row.listing_version) && row.listing_version.length === 2 &&
      row.listing_version[0] === crypto.listingId && row.listing_version[1] === crypto.launchTimeMs
  }
  if (row.cryptoRevision != null) return false
  const receipt = stockRoute(row.stockRoute)
  const bound = routeInUniverse(universe, label(row.symbol) ?? '')
  return !!receipt && !!bound && receipt.revision === bound.revision && receipt.assetClass === bound.assetClass &&
    receipt.instrument.marketClass === bound.instrument.marketClass &&
    receipt.source === bound.source && receipt.destination === bound.destination &&
    receipt.accountId === bound.accountId && receipt.mode === bound.mode && receipt.environment === bound.environment &&
    receipt.instrument.symbol === bound.instrument.symbol && receipt.instrument.listingId === bound.instrument.listingId &&
    receipt.instrument.revision === bound.instrument.revision && receipt.mapping?.listingId === bound.mapping?.listingId &&
    receipt.mapping?.revision === bound.mapping?.revision && receipt.mapping?.symbol === bound.mapping?.symbol
}
