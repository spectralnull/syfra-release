import { execFile } from 'node:child_process'
import { resolve } from 'node:path'
import type { SignalDetail, SignalEvent, SignalListView, SignalTapeSnapshot } from './types'

const pageSize = 100
interface Boundary {
  generation: string
  stamp: number
  ordinal: number
  highWater: number
}

interface ListRequest {
  view: SignalListView
  before?: Boundary
}

interface ReceiptRequest {
  view: 'detail'
  id: string
  campaign: string
  symbol: string
  barEnd: number
  entryKey: string
  receipt?: string
  venue: 'paper' | 'bybit' | 'bingx'
  account: string
}

function allowed(params: URLSearchParams, fields: string[]) {
  return [...params.keys()].every((key) => fields.includes(key) && params.getAll(key).length === 1)
}

function textField(value: string | null, limit: number): value is string {
  return value !== null && value.length > 0 && value.length <= limit && !/[\u0000-\u001f\u007f]/u.test(value)
}

export function signalListQuery(params: URLSearchParams): ListRequest | null {
  if (!allowed(params, ['view', 'cursor', 'campaign'])) return null
  const view = params.get('view') ?? 'detected'
  if (view !== 'detected' && view !== 'evaluations') return null
  if (params.has('campaign') && !textField(params.get('campaign'), 256)) return null
  const cursor = params.get('cursor')
  if (cursor === null) return { view }
  if (!/^[a-zA-Z0-9_-]{1,256}$/.test(cursor)) return null
  try {
    const token: unknown = JSON.parse(Buffer.from(cursor, 'base64url').toString('utf8'))
    if (!Array.isArray(token) || token.length !== 5) return null
    const [kind, generation, stamp, ordinal, highWater] = token
    if (kind !== view || typeof generation !== 'string' || !/^[a-f0-9]{64}$/.test(generation)
        || !Number.isSafeInteger(stamp) || stamp <= 0 || !Number.isSafeInteger(ordinal) || ordinal <= 0
        || !Number.isSafeInteger(highWater) || highWater < ordinal) return null
    return { view, before: { generation, stamp, ordinal, highWater } }
  } catch {
    return null
  }
}

export function signalDetailQuery(params: URLSearchParams): ReceiptRequest | null {
  if (!allowed(params, ['id', 'campaign', 'symbol', 'barEnd', 'entryKey', 'receipt', 'venue', 'account'])) return null
  const id = params.get('id'), campaign = params.get('campaign'), symbol = params.get('symbol')
  const entryKey = params.get('entryKey'), receipt = params.get('receipt'), venue = params.get('venue')
  const account = params.get('account'), end = params.get('barEnd') ?? ''
  const barEnd = Number(end)
  if (!id || !/^[a-f0-9]{64}$/.test(id) || !textField(campaign, 256) || !textField(symbol, 64)
      || !textField(entryKey, 256) || (receipt !== null && !textField(receipt, 256))
      || !/^\d+$/.test(end) || !Number.isSafeInteger(barEnd) || barEnd <= 0 || barEnd > 8.64e15
      || (venue !== 'paper' && venue !== 'bybit' && venue !== 'bingx')
      || !account || !(venue === 'paper' ? /^[a-z0-9][a-z0-9_-]{0,39}$/ : /^[A-Za-z0-9_-]{1,64}$/).test(account))
    return null
  return { view: 'detail', id, campaign, symbol, barEnd, entryKey, ...(receipt && { receipt }), venue, account }
}

function fromLedger<T>(root: string, liveDir: string, query: object): Promise<T> {
  return new Promise((done, reject) => {
    const child = execFile(
      'python3', ['-B', '-m', 'execution.signal_tape', root, liveDir],
      { timeout: 8000, maxBuffer: 4 * 1024 * 1024, encoding: 'utf8' },
      (error, output) => {
        if (error) return reject(error)
        try {
          done(JSON.parse(output))
        } catch (reason) {
          reject(reason)
        }
      },
    )
    child.stdin?.on('error', () => {})
    child.stdin?.end(JSON.stringify(query))
  })
}

type StoredEvent = SignalEvent & { ordinal: number }
interface Page extends Omit<SignalTapeSnapshot, 'events' | 'nextCursor'> {
  generation?: string
  highWater?: number
  checkpoint?: unknown
  events: StoredEvent[]
  reset?: boolean
  incremental?: boolean
  unchanged?: boolean
}

interface Cache {
  events: StoredEvent[]
  checkpoint?: unknown
  pending?: Promise<SignalTapeSnapshot>
}

export function signalTapeReader(root: string, liveDir = resolve(root, 'live')) {
  // Each view and historical boundary has its own checkpoint. Keep the two heads
  // and a bounded number of archive pages across local clients.
  const heads: Record<SignalListView, Cache> = { detected: { events: [] }, evaluations: { events: [] } }
  const archive = new Map<string, Cache>()
  async function read(query: ListRequest, cache: Cache): Promise<SignalTapeSnapshot> {
    let page: Page
    try {
      page = await fromLedger<Page>(root, liveDir, { ...query, checkpoint: cache.checkpoint })
    } catch {
      page = { status: 'unavailable', campaignId: null, heartbeatAt: null, events: [] }
    }
    const { campaignId, heartbeatAt, status } = page
    if (status === 'unavailable') return { status, campaignId, heartbeatAt, events: [], nextCursor: null }
    if (page.cursorExpired) {
      cache.events = []
      cache.checkpoint = undefined
      return { status, campaignId, heartbeatAt, events: [], nextCursor: null, cursorExpired: true }
    }
    const sortStamp = (e: StoredEvent) => query.view === 'detected' ? e.detectedAt ?? e.barEnd : e.barEnd
    if (!page.unchanged) {
      const prior = page.incremental && !page.reset ? cache.events : []
      const merged = new Map(prior.map((e) => [e.id, e]))
      for (const event of page.events) merged.set(event.id, event)
      cache.events = [...merged.values()].sort((a, b) => sortStamp(b) - sortStamp(a) || b.ordinal - a.ordinal)
        .slice(0, pageSize + 1)
    }
    cache.checkpoint = page.checkpoint
    const rows = cache.events.slice(0, pageSize)
    const last = rows.at(-1)
    const nextCursor = last && cache.events.length > pageSize
      ? Buffer.from(JSON.stringify([query.view, page.generation, sortStamp(last), last.ordinal, page.highWater])).toString('base64url')
      : null
    return { campaignId, heartbeatAt, status: rows.length ? 'ready' : status,
      events: rows.map(({ ordinal: _ordinal, ...row }) => row), nextCursor }
  }
  return (query: ListRequest = { view: 'detected' }) => {
    let cache = heads[query.view]
    if (query.before) {
      const key = JSON.stringify(query)
      cache = archive.get(key) ?? { events: [] }
      archive.delete(key)
      archive.set(key, cache)
      if (archive.size > 12) archive.delete(archive.keys().next().value!)
    }
    cache.pending ??= read(query, cache).finally(() => { cache.pending = undefined })
    return cache.pending
  }
}

export async function readSignalDetail(root: string, liveDir: string, query: ReceiptRequest) {
  try {
    const result = await fromLedger<SignalDetail | { status: string }>(root, liveDir, query)
    if (!('status' in result)) return { status: 200, body: result }
    if (result.status === 'missing') return { status: 404, body: { error: 'Evaluation no longer available.' } }
  } catch {
    // The detail is read live; never reuse another account's outcome.
  }
  return { status: 503, body: { error: 'Could not read the evaluation detail.' } }
}
