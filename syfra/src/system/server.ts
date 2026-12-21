import { execFile } from 'node:child_process'
import { createHash } from 'node:crypto'
import { readFile, stat } from 'node:fs/promises'
import { resolve } from 'node:path'
import { normalizeSnapshot } from '../strategies/data/normalize'
import { matchesFactoryRoute } from '../research/stockUniverse'
import { label, metric, object, rows } from '../strategies/data/values'
import { day, frames, strategyKey, type Book, type Fill, type Reference } from './model'

function run(root: string, live: string, q: object, signal: AbortSignal, omexUrl?: string) {
  return new Promise<string>((done, reject) => {
    const child = execFile(
      'python3',
      ['-B', '-m', 'execution.system_view', root, live],
      { env: { ...process.env, SYFRA_OMEX_URL: omexUrl ?? '' }, timeout: 15000, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024, signal },
      (error, data) => (error ? reject(error) : done(data)),
    )
    child.stdin?.on('error', () => {})
    child.stdin?.end(JSON.stringify(q))
  })
}

export function references(raw: unknown, target?: { scope: string; wallet: string }): Reference[] {
  const f = object(raw),
    profile = object(f.profile)
  const snapshot = normalizeSnapshot(f, null)
  const stocks = snapshot.stockUniverse
  if (profile.venue && profile.venue !== (stocks?.source === 'bingx' ? 'BingX Linear' : 'Bybit Linear')) return []
  if (stocks && target && (target.scope !== 'paper' || stocks.mode !== 'paper' ||
      stocks.accountId !== target.wallet)) return []
  const cross = stocks && (stocks.source !== stocks.destination || stocks.environment !== 'mainnet')
  const variants = new Map(
    rows(f.approved)
      .filter((r) => r.campaign_id === snapshot.campaignId && r.outcome === 'PASS' && matchesFactoryRoute(stocks, r))
      .map((r) => [r.strategy_id, r]),
  )
  return snapshot.approved.map((s) => {
    const r = variants.get(s.id)!
    const capital = snapshot.backtest?.initialCapital ?? null
    const final = metric(r.final_equity)
    return {
      campaign: snapshot.campaignId,
      ...(stocks && { source: stocks.source }),
      strategy: s.id,
      symbol: s.symbol,
      version: label(r.rule_version) ?? label(profile.rule_version),
      minutes: metric(r.sweep_minutes ?? profile.sweep_minutes),
      ...(cross && { metadataOnly: true }),
      pf: cross ? null : s.profitFactor,
      dd: cross ? null : s.drawdownPct,
      trades: cross ? null : s.trades,
      capital: cross ? null : capital,
      result: !cross && capital != null && final != null ? final - capital : null,
      start: !cross && snapshot.backtest?.oosStart ? Date.parse(snapshot.backtest.oosStart) : null,
      end: !cross && snapshot.backtest?.oosEndExclusive ? Date.parse(snapshot.backtest.oosEndExclusive) : null,
    }
  })
}

export function systemReader(root: string, live: string, scope: string, omexUrl?: string) {
  // The router already owns the venue, environment and account. Only cache
  // completed candles, never a mutable last bar or a failed response.
  const markets = new Map<string, { expires: number; body: unknown }>()
  const archives = new Map<string, { stamp: number; refs: Reference[] }>()
  const eventIndex = new Map<string, Map<string, Fill[]>>()
  let retained = 0
  async function factory(path: string, wallet: string) {
    try {
      const stamp = (await stat(path)).mtimeMs
      const key = JSON.stringify([path, wallet])
      const cached = archives.get(key)
      if (cached?.stamp === stamp) return cached.refs
      const refs = references(JSON.parse(await readFile(path, 'utf8')), { scope, wallet })
      archives.set(key, { stamp, refs })
      if (archives.size > 20) archives.delete(archives.keys().next().value!)
      return refs
    } catch {
      return []
    }
  }
  return async (p: URLSearchParams, signal: AbortSignal) => {
    const view = p.get('view'),
      wallet = p.get('wallet') ?? '',
      symbol = p.get('symbol') ?? ''
    const at = Number(p.get('at')),
      since = Number(p.get('since')),
      end = Number(p.get('end'))
    const today = Number(p.get('today')),
      minutes = Number(p.get('minutes'))
    const version = p.get('version') ?? '',
      replay = p.get('replay') === '1'
    const invalid = { status: 400, body: { error: 'Invalid System query.' } }
    const source = p.get('source'), stockRevision = p.get('stockRevision')
    if ((source !== null || stockRevision !== null) && (scope !== 'paper' ||
        (view !== 'bars' && view !== 'quotes' && view !== 'oi') ||
        (source !== 'bingx' && source !== 'bybit') || !/^[a-f0-9]{64}$/.test(stockRevision ?? ''))) return invalid
    if (scope === 'paper' ? !/^[a-z0-9][a-z0-9_-]{0,39}$/.test(wallet) : wallet || replay) return invalid
    if (
      ![at, since, end, today].every((n) => Number.isSafeInteger(n) && n >= 0 && n < 8.64e15) ||
      !at ||
      since > at ||
      (view !== 'book' &&
        view !== 'health' &&
        view !== 'quotes' &&
        !/^[A-Z0-9][A-Z0-9-]{0,51}USDT$/.test(symbol))
    )
      return invalid
    if (view === 'events') {
      const index = eventIndex.get(wallet + '/' + version)
      if (!index) return { status: 409, body: { error: 'Refresh the ledger.' } }
      const events = index.get(symbol) ?? []
      const offset = Number(p.get('offset'))
      if (!Number.isSafeInteger(offset) || offset < 0 || offset > events.length || end <= since)
        return invalid
      let lo = 0,
        hi = events.length
      while (lo < hi) {
        const mid = (lo + hi) >>> 1
        if (events[mid].time < since) lo = mid + 1
        else hi = mid
      }
      const page = events.slice(lo + offset, lo + offset + 512).filter((e) => e.time < end)
      return {
        status: 200,
        body: { events: page, more: (events[lo + offset + 512]?.time ?? Infinity) < end },
      }
    }
    if (view === 'bars') {
      if (!Object.hasOwn(frames, minutes) || end <= since || end - since > minutes * 60_000 * 1000)
        return invalid
    } else if (view === 'book') {
      if (today > at || at - today > day * 2) return invalid
    } else if (
      view !== 'health' &&
      ((view !== 'quotes' && !(view === 'oi' && (scope.startsWith('bingx/') || source === 'bingx'))) || replay)
    )
      return invalid
    const marketKey = JSON.stringify([
      wallet,
      source,
      stockRevision,
      view,
      symbol,
      minutes,
      since,
      end,
      replay ? at : Math.floor(at / (minutes * 60000 || day)),
    ])
    const cached = markets.get(marketKey)
    if (view !== 'book' && cached && Date.now() < cached.expires) return { status: 200, body: cached.body }
    try {
      const output = await run(
        root,
        live,
        { scope, view, at, since, today, end, symbol, minutes, wallet, replay,
          ...(stockRevision && { stockRevision, source }) },
        signal, omexUrl,
      )
      if (view === 'health') return { status: 200, body: JSON.parse(output) }
      if (view !== 'book') {
        const body = JSON.parse(output)
        if (body != null && !body.issue && !signal.aborted) {
          markets.set(marketKey, { body, expires: Date.now() + (view === 'bars' ? 300000 : 30000) })
          if (markets.size > 192) markets.delete(markets.keys().next().value!)
        }
        return { status: 200, body }
      }
      const { events, ...book } = JSON.parse(output) as Book & { events: Fill[] }
      const hash = createHash('sha256')
        .update(scope)
        .update(wallet)
        .update(JSON.stringify(events))
        .digest('hex')
      const key = wallet + '/' + hash
      if (!eventIndex.has(key)) {
        const index = new Map<string, Fill[]>()
        for (const event of events) {
          if (!index.has(event.symbol)) index.set(event.symbol, [])
          index.get(event.symbol)!.push(event)
        }
        eventIndex.set(key, index)
        retained += events.length
        while (eventIndex.size > 1 && (eventIndex.size > 3 || retained > 100_000)) {
          const [oldest, entries] = eventIndex.entries().next().value!
          for (const group of entries.values()) retained -= group.length
          eventIndex.delete(oldest)
        }
      }
      const current = await factory(resolve(root, 'factory.json'), wallet)
      // TradFi references above are scoped to the original Paper wallet. Legacy
      // crypto performance still belongs to Bybit Linear on mainnet.
      const compatible = scope === 'paper' || scope.startsWith('bybit/mainnet/')
      const refs = new Map((compatible ? current : []).map((r) => [strategyKey(r), r]))
      const campaigns = new Map<string, Map<string, Reference>>()
      for (const trade of book.trades) {
        const { campaign, strategy, symbol, signalSymbol } = trade
        if (
          !campaign ||
          !strategy ||
          refs.has(strategyKey(trade)) ||
          !/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,200}$/.test(campaign)
        )
          continue
        if (!campaigns.has(campaign)) {
          const archive =
            campaign === current[0]?.campaign
              ? current
              : await factory(resolve(root, 'campaigns', campaign, 'factory.json'), wallet)
          campaigns.set(
            campaign,
            new Map(archive.filter((r) => r.campaign === campaign).map((r) => [strategyKey(r), r])),
          )
        }
        const match = campaigns.get(campaign)?.get(strategyKey({ ...trade, symbol: signalSymbol ?? symbol }))
        if (!match) continue
        // Use only the rule identity and native interval of the linked signal
        // for cross-venue execution. Performance belongs to the tested market.
        refs.set(
          strategyKey(trade),
          compatible && match.symbol === symbol
            ? match
            : {
                campaign,
                strategy,
                symbol,
                ...(match.source && { source: match.source }),
                minutes: match.minutes,
                version: match.version,
                metadataOnly: true,
                pf: null,
                dd: null,
                start: null,
                end: null,
                trades: null,
                capital: null,
                result: null,
              },
        )
      }
      if (book.health && book.health.risk.campaign !== current[0]?.campaign && current.length) {
        delete book.health
        delete book.context
      }
      for (const member of book.health?.items ?? []) {
        const link = {
          campaign: book.health!.risk.campaign,
          strategy: member.strategy,
          symbol: member.symbol,
        }
        if (!refs.has(strategyKey(link)))
          refs.set(strategyKey(link), {
            ...link,
            metadataOnly: true,
            version: member.ref.version,
            minutes: member.ref.minutes,
            pf: null,
            dd: null,
            start: null,
            end: null,
            trades: null,
            capital: null,
            result: null,
          })
      }
      const references = [...refs.values()]
      const tradesId = createHash('sha256')
        .update(JSON.stringify(book.trades))
        .update(JSON.stringify(references))
        .digest('hex')
      const digest = createHash('sha256').update(output).update(tradesId).digest('hex')
      return {
        status: 200,
        body:
          p.get('digest') === digest
            ? { unchanged: true }
            : {
                ...book,
                version: hash,
                refs: references,
                digest,
                tradesId,
                ...(p.get('tradesId') === tradesId ? { trades: undefined, refs: undefined } : {}),
              },
      }
    } catch {
      return { status: 503, body: { error: 'System source unavailable.' } }
    }
  }
}


// One bounded public refresh for all campaign roots, independent of the active workspace.
export function startContext(root: string, url: string | undefined, blocked: () => Promise<boolean>) {
  const controller = new AbortController()
  let timer: ReturnType<typeof setTimeout>
  async function tick() {
    if (controller.signal.aborted || !url) return
    if (!(await blocked()) && !controller.signal.aborted) {
      await new Promise<void>((done) => {
        execFile('python3', ['-B', '-m', 'execution.system_context', root], {
          env: { PATH: process.env.PATH, SYFRA_OMEX_URL: url },
          timeout: 35000, signal: controller.signal, maxBuffer: 8192,
        }, () => done())
      })
    }
    if (!controller.signal.aborted) timer = setTimeout(tick, 15000)
  }
  void tick()
  return () => {
    controller.abort()
    clearTimeout(timer)
  }
}
