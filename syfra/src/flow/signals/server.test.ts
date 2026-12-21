import { execFile } from 'node:child_process'
import { mkdir, mkdtemp, rename, rm, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { promisify } from 'node:util'
import { afterEach, beforeEach, expect, it } from 'vitest'
import { readSignalDetail, signalDetailQuery, signalListQuery, signalTapeReader } from './server'

let root: string
const at = 1_800_000_000_000
const stamp = new Date(at).toISOString()
const campaign = 'campaign-a'
const symbol = 'BTCUSDT'
const price = '0.0000000123456789'

beforeEach(async () => {
  const base = resolve('node_modules/.cache')
  await mkdir(base, { recursive: true })
  root = await mkdtemp(resolve(base, 'signal-tape-'))
  await mkdir(resolve(root, 'monitor'))
})
afterEach(() => rm(root, { recursive: true, force: true }))

function monitor(id: string) {
  return writeFile(resolve(root, 'monitor/status.json'), JSON.stringify({ campaign_id: id, heartbeat_at: stamp }))
}

function row(key: string, side: 'long' | 'short' | null, detectedAt = at + 1000, id = campaign) {
  return [
    id, symbol, at, key,
    JSON.stringify({
      side, bybit_reference_price: price,
      receipts: { long: { outcome: 'PASS', available_at: detectedAt }, short: { outcome: 'FAIL' } },
    }),
    JSON.stringify([{ strategy_id: 'btc16' }, { strategy_id: 'btc8' }, { strategy_id: 'btc8' }]),
  ]
}

async function insert(rows: ReturnType<typeof row>[]) {
  const fixture = resolve(root, 'decisions.json')
  await writeFile(fixture, JSON.stringify(rows))
  await promisify(execFile)('python3', ['-c', `
import sqlite3, sys, json
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("""CREATE TABLE IF NOT EXISTS decisions(
        campaign,symbol,bar_end,entry_key,original,variants,PRIMARY KEY(campaign,symbol,bar_end,entry_key))""")
    with open(sys.argv[2]) as file:
        db.executemany("INSERT INTO decisions VALUES(?,?,?,?,?,?)", json.load(file))
`, resolve(root, 'monitor/signals.sqlite3'), fixture], { timeout: 5000 })
}

it('projects the selected PASS once across variants and recovers from missing and replaced ledgers', async () => {
  const read = signalTapeReader(root)
  expect((await read()).status).toBe('waiting')
  await monitor(campaign)
  expect(await read()).toMatchObject({ status: 'unavailable', campaignId: campaign, events: [] })
  const malformed = row('missing-variant-names', 'long')
  malformed[5] = 'malformed'
  await insert([
    row('good', 'long', at + 2000), row('wrong-direction', 'short'), row('ambiguous', null),
    malformed, row('other-campaign', 'long', at + 9000, 'campaign-b'),
  ])
  const first = await read()
  expect(first).toMatchObject({ status: 'ready', campaignId: campaign, heartbeatAt: stamp })
  expect(first.events).toHaveLength(2)
  expect(first.events[0]).toMatchObject({
    symbol, side: 'long', barEnd: at, detectedAt: at + 2000,
    strategies: ['btc16', 'btc8'], referencePrice: price,
  })
  expect(first.events[1].strategies).toEqual([])
  expect((await read()).events).toEqual(first.events)
  await rename(resolve(root, 'monitor/signals.sqlite3'), resolve(root, 'old-ledger'))
  await insert([row('replacement', 'long')])
  const replacement = await read()
  expect(replacement.events).toHaveLength(1)
  expect(first.events.map((event) => event.id)).not.toContain(replacement.events[0].id)
})

it('finds a sparse historical PASS, preserves live arrivals during backfill and resets at campaign change', async () => {
  const read = signalTapeReader(root)
  await monitor(campaign)
  await insert([row('older', 'long'), ...Array.from({ length: 525 }, (_, i) => row(String(i), null))])
  expect(await read()).toMatchObject({ status: 'waiting', events: [] })
  await insert([row('newer', 'long', at + 3000)])
  const second = await read()
  expect(second.events.map((event) => event.detectedAt)).toEqual([at + 3000, at + 1000])
  await monitor('campaign-b')
  expect(await read()).toEqual({
    status: 'ready', campaignId: 'campaign-b', heartbeatAt: stamp, events: [], nextCursor: null,
  })
  await insert([row('new-campaign-entry', 'long', at + 4000, 'campaign-b')])
  expect((await read()).events.map((event) => event.detectedAt)).toEqual([at + 4000])
})

it('keeps list cursors independent and stable across equal timestamps and new signals', async () => {
  const read = signalTapeReader(root)
  await monitor(campaign)
  // Equal closes and equal detection times require a stable second key.
  await insert(Array.from({ length: 112 }, (_, i) => row(String(i), i % 20 ? 'long' : null)))
  const detected = await read({ view: 'detected' })
  const evaluated = await read({ view: 'evaluations' })
  expect(detected.events).toHaveLength(100)
  expect(detected.events.every((e) => e.side === 'long')).toBe(true)
  expect(evaluated.events.some((e) => !e.side)).toBe(true)
  const nextPage = (view: 'detected' | 'evaluations', cursor: string | null) =>
    signalListQuery(new URLSearchParams({ view, cursor: cursor!, campaign }))!
  const olderSignals = nextPage('detected', detected.nextCursor)
  const olderEvaluations = nextPage('evaluations', evaluated.nextCursor)
  expect(nextPage('detected', evaluated.nextCursor)).toBeNull()
  await insert([row('fresh', 'long', at + 5000)])
  // A late publication belongs to the refreshed head, not the already-open archive.
  await insert([row('backdated', 'long', at + 800)])
  const older = await read(olderSignals)
  expect(older.events).toHaveLength(6)
  expect(new Set([...detected.events, ...older.events].map((e) => e.id)).size).toBe(106)
  expect((await read(olderEvaluations)).events).toHaveLength(12)
  expect(await read(olderSignals)).toEqual(older)
  await monitor('campaign-b')
  expect(await read(olderEvaluations)).toMatchObject({ campaignId: 'campaign-b', events: [] })
})

it.each(['replaced', 'shortened'])('expires both archive cursors when the same campaign ledger is %s', async (change) => {
  await monitor(campaign)
  await insert(Array.from({ length: 105 }, (_, i) => row(String(i), 'long')))
  const read = signalTapeReader(root)
  const views = ['detected', 'evaluations'] as const
  const cursors = await Promise.all(views.map(async (view) => {
    const head = await read({ view })
    const cursor = signalListQuery(new URLSearchParams({ view, cursor: head.nextCursor!, campaign }))!
    expect((await read(cursor)).events).toHaveLength(5)
    return cursor
  }))
  const path = resolve(root, 'monitor/signals.sqlite3')
  if (change === 'replaced') {
    await rename(path, resolve(root, 'old-ledger'))
    await insert(Array.from({ length: 110 }, (_, i) => row('replacement-' + i, 'long')))
  } else {
    await promisify(execFile)('python3', ['-c', `
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("DELETE FROM decisions WHERE rowid>2")
`, path])
  }
  for (const cursor of cursors) {
    expect(await read(cursor)).toMatchObject({ status: 'ready', campaignId: campaign,
      cursorExpired: true, events: [], nextCursor: null })
    const refreshed = await read({ view: cursor.view })
    expect(refreshed.cursorExpired).toBeUndefined()
    expect(refreshed.events).toHaveLength(change === 'replaced' ? 100 : 2)
  }
})

it('projects the two evaluated sides and checks the original receipt against the exact row on detail reads', async () => {
  await monitor(campaign)
  const decision = row('wick-rule', null)
  decision[4] = JSON.stringify({
    side: null,
    paperEntries: false,
    entry_receipt_id: 'full-entry-receipt',
    receipts: {
      long: { id: 'long-receipt', outcome: 'FAIL', reasons: ['no_ranked_wick_rejection'],
        valid_until: at + 2000, features: { evaluated_ms: at + 500, zone_source: 'pivot_proxy' } },
      short: { id: 'short-receipt', outcome: 'UNAVAILABLE', reasons: ['secret-from-collector'] },
    },
  })
  decision[5] = JSON.stringify(['v1', 'v2'].map((strategy_id) => ({ strategy_id, rule_version: 'wick' })))
  await insert([decision])
  const read = signalTapeReader(root)
  expect((await read()).events).toEqual([])
  const evaluated = await read({ view: 'evaluations' })
  expect(evaluated.events).toHaveLength(1)
  const [event] = evaluated.events
  expect(event).toMatchObject({
    entryReceiptId: 'full-entry-receipt', entryRule: 'wick', strategies: ['v1', 'v2'],
    paperEntries: false,
    entryKey: 'wick-rule', side: null, detectedAt: null,
    long: { outcome: 'FAIL', reasons: ['no ranked wick rejection'], zoneSource: 'pivot_proxy',
      evaluatedAt: at + 500, validUntil: at + 2000, receiptId: 'long-receipt' },
    short: { outcome: 'UNAVAILABLE', reasons: ['unrecognized signal reason'], evaluatedAt: null },
  })
  expect(event.id).not.toBe(event.entryReceiptId)
  const params = new URLSearchParams({ id: event.id, campaign, symbol, barEnd: String(at),
    entryKey: event.entryKey, receipt: event.entryReceiptId!, venue: 'paper', account: 'default' })
  const query = signalDetailQuery(params)!
  const live = resolve(root, 'overridden-live-dir')
  expect(await readSignalDetail(root, live, query)).toEqual({ status: 200, body: {
    id: event.id, campaignId: campaign, entryReceiptId: event.entryReceiptId, outcomes: [],
  } })
  expect((await readSignalDetail(root, live, { ...query, receipt: 'wrong-entry-receipt' })).status).toBe(404)
  expect((await readSignalDetail(root, live, { ...query, entryKey: 'another-rule' })).status).toBe(404)
  params.set('account', '../unrelated')
  expect(signalDetailQuery(params)).toBeNull()
})

it('rereads the selected executor directory when a fill arrives after the receipt is opened', async () => {
  await monitor(campaign)
  const raw = row('rule', 'long')
  raw[4] = JSON.stringify({ side: 'long', entry_receipt_id: 'entry',
    receipts: { long: { id: 'long', outcome: 'PASS', available_at: at + 1000 } } })
  await insert([raw])
  const live = resolve(root, 'custom-executor')
  const envelope = { campaign_id: campaign, signal_symbol: symbol, bar_end_ms: at, entry_key: 'rule',
    side: 'long', entry_receipt_id: 'entry', side_receipt_id: 'long' }
  await promisify(execFile)('python3', ['-B', '-c', `
import json, sqlite3, sys
from execution.store import open_ledger
monitor, live, payload = sys.argv[1:]
event = json.loads(payload)
with sqlite3.connect(monitor) as signals:
    signals.execute("CREATE TABLE live_signal_events(seq INTEGER PRIMARY KEY,payload TEXT)")
    signals.execute("INSERT INTO live_signal_events VALUES(1,?)", (payload,))
with open_ledger(live) as db:
    for account in ("first", "second"):
        db.execute("INSERT INTO accounts(id,venue,env,alias) VALUES(?,'bingx','vst',?)", (account, account))
    db.execute("INSERT INTO decisions VALUES('first',1,?,?,'entry','btc16','entry dispatched')",
               (event["bar_end_ms"], event["signal_symbol"]))
    db.execute("""INSERT INTO orders(client_id,account,signal_symbol,symbol,campaign,receipt,strategy,
        bar,due,purpose,side,qty,reserved,mapping,created,status,venue_id)
        VALUES('client','first',?,'BTC-USDT',?,'entry','btc16',?,?,'entry','buy','2','50','map',?,'open','ord')""",
        (event["signal_symbol"], event["campaign_id"], event["bar_end_ms"], event["bar_end_ms"] + 15000, event["bar_end_ms"]))
`, resolve(root, 'monitor/signals.sqlite3'), live, JSON.stringify(envelope)])
  const [event] = (await signalTapeReader(root, live)()).events
  const request = signalDetailQuery(new URLSearchParams({ venue: 'bingx', account: 'first',
    id: event.id, campaign, symbol, barEnd: String(at), entryKey: 'rule', receipt: 'entry' }))!
  expect(await readSignalDetail(root, live, request)).toMatchObject({ status: 200, body: {
    id: event.id, outcomes: [{ status: 'pending' }],
  } })
  await promisify(execFile)('python3', ['-B', '-c', `
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("INSERT INTO fills VALUES('first','BTC-USDT','fill','ord',?,?)", (int(sys.argv[2]),sys.argv[3]))
`, resolve(live, 'execution.sqlite3'), String(at + 2000), JSON.stringify({ side: 'buy', qty: '0.25' })])
  expect(await readSignalDetail(root, live, request)).toMatchObject({ status: 200, body: {
    id: event.id, outcomes: [{ status: 'partial', quantity: '0.25', at: at + 2000 }],
  } })
  expect(await readSignalDetail(root, live, { ...request, account: 'second' })).toMatchObject({ status: 200,
    body: { id: event.id, outcomes: [{ status: 'no_record' }] },
  })
})
