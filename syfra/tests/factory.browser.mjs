// Offline browser regression and before/after measurements on a local Vite bundle.
import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
const dir = resolve(process.argv[2] || 'dist')
const baseline = process.argv.includes('--baseline')
const quick = process.argv.includes('--quick')
const output = process.env.FACTORY_REPORT || '.playwright/factory-' + (baseline ? 'before' : 'after')
await mkdir(output, { recursive: true })
const browser = await chromium.launch({
  executablePath: process.env.CHROME_PATH,
  headless: true,
  args: [
    '--disable-background-networking',
    '--disable-component-update',
    '--disable-sync',
    '--enable-precise-memory-info',
  ],
})
const page = await browser.newPage({
  viewport: { width: 1440, height: 810 },
  deviceScaleFactor: 1,
  serviceWorkers: 'block',
  timezoneId: 'America/Sao_Paulo',
})
page.setDefaultTimeout(4500)
const errors = []
page.on('pageerror', (error) => {
  errors.push(error.message)
  console.error(error.message)
})
const cdp = await page.context().newCDPSession(page)
const symbols =
  'SOL BTC ETH HYPE LINK XRP AVAX SUI NEAR DOGE ADA ATOM TRX BNB DOT APT ALGO LTC UNI CRV PENDLE SEI OP ARB SHIB PEOPLE FET TON ZEC BERA WIF ZRO INJ ETC XLM AAVE BCH TAO ONDO ENA JUP FIL WLD LDO ZEN AERO SAND BOME ICP BONK RENDER'.split(
    ' ',
  )
let time = Date.parse('2025-05-24T12:00:00Z'),
  unavailable = false
const timestamp = () => new Date((time += 1000)).toISOString()
function row(i, approvedAt) {
  const symbol = symbols[i % 51] + 'USDT',
    name = [
      'Sweep_v6A_T8',
      'Sweep_v6A_T16',
      'Sweep_v6A_3R',
      'MSS_T8',
      'MSS_T16',
      'Sweep_v5_3R',
      'Sweep_v5_T8',
      'Sweep_v5_T16',
      'MSS_3R',
      'Sweep_v6A_EMA',
    ][Math.floor(i / 51) % 10]
  return {
    symbol,
    name,
    id: symbol + ':' + name,
    profitFactor: i === 3 ? 3.84 : i === 7 ? null : 1.24 + ((i * 31) % 181) / 100,
    trades: i === 3 ? 5 : 10 + (i % 49),
    drawdownPct: 6.13 + (i % 10),
    holdBars: 8,
    conditions: [],
    zoneSource: null,
    monitor: null,
    approvedAt,
  }
}
function snapshot(n, status = 'completed') {
  const at = timestamp()
  return {
    campaignId: 'sample-' + n,
    updatedAt: at,
    approved: Array.from({ length: n }, (_, i) => row(i, at)),
    testing: [],
    tested: n * 2,
    total: 510,
    processed: n,
    factoryStatus: status,
    monitorStatus: status === 'paused' ? 'paused' : 'running',
    monitorApproved: n,
    monitorUpdatedAt: at,
    timeframe: '15m',
    oosDays: 30,
    conditions: ['Net PF > 1.20', 'Max drawdown ≤ 20%', 'Out-of-sample window · 30 days'],
    rule: 'Simulated rule',
    recordingAvailable: true,
    // Replay of an archived response from before the single-version Factory.
    sweepComparison: { contracts: {} },
  }
}
let data = snapshot(33)
let controlGate, controlOverride, controlFailed = false
await page.route('**/*', async (route) => {
  const req = route.request(),
    url = new URL(req.url()),
    path = url.pathname
  if (url.origin !== 'https://research.test') return route.abort()
  const send = (json) => route.fulfill({ json })
  if (req.method() !== 'GET') {
    if (['/api/execution', '/api/strategies/control'].includes(path)) errors.push('Unexpected write ' + path)
    return send({})
  }
  if (path === '/api/execution')
    return send({
      paper: {
        revision: 1,
        activeWalletId: 'sim',
        wallets: [{ id: 'sim', positions: 0, initialCapitalUsdt: '5000', cashUsdt: '5000' }],
      },
      live: {
        revision: 1,
        workerHeartbeatMs: Date.now(),
        accounts: ['north', 'south'].map((id) => ({
          id,
          alias: id,
          venue: 'bybit',
          environment: 'testnet',
          accountTag: id,
          mode: 'observe',
          connected: true,
          available: '100',
          equity: '100',
          realizedPnl: '0',
          unrealizedPnl: '0',
          positions: [],
          orders: [],
          activity: [],
          fills: [],
          funding: [],
        })),
      },
    })
  if (path === '/api/strategies/portfolio')
    return send({
      mode: 'paper',
      status: 'running',
      initialCapital: 5000,
      equity: 5000,
      availableMargin: 5000,
      realized: 0,
      unrealized: 0,
      walletId: 'sim',
      heartbeatAt: new Date().toISOString(),
      positions: [],
      history: [],
      trades: [],
      orders: [],
      signals: [],
      fills: [],
      errors: [],
    })
  if (path === '/api/strategies/control') {
    await controlGate
    if (controlFailed) return route.fulfill({ status: 503, json: { error: 'Controle indisponível' } })
    return send({
      available: true,
      revision: 1,
      campaignId: data.campaignId,
      intent: 'start',
      lastCommand: null,
      monitorControlSupported: true,
      paperWalletId: 'sim',
      monitorPaused: false,
      factory: { state: data.factoryStatus, appliedRevision: 1 },
      executor: { state: 'running', appliedRevision: 1 },
      admission: { state: 'accepting', appliedRevision: 1 },
      ...controlOverride,
    })
  }
  if (path === '/api/strategies/replay') {
    return send({
      initial: { ...data, approved: [], tested: 0, processed: 0 },
      workers: 1,
      events: data.approved.slice(0, 2).map(strategy => ({ strategy, at: strategy.approvedAt, outcome: 'PASS' })),
    })
  }
  if (path === '/api/strategies/status') {
    const account = req.headers()['x-syfra-campaign-scope']
    if (account?.endsWith('/north') || account?.endsWith('/south'))
      return send({ ...data, approved: data.approved.slice(0, account.endsWith('/north') ? 6 : 4) })
    return send(unavailable ? { unavailable: true } : data)
  }
  if (path.startsWith('/api/')) return send({})
  if (!/^\/(assets\/|fonts\/)?[\w.% -]*$/.test(path)) return route.abort()
  const file = path === '/' ? 'index.html' : decodeURIComponent(path.slice(1))
  const contentType = file.endsWith('.js')
    ? 'text/javascript'
    : file.endsWith('.css')
      ? 'text/css'
      : file === 'index.html'
        ? 'text/html'
        : 'application/octet-stream'
  return route.fulfill({ body: await readFile(dir + '/' + file).catch(() => Buffer.alloc(0)), contentType })
})
await page.addInitScript(() => {
  const reads = new Set(),
    timer = window.setTimeout.bind(window)
  window.setTimeout = (fn, ms, ...args) => {
    if (ms !== 5000) return timer(fn, ms, ...args)
    reads.add(fn)
    return timer(fn, 600000, ...args)
  }
  window.poll = async () => {
    const pending = [...reads]
    reads.clear()
    await Promise.all(pending.map((f) => f()))
  }
  const raf = requestAnimationFrame.bind(window)
  window.frame = () => new Promise((resolve) => raf(resolve))
  const ctx = CanvasRenderingContext2D.prototype
  const clear = ctx.clearRect,
    ellipse = ctx.ellipse
  let drawing = false
  ctx.clearRect = function (...args) {
    if (this.canvas.classList.contains('strategy-orb')) {
      drawing = true
      if (window.capture) window.lights = []
    }
    return clear.apply(this, args)
  }
  window.captureLights = () => {
    window.capture = true
    ctx.ellipse = function (x, y, ...args) {
      if (window.capture && this.canvas.classList.contains('strategy-orb')) {
        const p = this.getTransform().transformPoint({ x, y })
        window.lights.push({ x: p.x, y: p.y })
      }
      return ellipse.call(this, x, y, ...args)
    }
  }
  window.requestAnimationFrame = (callback) =>
    raf((now) => {
      if (!window.sample) return callback(now)
      drawing = false
      const start = performance.now()
      callback(now)
      if (drawing) window.sample.push([now, performance.now() - start])
    })
})
const report = { chrome: browser.version(), baseline, cases: [] }
const canvas = page.locator('.strategy-orb')
const shot = (name) => page.screenshot({ path: output + '/' + name + '.png' })
const rows = page.locator('.st-ledger-row'),
  filter = page.locator('.st-filter input')
const active = '[data-approval-flight]'
const count = async () => page.locator(active).count()
const wait = async (n) =>
  page.waitForFunction((n) => Number(document.querySelector('.st-registry-total strong')?.textContent) === n, n)
const poll = async () => {
  await page.evaluate(async () => {
    await window.poll()
    await window.frame()
    await window.frame()
  })
  if (!unavailable) await wait(data.approved.length)
}
async function open(n, status) {
  data = snapshot(n, status)
  await page.goto('https://research.test/?t=' + time + '#research')
  await wait(n)
  await page.waitForTimeout(300)
}
function add(n = 1) {
  const at = timestamp()
  const more = Array.from({ length: n }, (_, i) => row(data.approved.length + i, at))
  data = { ...data, updatedAt: at, tested: data.tested + n, approved: [...more, ...data.approved] }
}
function summary(a) {
  const sorted = a.toSorted((a, b) => a - b)
  return [0.5, 0.95].map((q) => +sorted[Math.ceil(q * a.length) - 1].toFixed(2))
}
async function measure(n) {
  await cdp.send('HeapProfiler.collectGarbage')
  const heap = await cdp.send('Runtime.getHeapUsage')
  await page.evaluate(() => {
    window.sample = []
  })
  await page.waitForFunction(() => window.sample.length >= 102, null, { timeout: 14000 })
  const values = await page.evaluate(async () => {
    const draws = window.sample.slice(12, 102)
    window.sample = null
    const latency = []
    for (let i = 0; i < 20; i++) {
      await window.frame()
      const start = performance.now()
      document.querySelectorAll('.st-ledger-row')[i % 2].click()
      await window.frame()
      latency.push(performance.now() - start)
    }
    return { draws, latency }
  })
  const { draws, latency } = values
  report.cases.push({
    n,
    canvas: await canvas.evaluate((el) => [el.width, el.height]),
    heapMiB: +(heap.usedSize / 1048576).toFixed(2),
    draw: summary(draws.map((d) => d[1])),
    interval: summary(draws.slice(1).map((d, i) => d[0] - draws[i][0])),
    click: summary(latency),
  })
}
// The Factory can still publish a completed campaign after the controller reset it.
// Observe the entire return to Research, including frames before the next control GET.
async function returnToResearch(name, expectedMode, expectedRows, fail = false) {
  await page.locator('a[href="#flow"]').click()
  await canvas.waitFor({ state: 'detached' })
  const gate = Promise.withResolvers()
  controlGate = gate.promise
  controlFailed = fail
  await page.evaluate(() => {
    window.views = []
    window.observeDesk = new MutationObserver(() => {
      const orb = document.querySelector('.strategy-orb')
      if (!orb) return
      const view = {
        mode: orb.dataset.orbitMode,
        rows: document.querySelectorAll('.st-ledger-row').length,
        setup: !!document.querySelector('.st-record-details[data-selected-id]'),
        footer: !!document.querySelector('.st-orbit-footer'),
        canvases: document.querySelectorAll('.strategy-orb').length,
      }
      if (JSON.stringify(view) !== JSON.stringify(window.views.at(-1))) window.views.push(view)
    })
    window.observeDesk.observe(document.body, { childList: true, subtree: true, attributes: true })
  })
  const received = page.waitForResponse(res => res.url().endsWith('/strategies/status'))
  try {
    await page.locator('a[href="#research"]').click()
    await (await received).finished()
    await canvas.waitFor()
    await page.getByText('Consultando o controlador…').waitFor()
    await page.evaluate(async () => { await window.frame(); await window.frame() })
    if (name === 'reset') await shot('return-pending')
    assert.equal(await page.locator('.monitor-controls').count(), 0)
  } finally {
    gate.resolve()
    controlGate = undefined
  }
  await page.getByText('Consultando o controlador…').waitFor({ state: 'detached' })
  if (fail) await page.getByText(/Controle indisponível/).waitFor()
  if (name === 'reset') await shot('return-confirmed')
  const views = await page.evaluate(() => {
    window.observeDesk.disconnect()
    return window.views
  })
  report[name] = views
  assert.deepEqual(views, [{
    mode: expectedMode, rows: expectedRows, setup: expectedRows > 0, footer: expectedMode === 'coasting', canvases: 1,
  }], name)
  assert.equal(await count(), 0)
  controlFailed = false
}

async function navigation() {
  data = { ...snapshot(5), monitorStatus: 'waiting_approval' }
  controlOverride = {
    revision: 83, lastResetRevision: 83, campaignId: null, intent: null,
    lastCommand: { action: 'reset', requestId: 'reset', revision: 83, requestedAt: data.updatedAt },
  }
  await page.goto('https://research.test/#flow')
  await returnToResearch('coldStart', 'still', 0)
  await page.getByText('Pronto para nova pesquisa').waitFor()
  await returnToResearch('reset', 'still', 0)
  await returnToResearch('failedReadAfterReset', 'still', 0)
  controlOverride = { revision: 84, lastResetRevision: 83, campaignId: 'next' }
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
  await page.getByText('Aguardando a nova campanha.').first().waitFor()
  await returnToResearch('awaitingCampaign', 'still', 0)
  data = { ...data, campaignId: 'next' }
  await poll()
  await returnToResearch('active', 'coasting', 5)
  controlOverride.monitorPaused = true
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
  await page.locator('.strategy-orb[data-orbit-mode="still"]').waitFor()
  await returnToResearch('paused', 'still', 5)
  controlOverride = undefined
}

async function coverage() {
  await open(3, 'running')
  const factory = page.locator('[data-strategy-window="factory"]')
  const monitor = page.locator('[data-strategy-window="monitor"]')
  const summary = monitor.locator('.stock-report summary')
  const crypto = Object.fromEntries(Array.from({ length: 508 }, (_, i) => [
    (symbols[i] ?? 'COIN' + i) + 'USDT', { listingId: i + 1, revision: 'sim', launchTimeMs: time },
  ]))
  const instruments = Object.fromEntries(Array.from({ length: 254 }, (_, i) => {
    const symbol = 'STOCK' + i + 'USDT'
    return [symbol, { symbol, listingId: String(509 + i), exchange: 'bybit', environment: 'mainnet',
      underlyingId: symbol, marketClass: 'stock', session: { state: 'unknown' }, simulated: true }]
  }))
  const stockUniverse = {
    schema: 1, marketClass: 'mixed', assetClass: 'stock_perpetuals', revision: 'sim', filter: 'all',
    source: 'bybit', destination: 'bybit', mode: 'paper', environment: 'mainnet', accountId: 'sim',
    symbols: [...Object.keys(crypto), ...Object.keys(instruments)], instruments, crypto, cryptoRevision: 'sim',
    counts: { eligible: 762, approved: 3 }, classCounts: {}, mappings: instruments,
    exclusions: {}, aliases: {}, unmapped: {}, coverage: {},
  }
  data = { ...data, stockUniverse, total: 762, updatedAt: timestamp() }
  await poll()
  await summary.waitFor()
  const label = 'Cripto e perpétuos de ações · Bybit → Paper Bybit · 762 elegíveis'
  assert.equal(await summary.innerText(), label)
  const toggle = factory.locator('.st-factory-toggle')
  report.coverage = { onFactory: await toggle.count(), onMonitor: await summary.count() }
  await shot('coverage')
  if (baseline) {
    await toggle.click()
    await factory.locator('.stock-report[open]').waitFor()
    assert.equal(await canvas.count(), 0)
    return
  }
  assert.deepEqual(report.coverage, { onFactory: 0, onMonitor: 1 })
  assert((await summary.boundingBox()).y < (await monitor.locator('.st-ledger-count').boundingBox()).y)
  const orb = await canvas.elementHandle()
  await summary.press('Enter')
  const search = monitor.getByRole('searchbox', { name: 'Filtrar Cripto e perpétuos de ações' })
  await search.fill('STOCK253')
  await monitor.getByText('Bybit · STOCK253USDT · ID 762').first().waitFor()
  assert(await monitor.locator('.stock-table').evaluate(el => el.scrollWidth <= el.clientWidth))
  assert.equal(await filter.inputValue(), '')
  assert.equal(await orb.evaluate(el => el.isConnected), true)
  assert.equal(await canvas.getAttribute('data-orbit-mode'), 'mining')
  await shot('coverage-open')
  await summary.press('Space')
  await search.waitFor({ state: 'hidden' })
  await monitor.getByRole('button', { name: 'Float Monitor' }).click()
  await monitor.evaluate(el => { el.style.width = '330px'; el.style.left = '20px' })
  assert(await summary.evaluate(el => el.scrollWidth <= el.clientWidth))
  await monitor.screenshot({ path: output + '/coverage-narrow.png' })
  await monitor.getByRole('button', { name: 'Dock Monitor' }).click()
  for (const eligible of [0, null]) {
    data = { ...data, updatedAt: timestamp(), stockUniverse: { ...stockUniverse, counts: { eligible } } }
    await poll()
    assert.equal(await summary.innerText(), label.replace('762', eligible ?? '—'))
  }
  data = { ...snapshot(3, 'running'), contractResults: [] }
  await poll()
  assert.equal(await summary.count(), 0)
  await toggle.waitFor()
  const drawing = await canvas.boundingBox(), control = await toggle.boundingBox()
  assert(control.y >= drawing.y + drawing.height - 1)
  await toggle.click()
  await factory.getByText('Aguardando o primeiro contrato avaliado.').waitFor()
  data = { ...data, updatedAt: timestamp(), contractResults: [{ symbol: 'BTCUSDT', outcome: 'PASS', reason: '' }] }
  await poll()
  await factory.getByRole('table', { name: 'Resultados por contrato' }).getByText('BTCUSDT').waitFor()
  await factory.getByText('Voltar à animação').click()
  await canvas.waitFor()
}

async function exerciseDesk() {
  if (!baseline) await navigation()
  for (const n of quick ? [33] : [33, 128, 510]) {
    await open(n)
    assert.equal(await count(), 0)
    if (n === 33) await shot('orbit')
    if (!quick) await measure(n)
  }

  await open(33, 'running')
  await filter.fill('SOLUSDT')
  add()
  await poll()
  report.filteredLandingRows = await page.locator('.st-landing-row').count()
  if (baseline) assert.equal(report.filteredLandingRows, 1)
  else {
    assert.equal(report.filteredLandingRows, 0)
    assert.equal(await count(), 0)
    const factory = page.locator('[data-strategy-window="factory"]')
    assert.equal(await factory.locator('.st-factory-toggle').count(), 0)
    assert.equal(await factory.locator('.st-orbit-footer').count(), 0)
    await open(0, 'paused')
    assert.equal(await canvas.getAttribute('data-orbit-mode'), 'still')
    assert.equal(await canvas.getAttribute('data-motion'), 'auto')
    assert.equal(await factory.locator('.st-orbit-footer').count(), 0)
    await factory.screenshot({ path: output + '/idle.png' })
    // Check the bitmap in the same task that changes its dimensions. An
    // eventual screenshot would miss a blank frame before the next repaint.
    await canvas.evaluate((el) => {
      window.resizes = []
      const observer = new MutationObserver(() => {
        const { width, height } = el
        const strip = el.getContext('2d').getImageData(Math.floor(width / 2) - 2, 0, 5, height)
        window.resizes.push({ height, visible: strip.data.some((v, i) => i % 4 === 3 && v > 15) })
      })
      observer.observe(el, { attributeFilter: ['width', 'height'] })
    })
    for (const status of ['completed', 'paused']) {
      data = snapshot(0, status)
      await poll()
      const mode = status === 'paused' ? 'still' : 'coasting'
      await page.locator('.strategy-orb[data-orbit-mode="' + mode + '"]').waitFor()
    }
    await page.waitForFunction(() => window.resizes.length >= 2)
    report.resizes = await page.evaluate(() => window.resizes)
    assert.ok(report.resizes[0].height < report.resizes.at(-1).height)
    assert.ok(report.resizes.every((r) => r.visible), 'orbit disappeared when the footer changed')
    const selected = () => page.locator('.st-record-details').getAttribute('data-selected-id')
    const pinned = () => canvas.getAttribute('data-selection')
    const mode = async (name) => page.getByRole('button', { name, exact: true }).click()
    const sync = async () => {
      assert.ok(await pinned())
      assert.equal(await pinned(), await selected())
      assert.equal(await pinned(), await page.locator('.st-ledger-row.selected').getAttribute('data-strategy-id'))
    }
    await open(510)
    assert.doesNotMatch(await factory.innerText(), /arraste para girar/i)
    assert.equal(await factory.locator('.st-orbit-footer button').count(), 0)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.evaluate(() => window.captureLights())
    await canvas.press('Home')
    // The media change and Home each invalidate the static view. Let Home's
    // requested frame finish before counting unprompted animation frames.
    await page.evaluate(() => window.frame())
    await page.waitForFunction(() => window.lights?.length === 510)
    const light = await page.evaluate(() =>
      window.lights.find((p) => window.lights.filter((q) => Math.hypot(p.x - q.x, p.y - q.y) < 11).length >= 2),
    )
    assert.ok(light)
    await page.evaluate(() => {
      window.sample = []
    })
    await page.waitForTimeout(150)
    assert.equal(
      await page.evaluate(() => {
        const n = window.sample.length
        window.sample = null
        return n
      }),
      0,
    )
    const box = await canvas.boundingBox(),
      x = box.x + light.x,
      y = box.y + light.y
    await page.mouse.move(x, y)
    await page.locator('.st-orbit-tip').waitFor()
    assert.match(await page.locator('.st-pagination').innerText(), /^1–/)
    await page.mouse.down()
    await page.mouse.move(x + 32, y + 10)
    await page.mouse.move(x, y)
    await page.mouse.up()
    assert.equal(await pinned(), null)
    await page.mouse.click(x, y)
    await sync()
    const first = await pinned()
    await page.locator('.st-neighbors').click()
    await sync()
    assert.notEqual(await pinned(), first)
    await canvas.focus()
    const before = await pinned()
    await page.keyboard.press('ArrowRight')
    await sync()
    assert.notEqual(await pinned(), before)
    await page.keyboard.press('Escape')
    assert.equal(await pinned(), null)
    await filter.fill('solusdt')
    assert.equal(await canvas.getAttribute('data-points'), '10')
    await page.waitForFunction(() => window.lights.length === 10)
    const coords = () =>
      page.evaluate(() => window.lights.map((p) => p.x.toFixed(1) + '/' + p.y.toFixed(1)).sort())
    const a = await coords()
    await mode('Ordenar por PF líquido')
    await page.evaluate(() => window.frame())
    assert.deepEqual(await coords(), a)
    await mode(
      (await page.getByRole('button', { name: 'Next approved strategies' }).isDisabled())
        ? 'Previous approved strategies'
        : 'Next approved strategies',
    )
    assert.equal(await canvas.getAttribute('data-points'), '10')
    await rows.first().click()
    await sync()
    await mode('Próxima estratégia')
    await sync()
    const fromSetup = await pinned()
    await page.keyboard.press('ArrowLeft')
    await sync()
    assert.notEqual(await pinned(), fromSetup)
    await mode('Voltar')
    assert.equal(await pinned(), null)
    await mode('Ampliar')
    await sync()
    await filter.fill('absent')
    assert.equal(await selected(), null)
    assert.equal(await pinned(), null)
    assert.equal(await canvas.getAttribute('data-points'), '0')
    await filter.fill('')
    await page.evaluate(() => {
      window.capture = false
    })
    await page.emulateMedia({ reducedMotion: 'no-preference' })
    await open(33)
    await rows.last().click()
    await page.keyboard.press('ArrowRight')
    await sync()
    assert.equal(await page.evaluate(() => document.activeElement.dataset.strategyId), await selected())
    await page.keyboard.press('ArrowLeft')
    await sync()
    await canvas.press('Escape')
    await rows.nth(3).click()
    await sync()
    await page.waitForTimeout(720)
    assert.match(await page.locator('.st-lens').innerText(), /Amostra curta/)
    await shot('inspect')
    await page.setViewportSize({ width: 420, height: 850 })
    await canvas.scrollIntoViewIfNeeded()
    await page.waitForTimeout(180)
    await shot('narrow')
    const narrow = await canvas.boundingBox(),
      lens = await page.locator('.st-lens').boundingBox()
    assert.ok(
      lens.y > narrow.y + narrow.height * 0.3 &&
        lens.x >= narrow.x &&
        lens.x + lens.width <= narrow.x + narrow.width + 1,
    )
    await page.setViewportSize({ width: 1440, height: 810 })
    await open(12, 'running')
    const original = await selected()
    add()
    await poll()
    assert.equal(await count(), 1)
    const channel = page.locator(active + ' g')
    await page.waitForFunction(
      () => document.querySelector('[data-approval-flight] g path')?.getAttribute('d')?.length > 60,
    )
    const origin = await channel.getAttribute('transform')
    await page.locator('.st-receipt').waitFor()
    assert.notEqual(origin, await channel.getAttribute('transform'))
    assert.match(await page.locator('.st-receipt').innerText(), /Aprovada/i)
    await shot('approval')
    assert.equal(await selected(), original)
    await page.waitForSelector(active, { state: 'detached' })
    await poll()
    assert.equal(await count(), 0)
    add(6)
    await poll()
    assert.equal(await count(), 4)
    await page.waitForFunction(() => document.querySelectorAll('[data-landing]').length === 4)
    assert.ok(await page.locator('.st-monitor').evaluate((el) => +el.style.getPropertyValue('--heat') <= 0.14))
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.waitForSelector(active, { state: 'detached' })
    assert.equal(await count(), 0)
    assert.equal(await page.locator('[data-landing]').count(), 0)
    add()
    await poll()
    assert.equal(await count(), 0)
    await page.emulateMedia({ reducedMotion: 'no-preference' })
    // Simulate six expensive canvas draws to exercise Auto's fallback.
    await page.evaluate(() => {
      const ctx = CanvasRenderingContext2D.prototype
      const clear = ctx.clearRect,
        now = performance.now.bind(performance)
      let extra = 0
      performance.now = () => now() + extra
      ctx.clearRect = function (...args) {
        if (this.canvas.classList.contains('strategy-orb')) extra += 8
        return clear.apply(this, args)
      }
      window.restoreClock = () => {
        ctx.clearRect = clear
        performance.now = now
      }
    })
    await page.locator('.strategy-orb[data-motion="eco"]').waitFor()
    await page.evaluate(() => window.restoreClock())
    add()
    await poll()
    await page.locator('.st-receipt').waitFor()
    assert.equal(await channel.locator('path').last().getAttribute('d'), '')
    await mode('Next approved strategies')
    await page.waitForSelector(active, { state: 'detached' })
    await page.locator('.strategy-orb[data-motion="auto"]').waitFor()
    const current = await page.locator('.st-pagination').innerText()
    add()
    await poll()
    assert.equal(await count(), 0)
    assert.equal((await page.locator('.st-pagination').innerText()).split(' of ')[0], current.split(' of ')[0])
    await mode('Previous approved strategies')
    add()
    await poll()
    assert.equal(await count(), 1)
    await rows.first().evaluate((el) => {
      el.dataset.strategyId = 'recycled'
    })
    await page.waitForSelector(active, { state: 'detached' })
    assert.equal(await page.locator('.st-receipt').count(), 0)
    add()
    await poll()
    await mode('Focus Monitor')
    assert.equal(await count(), 0)
    await mode('Restore Monitor')
    await page.waitForTimeout(100)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    add()
    await poll()
    assert.equal(await count(), 0)
    await page.emulateMedia({ reducedMotion: 'no-preference' })
    await poll()
    assert.equal(await count(), 0)

    await mode('Float Monitor')
    const frame = page.locator('[data-strategy-window="monitor"]')
    const drag = async (selector, dx, dy) => {
      const box = await frame.locator(selector).boundingBox()
      const x = box.x + box.width / 2,
        y = box.y + box.height / 2
      await page.mouse.move(x, y)
      await page.mouse.down()
      await page.mouse.move(x + dx, y + dy, { steps: 3 })
      await page.mouse.up()
    }
    await drag('.sy-window-chrome', 50, 20)
    await drag('.strategy-resize', -225, -90)
    await drag('.sy-window-chrome', 168, 0)
    await page.waitForTimeout(90)
    add()
    await poll()
    await page.locator(active + '[visibility="visible"]').waitFor({ state: 'attached' })
    const from = await rows.first().boundingBox()
    await drag('.sy-window-chrome', 30, 44)
    await page.evaluate(async () => {
      await window.frame()
      await window.frame()
    })
    const to = await rows.first().boundingBox()
    assert.ok(to.y > from.y + 30)
    const end = await page.locator(active + ' > ellipse:last-child').getAttribute('transform')
    const [edge, center] = end.match(/[0-9.]+/g).map(Number)
    assert.ok(Math.abs(edge - to.x) < 3 && Math.abs(center - to.y - to.height / 2) < 1)
    await mode('Dock Monitor')
    await page.waitForSelector(active, { state: 'detached' })
    await page.evaluate(() => {
      const cover = document.createElement('div')
      cover.id = 'cover'
      cover.style.cssText = 'position:fixed;inset:0;z-index:1000'
      document.body.append(cover)
    })
    add()
    await poll()
    await page.waitForSelector(active, { state: 'detached' })
    await page.locator('#cover').evaluate((el) => el.remove())
    assert.equal(await page.locator('.st-receipt').count(), 0)
    unavailable = true
    await poll()
    unavailable = false
    add()
    await poll()
    assert.equal(await count(), 0)
    add()
    await poll()
    assert.equal(await count(), 1)
    data = snapshot(10)
    await poll()
    assert.equal(await count(), 0)
    assert.equal(await pinned(), null)
    await page.keyboard.press('Alt+3')
    await canvas.waitFor({ state: 'detached' })
    add()
    await page.keyboard.press('Alt+2')
    await wait(data.approved.length)
    assert.equal(await count(), 0)
    await rows.nth(2).click()
    await sync()
    await mode('Settings')
    await mode('Live · Bybit')
    const account = page.getByLabel('Execution account', { exact: true })
    await account.selectOption('north')
    await wait(6)
    assert.equal(await pinned(), null)
    await account.selectOption('south')
    await wait(4)
    assert.equal(await count(), 0)
    await mode('Paper')
    await page.keyboard.press('Escape')
    await wait(data.approved.length)
    await page.getByRole('tab', { name: 'Replay', exact: true }).click()
    await mode('Reproduzir campanha')
    await wait(0)
    await page.waitForSelector(active)
    assert.equal(await count(), 1)
  }
}

try {
  const coverageOnly = process.argv.includes('--coverage')
  if (!baseline || coverageOnly) await coverage()
  if (!coverageOnly) await exerciseDesk()
  assert.deepEqual(errors, [])
  console.log(JSON.stringify(report))
  await writeFile(output + '/report.json', JSON.stringify(report, null, 2) + '\n')
} catch (error) {
  await shot('failure')
  console.log(
    await page
      .locator('body')
      .innerText()
      .then((s) => s.slice(0, 500)),
  )
  throw error
} finally {
  await browser.close()
}
