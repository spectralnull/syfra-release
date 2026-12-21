// Exercise the actual Research workspace against an isolated simulated controller.
import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
const dir = resolve(process.argv[2] || 'dist')
const output = process.env.FACTORY_REPORT || '.playwright/actions'
await mkdir(output, { recursive: true })
const browser = await chromium.launch({
  executablePath: process.env.CHROME_PATH,
  args: ['--disable-background-networking', '--disable-component-update', '--disable-sync'],
})
const page = await browser.newPage({
  viewport: { width: 1440, height: 810 }, serviceWorkers: 'block', timezoneId: 'America/Sao_Paulo',
})
page.setDefaultTimeout(5000)
const errors = [], posts = []
const editor = process.argv.includes('--editor')
let editorRecord
page.on('pageerror', (error) => errors.push(error.message))
const campaignId = 'sample.bybit.' + 'x'.repeat(74)
const requestId = 'e13b9423-68de-482f-8472-c0d56598c406'
const at = '2026-11-14T19:00:00Z'
const target = { venue: 'paper', accountId: 'sim' }
const record = {
  requestId, text: 'Teste local', version: 1, status: 'accepted', target,
  message: 'Pedido simulado.', receipt: { requestId, revision: 7, campaignId },
}
const snapshot = {
  campaignId, updatedAt: at, approved: [], testing: [], tested: 3, total: 3, processed: 3,
  factoryStatus: 'running', monitorStatus: 'running', monitorApproved: 0, monitorUpdatedAt: at,
  timeframe: '15m', oosDays: 180, conditions: [], rule: 'Simulação', recordingAvailable: true,
}
const events = ['FAIL', 'PASS', 'FAIL'].map((outcome, i) => ({
  at, outcome, strategy: {
    name: 'sample', id: 'sample-' + i, symbol: ['BTCUSDT','ETHUSDT','SOLUSDT'][i], conditions: [],
    holdBars: 8, drawdownPct: 1, profitFactor: 1.2, trades: 5, zoneSource: null, monitor: null, approvedAt: at,
  },
}))
let control = {
  available: true, revision: 7, campaignId, intent: 'start', paperEntries: true,
  lastCommand: { action: 'research', requestId, revision: 7, requestedAt: at },
  monitorControlSupported: true, paperWalletId: 'sim', monitorPaused: false,
  factory: { state: 'running', appliedRevision: 7 }, executor: { state: 'waiting_approval', appliedRevision: 7 },
  admission: { state: 'accepting', appliedRevision: 7 },
  liveService: { state: 'active', bingxProtection: true, bingxOrderTypes: true },
}
let recording = { initial: snapshot, events, workers: 2 }
let unavailable = false, hold, wallet = 'sim'
await page.addInitScript((id) => localStorage.setItem('syfra.last-research.v1:paper', id), requestId)
await page.route('**/*', async (route) => {
  const request = route.request(), { origin, pathname } = new URL(request.url())
  if (origin !== 'https://research.test') return route.abort()
  const send = (json, status = 200) => route.fulfill({ json, status })
  if (request.method() !== 'GET') {
    if (editor && pathname === '/api/strategies/research') {
      const op = request.postDataJSON()
      posts.push({ op, scope: request.headers()['x-syfra-campaign-scope'] })
      if (posts.length === 1) return send({ code: 'cpu_confirmation_required',
        campaigns: [{ venue: 'bingx', accountId: 'test', environment: 'vst', cores: 3 }] }, 409)
      if (op.text === 'Próxima tese') return send({ code: 'campaign_scope_changed',
        target: { venue: 'bingx', accountId: 'test', environment: 'vst' } }, 409)
      editorRecord = op.answer
        ? { ...record, version: 2, requestId: op.requestId, text: op.text, receipt: { ...record.receipt, requestId: op.requestId } }
        : { requestId: op.requestId, text: op.text, version: 1, status: 'clarification', message: 'Qual destino?', target }
      return send(editorRecord)
    }
    if (pathname === '/api/strategies/control' || pathname === '/api/strategies/period') {
      const op = request.postDataJSON()
      posts.push({ op, scope: request.headers()['x-syfra-campaign-scope'] })
      if (hold) return hold(route)
      const revision = control.revision + 1
      control = { ...control, revision, lastCommand: { revision, requestId: op.requestId, action: op.action || 'period', requestedAt: at } }
      if (op.action === 'pause-monitor') control.monitorPaused = true
      if (op.action === 'configure-monitor') control.monitorExecution = op.monitorExecution
      if (op.action === 'resume-monitor') control.monitorPaused = false
      control.executor.appliedRevision = revision
      control.admission = { state: control.monitorPaused ? 'blocked' : 'accepting', appliedRevision: revision }
      return send(control, 202)
    }
    if (pathname === '/api/execution' || pathname.startsWith('/api/strategies/')) errors.push('Unexpected POST ' + pathname)
    return send({})
  }
  if (pathname === '/api/strategies/research/settings') return send({
    config: {provider: 'codex', model: '', mcpMode: 'official', mcpUrl: '', mcpTools: []},
    availability: {codex: {installed: true, authenticated: true}, claude: {installed: false, authenticated: false}},
  })
  if (pathname === '/api/strategies/research/campaigns') return send({campaigns: []})
  if (editorRecord && pathname === '/api/strategies/research/' + editorRecord.requestId) return send(editorRecord)
  if (pathname === '/api/execution') return send({
    paper: { revision: 1, activeWalletId: wallet, wallets: ['sim', 'other'].map(id => ({
      id, positions: 0, initialCapitalUsdt: '5000', cashUsdt: '5000',
    })) },
    live: { revision: 1, workerHeartbeatMs: Date.now(), accounts: [{
      id: 'test', alias: 'Simulação', venue: 'bingx', environment: 'vst', mode: 'live', connected: true,
      allocation: { manualUsdt: '40', monitorUsdt: '60', manualUsedUsdt: '0', monitorUsedUsdt: '0',
        manualAvailableUsdt: '40', monitorAvailableUsdt: '60' },
      accountTag: 'test', campaignId, authorizedPolicyRef: 'a'.repeat(64), lastReconciledMs: Date.now(),
      available: '100', equity: '100', realizedPnl: '0', unrealizedPnl: '0',
      positions: [], orders: [], activity: [], fills: [], funding: [], error: null,
    }] },
  })
  if (pathname === '/api/strategies/portfolio') return send({
    mode: 'paper', status: 'running', walletId: wallet, heartbeatAt: new Date().toISOString(),
    initialCapital: 5000, equity: 5000, availableMargin: 5000, realized: 0, unrealized: 0,
    positions: [], history: [], trades: [], orders: [], signals: [], fills: [], errors: [],
  })
  if (pathname === '/api/strategies/control') return unavailable ? send({ error: 'Falha simulada' }, 503) : send(control)
  if (pathname === '/api/strategies/status') return send(snapshot)
  if (pathname === '/api/strategies/replay') return send(recording)
  if (pathname === '/api/strategies/research/' + requestId) return send(record)
  if (pathname.startsWith('/api/')) return send({})
  if (!/^\/(assets\/|fonts\/)?[\w.% -]*$/.test(pathname)) return route.abort()
  const file = pathname === '/' ? 'index.html' : decodeURIComponent(pathname.slice(1))
  const contentType = file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css'
    : file === 'index.html' ? 'text/html' : 'application/octet-stream'
  return route.fulfill({ body: await readFile(dir + '/' + file).catch(() => Buffer.alloc(0)), contentType })
})
const pane = page.locator('[data-strategy-window="actions"]')
const shot = (name) => pane.screenshot({ path: output + '/' + name + '.png' })
const button = (name) => pane.getByRole('button', { name, exact: true })
const tab = (name) => pane.getByRole('tab', { name, exact: true })
const report = { chrome: browser.version(), posts, errors }

async function checkEmptyWorkspaces() {
  await page.addInitScript(() => {
    localStorage.setItem('syfra.workspace.v1', JSON.stringify({ active: 'oi' }))
    localStorage.setItem('syfra.workspace.macro.v1', JSON.stringify({ active: 'cvd' }))
  })
  await page.goto('https://research.test/#market')
  for (const [desk, key] of [['Market', 'Alt+1'], ['Macro', 'Alt+4']]) {
    await page.keyboard.press(key)
    const main = page.getByRole('main', { name: desk + ' workspace' })
    await main.getByRole('heading', { name: 'Workspace', exact: true }).waitFor()
    assert.equal(await main.innerText(), 'Workspace')
    assert.equal(await page.locator('.explorer, .top-layout, .command-data-source, [data-tool], canvas').count(), 0)
    assert.doesNotMatch(await page.locator('body').innerText(), /BTCUSDT|ETHUSDT|SOLUSDT|MOCK DATA|BYBIT \/ LINEAR/)
    await page.keyboard.press('Control+k')
    const tools = page.locator('.launcher-results')
    await tools.waitFor()
    assert.doesNotMatch(await tools.innerText(), /Open Interest|CVD|Funding/)
    assert.match(await tools.innerText(), /open actions/)
    await page.keyboard.press('Escape')
    await tools.waitFor({ state: 'hidden' })
  }
  await page.reload()
  await page.getByRole('main', { name: 'Macro workspace' }).waitFor()
  await page.locator('#command-input').fill('open actions')
  await page.locator('#command-input').press('Enter')
  await pane.waitFor()
  assert.equal(posts.length, 0)
}

try {
  if (editor || process.argv.includes('--baseline')) await page.goto('https://research.test/#research')
  else await checkEmptyWorkspaces()
  await button('Pausar Monitor').waitFor()
  await page.waitForTimeout(300)
  await shot('initial')
  if (editor) await checkEditor()
  else if (process.argv.includes('--baseline')) {
    await button('Demo replay').click()
    report.localReceiptDuringDemo = await pane.locator('.research-receipt').isVisible()
    await button('Show next evaluation').click()
    report.playingAfterStep = await button('Pause replay').isVisible()
    await button('Local').click()
    await button('Pausar Monitor').waitFor()
    hold = (route) => new Promise(resolve => setTimeout(() => resolve(route.abort()), 1500))
    await button('Pausar Monitor').click()
    await page.keyboard.press('Alt+3')
    await pane.waitFor({ state: 'detached' })
    await page.keyboard.press('Alt+2')
    await pane.waitFor()
    await page.waitForTimeout(1800)
    report.locked = await button('Pausar Monitor').isDisabled() && !(await button('Retry pending pause-monitor').isVisible())
    await shot('interrupted')
  } else {
    const panel = pane.getByRole('tabpanel')
    const frame = () => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
    const layout = async () => {
      await frame()
      return panel.evaluate(el => ({
        width: el.clientWidth, height: el.clientHeight,
        overflowX: el.scrollWidth - el.clientWidth, overflowY: el.scrollHeight - el.clientHeight,
      }))
    }
    const main = await layout()
    report.main = main
    assert.equal(main.overflowY, 0)
    assert.match(await panel.innerText(), /180d/)
    await tab('Operação').press('ArrowRight')
    await pane.locator('.research-receipt').waitFor()
    assert.equal((await layout()).height, main.height)
    await shot('research')
    await tab('Pesquisa').press('End')
    await shot('sources')
    await tab('Replay').press('Home')
    await button('Float Actions').click()
    report.widths = []
    for (const width of [320, 430, 520, 665, 1024]) {
      await pane.evaluate((el, w) => {
        el.style.width = w + 'px'
        el.style.height = '314px'
        el.style.left = '10px'
        el.style.top = '10px'
      }, width)
      for (const name of ['Operação', 'Pesquisa', 'Replay']) {
        await tab(name).click()
        const dims = await layout()
        report.widths.push({ width, name, ...dims })
        assert.equal(dims.overflowX, 0, name + ' ' + width)
        await shot(name + '-' + width)
      }
    }
    await button('Dock Actions').click()
    await tab('Operação').click()
    await button('Focus Actions').click()
    await tab('Pesquisa').click()
    await shot('focus')
    await button('Evidências').click()
    await page.locator('.ev-dialog[open]').waitFor()
    await page.keyboard.press('Escape')
    await page.locator('.ev-dialog[open]').waitFor({ state: 'detached' })
    await button('Restore Actions').click()
    await tab('Operação').click()
    const update = () => page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
    await button('Encerrar campanha').click()
    await shot('confirmation')
    await button('Cancelar').click()
    await button('Encerrar campanha').click()
    control.revision++
    control.admission.appliedRevision = control.executor.appliedRevision = control.revision
    await update()
    await button('Confirmar encerramento').waitFor({ state: 'detached' })
    assert.equal(posts.length, 0)
    unavailable = true
    await update()
    await pane.getByText(/Falha simulada/).waitFor()
    assert.ok(await button('Pausar Monitor').isDisabled())
    await shot('read-error')
    unavailable = false
    await button('Atualizar').click()
    await pane.getByText(/Falha simulada/).waitFor({ state: 'detached' })

    // A lost reply cannot lead to a new request or to retrying on a different wallet.
    let release
    const intercepted = new Promise(resolve => {
      hold = route => new Promise(done => {
        release = () => done(route.abort())
        resolve()
      })
    })
    await button('Pausar Monitor').click()
    await intercepted
    await tab('Replay').click()
    assert.ok(await button('Reproduzir campanha').isDisabled())
    await page.keyboard.press('Alt+3')
    await pane.waitFor({ state: 'detached' })
    release()
    hold = null
    wallet = 'other'
    await update()
    await page.keyboard.press('Alt+2')
    await pane.getByText('Paper · other').waitFor()
    await button('Reenviar mesmo pedido').waitFor()
    assert.ok(await button('Reenviar mesmo pedido').isDisabled())
    await tab('Pesquisa').click()
    await pane.locator('.research-receipt').waitFor()
    assert.doesNotMatch(await panel.innerText(), /Heartbeat paper/)
    await tab('Operação').click()
    wallet = 'sim'
    await update()
    await pane.getByText('Paper · sim').waitFor()
    await shot('retry')
    await button('Reenviar mesmo pedido').click()
    await button('Alterar entrada e saída').waitFor()
    assert.equal(posts.length, 2)
    assert.deepEqual(posts[0], posts[1])
    assert.equal(posts[0].op.paperWalletId, wallet)
    assert.equal(posts[0].op.campaignId, campaignId)
    await button('Alterar entrada e saída').click()
    const form = pane.locator('.monitor-editor')
    await form.waitFor()
    assert.doesNotMatch(await form.innerText(), /BingX|FOK/)
    assert.ok(await button('Salvar métodos').isDisabled())
    await form.locator('select').first().selectOption('chase_continuous')
    await form.locator('select').last().selectOption('market')
    await form.getByLabel(/Máximo/).fill('3')
    await form.getByLabel(/Espera/).fill('0')
    assert.ok(await button('Salvar métodos').isDisabled())
    await form.getByLabel(/Espera/).fill('9')
    await shot('editor')
    await button('Salvar métodos').click()
    await form.waitFor({ state: 'detached' })
    assert.deepEqual(posts.at(-1).op.monitorExecution, {
      entry: { mode: 'chase_continuous', maxAttempts: 3, expirySeconds: 9 }, exit: { mode: 'market' },
    })
    await button('Retomar Monitor').click()
    await button('Pausar Monitor').waitFor()
    assert.equal(posts.at(-1).op.action, 'resume-monitor')
    await tab('Pesquisa').click()
    await pane.locator('.actions-period summary').click()
    const period = button('Iniciar período Paper')
    assert.ok(await period.isDisabled())
    await pane.getByRole('checkbox', { name: /Confirmo/ }).check()
    await period.click()
    await pane.getByText('Comando aceito.').waitFor()
    assert.equal(posts.at(-1).op.periodEnd, new Date().toISOString().slice(0, 10))
    const beforePlayback = posts.length
    await tab('Replay').click()
    assert.equal(await button('Iniciar demonstração').count(), 0)
    await button('Reproduzir campanha').click()
    await pane.getByText('Replay · dados históricos').waitFor()
    assert.equal(await pane.locator('.research-receipt').count(), 0)
    assert.equal(await button('Pausar Monitor').count(), 0)
    await button('Próxima avaliação').click()
    await button('Continuar').waitFor()
    await page.waitForTimeout(2050)
    assert.match(await pane.innerText(), /1 \/ 3 avaliações/)
    await button('Próxima aprovação').click()
    assert.match(await pane.innerText(), /2 \/ 3 avaliações/)
    await shot('replay')
    await button('Voltar ao local').click()
    await tab('Replay').click()
    await button('Reproduzir campanha').click()
    await button('Próxima aprovação').click()
    assert.match(await pane.innerText(), /2 \/ 3 avaliações/)
    assert.ok(await button('Próxima aprovação').isDisabled())
    await button('Próxima avaliação').click()
    assert.match(await pane.innerText(), /Concluído/)
    assert.ok(await button('Próxima avaliação').isDisabled())
    await button('Reiniciar').click()
    await button('Pausar replay').click()
    assert.match(await pane.innerText(), /0 \/ 3 avaliações/)
    await button('Voltar ao local').click()
    await tab('Replay').click()
    recording = { ...recording, initial: { ...snapshot, campaignId: 'other' } }
    await button('Reproduzir campanha').click()
    await pane.getByText(/A campanha mudou/).waitFor()
    recording = { initial: snapshot, events: [null], workers: 2 }
    await button('Tentar novamente').click()
    await pane.getByText(/Dados da campanha inválidos/).waitFor()
    recording = { ...recording, events: [] }
    await button('Tentar novamente').click()
    await pane.getByText('Gravação sem avaliações.').waitFor()
    assert.equal(await button('Pausar replay').count(), 0)
    await button('Voltar ao local').click()
    await tab('Operação').click()
    assert.equal(posts.length, beforePlayback)
    await button('Encerrar campanha').click()
    await button('Confirmar encerramento').click()
    await button('Encerrar campanha').waitFor({ state: 'detached' })
    assert.equal(posts.at(-1).op.action, 'reset')
    assert.ok(posts.every(post => post.scope === 'paper'))
    await tab('Replay').click()
    assert.ok(await button('Reproduzir campanha').isDisabled())
    const rev = control.revision
    control = { ...control, lastCommand: null, paperEntries: false, monitorExecution: null,
      executor: { state: 'waiting_approval', appliedRevision: rev }, admission: { state: 'signals_only', appliedRevision: rev } }
    await page.evaluate(() => localStorage.setItem('syfra.execution-view.v1', JSON.stringify({ venue: 'bingx', accountId: 'test' })))
    await page.reload()
    await pane.getByText(/Conta conciliada/).waitFor()
    report.live = await layout()
    await shot('live')
    assert.equal(report.live.overflowY, 0)
    assert.equal(report.live.overflowX, 0)
    assert.equal(await button('Iniciar executor BingX').count(), 0)
    assert.equal(await button('Pausar Factory').count(), 1)
    assert.equal(await button('Pausar Factory + Paper').count(), 0)
    assert.equal(posts.length, beforePlayback + 1)
    control.liveService = { ...control.liveService, state: 'inactive' }
    await update()
    await button('Iniciar executor BingX').waitFor()
    // The mock deliberately returns a malformed acceptance. The service remains unconfirmed.
    hold = route => route.fulfill({ status: 202, json: {} })
    await button('Iniciar executor BingX').click()
    await button('Reenviar mesmo pedido').waitFor()
    assert.deepEqual(posts.at(-1).op.executionTarget, { venue: 'bingx', accountId: 'test', environment: 'vst' })
    assert.equal(posts.at(-1).scope, 'bingx/vst/test')
    await button('Descartar tentativa local').click()
    assert.equal(posts.length, beforePlayback + 2)
    assert.deepEqual(errors, [])
  }
} catch (err) {
  await page.screenshot({ path: output + '/failure.png' })
  console.error(await pane.innerText({ timeout: 500 }).catch(() => 'No Actions window'))
  throw err
} finally {
  console.log(JSON.stringify(report))
  await writeFile(output + '/report.json', JSON.stringify(report, null, 2))
  await browser.close()
}

async function checkEditor() {
  const dialog = page.getByRole('dialog', { name: 'Console de pesquisa' })
  const field = dialog.getByRole('textbox', { name: 'Configuração da pesquisa' })
  const example = dialog.getByRole('combobox', { name: 'Exemplo de pesquisa' })
  const action = name => dialog.getByRole('button', { name, exact: true })
  const send = action('Enviar pesquisa')
  const draft = 'Tese local.\nPreservar acentuação e 2ª linha.'
  const capture = name => dialog.screenshot({ path: output + '/' + name + '.png' })
  const layout = () => dialog.evaluate(el => {
    const box = el.getBoundingClientRect()
    const content = el.querySelector('.research-editor-body')
    const submit = [...el.querySelectorAll('button')].find(b => b.textContent.includes('Enviar pesquisa'))
    const bottom = submit.getBoundingClientRect().bottom
    return {
      width: box.width, height: box.height,
      overflow: Math.max(el.scrollWidth - el.clientWidth, content.scrollWidth - content.clientWidth),
      visible: box.top >= 0 && bottom <= box.bottom && box.bottom <= innerHeight,
    }
  })
  await button('Nova pesquisa').click()
  await page.setViewportSize({ width: 1200, height: 810 })
  await dialog.evaluate(el => el.style.maxWidth = '665px')
  await dialog.getByText(/Codex · MCP oficial/).waitFor()
  await capture('editor')
  report.placeholder = (await field.getAttribute('placeholder')).length
  assert.equal(await field.inputValue(), '')
  assert(await send.isDisabled())
  await dialog.locator('button, summary').filter({ hasText: /^Perpétuos/ }).first().click()
  await dialog.getByLabel('Fonte do sinal').selectOption('both')
  await capture('markets')
  report.markets = await layout()
  await field.fill(draft)
  await action('Campanhas salvas').click()
  await dialog.getByText('Nenhuma campanha salva.').waitFor()
  await action('Nova pesquisa').click()
  report.afterSaved = await field.inputValue()
  await field.fill(draft)
  await action('Pedido atual').click()
  await dialog.getByText('Texto enviado').waitFor()
  await capture('receipt')
  await action('Nova pesquisa').click()
  report.afterReceipt = await field.inputValue()
  if (process.argv.includes('--baseline')) return
  assert(report.placeholder < 160 && report.markets.visible)
  assert.equal(report.afterSaved, draft)
  assert.equal(report.afterReceipt, draft)
  await action('Minimizar pesquisa').click()
  await page.getByRole('button', { name: 'Restaurar pesquisa' }).click()
  assert.equal(await field.inputValue(), draft)
  await example.selectOption('occ')
  await action('Usar exemplo').click()
  await action('Cancelar').click()
  assert.equal(await field.inputValue(), draft)
  await action('Usar exemplo').click()
  await action('Substituir').click()
  assert.match(await field.inputValue(), /QI_OCC_EMA/)
  assert.equal(await dialog.getByText('Ordens e alvo do Paper').count(), 0)
  await field.fill('')
  assert.equal(await field.inputValue(), '')
  await action('Ordens e alvo do Paper').click()
  await dialog.getByLabel('Alvo em R').fill('8')
  await example.selectOption('15m')
  await action('Usar exemplo').click()
  assert.match(await field.inputValue(), /^Use o motor do AlgoMaker .*15 minutos/)
  assert.equal(await action('Substituir').count(), 0)
  assert.equal(await dialog.getByLabel('Alvo em R').count(), 0)
  assert.equal(await field.evaluate(el => el.scrollTop), 0)
  await capture('example')
  await field.fill(draft)
  await action('Perpétuos TradFi').click()
  await dialog.getByLabel('Universo').selectOption('list')
  const symbols = dialog.getByLabel(/Símbolos .*separados/)
  await symbols.fill('NVDAUSDT, nvdausdt')
  assert(await action('Aplicar ao texto').isDisabled())
  await symbols.fill('NVDAUSDT')
  await action('Aplicar ao texto').click()
  assert.match(await field.inputValue(), /Símbolos NVDAUSDT\./)
  await action('No texto · Perpétuos TradFi').click()
  assert.equal(await symbols.inputValue(), 'NVDAUSDT')
  await action('Remover do texto').click()
  assert.equal(await field.inputValue(), draft)
  await action('Take Profit · ROI').click()
  const roi = dialog.getByLabel('ROI bruto (%)')
  await roi.fill('-1')
  assert(await action('Aplicar ao texto').isDisabled())
  await roi.fill('7,5')
  await dialog.getByLabel('Gatilho').selectOption('MARK')
  await dialog.getByRole('combobox', { name: 'Saída', exact: true }).selectOption('only')
  await action('Aplicar ao texto').click()
  await action('No texto · Take Profit · ROI').click()
  assert.equal(await roi.inputValue(), '7,5')
  assert.equal(await dialog.getByLabel('Gatilho').inputValue(), 'MARK')
  assert.equal(await dialog.getByRole('combobox', { name: 'Saída', exact: true }).inputValue(), 'only')
  await roi.press('Escape')
  await action('Ordens e alvo do Paper').click()
  assert.equal(await dialog.getByLabel('Alvo em R').inputValue(), '')
  await dialog.getByLabel('Método de entrada paper').selectOption('limit_gtc')
  await dialog.getByLabel('Alvo em R').fill('3')
  await action('Aplicar ao texto').click()
  await action('No texto · Ordens e alvo do Paper').click()
  assert.equal(await dialog.getByLabel('Método de entrada paper').inputValue(), 'limit_gtc')
  assert.equal(await dialog.getByLabel('Alvo em R').inputValue(), '3')
  await dialog.getByLabel('Alvo em R').fill('4')
  await action('Aplicar ao texto').click()
  const composed = await field.inputValue()
  assert.match(composed, /7,5% .*MARK, sem saída temporal/)
  assert.match(composed, /Limit Order GTC/)
  assert.match(composed, /4R/)
  assert.equal(composed.split('Configuração de execução Paper').length, 2)
  await capture('composed')
  report.sizes = []
  for (const [width, height] of [[320, 580], [360, 640], [412, 820], [550, 650], [700, 460], [1280, 800]]) {
    await page.setViewportSize({ width, height })
    await capture('editor-' + width)
    const dims = await layout()
    report.sizes.push(dims)
    assert.equal(dims.overflow, 0)
    assert(dims.visible, 'Submit not visible at ' + width)
    await action('Perpétuos TradFi').click()
    const open = await layout()
    assert.equal(open.overflow, 0)
    assert(open.visible)
    await dialog.getByLabel('Fonte do sinal').press('Escape')
  }
  await field.fill('á'.repeat(6000))
  assert(await send.isEnabled())
  await field.fill('á'.repeat(6000) + 'x')
  assert(await send.isDisabled())
  await field.press('Enter')
  await field.fill('Teste')
  await field.press('Shift+Enter')
  assert.equal(await field.inputValue(), 'Teste\n')
  await field.dispatchEvent('keydown', { key: 'Enter', repeat: true })
  await field.dispatchEvent('keydown', { key: 'Enter', isComposing: true })
  assert.deepEqual(posts, [])
  await field.fill(draft)
  await field.press('Enter')
  await action('Voltar e revisar').click()
  assert.equal(await field.inputValue(), draft)
  await send.click()
  const reply = dialog.getByLabel('Resposta ao agente de pesquisa')
  await reply.fill('á'.repeat(2001))
  assert(await action('Responder').isDisabled())
  await reply.fill('Simulação local')
  await action('Nova pesquisa').click()
  assert.equal(await field.inputValue(), '')
  await field.fill('Próxima tese')
  await action('Pedido atual').click()
  assert.equal(await reply.inputValue(), 'Simulação local')
  await action('Responder').click()
  await dialog.getByText('Aceito pelo controlador').waitFor()
  await action('Nova pesquisa').click()
  assert.equal(await field.inputValue(), 'Próxima tese')
  assert.equal(posts.length, 3)
  assert(posts.every(p => p.scope === 'paper' && p.op.text === draft && p.op.expectedRevision === 7))
  assert.deepEqual(posts[1].op.target, target)
  assert.equal(posts[2].op.answer, 'Simulação local')
  assert.equal(posts[2].op.requestId, posts[1].op.requestId)
  await send.click()
  await dialog.getByRole('button', { name: /Revisar em Live · BingX/ }).waitFor()
  assert.equal(await field.inputValue(), 'Próxima tese')
  assert.equal(posts[3].scope, 'paper')
  await field.fill('Tese revisada')
  assert.equal(await dialog.getByRole('button', { name: /Revisar em/ }).count(), 0)
  await field.press('Escape')
  await page.locator('#command-input').fill('/pesquisa')
  await page.locator('#command-input').press('Enter')
  assert.equal(await field.inputValue(), 'Tese revisada')
  await field.fill('Databank .alg')
  await dialog.getByText('Databank · simulação isolada').waitFor()
  assert.equal(await send.count(), 0)
  await page.evaluate(() => localStorage.setItem('syfra.execution-view.v1', JSON.stringify({ venue: 'bingx', accountId: 'test' })))
  await page.reload()
  await button('Nova pesquisa').click()
  await dialog.getByText(/Destino · Live · BingX .*vst/).waitFor()
  assert.equal(await field.inputValue(), '')
  assert.equal(await dialog.getByText('Ordens e alvo do Paper').count(), 0)
  await capture('live')
  assert.equal(posts.length, 4)
  assert.deepEqual(errors, [])
}
