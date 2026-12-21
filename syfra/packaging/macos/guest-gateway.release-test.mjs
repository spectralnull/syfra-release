// Maintainer smoke test. Pass a verified ZIP, a Playwright module and a headless Chrome executable.
import assert from 'node:assert/strict'
import { execFileSync, spawn } from 'node:child_process'
import { randomBytes, randomUUID } from 'node:crypto'
import { mkdir, mkdtemp, readdir, rm, symlink, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { basename, join, resolve } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { pathToFileURL } from 'node:url'

const [archive, playwrightPath, chromeBin] = process.argv.slice(2)
if (!archive || !playwrightPath || !chromeBin) throw Error('Required: ZIP, Playwright module, Chrome executable')
execFileSync('python3', ['packaging/macos/build_zip.py', '--verify', archive], { stdio: 'inherit' })
const privateDir = await mkdtemp(join(tmpdir(), 'syfra-paper-release-'))
const folder = join(privateDir, 'syfra-mac')
const project = join(folder, 'payload/syfra')
const state = join(privateDir, 'state')
const bin = join(privateDir, 'bin')
const env = {
  PATH: bin + ':/usr/bin:/bin', LANG: 'C.UTF-8', PYTHONDONTWRITEBYTECODE: '1', PYTHONNOUSERSITE: '1',
  SYFRA_STRATEGY_STATE_DIR: state, SYFRA_STRATEGY_RUNTIME_DIR: join(folder, 'payload/zustmme'),
  SYFRA_EXECUTION_DIR: join(privateDir, 'empty-live'), SYFRA_RESEARCH_CODEX_HOME: join(privateDir, 'codex'),
  SYFRA_RESEARCH_CLAUDE_HOME: join(privateDir, 'claude'), ALGOMAKER_PYTHON: '/usr/bin/false',
  XDG_DATA_HOME: privateDir, XDG_CONFIG_HOME: privateDir, XDG_RUNTIME_DIR: privateDir,
  DBUS_SESSION_BUS_ADDRESS: 'unix:path=' + join(privateDir, 'absent-bus'),
}
let browser, gateway, preview
try {
  execFileSync('unzip', ['-q', resolve(archive), '-d', privateDir])
  await mkdir(bin)
  // Prohibit accessing a real journal or user service manager; the worker's read-only manager probe succeeds.
  for (const [command, script] of Object.entries({
    systemctl: 'test "$*" = "--user show --property=Version --value" && echo 252',
    'systemd-run': 'exit 1', journalctl: 'exit 0',
  })) await writeFile(join(bin, command), '#!/bin/sh\n' + script + '\n', { mode: 0o700 })
  const nodeModules = join(project, 'node_modules')
  await mkdir(nodeModules)
  for (const name of await readdir(resolve('node_modules'))) {
    if (!name.startsWith('.')) await symlink(resolve('node_modules', name), join(nodeModules, name))
  }
  const vite = join(nodeModules, 'vite/bin/vite.js')
  execFileSync(process.execPath, [vite, 'build'], { cwd: project, env, stdio: 'pipe' })
  const reserve = createServer()
  await new Promise(resolve => reserve.listen(0, '127.0.0.1', resolve))
  const upstreamPort = reserve.address().port
  await new Promise(resolve => reserve.close(resolve))
  preview = spawn(process.execPath, [vite, 'preview', '--host', '127.0.0.1', '--port', String(upstreamPort), '--strictPort'],
    { cwd: project, env, stdio: ['ignore', 'ignore', 'inherit'] })
  let ready = false
  for (let attempt = 0; attempt < 80; attempt++) {
    if (preview.exitCode !== null) throw Error('Vite Preview exited')
    ready = await fetch('http://127.0.0.1:' + upstreamPort + '/').then(r => r.ok, () => false)
    if (ready) break
    await delay(150)
  }
  assert.ok(ready, 'Vite readiness')
  const { createGateway } = await import(pathToFileURL(join(folder, 'guest-gateway.mjs')))
  const ticket = randomBytes(32).toString('hex')
  const ticketFile = join(privateDir, 'ticket')
  await writeFile(ticketFile, ticket, { mode: 0o600 })
  gateway = createGateway({ dist: join(project, 'dist'), ticketFile, upstreamPort })
  await new Promise(resolve => gateway.listen(0, '127.0.0.1', resolve))
  const origin = 'http://127.0.0.1:' + gateway.address().port
  const { chromium } = await import(pathToFileURL(resolve(playwrightPath)))
  browser = await chromium.launch({ headless: true, executablePath: chromeBin,
    args: ['--disable-background-networking', '--disable-dev-shm-usage'] })
  const page = await browser.newPage({ viewport: { width: 1366, height: 768 } })
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  await page.route('**/*', route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort())
  await page.goto(origin + '/connect#' + ticket)
  await page.waitForURL(origin + '/#research/actions')
  await page.getByRole('button', { name: 'Settings', exact: true }).click()
  for (const [wallet, capital] of [['release-paper', '250.75'], ['second', '100']]) {
    await page.getByLabel('Wallet ID').fill(wallet)
    await page.getByLabel('Initial wallet capital').fill(capital)
    const sent = page.waitForResponse(r => r.url() === origin + '/api/execution' && r.request().method() === 'POST')
    await page.getByRole('button', { name: 'Create and select wallet' }).click()
    const response = await sent
    const data = await response.json()
    assert.equal(response.status(), 200, JSON.stringify(data))
    assert.equal(data.live, null)
    assert.equal(data.paper.activeWalletId, wallet)
    assert.equal(data.paper.wallets.find(x => x.id === wallet).cashUsdt, capital)
  }
  await page.getByLabel('Paper wallet', { exact: true }).selectOption('release-paper')
  const resumed = page.waitForResponse(r => r.url() === origin + '/api/execution' && r.request().method() === 'POST')
  await page.getByRole('button', { name: 'Resume recorded wallet' }).click()
  assert.equal((await (await resumed).json()).paper.activeWalletId, 'release-paper')
  await page.reload()
  const status = await page.evaluate(async () => (await fetch('/api/execution')).json())
  assert.equal(status.paper.activeWalletId, 'release-paper')
  assert.equal(status.paper.wallets.find(w => w.id === 'release-paper').cashUsdt, '250.75')
  const cmd = page.getByRole('textbox', { name: 'Workspace command' })
  await cmd.fill('/pesquisa')
  await cmd.press('Enter')
  const edit = page.getByLabel('Configuração da pesquisa')
  await edit.fill('Use o Liquidity Sweep com candles de 2h e a carteira Paper release-paper.')
  const accepted = page.waitForResponse(r => r.url() === origin + '/api/strategies/research' && r.request().method() === 'POST')
  await page.getByRole('button', { name: 'Enviar pesquisa' }).click()
  const response = await accepted
  const record = await response.json()
  assert.equal(response.status(), 202, JSON.stringify(record))
  assert.equal(record.selectedTarget.venue, 'paper')
  assert.equal(record.selectedTarget.accountId, 'release-paper')
  assert.equal(record.requestId.length, randomUUID().length)
  const settings = await page.evaluate(async () => (await fetch('/api/strategies/research/settings')).json())
  assert.equal(settings.config.provider, 'codex')
  assert.equal(settings.availability.codex.authenticated, false)
  assert.deepEqual(errors, [])
  console.log(basename(archive) + ': Research, Settings, duas carteiras, retomada após reload e recibo Paper verificados no Chrome.')
} finally {
  await browser?.close()
  if (gateway) { gateway.closeAllConnections(); await new Promise(resolve => gateway.close(resolve)) }
  if (preview && preview.exitCode === null) {
    const exited = new Promise(resolve => preview.once('exit', resolve))
    preview.kill()
    await exited
  }
  await rm(privateDir, { recursive: true, force: true })
}
