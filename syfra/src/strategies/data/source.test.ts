import { afterEach, describe, expect, it } from 'vitest'
import { mkdtemp, mkdir, rm, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { IncomingMessage, ServerResponse } from 'node:http'
import { normalizeSnapshot } from './normalize'
import { replayAt } from './replay'
import { readRecording, strategyBridge, strategyMiddleware } from './bridge'

const id = 'sample-campaign'
const at = '2025-05-24T12:00:00Z'
const pass = {
  symbol: 'SOLUSDT',
  campaign_id: id,
  strategy_id: 'SOLUSDT:wick_sweep_t8',
  hold_bars: 8,
  outcome: 'PASS',
  profit_factor: '1.38',
  max_drawdown_pct: '3.5',
  trades: 16,
  zone_source: 'pivot_proxy',
}
const rejected = { ...pass, strategy_id: 'SOLUSDT:wick_sweep_t16', hold_bars: 16, outcome: 'FAIL' }
const factory = {
  campaign_id: id,
  status: 'running',
  started_at: at,
  updated_at: at,
  completed: 1,
  universe_total: 2,
  candidates_tested: 2,
  active_symbols: ['ETHUSDT'],
  approved: [pass, rejected, { ...pass, campaign_id: 'previous' }],
  profile: {
    rule_version: 'zustmme.bybit.pivot_sweep.v5',
    holdings_bars: [8, 16],
    sweep_minutes: 15,
    profit_factor_strictly_above: 1.2,
    max_drawdown_pct: 20,
    oos_days: 30,
  },
}
const dirs: string[] = []
it('keeps SMA candidates and reports insufficient history apart from an evaluated contract', () => {
  const preset = 'sma_crossover_long_rsima@1.0.0'
  const report = normalizeSnapshot({ ...factory, approved: [], profile: { ...factory.profile, research_profile: { preset } },
    contract_results: [
      { symbol: 'SOLUSDT', status: 'unavailable', reason: 'incomplete_contiguous_2h_history' },
      { symbol: 'ETHUSDT', outcome: 'PASS', trades: 2, profit_factor: '3.1',
        history_coverage: { warmup_bars: 1000, required_warmup_bars: 1000, evaluated_bars: 360, expected_bars: 360 },
        funding_coverage: { expected_events: 90, observed_events: 89, missing_during_exposure: 0 } },
    ] }, {}, Date.parse(at))
  expect(report.testing.map(item => item.id)).toEqual(['ETHUSDT:' + preset])
  expect(report.contractResults?.[0]).toMatchObject({ outcome: 'unavailable', trades: null })
  expect(report.contractResults?.[1]).toMatchObject({ profitFactor: 3.1, warmup: 1000, fundingObserved: 89 })
})
afterEach(async () => {
  await Promise.all(dirs.splice(0).map((dir) => rm(dir, { recursive: true, force: true })))
})

async function makeState() {
  const base = resolve('node_modules/.cache')
  await mkdir(base, { recursive: true })
  const root = await mkdtemp(resolve(base, 'syfra-source-'))
  dirs.push(root)
  const results = resolve(root, 'campaigns', id, 'results')
  await mkdir(results, { recursive: true })
  await writeFile(resolve(root, 'factory.json'), JSON.stringify(factory))
  await writeFile(
    resolve(results, 'SOLUSDT.json'),
    JSON.stringify({
      campaign_id: id,
      processed_at: at,
      strategies: [rejected, pass, { ...pass, strategy_id: 'unpublished' }],
    }),
  )
  return root
}

async function request(
  middleware: ReturnType<typeof strategyMiddleware>,
  url: string,
  method = 'GET',
  scope?: string,
) {
  let body = ''
  const headers = new Map<string, string>()
  const response = {
    statusCode: 0,
    setHeader: (k: string, v: string) => headers.set(k, v),
    end: (s: string) => {
      body = s
    },
  }
  await middleware(
    {
      url,
      method,
      headers: { host: '127.0.0.1:5173', ...(scope && { 'x-syfra-campaign-scope': scope }) },
      socket: { remoteAddress: '127.0.0.1' },
    } as IncomingMessage,
    response as unknown as ServerResponse,
    () => {},
  )
  return { status: response.statusCode, value: body ? JSON.parse(body) : null, headers }
}

describe('ALGOMAKERS strategy feed', () => {
  it('publishes only explicit same-campaign approvals and exposes predeclared variants with no metrics in flight', () => {
    const snapshot = normalizeSnapshot(factory, {}, Date.parse(at))
    expect(snapshot).toMatchObject({ tested: 2, processed: 1, total: 2 })
    expect(snapshot.approved.map((row) => row.id)).toEqual([pass.strategy_id])
    expect(snapshot.approved[0].conditions).toContain('Net PF > 1.20')
    expect(snapshot.approved[0].profitFactor).toBe(1.38)
    expect(snapshot.testing.map((row) => row.holdBars)).toEqual([8, 16])
    expect(snapshot.testing.every((row) => row.profitFactor === null)).toBe(true)
  })

  it('shows one fixed 3R variant during a wick-bracket campaign', () => {
    const profile = { ...factory.profile, research_profile: { exitMode: 'sweep_wick_3r' }, holdings_bars: [] }
    const snapshot = normalizeSnapshot({ ...factory, profile }, {}, Date.parse(at))
    expect(snapshot.testing).toHaveLength(1)
    expect(snapshot.testing[0]).toMatchObject({ name: 'wick_sweep_3r', holdBars: null })
    expect(snapshot.testing[0].conditions).toContain('Exit · Sweep candle stop and fixed 3R target')
  })

  it('shows the standalone MSS variants and preserves the compounded backtest sizing', () => {
    const preset = 'market_structure_shift@1.0.0'
    const profile = { ...factory.profile, rule_version: preset, initial_equity: '100',
      research_profile: { preset, backtestSizing: 'available_equity' } }
    const approved = [{ ...pass, strategy_id: 'SOLUSDT:market_structure_shift_v1_0_0_t8', zone_source: undefined }]
    const snapshot = normalizeSnapshot({ ...factory, profile, approved }, {}, Date.parse(at))
    expect(snapshot.testing.map(item => item.id)).toEqual([
      'ETHUSDT:market_structure_shift_v1_0_0_t8', 'ETHUSDT:market_structure_shift_v1_0_0_t16',
    ])
    expect(snapshot.approved[0].conditions).toContain('Market Structure Shift · Balanced · bar close')
    expect(snapshot.approved[0].conditions).toContain('Exit · 8 bars × 15m')
    expect(snapshot.backtest).toMatchObject({ initialCapital: 100, backtestSizing: 'available_equity', referenceNotional: null })
  })

  it('shows both historical multipliers and distinguishes zero liquidations from unavailable', () => {
    const approved = [{ ...pass, backtest_leverage: {mode: 'venue_snapshot'},
      leverage_by_side: {long: 5, short: 10}, liquidations: 0 }]
    const snapshot = normalizeSnapshot({ ...factory, approved }, {}, Date.parse(at))
    expect(snapshot.approved[0].conditions).toContain('Factory · LONG 5× · SHORT 10×')
    expect(snapshot.approved[0].conditions).toContain('Liquidações simuladas · 0 · AlgoMaker LAST')
  })

  it('shows the paper multiple on an in-flight variant and its approved counterpart', () => {
    const profile = { ...factory.profile, research_profile: {
      exitMode: 'sweep_wick_3r', riskRewardMultiple: 6.5, paperExecution: { entryMode: 'market', exitMode: 'limit_gtc' },
    } }
    const approved = [{ ...pass, strategy_id: 'SOLUSDT:wick_sweep_6p5r', exit_mode: 'sweep_wick_rr', risk_multiple: 6.5 }]
    const snapshot = normalizeSnapshot({ ...factory, profile, approved }, {}, Date.parse(at))
    expect(snapshot.testing[0].id).toBe('ETHUSDT:wick_sweep_6p5r')
    expect(snapshot.approved[0].conditions).toContain('Exit · Sweep candle stop and fixed 6.5R target')
  })

  it('distinguishes zero progress from missing or invalid campaign counts', () => {
    const start = { ...factory, candidates_tested: 0, completed: 0, approved: [] }
    expect(normalizeSnapshot(start, {})).toMatchObject({ tested: 0, processed: 0, total: 2 })
    expect(
      normalizeSnapshot(
        { ...start, candidates_tested: undefined, completed: -1, universe_total: 0.5 },
        {},
      ),
    ).toMatchObject({ tested: null, processed: null, total: null })
  })

  it('uses only matching paper receipts and marks old worker heartbeats stale', () => {
    const monitor = {
      campaign_id: id,
      status: 'running',
      mode: 'paper',
      heartbeat_at: at,
      approved_count: 1,
      observations: [
        {
          campaign_id: id,
          time: at,
          strategy_id: pass.strategy_id,
          side: 'long',
          receipts: { long: { outcome: 'PASS' }, short: { outcome: 'FAIL' } },
        },
      ],
    }
    const state = normalizeSnapshot(factory, monitor, Date.parse(at) + 123_000)
    expect(state.monitorStatus).toBe('stale')
    expect(
      normalizeSnapshot({ ...factory, status: 'pausing' }, monitor, Date.parse(at) + 123_000)
        .factoryStatus,
    ).toBe('stale')
    expect(state.testing).toEqual([])
    expect(state.approved[0].monitor?.long).toBe('PASS')
    expect(
      normalizeSnapshot(factory, { ...monitor, campaign_id: 'old' }).approved[0].monitor,
    ).toBeNull()
  })

  it('reads the selected paper wallet separately from the campaign wallet, including older monitors', async () => {
    const root = await makeState()
    const directory = resolve(root, 'monitor')
    await mkdir(directory)
    const read = () => request(strategyMiddleware(root), '/api/strategies/portfolio', 'GET', 'paper')
    await writeFile(resolve(directory, 'status.json'), JSON.stringify({ mode: 'paper', wallet_id: 'campaign-wallet' }))
    expect((await read()).value.walletId).toBe('campaign-wallet')
    await writeFile(resolve(directory, 'portfolio.json'), JSON.stringify({ mode: 'paper', wallet_id: 'selected-wallet', orders: [] }))
    expect((await read()).value).toMatchObject({ walletId: 'selected-wallet', orders: [] })
    await writeFile(resolve(directory, 'portfolio.json'), 'invalid')
    expect((await read()).value.unavailable).toBe(true)
  })

  it('routes concurrent views to distinct account snapshots and rejects invalid scopes', async () => {
    const root = await makeState()
    const middleware = strategyMiddleware(root)
    const scopes = ['bybit/mainnet/main', 'bingx/mainnet/main']
    for (const scope of scopes) {
      const folder = resolve(root, 'account-runtimes', scope)
      await mkdir(folder, { recursive: true })
      await writeFile(resolve(folder, 'factory.json'), JSON.stringify({ ...factory, campaign_id: scope.split('/')[0] }))
    }
    const read = (scope: string) => request(middleware, '/api/strategies/status', 'GET', scope)
    const results = await Promise.all([read(scopes[0]), read(scopes[1]), read('paper'), read(scopes[0])])
    expect(results.map(r => r.value.campaignId)).toEqual(['bybit', 'bingx', id, 'bybit'])
    expect((await read('bybit/mainnet/../other')).status).toBe(400)
    expect((await read('bybit/mainnet/unconfigured')).value).toHaveProperty('unavailable', true)
  })

  it('keeps the same allowlisted read interface in dev and preview', async () => {
    const root = await makeState()
    const middleware = strategyMiddleware(root)
    const plugin = strategyBridge(root)
    const mounted: unknown[] = []
    const server = { middlewares: { use: (handler: unknown) => mounted.push(handler) } }
    await (plugin.configureServer as (srv: unknown) => unknown)(server)
    await (plugin.configurePreviewServer as (srv: unknown) => unknown)(server)
    expect(mounted).toHaveLength(2)
    for (const handler of mounted) {
      const result = await request(handler as typeof middleware, '/api/strategies/status')
      expect(result.status).toBe(200)
      expect(result.value.approved).toHaveLength(1)
      expect(result.value.monitorStatus).toBe('unavailable')
      expect(result.headers.get('Cache-Control')).toBe('no-store')
      const tape = await request(handler as typeof middleware, '/api/strategies/signals')
      expect(tape.status).toBe(200)
      expect(tape.value).toMatchObject({ status: 'waiting', events: [], campaignId: null })
    }
    expect((await request(middleware, '/api/strategies/status', 'POST')).status).toBe(405)
    expect((await request(middleware, '/api/strategies/signals', 'POST')).status).toBe(405)
    expect((await request(middleware, '/api/strategies/other')).status).toBe(404)
    expect((await request(middleware, '/api/status')).value).toBeNull()
    expect(
      (await request(strategyMiddleware(resolve(root, 'absent')), '/api/strategies/status')).value
        .unavailable,
    ).toBe(true)
  })

  it('replays published results, conceals future metrics and does not promote rejected or unpublished rows', async () => {
    const recording = await readRecording(await makeState())
    expect(recording.events.map((row) => row.strategy.id).sort()).toEqual(
      [rejected.strategy_id, pass.strategy_id].sort(),
    )
    const before = replayAt(recording, 0)
    expect(before).toMatchObject({ tested: 0, processed: 0, total: 2 })
    expect(before.approved).toHaveLength(0)
    expect(before.testing.every((s) => s.profitFactor === null && s.trades === null)).toBe(true)
    const after = replayAt(recording, recording.events.length)
    expect(after).toMatchObject({ tested: 2, processed: 1, total: 2 })
    expect(after.approved.map((row) => row.id)).toEqual([pass.strategy_id])
    expect(after.monitorApproved).toBeNull()
    expect(after.approved[0].approvedAt).toBe(at)
    const partial = replayAt(recording, 1)
    expect(partial.approved).toHaveLength(recording.events[0].outcome === 'PASS' ? 1 : 0)
    expect(partial).toMatchObject({ tested: 1, processed: 0, total: 2 })
  })
})
