// Isolated production-bundle browser smoke test and chart benchmark.
// All HTTP responses, including static assets, are fulfilled locally.
import { mkdir, readFile } from 'node:fs/promises'
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
await mkdir('.playwright/system-check', { recursive: true })
import { strict as assert } from 'node:assert'
import { setTimeout as delay } from 'node:timers/promises'
const browser = await chromium.launch({
  executablePath: process.env.CHROME_PATH,
  headless: true,
  args: ['--disable-background-networking'],
})
const page = await browser.newPage({
  viewport: { width: 1440, height: 950 },
  timezoneId: 'America/Sao_Paulo',
})
const errors = []
page.on('pageerror', (e) => {
  errors.push(String(e))
  console.log(e.message)
})
page.setDefaultTimeout(4500)
const n = 10000,
  now = Date.now(),
  step = 900000
const accounts = [
  ['bybit', 'a'],
  ['bingx', 'b'],
  ['bingx', 'c'],
].map(([venue, id], i) => ({
  venue,
  id,
  alias: 'Account ' + id,
  environment: 'mainnet',
  mode: 'observe',
  connected: true,
  positions: [],
  positionField: { records: [], events: [], divergent: false },
  equity: String(9000 + i),
  available: '8900',
  realizedPnl: '0',
  unrealizedPnl: '0',
  lastReconciledMs: now,
  positionSnapshotMs: now,
  orders: [],
  fills: [],
  funding: [],
  activity: [],
}))
Object.assign(accounts[1], {
  campaignId: 'test',
  equity: '120',
  available: '93.8',
  unrealizedPnl: '2',
  positions: [
    {
      symbol: 'X-USDT',
      side: 'short',
      quantity: '20000',
      avgEntryPrice: '0.0121',
      markPrice: '0.012',
      initialMargin: '24.2',
      unrealizedPnl: '2',
      leverage: '10',
    },
  ],
})
const balance = {
  equity:100,ddPct:2,dd:2,open:0,trades:1,entries:1,free:100,cash:100,margin:0,peakMargin:99,
  fees:0.1,funding:0,pf:null,expectancy:0,adjustedDD:0,adjustedMaxDD:2,returnPct:0,
}
const healthFixture = {
  fixed: {
    mode:'prospective', model:'health.fixed.v1', simulated:true, matched:1, signals:1, unfilled:0,
    since:now-60000,initial:100,slots:1,original:balance,shadow:balance,delta:{equity:0,ddPct:0},
  },
  prospective: {
    mode:'prospective',simulated:true,matched:1,signals:1,at:now,since:now-60000,initial:100,slots:1,
    service:{state:'observing',heartbeat:now,age:0,lag:0,writerAge:0,errors:0,writerErrors:0,dropped:0},
    coverage:{expected:1,received:1,missing:0,recovered:0,decisions:1,depth:1,exitsCovered:1,exitsExpected:1,refused:{},receipts:[]},
    original:balance,shadow:{...balance,equity:105,returnPct:5},delta:{equity:5,returnPct:5,ddPct:-1},
    curve:[{kind:'base',receipt:'base',at:now-60000,a:100,b:100},{kind:'close',receipt:'sample',at:now,a:100,b:105}],
    suggested:1,applied:0,suspended:['s2'],residual:0,additional:5,avoided:0,sacrificed:0,extra:1,
  },
  observation: { started: now - 90000, sampled: now, captured: 2, gaps: 0, unknown: 0 },
  portfolio: {
    mode: 'observed', signals: 2, matched: 1, since: now - 90000,
    issue: 'Destination execution evidence incomplete',
  },
  risk: {
    campaign: 'test',
    revision: 'f'.repeat(64),
    version: 0,
    mode: 'observe',
    at: now,
    reconciled: now,
    elapsedMs: 1.25,
    reasons: [],
    policy: { maxAgeMs: 90000, window: 30, days: 30 },
    dailyLoss: 2,
    walletDD: 7,
    gross: 0,
    campaignResult: 2500,
  },
  items: ['Healthy', 'Watchlist', 'Suspended', 'Warming up'].map((state, i) => {
    const stats = {
      net: [12, -3, -6, 0][i],
      pf: [2, 0.8, 0.5, null][i],
      count: i === 3 ? 0 : 36,
      known: i === 3 ? 0 : 36,
      dd: [1, 3, 6, 0][i],
      maxDD: 6,
      fees: 1,
      funding: 0,
    }
    return {
      id: 'member' + i,
      strategy: 's' + i,
      symbol: i === 3 ? 'ETHUSDT' : 'BTCUSDT',
      state,
      blocked: false,
      proposed: i === 2,
      since: now - 300000,
      at: now,
      reasons: i === 2 ? ['minPF'] : [],
      data: [],
      causes: [],
      ref: { source: 'BTCUSDT', version: 'demo', pf: 2.1, model: 'synthetic', trades: 60 },
      full: stats,
      period: stats,
      recent: stats,
      open: 0,
    }
  }),
  events: [
    {
      event: 'transition',
      strategy: 's2',
      identity: 'member2',
      previous: 'Watchlist',
      state: 'Suspended',
      version: 0,
      time: now - 300000,
      reasons: ['minPF'],
    },
  ],
  signals: [
    {
      strategy: 's2',
      identity: 'member2',
      kind: 'signal',
      time: now - 180000,
      bar: now - 180000,
      side: 'short',
      version: 0,
      proposed: true,
      applied: false,
      delay: 120,
    },
  ],
}
const trades = Array.from({ length: n }, (_, i) => ({
  id: 'lot' + i,
  strategy: 's' + (i % 4),
  campaign: 'test',
  symbol: i % 4 === 3 ? 'ETHUSDT' : 'BTCUSDT',
  side: i % 2 ? 'short' : 'long',
  origin: 'monitor',
  opened: now - 120000 * (n - i) - 90000,
  closed: now - 120000 * (n - i),
  entry: 101,
  exit: 102,
  fee: 0.05,
  qty: 1,
  funding: 0,
  net: i % 3 === 1 ? -1 : 1,
  reason: 'time',
  risk: null,
}))
const events = trades.flatMap((t) =>
  ['open', 'reduce', 'close'].map((kind, j) => ({
    id: t.id + '-' + j,
    trade: t.id,
    symbol: t.symbol,
    kind,
    time: t.opened + 45000 * j,
    price: 101 + j * 0.5,
    qty: j === 0 ? 1 : 0.5,
    fee: 0.01,
    pnl: 0,
  })),
)
const refs = trades.slice(0, 4).map((t) => ({
  strategy: t.strategy,
  symbol: t.symbol,
  campaign: 'test',
  minutes: 15,
  version: 'v1',
  trades: 80,
  dd: 2,
  pf: 1.5,
}))
let fail = false,
  slow = '',
  held = 0
const calls = []
let marketStep = 0
const dailyReads = []
const members = ['BEAM-USDT', 'PEOPLE-USDT', 'GLM-USDT', 'A-USDT', 'ME-USDT', 'X-USDT']
  .map((symbol, i) => ({ ...healthFixture.items[0], symbol, id: 'm' + i, strategy: 'm' + i }))
await page.route('**/*', async (r) => {
  const request = r.request(),
    url = new URL(request.url()),
    path = url.pathname,
    p = url.searchParams
  if (!path.startsWith('/api/')) {
    if (!/^\/(assets\/[^/]+|fonts\/[^/]+|[^/]*)$/.test(path)) return r.abort()
    const file = path === '/' ? 'index.html' : decodeURIComponent(path.slice(1))
    const type = file.endsWith('.js')
      ? 'application/javascript'
      : file.endsWith('.css')
        ? 'text/css'
        : file.endsWith('.html')
          ? 'text/html'
          : 'application/octet-stream'
    return r.fulfill({ body: await readFile('dist/' + file).catch(() => Buffer.alloc(0)), contentType: type })
  }
  const scope = request.headers()['x-syfra-campaign-scope'] ?? ''
  const send = (json) => r.fulfill({ json }).catch(() => {})
  if (path === '/api/execution')
    return send({
      paper: {
        activeWalletId: 'paper1',
        wallets: [{ id: 'paper1', cashUsdt: '8000', initialCapitalUsdt: '8000', positions: 0 }],
        revision: 1,
      },
      live: { revision: 1, workerHeartbeatMs: now,
        accounts: marketStep ? accounts.map(a => a.id === 'b'
          ? { ...a, positionSnapshotMs: now - 1000, equity: '77', positions: [] } : a) : accounts },

    })
  if (path === '/api/strategies/status')
    return send({
      campaignId: 'test',
      updatedAt: new Date(now).toISOString(),
      factoryStatus: 'running',
      monitorStatus: 'running',
      monitorUpdatedAt: new Date(now).toISOString(),
      monitorApproved: 0,
      processed: 0,
      tested: 0,
      total: 0,
      testing: [],
      approved: [],
      conditions: [],
      rule: '',
    })
  if (path === '/api/strategies/portfolio')
    return send({
      mode: 'paper',
      status: 'running',
      walletId: 'paper1',
      heartbeatAt: new Date(now).toISOString(),
      initialCapital: 8000,
      equity: 8010,
      unrealized: 10,
      availableMargin: 7990,
      history: [],
      positions: [],
      trades: [],
      orders: [],
      signals: [],
      fills: [],
      errors: [],
    })
  if (path !== '/api/strategies/system') return send({})
  calls.push([scope, p.get('view')])
  if (p.get('view') === 'health')
    return send({ campaign: 'test', mode: 'observe', at: now, maxAge: 90000, states: {} })
  if (p.get('view') === 'book') {
    if (fail) return r.fulfill({ status: 503, json: {} })
    if (scope === slow) {
      held++
      await delay(900)
    }
    const round = scope === 'bingx/mainnet/b' ? marketStep : 0
    const digest = round ? 'market' + round : 'v1'
    if (p.get('digest') === digest) return send({ unchanged: true })
    const roster = round === 2 ? [...members].reverse() : round === 4
      ? [...members.slice(1), { ...members[0], symbol: 'NEW-USDT' }]
      : round && round !== 3 ? [...members] : []
    // Factory symbol without an equivalent contract in the execution catalog.
    if (roster.length) roster.push({ ...members[0], id: 'bundled', strategy: 'bundled', symbol: '10000SATSUSDT' })
    const covered = { since: now - 40 * 86400000, through: now, complete: true, total: 20, count: 1 }
    return send({
      context: scope === 'paper' ? {
        total: 1, state: 'ready', catalog: now - 2000,
        rows: [{ symbol: 'BTCUSDT', closes: [120, 100], through: now - 86400000,
          funding: 0.00012345, event: now - 10000, received: now - 1000 }],
      } : undefined,
      capital: scope === 'bingx/mainnet/b' ? {
        streams: {
          futures: covered, deposit: covered,
          withdrawal: { ...covered, total: null, complete: false, issue: 'Stale statement' },
        },
        count: 2,
        items: [
          { at: now - 10, amount: '20.00000001', kind: 'transfer-in', known: now },
          { at: now - 20, amount: '20.00000001', kind: 'deposit', known: now },
        ],
        account: { since: now - 100000, through: now, nominal: 120, flow: 20, returnPct: 0, adjustedDD: 0 },
      } : undefined,
      health: scope === 'paper' ? healthFixture : scope === 'bingx/mainnet/b' && round !== 3 ? {
        ...healthFixture, signals:[], items:roster,events:[],observation:undefined,
        prospective: {mode:'prospective',matched:0,signals:0,issue:'Waiting for opportunities',applied:0},
      } : undefined,
      version: 'v1',
      digest,
      trades: scope === 'paper' ? trades : [],
      refs: scope === 'paper' ? refs : roster.map(({ symbol, strategy }) =>
        ({ ...refs[0], symbol, strategy, metadataOnly: true })),
      equity:
        scope === 'paper'
          ? Array.from({ length: 99 }, (_, i) => [
              now - (99 - i) * step,
              8000 + Math.cos(i / 8) * 4 + i * 0.12,
            ])
          : [],
      today: 1,
      rolling: 3,
      missing: 0,
      costs: [],
      stops: null,
    })
  }
  if (p.get('view') === 'events') {
    const list = events.filter(
        (t) => t.symbol === p.get('symbol') && t.time >= +p.get('since') && t.time < +p.get('end'),
      ),
      off = +p.get('offset')
    return send({ events: list.slice(off, off + 512), more: list.length > off + 512 })
  }
  if (p.get('view') === 'bars') {
    if (marketStep && scope === 'bingx/mainnet/b' && p.get('minutes') === '1440') {
      dailyReads.push(p.get('symbol'))
      if (p.get('symbol') === 'NEW-USDT') return r.fulfill({ status: 503, json: {} })
    }
    const bars = []
    for (
      let i = +p.get('since');
      i + 60000 * +p.get('minutes') <= Math.min(now, +p.get('end'));
      i += 60000 * +p.get('minutes')
    ) {
      const price = 101 + Math.sin(i / step / 6)
      bars.push([i, price, price + 1, price - 1, price + Math.sin(i / step) / 2])
    }
    return send({ bars, issue: false })
  }
  return send({})
})
await page.addInitScript(() => {
  const proto = CanvasRenderingContext2D.prototype,
    orig = proto.clearRect,
    draw = proto.fillRect
  const text = proto.fillText
  proto.fillText = function (...args) {
    if (this.canvas.closest('.sys-price') && String(args[0]).startsWith('×'))
      window.marker = { x: args[1] + 4, y: args[2] + 9 }
    return text.apply(this, args)
  }
  window.draws = 0
  proto.clearRect = function (...a) {
    if (this.canvas.closest('.sys-price')) window.draws++
    return orig.apply(this, a)
  }
  proto.fillRect = function (...a) {
    if (this.canvas.closest('.sys-price') && window.clickTime && !window.firstDraw)
      window.firstDraw = performance.now() - window.clickTime
    return draw.apply(this, a)
  }
  document.addEventListener(
    'click',
    (e) => {
      if (e.target.textContent.startsWith('VIEW CHART')) window.clickTime = performance.now()
    },
    true,
  )
})
const btn = (name) => page.getByRole('button', { name, exact: true })
const sys = page.locator('.system-desk')
const chart = page.locator('[data-tool="strategy-chart"]')
const open = () => page.getByRole('button', { name: /VIEW CHART/ }).click()
const close = () => btn('Close Strategy Chart').click()
const shot = () => page.screenshot({ path: '.playwright/system-check/view.png' })
try {
  await page.goto('http://127.0.0.1:5377/#system')
  await sys.getByText('8,010', { exact: true }).first().waitFor()
  await page.waitForTimeout(450)
  await shot()
  const repeated = await sys.locator('.sys-context').count()
  console.log('global OMEX copies outside Signal Context', repeated)
  const contextTab = btn('Signal Context')
  assert.equal(repeated, 0)
  await contextTab.click()
  await sys.locator('[data-tool=regime]').getByText('0.012345', { exact: true }).waitFor()
  await page.screenshot({ path: '.playwright/system-check/context.png' })
  await btn('Regime').click()
  await btn('Health').click()
  await sys.getByText('Suggested hold', { exact: true }).waitFor()
  await sys.getByText(/Isolated Observe/).waitFor()
  const comparison = sys.getByText(/Shadow Portfolio · simulated/)
  await comparison.click()
  await sys.getByText(/Destination execution evidence incomplete/).waitFor()
  await btn('Prospective Shadow').click()
  await sys.getByText(/Δ equity 5 USDT/).waitFor()
  await sys.getByText(/Simulated equity B/).waitFor()
  await page.screenshot({ path: '.playwright/system-check/prospective.png' })
  await btn('Prospective · fixed lots').click()
  await sys.getByText(/Fixed observed lots · net at final closes/).waitFor()
  await btn('Historical Replay').click()
  await sys.getByText(/Destination execution evidence incomplete/).waitFor()
  await comparison.click()
  await page.screenshot({ path: '.playwright/system-check/health.png' })
  await page.getByLabel('Search health').fill('minPF')
  const heldRow = sys.locator('tr[tabindex]').filter({ hasText: 'Suggested hold' })
  await heldRow.press('Enter')
  await sys.getByText('Would block').waitFor()
  await page.getByLabel('Health sample').selectOption('recent')
  const downloaded = page.waitForEvent('download')
  await btn('Export evidence').click()
  const report = JSON.parse(await readFile(await (await downloaded).path(), 'utf8'))
  assert.equal(report.authorization, 'none')
  assert.equal(report.items.length, 4)
  assert.equal(report.prospective.applied,0)
  await btn('Ranking').click()
  const evidence = page.getByRole('dialog', { name: 'Evidências de validação' })
  await btn('Evidências').click()
  const upload = evidence.getByLabel('Abrir relatório JSON')
  const localFile = (value) => ({
    name: 'check.json',
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify(value)),
  })
  await upload.setInputFiles(localFile(report))
  await evidence.getByText(/Strategy Health · relatório local/).waitFor()
  await upload.setInputFiles(localFile({ schema: 99 }))
  await evidence.getByRole('alert').waitFor()
  await upload.setInputFiles(
    localFile({
      schema: 1,
      resultHash: 'c'.repeat(64),
      timestamp: '2026-01-01T00:00:00Z',
      verdict: {
        technical: 'pass',
        quantitative: 'pass',
        economic: 'insufficient',
        operational: 'unobserved',
        authorization: 'none',
      },
      plan: {
        kind: 'synthetic',
        tasks: [],
        issues: [],
        impact: { ranking: ['compiled'], layout: ['visual'] },
        base: {},
        candidate: {},
        files: {},
        sources: {},
      },
      results: [
        {
          check: 'selection',
          status: 'pass',
          version: 1,
          subjects: { ranking: ['selection'] },
          data: {
            firstDifference: 'receipt-1',
            trace: [{ id: 'receipt-1', base: { net: 1 }, candidate: { net: 2 } }],
          },
        },
      ],
    }),
  )
  const divergence = evidence.getByText(/Primeira divergência/)
  await divergence.waitFor()
  await evidence.getByLabel('Componente').selectOption('layout')
  assert.equal(await divergence.count(), 0)
  await evidence.getByLabel('Componente').selectOption('ranking')
  await evidence.getByText('Candidata · net 2').waitFor()
  await page.screenshot({ path: '.playwright/system-check/evidence.png' })
  await page.keyboard.press('Escape')
  await evidence.waitFor({ state: 'hidden' })
  assert(await btn('Evidências').evaluate((el) => document.activeElement === el))
  for (const tab of [
    'Overview',
    'Equity History',
    'Trading History',
    'Capital & Costs',
    'Exposure',
    'Limits',
    'Drawdown',
    'Regime',
    'Bias',
    'Exhaustion',
    'Validation',
    'Adherence',
    'Quality',
    'Attribution',
    'Ranking',
  ])
    await btn(tab).click()
  await btn('Focus Strategy').click()
  for (const id of ['s0', 's1', 's2', 's3'])
    await page.locator('input[type=checkbox][aria-label*="' + id + '"]').check()
  await open()
  await page.waitForFunction(() => window.firstDraw)
  console.log({
    trades: trades.length,
    events: events.length,
    strategies: refs.length,
    firstDraw: await page.evaluate(() => window.firstDraw),
  })
  await chart.getByText(/closed bars/).waitFor()
  await chart.getByRole('button', { name: /Shadow/ }).click()
  await chart.getByText(/hypothetical signals/).waitFor()
  await page.waitForTimeout(150)
  const original = await chart.locator('canvas').elementHandle()
  await chart.locator('.sys-legend button[aria-pressed]').first().click()
  await chart.locator('.sys-legend button[aria-pressed]').first().click()
  assert(await original.evaluate((node) => node.isConnected))
  await btn('Restore Strategy Chart').click()
  await page.screenshot({ path: '.playwright/system-check/chart.png' })
  await page.waitForFunction(() => window.marker)
  await chart.locator('canvas').click({ position: await page.evaluate(() => window.marker) })
  await chart.getByText('Fill ID', { exact: true }).waitFor()
  await chart.locator('tr[aria-selected=true]').first().waitFor()
  await page.getByLabel('Chart instrument').selectOption('ETHUSDT')
  await page.getByLabel('Chart instrument').selectOption('BTCUSDT')
  const eth = chart.locator('.sys-legend button[aria-pressed]').filter({ hasText: 'ETHUSDT' })
  await eth.click()
  assert.equal(await eth.getAttribute('aria-pressed'), 'false')
  await chart.getByRole('button', { name: /Remove ETHUSDT/ }).click()
  await page.getByLabel('Find strategy').fill('s3')
  await page.getByLabel('Add strategy', { exact: true }).selectOption({ index: 1 })
  assert.equal(await chart.locator('.sys-legend span').count(), 4)
  assert.equal(await eth.getAttribute('aria-pressed'), 'true')
  await btn('Dock Strategy Chart').click()
  await btn('Float Strategy Chart').click()
  await chart.locator('tr[tabindex]').first().click()
  await chart.locator('.sys-detail').waitFor()
  await btn('LATEST').click()
  await page.waitForTimeout(400)
  const nav = await page.evaluate(async () => {
    const cv = document.querySelector('.sys-price canvas')
    const times = []
    let prev = performance.now()
    for (let i = 0; i < 90; i++) {
      cv.dispatchEvent(new WheelEvent('wheel', { bubbles: true, deltaY: i % 2 ? -100 : 100 }))
      await new Promise(requestAnimationFrame)
      times.push(performance.now() - prev)
      prev = performance.now()
    }
    return {
      fps: 90000 / times.reduce((x, y) => x + y),
      p95: times.sort((a, b) => a - b)[85],
      draws: window.draws,
    }
  })
  console.log('nav', nav)
  await page.waitForTimeout(500)
  const before = await page.evaluate(() => window.draws)
  await page.waitForTimeout(5500)
  const redraws = (await page.evaluate(() => window.draws)) - before
  console.log('idle draws', redraws)
  assert.equal(redraws, 0)
  await close()
  const cdp = await page.context().newCDPSession(page)
  const heap = async () => {
    await cdp.send('HeapProfiler.collectGarbage')
    return (await cdp.send('Runtime.getHeapUsage')).usedSize
  }
  const h1 = await heap()
  for (let i = 0; i < 10; i++) {
    await open()
    await chart.locator('canvas').waitFor()
    await chart.getByText(/closed bars/).waitFor()
    await close()
  }
  console.log('heap', h1, await heap())
  await btn('Trading History').click()
  const instrument = page.getByLabel('Trade instrument')
  await instrument.selectOption('BTCUSDT')
  const hist = await page.locator('[data-tool=financial] .sys-kpis strong').nth(1).textContent()
  await open()
  assert.ok((await chart.innerText()).includes(hist + ' USDT'))
  console.log('reconciliation', hist)
  await btn('Settings').click()
  slow = 'bybit/mainnet/a'
  await btn('Live · Bybit').click()
  await page.waitForTimeout(150)
  await btn('Live · BingX').click()
  const account = page.getByLabel('Execution account')
  await account.selectOption('b')
  await page
    .locator('footer')
    .first()
    .getByText(/Account b/)
    .waitFor()
  const risk = page.locator('[data-tool="risk"]')
  const kpi = (label) =>
    risk.locator('.sys-kpis > div').filter({ has: page.getByText(label, { exact: true }) })
  await kpi('Net exposure').getByText(/SHORT/).waitFor()
  assert.equal(await kpi('Net exposure').locator('strong').textContent(), '-240')
  assert.equal(await risk.locator('.negative').count(), 0)
  assert.equal(await kpi('Wallet equity').locator('strong').textContent(), '120')
  assert.equal(await kpi('Initial margin').locator('strong').textContent(), '24.2')
  assert.equal(await kpi('Account leverage').locator('strong').textContent(), '2×')
  assert(!(await chart.innerText()).includes('hypothetical signals'))
  await page.keyboard.press('Escape')
  const financial = page.locator('[data-tool=financial]')
  await btn('Capital & Costs').press('Enter')
  await financial.getByText('transfer-in', { exact: true }).waitFor()
  await financial.getByText('Stale statement').waitFor()
  assert.equal(await financial.getByText('20.00000001', { exact: true }).count(), 2)
  await btn('Equity History').press('Enter')
  await financial.getByText(/USDT-M · automatic/).waitFor()
  await btn('Drawdown').press('Enter')
  await risk.getByText(/USDT-M · automatic/).waitFor()
  await btn('Exposure').press('Enter')
  await btn('Capital & Costs').press('Enter')
  await btn('Health').press("Enter")
  await comparison.press("Enter")
  await btn('Prospective Shadow').press("Enter")
  await sys.getByText(/Waiting for opportunities/).waitFor()
  await page.screenshot({path: '.playwright/system-check/waiting.png'})
  const market = sys.locator('[data-tool=regime]')
  const contracts = market.locator('.sys-scroll > .sys-table tbody tr td:first-child')
  async function reconcile(step) {
    const response = page.waitForResponse(async (r) => r.url().includes('view=book') &&
      r.ok() && (await r.json()).digest === 'market' + step, { timeout: 8000 })
    marketStep = step
    await response
    await page.waitForTimeout(650)
    return contracts.allTextContents()
  }
  const initialContracts = await reconcile(1)
  console.log('first market', initialContracts, dailyReads)
  const wrongVenue = dailyReads.includes('10000SATSUSDT')

  dailyReads.length = 0
  await market.evaluate((node) => {
    window.coverage = []
    new MutationObserver(() => window.coverage.push(node.querySelector('.sys-heading span')?.textContent))
      .observe(node.querySelector('.sys-scroll'), { subtree: true, childList: true, characterData: true })
  })
  const reordered = await reconcile(2)
  const gap = await reconcile(3)
  const replaced = await reconcile(4)
  const coverage = await page.evaluate(() => [...new Set(window.coverage)])
  console.log('market', { dailyReads, coverage, initialContracts, reordered, gap, replaced })
  const equity = await kpi('Wallet equity').locator('strong').textContent()
  const net = await kpi('Net exposure').locator('strong').textContent()
  console.log('after late snapshot', { equity, net })
  assert.equal(equity, '120')
  assert.equal(net, '-240')
  await market.getByText(/no execution contract mapped for 10000SATSUSDT/).waitFor()
  await btn('Overview').click()
  assert.equal(await financial.locator('.sys-kpis strong').first().textContent(), '120')
  await btn('Capital & Costs').press('Enter')
  assert.equal(wrongVenue, false)
  assert.equal(new Set(initialContracts).size, 7)
  assert.deepEqual(dailyReads, ['NEW-USDT'])
  assert.deepEqual(reordered, initialContracts)
  assert.deepEqual(gap, initialContracts)
  assert.equal(replaced.length, 7)
  assert(replaced.includes('NEW-USDT') && !replaced.includes('BEAM-USDT'))
  assert(coverage.every((s) => /[67]\/7 covered/.test(s)))
  await market.getByText(/6\/7 covered/).waitFor()
  await market.getByText(/missing latest daily close on 1 instruments/).waitFor()
  marketStep = 0
  await btn('Settings').click()
  await account.selectOption('c')
  await page
    .locator('footer')
    .first()
    .getByText(/Account c/)
    .waitFor()
  assert.equal(await kpi('Wallet equity').locator('strong').textContent(), '9,002')
  await market.getByText(/1\/1 covered/).waitFor()
  assert.deepEqual(await contracts.allTextContents(), ['BTC-USDT'])
  await financial.getByText('transfer-in', { exact: true }).waitFor({state:'hidden'})
  await sys.getByText(/Waiting for opportunities/).waitFor({state:'hidden'})
  assert.equal(await kpi('Net exposure').locator('strong').textContent(), '0')
  await btn('Live · Bybit').click()
  await page.waitForTimeout(90)
  await btn('Live · BingX').click()
  await page.getByLabel('Execution account').selectOption('b')
  await page.waitForTimeout(950)
  assert.equal(await page.locator('footer:has-text("Account b")').count(), 5)
  fail = true
  await btn('Paper').click()
  await page.keyboard.press('Escape')
  await page.waitForTimeout(1200)
  assert(held > 0)
  await page.locator('footer:has-text("Ledger unavailable")').first().waitFor()
  fail = false
  await page.locator('footer:has-text("ready")').first().waitFor({ timeout: 8000 })
  assert.equal(await page.locator('footer:has-text("PAPER")').count(), 5)
  assert.equal(await chart.locator('canvas').count(), 0)
  await close()
  await page.setViewportSize({ width: 390, height: 844 })
  await page.waitForTimeout(200)
  await btn('Health').click()
  await page.getByLabel('Search health').fill('s2')
  await sys.getByText('Suggested hold', { exact: true }).waitFor()
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390)
  await page.setViewportSize({ width: 1440, height: 950 })
  await btn('Health').focus()
  await page.keyboard.press('Alt+3')
  await sys.waitFor({ state: 'hidden' })
  await page.keyboard.press('Alt+5')
  await btn('Health').waitFor()
  assert.equal(await sys.locator('[data-tool]').count(), 4)
  await page.keyboard.press('Alt+2')
  await page.getByRole('button', { name: /Health ↗ observe/ }).click()
  await page.getByLabel('Search health').waitFor()
  await btn('Float Risk').click()
  await page.waitForFunction(() => JSON.parse(localStorage.getItem('syfra.system-layout.v1'))?.windows.risk.floating)
  await page.reload()
  await btn('Dock Risk').click()
  assert.equal(await sys.locator('[data-tool]').count(), 4)
  assert(!errors.length)
  console.log('passed', calls.length, Array.from(new Set(calls.map((c) => c[0]))))
} catch (e) {
  console.log('ui', (await page.locator('body').innerText()).slice(0, 950))
  await page.screenshot({ path: '.playwright/system-check/failure.png' })
  throw e
} finally {
  await browser.close()
}
