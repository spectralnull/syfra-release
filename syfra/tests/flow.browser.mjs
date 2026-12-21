// Offline production bundle. Run with the bundle directory and an optional baseline flag.
import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
const dir = resolve(process.argv[2] || 'dist')
const baseline = process.argv.includes('--baseline')
const gravity = process.argv.includes('--gravity')
const commands = []
const quick = process.argv.includes('--quick')
const output = process.env.FLOW_REPORT || '.playwright/flow-' + (baseline ? 'before' : 'after')
await mkdir(output, { recursive: true })
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, headless: true,
  args: ['--disable-background-networking', '--disable-component-update', '--disable-sync'] })
const page = await browser.newPage({ viewport: { width: 1440, height: 720 }, deviceScaleFactor: 1,
  serviceWorkers: 'block', timezoneId: 'America/Sao_Paulo' })
page.setDefaultTimeout(4000)
const errors = []
page.on('pageerror', e => { errors.push(String(e)); console.error(e.message) })
const account = { id: 'fixture', alias: 'Desk', venue: 'bybit', environment: 'testnet', accountTag: 'fixture-1',
  mode: 'observe', connected: true, available: '82.1284', equity: '101.101438', realizedPnl: '4.2811',
  unrealizedPnl: '2.3011', walletDay: { all: '2.6189', manual: '-0.452', monitor: '3.0709' },
  orders: [], activity: [], fills: [], funding: [], positions: [] }
let time = Date.now() - 10000, cycle = 0
function advance() {
  account.lastReconciledMs = account.positionSnapshotMs = ++time
  account.positions = account.positionField.records.filter(r => !r.closedAt).map(r => ({ ...r, initialMargin: r.margin }))
}
function reset() {
  cycle++
  account.positionField = { divergent: false, events: [], records:
    ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'XRPUSDT', 'ADAUSDT'].map((symbol, i) => ({
      entryId: cycle + '-' + symbol, symbol, side: i % 2 ? 'short' : 'long', origin: i % 2 ? 'manual' : 'monitor',
      openedAt: time - 1000, closedAt: null, markPrice: '32', notional: String([875, 530, 602, 440, 360][i]),
      strategyId: 'Test', campaignId: 'desk', receiptId: 'sample', quantity: '2', entryPrice: '30',
      margin: '4', unrealizedPnl: ['.81', '-.34', '.57', '-.23', '.1'][i], leverage: '8', fillIds: [], orderIds: [],
    })) }
  account.equity = '101.101438'
  advance()
}
function close(indices, equity) {
  advance()
  for (const i of indices) {
    const row = account.positionField.records[i]
    const netPnl = ['4.2301', '-2.07', '0', null, '0.074'][i]
    Object.assign(row, { closedAt: time, netPnl, realizedPnl: '5', exitPrice: '33' })
    account.positionField.events.push({ kind: 'close', symbol: row.symbol, entryId: row.entryId,
      fillId: 'exit-' + row.entryId, time })
  }
  account.equity = equity
  advance()
}
reset()
let paper = null
let statusReads = 0
await page.route('**/*', async route => {
  const request = route.request(), url = new URL(request.url()), path = url.pathname
  if (url.origin !== 'http://flow.localhost') return route.abort()
  if (request.method() !== 'GET') {
    if (gravity && path === '/api/execution' && request.method() === 'POST') {
      const cmd = request.postDataJSON()
      if (cmd.intervention !== 'NET_DRAG' || cmd.requestId !== request.headers()['x-syfra-confirm'])
        errors.push('Unbound NET request')
      commands.push(cmd)
      return route.fulfill({ json: { paper: { revision: 1, activeWalletId: 'sim', wallets: [{ id: 'sim', positions: 1 }] },
        live: { revision: cycle, workerHeartbeatMs: Date.now(), accounts: [account] } } })
    }
    if (path === '/api/execution') errors.push('Unexpected execution write')
    return route.fulfill({ json: {} })
  }
  if (path === '/api/execution') {
    statusReads++
    return route.fulfill({ json: {
      paper: { revision: 1, activeWalletId: 'sim', wallets: [{ id: 'sim', positions: 1 }] },
      live: { revision: cycle, workerHeartbeatMs: Date.now() - 10, accounts: [account] },
    } })
  }
  if (path === '/api/strategies/portfolio') return route.fulfill({ json: paper || {
    mode: 'paper', walletId: 'sim', heartbeatAt: new Date(time).toISOString(), positions: [],
    history: [], trades: [], orders: [], signals: [], fills: [], errors: [],
  } })
  if (path === '/api/strategies/signals') return route.fulfill({ json: {
    status: 'waiting', events: [], campaignId: null, heartbeatAt: null, nextCursor: null,
  } })
  if (path.startsWith('/api/')) return route.fulfill({ json: {} })
  if (!/^\/(assets\/|fonts\/)?[\w.% -]*$/.test(path)) return route.abort()
  const file = path === '/' ? 'index.html' : decodeURIComponent(path.slice(1))
  const type = file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' :
    file === 'index.html' ? 'text/html' : 'application/octet-stream'
  return route.fulfill({ body: await readFile(dir + '/' + file).catch(() => Buffer.alloc(0)), contentType: type })
})

await page.addInitScript(() => {
  if (!location.search.includes('paper'))
    localStorage.setItem('syfra.execution-view.v1', JSON.stringify({
      venue: location.search.includes('bingx') ? 'bingx' : 'bybit', accountId: 'fixture',
    }))
  else localStorage.removeItem('syfra.execution-view.v1')
  // A pre-upgrade browser may still have visual overrides in storage.
  localStorage.setItem('syfra.positions.motion-override.v1', 'true')
  localStorage.setItem('syfra.positions.roi-thresholds.v1', '{"surge":2,"severe":-2}')
  // Drive the existing read callback without real timers, endpoint writes or a server.
  const interval = window.setInterval.bind(window)
  window.setInterval = (fn, ms, ...args) => {
    if (ms !== 5000) return interval(fn, ms, ...args)
    window.pollFlow = fn
    return interval(fn, 600000, ...args)
  }
  const raf = requestAnimationFrame.bind(window)
  let stats
  window.startSample = () => { stats = { frames: [], costs: [], clicks: [], commits: 0, long: 0 } }
  window.finishSample = () => { const done = stats; stats = null; return done }
  window.__REACT_DEVTOOLS_GLOBAL_HOOK__ = {
    supportsFiber: true, inject: () => 1, onCommitFiberUnmount() {},
    onCommitFiberRoot() { if (stats) stats.commits++ },
  }
  new PerformanceObserver(list => {
    if (stats) stats.long += list.getEntries().length
  }).observe({ type: 'longtask' })
  window.requestAnimationFrame = callback => raf(t => {
    if (!stats) return callback(t)
    if (stats.frames.at(-1) !== t) { stats.frames.push(t); stats.costs.push(0) }
    const start = performance.now()
    callback(t)
    if (stats) stats.costs[stats.costs.length - 1] += performance.now() - start
  })
  document.addEventListener('click', event => {
    const sample = stats
    if (sample) raf(() => sample.clicks.push(performance.now() - event.timeStamp))
  }, true)
})
const wallet = page.locator('.wt-window'), amount = wallet.locator('output')
const positions = page.locator('.pos-window')
const field = positions.getByRole('button', { name: /^field$/i })
const details = positions.getByRole('button', { name: /^details$/i })
const canvas = positions.locator('.ef-canvas')
const selectedSymbol = positions.locator('.pos-result strong')
const filter = positions.getByRole('searchbox')
const overlay = page.locator('[data-wallet-magnet]')
const shot = name => page.screenshot({ path: output + '/' + name + '.png' })
const read = () => page.evaluate(() => window.pollFlow())
const waitFor = css => page.locator(css).first().waitFor({ state: 'attached' })
const waitAmount = value => page.waitForFunction(v => document.querySelector('.wt-window output')?.textContent === v, value)
const fieldMoving = () => canvas.evaluate(async node => {
  await new Promise(requestAnimationFrame)
  const before = node.toDataURL()
  await new Promise(resolve => setTimeout(resolve, 200))
  return before !== node.toDataURL()
})
const report = { chrome: browser.version(), baseline }
const start = () => page.evaluate(() => window.startSample())
async function finish(name) {
  const stats = await page.evaluate(() => window.finishSample())
  const summary = values => {
    const a = values.sort((x,y) => x - y)
    return { n: a.length, p50: a[Math.floor(a.length / 2)], p95: a[Math.ceil(.95 * a.length) - 1] }
  }
  report[name] = { rafJs: summary(stats.costs), interval: summary(stats.frames.slice(1).map((t,i) => t - stats.frames[i])),
    clickToRaf: summary(stats.clicks), commits: stats.commits, longTasks: stats.long }
}
async function view() {
  const windowSize = await page.locator('[data-tool=wallet]').boundingBox()
  const scroll = await wallet.evaluate(el => [el.scrollWidth - el.clientWidth, el.scrollHeight - el.clientHeight])
  return { windowSize, scroll }
}
// Sample a vertical slice of the actual canvas. data-links counts positions, not strokes.
async function checkSingleFilament(expected) {
  await page.waitForFunction(color => {
    const el = document.querySelector('[data-wallet-magnet][data-links="1"]')
    if (!el?.width || !el.height) return false
    const pixels = el.getContext('2d').getImageData(Math.floor(el.width / 2), 0, 1, el.height).data
    let bands = 0, peak = 0, inside = false
    for (let i = 0; i < pixels.length; i += 4) {
      if (pixels[i + 3] > pixels[peak + 3]) peak = i
      const visible = pixels[i + 3] > 12
      if (visible && !inside) bands++
      inside = visible
    }
    const [r, g, b] = pixels.slice(peak, peak + 3)
    return bands === 1 && (color === 'red' ? r > g && r > b : g > r && g > b)
  }, expected)
}
async function checkPositions(showField) {
  assert.equal(await field.getAttribute('aria-pressed'), String(showField))
  assert.equal(await details.getAttribute('aria-pressed'), String(!showField))
  assert.equal(await canvas.isVisible(), showField)
  for (const selector of ['.pos-books', '.pos-detail', '.pos-registry', '.pos-latest']) {
    assert.equal(await positions.locator(selector).isVisible(), !showField, selector)
  }
  assert.equal(await positions.evaluate(el => el.scrollWidth - el.clientWidth), 0)
  if (showField) {
    const width = await positions.evaluate(el => el.clientWidth)
    const box = await canvas.boundingBox()
    assert.equal(box.width, width)
    assert.equal(box.y, (await positions.locator('.pos-field-slot').boundingBox()).y)
    assert.equal(await positions.locator('.execution-field :is(button, form, input, select, .ef-toolbar)').count(), 0)
    assert.doesNotMatch(await canvas.getAttribute('aria-keyshortcuts'), /Space/)
    assert.equal(await positions.evaluate(el => el.scrollHeight - el.clientHeight), 0)
  } else {
    await waitFor('[data-wallet-magnet][data-links="0"]')
  }
}
async function testGravity() {
  const lot = { symbol: 'BTCUSDT', quantity: 2, side: 'long', strategyId: 'test', campaignId: 'sim',
    openedMs: time - 1000, openedAt: new Date(time - 1000).toISOString(), entryPrice: 30 }
  paper = { mode: 'paper', walletId: 'sim', heartbeatAt: new Date(time).toISOString(), status: 'running',
    initialCapital: 100, availableMargin: 89, reservedMargin: 9, equity: 98, realized: -2, unrealized: 0,
    positions: [{ ...lot, markPrice: 30, margin: 9, pnl: 0 }], history: [], trades: [], orders: [],
    signals: [], fills: [], errors: [] }
  const net = page.locator('[data-wallet-net]')
  const phase = value => waitFor('.net-prompt[data-phase=' + value + ']')
  const drag = async () => {
    const r = await canvas.boundingBox(), n = await net.boundingBox()
    await page.mouse.move(r.x + r.width / 2, r.y + r.height / 2 - 16)
    await page.mouse.down()
    await page.mouse.move(n.x + n.width / 2, n.y + n.height / 2, { steps: 7 })
  }
  const returned = () => page.waitForFunction(() => !document.querySelector('[data-net-phase],.net-prompt'))
  await page.goto('http://flow.localhost/?paper#flow')
  await waitFor('[data-wallet-magnet][data-links="1"]')
  await drag()
  await page.mouse.up()
  await returned()
  await drag()
  await phase('armed')
  await page.keyboard.press('Escape')
  await page.mouse.up()
  await returned()
  await drag()
  await phase('armed')
  await page.mouse.move(100, 60)
  await page.mouse.up()
  await returned()
  assert.equal(commands.length, 0)
  // Exercise the most crowded saved desktop, including Executions and Manual.
  await page.evaluate(() => {
    const key = 'syfra.flow-layout.v5'
    const saved = JSON.parse(localStorage.getItem(key))
    for (const tile of Object.values(saved.windows)) tile.open = true
    localStorage.setItem(key, JSON.stringify(saved))
  })
  await page.reload()
  await waitFor('[data-wallet-magnet][data-links="1"]')
  for (const tool of ['wallet','positions','signals','executions','manual'])
    assert.ok(await page.locator('[data-tool=' + tool + ']').isVisible(), tool)
  report.activeWindows = 5
  assert.equal(await positions.locator('select').count(), 0)
  await page.setViewportSize({ width: 1360, height: 768 })
  await page.waitForTimeout(150)
  await start()
  await drag()
  await phase('armed')
  await shot('armed')
  await page.mouse.up()
  await phase('closing')
  await page.waitForTimeout(350)
  await finish('dragAuto')
  assert.equal(commands.length, 1)
  assert.equal(commands[0].walletId, 'sim')
  assert.equal(commands[0].openedMs, lot.openedMs)
  assert.equal(commands[0].quantity, '2')
  assert.equal(await amount.textContent(), '98.00')
  const at = new Date(++time).toISOString()
  Object.assign(paper, { positions: [], trades: [{ ...lot, closedAt: at, pnl: 2, fundingPending: false,
    closeRequestId: commands[0].requestId }], fills: [{ ...lot, action: 'close', time: at }],
    heartbeatAt: at, equity: 100, realized: 0 })
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
  await waitFor('[data-net-phase=absorb]')
  await waitFor('.wt-window output[data-impact=gain]')
  await waitAmount('100.00')
  for (const venue of ['bybit','bingx']) {
    reset()
    account.positionField.records = [account.positionField.records[1]]
    account.positionField.records[0].closeRef = 'f'.repeat(64)
    if (venue === 'bingx') Object.assign(account.positionField.records[0],
      { origin: 'monitor', symbol: 'GLM-USDT', positionId: 'venue-lifetime' })
    Object.assign(account, { venue, positionCloseSupported: true, netDragSupported: true,
      environment: venue === 'bingx' ? 'vst' : 'testnet' })
    time = Date.now() - 100
    advance()
    await page.goto('http://flow.localhost/?' + venue + '#flow')
    await waitFor('[data-wallet-magnet][data-links="1"]')
    await drag()
    await phase('armed')
    // Deactivate the target between arming and release.
    await net.evaluate(node => { node.style.visibility = 'hidden' })
    await page.mouse.up()
    await returned()
    await net.evaluate(node => { node.style.visibility = '' })
    await waitFor('[data-wallet-magnet][data-links="1"]')
    assert.equal(commands.length, venue === 'bybit' ? 1 : 2)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await canvas.press('Enter')
    await phase('armed')
    await canvas.press('Enter')
    await phase('review')
    await shot('review-' + venue)
    assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Cancelar')
    const before = commands.length
    await page.keyboard.press('Escape')
    await returned()
    await page.emulateMedia({ reducedMotion: 'no-preference' })
    await drag()
    await phase('armed')
    await page.mouse.up()
    await phase('review')
    assert.equal(commands.length, before)
    await page.getByRole('button', { name: 'Confirmar Live' }).click()
    await phase('closing')
    await page.waitForTimeout(300)
    assert.equal(commands.length, before + 1)
    const cmd = commands.at(-1)
    assert.equal(cmd.orderType, 'market')
    assert.equal(cmd.positionRef, 'f'.repeat(64))
    assert.equal(cmd.side, 'short')
    assert.equal(cmd.accountId, 'fixture')
    if (venue === 'bingx') {
      // The fill can arrive while the previous venue exposure is still published.
      const records = account.positionField.records
      account.manualTickets = [{ id: cmd.requestId, intervention: 'NET_DRAG', action: 'close',
        entryId: records[0].entryId, positionRef: cmd.positionRef, positionOrigin: 'monitor',
        symbol: 'GLMUSDT', side: cmd.side, quantity: '2.00', limitPrice: null, createdMs: time,
        status: 'submitted', orderStatus: 'awaiting-fills', filled: '2' }]
      account.positionField.records = []
      account.positionField.divergent = true
      account.positions = [{ ...account.positions[0], origin: 'unknown', closeRef: undefined }]
      await read()
      await waitFor('.pos-sync[data-sync=stale]')
      await phase('closing')
      await page.waitForTimeout(150)
      await shot('pending-fill')
      assert.equal(await overlay.getAttribute('data-links'), '0', 'duplicated closing lot in Positions')
      assert.equal(await overlay.getAttribute('data-net-phase'), 'closing')
      assert.match(await positions.locator('.pos-sync').innerText(), /GLM-USDT/)
      assert.equal(await page.locator('.wt-warning').count(), 0)
      assert.doesNotMatch(await positions.locator('.ef-summary').innerText(), /unattributed/i)
      assert.equal(await amount.getAttribute('data-impact'), '')
      await canvas.press('Enter')
      await read()
      assert.equal(commands.length, before + 1)
      account.positionField.records = records
      account.positionField.divergent = false
      delete account.manualTickets
    }
    close([0], '99')
    Object.assign(account.positionField.records[0], { netPnl: '-2', closeRequestId: cmd.requestId,
      intervention: 'NET_DRAG' })
    await read()
    await waitFor('[data-net-phase=absorb]')
    await waitFor('.wt-window output[data-impact=loss]')
    await waitAmount('99.00')
  }
  reset()
  time = Date.now() - 50
  account.positionField.records = [account.positionField.records[0]]
  account.positionField.records[0].closeRef = 'a'.repeat(64)
  advance()
  await page.reload()
  await waitFor('[data-wallet-magnet][data-links="1"]')
  await drag()
  await phase('armed')
  close([0], '103')
  await read()
  await waitFor('[data-wallet-transfer]')
  await page.mouse.up()
  await waitAmount('103.00')
  assert.equal(commands.length, 3)
  report.externalDuringDrag = 'meteor'

  // An actual residual must replace the suspended nucleus, with reduced motion.
  reset()
  time = Date.now() - 100
  const manual = account.positionField.records[1]
  Object.assign(manual, { closeRef: 'c'.repeat(64), positionId: 'manual-v1' })
  account.positionField.records = [manual]
  advance()
  await page.reload()
  await waitFor('[data-wallet-magnet][data-links="1"]')
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await canvas.press('Enter')
  await phase('armed')
  await canvas.press('Enter')
  await phase('review')
  await page.getByRole('button', { name: 'Confirmar Live' }).click()
  await phase('closing')
  await waitFor('[data-net-phase=closing]')
  const request = commands.at(-1)
  account.manualTickets = [{ id: request.requestId, action: 'close', intervention: 'NET_DRAG',
    entryId: manual.entryId, positionRef: request.positionRef, positionOrigin: 'manual',
    symbol: manual.symbol, side: manual.side, quantity: '2', limitPrice: null, createdMs: time,
    status: 'submitted', orderStatus: 'partial', filled: '1.5' }]
  account.positionField.records = []
  account.positionField.divergent = true
  account.positions = [{ ...account.positions[0], quantity: '0.5', origin: 'unknown', closeRef: undefined }]
  await read()
  await waitFor('.pos-sync[data-sync=stale]')
  await waitFor('[data-wallet-magnet][data-links="1"]:not([data-net-phase])')
  await phase('closing')
  assert.match(await positions.locator('.ef-summary').innerText(), /unattributed/i)
  assert.equal(await amount.getAttribute('data-impact'), '')
  await shot('partial')
  // Fresh venue positions remain authoritative even while fill history is unavailable.
  Object.assign(account, { entryHold: 'fill-history-pending', error: 'BingX fill history unavailable.',
    positionCloseSupported: false })
  advance()
  account.positions = [{ ...manual, initialMargin: manual.margin, quantity: '0.5', origin: 'unknown', closeRef: undefined }]
  await read()
  await waitFor('.pos-sync[data-sync=ready]')
  await page.waitForTimeout(100)
  await phase('closing')
  assert.equal(await overlay.getAttribute('data-net-phase'), null, 'duplicated residual during fill history recovery')
  Object.assign(account, { entryHold: null, error: null, positionCloseSupported: true })
  account.manualTickets[0].orderStatus = 'cancelled'
  account.positionField.divergent = false
  account.positionField.records = [{ ...manual, quantity: '0.5' }]
  advance()
  await read()
  await phase('error')
  assert.match(await page.locator('.net-prompt').innerText(), /parcial/)
  assert.equal(commands.length, 4)
  report.reconciliation = { pending: 'single orbit', partial: 'remaining exposure', repeatedOrders: 0 }
  report.gravity = { simulatedRequests: commands.length, destinations: ['paper', 'bybit', 'bingx'] }
}

// Include both scroll containers in the visibility check. A non-empty DOM
// rectangle (and even keyboard focus) can still be entirely clipped.
async function fullyVisible(selector) {
  await page.locator(selector).evaluate(element => new Promise((resolve, reject) => {
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.intersectionRatio < .99) return
      observer.disconnect()
      clearTimeout(timer)
      resolve(true)
    }, { threshold: [.99] })
    const timer = setTimeout(() => {
      observer.disconnect()
      reject(new Error('Clipped control: ' + element.outerHTML.slice(0, 140)))
    }, 1500)
    observer.observe(element)
  }))
}

async function testFieldAndWallet() {
  const before = commands.length
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  await page.evaluate(() => localStorage.removeItem('syfra.flow-layout.v5'))
  await page.setViewportSize({ width: 1440, height: 720 })
  Object.assign(account, { venue: 'bybit', environment: 'testnet', manualTickets: [],
    netDragSupported: true, positionCloseSupported: true })
  time = Date.now() - 100
  reset()
  const lot = account.positionField.records[0]
  lot.closeRef = 'f'.repeat(64)
  account.positionField.records = [lot]
  advance()
  await page.goto('http://flow.localhost/?visual#flow')
  await waitFor('[data-wallet-magnet][data-links="1"]')
  await details.click()
  await positions.getByRole('tab', { name: /CLOSED/ }).click()
  await field.click()
  await waitFor('[data-wallet-magnet][data-links="1"]')
  await canvas.press('Enter')
  await page.waitForFunction(() => document.querySelector('.ef-selection')?.textContent === 'BTCUSDT LONG')
  assert.equal(await page.locator('.net-prompt').count(), 0)

  // Inspect the text actually painted by the flying body, independently of the DOM summary.
  await overlay.evaluate(el => {
    const ctx = el.getContext('2d'), draw = ctx.fillText.bind(ctx)
    ctx.fillText = (text, ...args) => { window.lastDragLabel = text; draw(text, ...args) }
  })
  const rect = await canvas.boundingBox()
  const x = rect.x + rect.width / 2, y = rect.y + rect.height / 2 - 16
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x + 70, y, { steps: 6 })
  await page.waitForFunction(() => window.lastDragLabel?.includes('+0.81 USDT'))
  for (const [pnl, expected] of [['-1.12', '-28.0% ROI · -1.12 USDT'], ['0.00001', '+0.00025% ROI · +0.00001 USDT']]) {
    lot.unrealizedPnl = pnl
    advance()
    await read()
    await page.waitForFunction(value => window.lastDragLabel?.includes(value), expected)
  }
  await page.keyboard.press('Escape')
  await page.mouse.up()
  await page.waitForFunction(() => !document.querySelector('[data-net-phase]'))

  for (const [width, height] of [[360, 780], [390, 844], [768, 900]]) {
    await page.setViewportSize({ width, height })
    await page.reload()
    await waitFor('[data-wallet-magnet][data-links="1"]')
    await fullyVisible('.wt-environment')
    await canvas.press('Enter')
    await fullyVisible('.net-prompt[data-phase=armed]')
    await canvas.press('Enter')
    await fullyVisible('.net-prompt[data-phase=review]')
    await fullyVisible('.net-prompt button:first-child')
    await fullyVisible('.net-prompt button:last-child')
    assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Cancelar')
    await shot('review-' + width)
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => !document.querySelector('[data-net-phase], .net-prompt'))
  }
  account.positionField.records = Array.from({ length: 16 }, (_, i) => ({
    ...lot, symbol: 'COIN' + String(i + 1).padStart(2, '0') + 'USDT', entryId: 'entry-' + i,
    closeRef: i.toString(16).repeat(64),
  }))
  advance()
  for (const [width, height] of [[1440, 720], [360, 780]]) {
    await page.setViewportSize({ width, height })
    await page.reload()
    await waitAmount('101.1014')
    await details.click()
    for (const selector of ['.pos-table-scroll', '.pos-detail'])
      await positions.locator(selector).evaluate(el => { el.scrollTop = el.scrollHeight })
    await positions.getByRole('button', { name: 'Next positions' }).click()
    assert.equal(await selectedSymbol.textContent(), 'COIN09USDT')
    await fullyVisible('.pos-result strong')
    await fullyVisible('tr[data-selected=true] button')
    await field.click()
    await waitFor('[data-wallet-magnet][data-links="16"]')
    await canvas.press('Home')
    await details.click()
    assert.equal(await selectedSymbol.textContent(), 'COIN01USDT')
    await fullyVisible('.pos-result strong')
    await fullyVisible('tr[data-selected=true] button')
  }
  assert.equal(commands.length, before)
  report.fieldAndWallet = 'pass'
}
try {
  if (gravity) {
    await testGravity()
    await testFieldAndWallet()
  } else await standardFlow()
  assert.deepEqual(errors, [])
  console.log(JSON.stringify(report, null, 2))
  await writeFile(output + '/report.json', JSON.stringify(report, null, 2))
} catch (error) {
  await shot('failure')
  throw error
} finally {
  await browser.close()
}

async function standardFlow() {
  await page.goto('http://flow.localhost/#flow')
  await waitAmount('101.1014')
  await waitFor('[data-wallet-magnet][data-links="5"]')
  await page.waitForTimeout(330)
  report.layout = await view()
  report.field = await canvas.boundingBox()
  await shot('initial')
  if (!baseline) {
    assert.deepEqual(report.layout.scroll, [0, 0])
    assert.equal(await amount.getAttribute('title'), '101.101438 USDT')
    assert.equal(await wallet.locator('footer, .wt-receipt').count(), 0)
    assert.doesNotMatch(await wallet.textContent(), /Balance confirmed/)
    assert.match(await wallet.locator('.wt-context strong').getAttribute('title'), /UTC/)
    await checkPositions(true)
    assert.ok(report.field.height > (await positions.boundingBox()).height * .6)
    await canvas.press('Space')
    assert.equal(await fieldMoving(), true)
    await details.press('Enter')
    await checkPositions(false)
    await positions.getByRole('button', { name: /^Select ETHUSDT/ }).click()
    assert.equal(await selectedSymbol.textContent(), 'ETHUSDT')
    await shot('details')
    await filter.fill('ETH')
    await field.click()
    await checkPositions(true)
    await waitFor('[data-wallet-magnet][data-links="5"]')
    assert.match(await canvas.getAttribute('aria-label'), /5 open/)
    await details.click()
    assert.equal(await filter.inputValue(), 'ETH')
    assert.equal(await selectedSymbol.textContent(), 'ETHUSDT')
    await positions.getByRole('tab', { name: /CLOSED/ }).click()
    await field.click()
    await waitFor('[data-wallet-magnet][data-links="5"]')
    await details.click()
    assert.equal(await positions.getByRole('tab', { selected: true }).textContent(), 'CLOSED [0]')
    await field.click()
    // The first body in this five-column layout is BTC, independent of the registry sort.
    await canvas.click({ position: { x: report.field.width / 10, y: report.field.height / 2 - 16 } })
    await details.click()
    assert.equal(await selectedSymbol.textContent(), 'BTCUSDT')
    assert.equal(await positions.getByRole('tab', { selected: true }).textContent(), 'OPEN [5]')
    await page.getByRole('button', { name: 'Focus Positions' }).click()
    await shot('focused-details')
    await field.click()
    await checkPositions(true)
    await shot('focused-field')
    await page.getByRole('button', { name: 'Restore Positions' }).click()
    // With a single open position the canvas must show exactly one signed connection.
    const records = account.positionField.records
    const eth = records[1]
    account.positionField.records = [eth]
    const original = eth.unrealizedPnl
    for (const [pnl, color] of [[original, 'red'], ['.0041', 'green'], [original, 'red']]) {
      eth.unrealizedPnl = pnl
      advance()
      await read()
      await checkSingleFilament(color)
    }
    report.singleFilament = 'pass'
    account.positionField.records = records
    advance()
  }
  // Both builds use identical saved tile and float dimensions during measurement.
  await page.evaluate(() => {
    const key = 'syfra.flow-layout.v5'
    const saved = JSON.parse(localStorage.getItem(key))
    saved.windows.wallet.rect.height = .4
    saved.windows.executions.open = true
    saved.splitX = 1 - 540 / 1412
    saved.splitY = 278 / 610
    localStorage.setItem(key, JSON.stringify(saved))
  })
  await page.reload()
  await waitFor('[data-wallet-magnet][data-links="5"]')
  await waitFor('[data-tool="executions"]')
  await page.waitForTimeout(350)
  report.benchmark = await view()
  await start()
  await page.waitForTimeout(quick ? 200 : 1800)
  await finish('idle')
  close([0], '100.5011')
  await start()
  await read()
  await waitFor('[data-wallet-transfer]')
  assert.equal(await amount.textContent(), '101.1014')
  await page.waitForTimeout(620)
  await shot('flight')
  await waitFor('.wt-window output[data-impact="gain"]')
  await page.waitForTimeout(120)
  await shot('impact')
  await waitAmount('100.5011')
  await page.waitForTimeout(600)
  close([1], '100.6012')
  await read()
  await waitFor('.wt-window output[data-impact="loss"]')
  await waitAmount('100.6012')
  await page.waitForTimeout(580)
  await finish('impact')
  assert.equal(await amount.textContent(), '100.6012')
  assert.equal(await overlay.evaluate(el => getComputedStyle(el).pointerEvents), 'none')
  if (!quick) {
    await page.getByRole('button', { name: 'Float Wallet' }).click()
    await page.waitForTimeout(260)
    close([2, 3], '101.1012')
    await start()
    await read()
    const frame = page.locator('[data-tool=wallet]')
    for (const selector of ['.sy-window-chrome', '.sy-resize-handle']) {
      const box = await frame.locator(selector).boundingBox()
      const x = box.x + box.width/2, y = box.y + box.height/2
      await page.mouse.move(x, y)
      await page.mouse.down()
      await page.mouse.move(x-90, y+48, { steps: 21 })
      await page.mouse.move(x, y, { steps: 21 })
      await page.mouse.up()
    }
    for (let i = 0; i < 8; i++) {
      await frame.locator('h2').click()
      await page.waitForTimeout(32)
    }
    await waitAmount('101.1012')
    await finish('drag')
    await page.getByRole('button', { name: 'Dock Wallet' }).click()
    const session = await page.context().newCDPSession(page)
    async function heap() {
      await session.send('HeapProfiler.collectGarbage')
      return (await session.send('Runtime.getHeapUsage')).usedSize
    }
    report.heapBefore = await heap()
    for (let i = 0; i < 100; i++) {
      reset()
      await read()
      await page.evaluate(() => new Promise(requestAnimationFrame))
      close([0], '101.1012')
      await read()
      await page.evaluate(() => new Promise(requestAnimationFrame))
    }
    await page.waitForTimeout(2500)
    report.heapAfter = await heap()
    await waitAmount('101.1012')
    assert.equal(await page.locator('[data-wallet-transfer]').count(), 0)
    assert.equal(await overlay.count(), 1)
  }
  advance()
  account.equity = '80'
  await read()
  await waitAmount('80.00')
  account.positionSnapshotMs -= 10
  account.equity = '7'
  await read()
  await page.waitForTimeout(800)
  report.regression = await amount.textContent()
  if (!baseline) {
    assert.equal(report.regression, '80.00')
    const noFlight = async () => assert.equal(await page.locator('[data-wallet-transfer]').count(), 0)
    const receipt = wallet.locator('.wt-context [role="status"]')
    assert.equal(await wallet.locator('.wt-context button, .wt-core > span').count(), 0)
    assert.equal(await wallet.locator('[data-wallet-net]').count(), 1)
    reset()
    await read()
    await waitAmount('101.1014')
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await waitFor('[data-wallet-magnet][data-links="5"]')
    assert.equal(await fieldMoving(), false)
    close([0, 1, 2], '101.1012')
    await read()
    await waitAmount('101.1012')
    await noFlight()
    assert.match(await receipt.textContent(), /SOLUSDT.*0.00/)
    assert.match(await wallet.locator('.wt-context strong').getAttribute('title'), /SOLUSDT.*0.00/)
    assert.equal(await wallet.locator('footer, .wt-receipt').count(), 0)
    await page.emulateMedia({ reducedMotion: 'no-preference' })
    await page.evaluate(() => new Promise(requestAnimationFrame))
    await noFlight()
    reset()
    await read()
    await waitAmount('101.1014')
    await details.click()
    await positions.getByRole('button', { name: /^Select ADAUSDT/ }).click()
    await field.click()
    await waitFor('[data-wallet-magnet][data-links="5"]')
    // A confirmed exit from a different lot also departs from the visible portfolio.
    close([3], '102')
    await read()
    await waitFor('[data-wallet-transfer]')
    await waitFor('.wt-window output[data-impact="unknown"]')
    assert.match(await receipt.textContent(), /XRPUSDT.*N\/A/)
    await waitAmount('102.00')
    // Closing the selected ADA lot keeps Field open and shows the remaining portfolio.
    close([4], '103')
    await read()
    await waitFor('[data-wallet-transfer]')
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await waitAmount('103.00')
    await noFlight()
    await checkPositions(true)
    await waitFor('[data-wallet-magnet][data-links="3"]')
    await page.emulateMedia({ reducedMotion: 'no-preference' })
    await page.waitForTimeout(1000)
    assert.equal(await amount.getAttribute('data-impact'), '')
    await details.click()
    await checkPositions(false)
    assert.equal(await selectedSymbol.textContent(), 'ADAUSDT')
    close([0], '104')
    await read()
    await waitFor('.wt-window output[data-impact="gain"]')
    await noFlight()
    await waitAmount('104.00')
    await field.click()
    await waitFor('[data-wallet-magnet][data-links="2"]')
    await noFlight()
    for (const tag of ['fixture-2', 'fixture-1']) {
      account.accountTag = tag
      advance()
      await read()
      await page.waitForFunction(() => document.querySelector('.wt-context [role="status"]')?.textContent === '')
      await noFlight()
    }
    reset()
    await read()
    await waitFor('[data-wallet-magnet][data-links="5"]')
    close([1], '99.37')
    await read()
    await waitFor('[data-wallet-transfer]')
    await page.getByRole('button', { name: 'Focus Positions' }).click()
    await noFlight()
    await page.getByRole('button', { name: 'Restore Positions' }).click()
    await waitAmount('99.37')
    assert.equal(await amount.getAttribute('data-impact'), '')
    await page.locator('.flow-notification').getByRole('button', { name: /ETHUSDT.*Position closed/ }).click()
    await positions.getByRole('table', { name: 'Closed positions' }).waitFor()
    await checkPositions(false)
    assert.equal(await selectedSymbol.textContent(), 'ETHUSDT')
    await page.setViewportSize({ width: 1920, height: 930 })
    await page.evaluate(() => localStorage.removeItem('syfra.flow-layout.v5'))
    await page.reload()
    await waitAmount('99.37')
    await page.waitForTimeout(300)
    report.wide = await view()
    assert.deepEqual(report.wide.scroll, [0, 0])
    await shot('wide')
    await details.click()
    await checkPositions(false)
    await shot('wide-details')
    await field.click()
    await page.setViewportSize({ width: 360, height: 780 })
    await page.waitForTimeout(300)
    report.narrow = await view()
    assert.equal(report.narrow.scroll[0], 0)
    await shot('narrow')
    await checkPositions(true)
    await details.click()
    await checkPositions(false)
    assert.ok(await selectedSymbol.evaluate(el => el.getBoundingClientRect().bottom <=
      el.closest('.pos-detail').getBoundingClientRect().bottom))
    await shot('narrow-details')
    await page.setViewportSize({ width: 1440, height: 720 })
    const lot = { symbol: 'BTCUSDT', quantity: 2, side: 'long', strategyId: 'test', campaignId: 'sim',
      openedMs: time - 1000, openedAt: new Date(time - 1000).toISOString(), entryPrice: 30 }
    paper = { mode: 'paper', walletId: 'sim', heartbeatAt: new Date(time).toISOString(), status: 'running',
      initialCapital: 100, availableMargin: 89, reservedMargin: 9, equity: 98, realized: -2, unrealized: 0,
      positions: [{ ...lot, markPrice: 30, margin: 9, pnl: 0 }], history: [], trades: [], orders: [],
      signals: [], fills: [], errors: [] }
    await page.goto('http://flow.localhost/?paper#flow')
    await waitAmount('98.00')
    await waitFor('[data-wallet-magnet][data-links="1"]')
    assert.equal(await positions.getByRole('button', { name: /Fechar/ }).count(), 0)
    await details.click()
    await positions.getByRole('button', { name: 'Fechar posição', exact: true }).click()
    await positions.getByText('Confirmar fechamento em paper').waitFor()
    await field.click()
    await waitFor('[data-wallet-magnet][data-links="1"]')
    assert.equal(await positions.locator('.pos-close-review').count(), 0)
    const at = new Date(++time).toISOString()
    Object.assign(paper, { positions: [], trades: [{ ...lot, closedAt: at, pnl: 2, fundingPending: false }],
      fills: [{ ...lot, action: 'close', time: at }], heartbeatAt: at, equity: 100, realized: 0 })
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
    await waitFor('[data-wallet-transfer]')
    await waitFor('.wt-window output[data-impact="gain"]')
    await waitAmount('100.00')
    assert.match(await receipt.textContent(), /BTCUSDT.*Monitor.*\+2.00/)
    await checkPositions(true)
    await positions.getByText('No open positions', { exact: true }).waitFor()
    assert.deepEqual(await canvas.boundingBox(), await positions.locator('.pos-field-slot').boundingBox())
    await shot('empty-field')
    await details.click()
    await checkPositions(false)
    assert.equal(await positions.getByRole('tab', { selected: true }).textContent(), 'CLOSED [1]')
    assert.equal(await selectedSymbol.textContent(), 'BTCUSDT')
    report.paper = 'pass'
    await page.evaluate(() => {
      const key = 'syfra.flow-layout.v5'
      const saved = JSON.parse(localStorage.getItem(key))
      saved.windows.executions.open = true
      saved.windows.manual.open = false
      saved.executionTab = 'Orders'
      localStorage.setItem(key, JSON.stringify(saved))
    })
    reset()
    Object.assign(account, { venue: 'bingx', environment: 'vst', mode: 'live' })
    await page.goto('http://flow.localhost/?bingx#flow')
    await waitFor('[data-wallet-magnet][data-links="5"]')
    await page.waitForTimeout(300)
    const closing = { id: 'sim-close', clientId: 'sim-exit', action: 'close', symbol: 'BTCUSDT',
      side: 'long', quantity: '2', filled: '0', limitPrice: null, status: 'submitted', orderStatus: 'open', createdMs: time }
    account.manualTickets = [closing]
    advance()
    await read()
    const pendingClose = page.getByText('Aguardando confirmação da saída', { exact: true })
    await pendingClose.waitFor()
    assert.ok(await pendingClose.evaluate(el => el.getBoundingClientRect().right <=
      el.closest('.execution-table').getBoundingClientRect().right))
    await noFlight()
    assert.equal(await amount.textContent(), '101.1014')
    await shot('pending-close')
    // The regular five-second timer is suspended. Only a follow-up GET can pick up this fill.
    const pendingReads = statusReads
    Object.assign(closing, { orderStatus: 'filled', filled: '2' })
    close([0], '102')
    await waitFor('[data-wallet-transfer]')
    await waitAmount('102.00')
    await waitFor('[data-wallet-magnet][data-links="4"]')
    await page.waitForTimeout(1200)
    assert.equal(statusReads - pendingReads, 1)
    account.error = 'BingX private stream changed during reconciliation. A fresh account read is required.'
    advance()
    await read()
    await positions.locator('.pos-sync').getByText(/Conferindo ordens/).waitFor()
    assert.match(await wallet.locator('.wt-warning').textContent(), /Conferindo ordens/)
    assert.match(await page.locator('[data-tool="executions"] .pp-error').textContent(), /Conferindo ordens/)
    const staleReads = statusReads
    await shot('reconciling')
    await page.waitForTimeout(4100)
    assert.equal(statusReads - staleReads, 3)
    account.error = null
    advance()
    await read()
    await waitFor('.wt-context strong[data-sync="ready"]')
    await noFlight()
    report.marketClose = 'pass'
    // A failed historical funding page must not imply that the latest book is missing.
    const records = account.positionField.records
    account.positionField.records = []
    time = Date.now() - 1000
    Object.assign(account, { positionCloseSupported: true, walletDay: null,
      historyBackfillIssue: { symbol: 'ETH-USDT',
        reason: 'BingX GET /openApi/swap/v2/user/income: API code 109400 (invalid timestamp parameter)' } })
    advance()
    await read()
    await positions.locator('.pos-sync').getByText('HISTORY', { exact: true }).waitFor()
    await positions.locator('.ef-empty').waitFor()
    assert.equal(await positions.locator('.ef-empty').textContent(), 'No open positions')
    assert.equal(await wallet.locator('.wt-context strong').textContent(), 'History')
    assert.match(await wallet.locator('.wt-warning').textContent(), /ETH-USDT.*109400/)
    assert.equal(await amount.textContent(), '102.00')
    assert.equal(await wallet.locator('.wt-summary dd').first().textContent(), 'N/A')
    await shot('archive-only')
    account.positionField.records = records
    delete account.historyBackfillIssue
    delete account.positionCloseSupported
    advance()
    await read()
    await waitFor('.wt-context strong[data-sync="ready"]')
    await noFlight()
    report.archiveRecovery = 'pass'
    Object.assign(account, { venue: 'bybit', environment: 'testnet', mode: 'observe', manualTickets: [] })
    await page.addInitScript(() => {
      const original = HTMLCanvasElement.prototype.getContext
      HTMLCanvasElement.prototype.getContext = function(...args) {
        return this.closest('.wt-window') ? null : original.apply(this, args)
      }
    })
    reset()
    await page.goto('http://flow.localhost/?fallback#flow')
    await waitAmount('101.1014')
    // AccountWorkspace starts another read when the first response binds the account.
    await page.waitForTimeout(300)
    close([1], '97')
    await read()
    await waitAmount('97.00')
    assert.match(await receipt.textContent(), /ETHUSDT.*Manual.*-2.07/)
    await noFlight()
    report.withoutCanvas = 'pass'
  }
}
