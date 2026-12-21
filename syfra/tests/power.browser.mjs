// The application runs from a production bundle. No request is sent to a running terminal.
import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
const dist = resolve(process.argv[2] || 'dist')
const output = '.playwright/power'
await mkdir(output, { recursive: true })
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, headless: true,
  args: ['--disable-background-networking', '--disable-component-update', '--disable-sync'] })
try {
  for (const width of [1440, 390, 320]) {
    const page = await browser.newPage({ viewport: { width, height: 840 }, serviceWorkers: 'block' })
    page.setDefaultTimeout(6000)
    let on = true, revision = 1, refuse = false
    const writes = [], errors = []
    const hooks = Object.fromEntries(['paper', 'bybit', 'bingx'].map(key => [key,
      { configured: false, open: false, close: false, revision: 0, status: null, last: null }]))
    const messages = []
    page.on('pageerror', error => errors.push(error.message))
    await page.route('**/*', async route => {
      const req = route.request()
      const url = new URL(req.url())
      if (url.hostname !== 'localhost') return route.abort()
      const path = decodeURIComponent(url.pathname)
      if (path === '/api/syfra/notifications') {
        if (req.method() === 'POST') {
          const input = req.postDataJSON()
          messages.push(input)
          const channel = hooks[input.venue]
          assert.equal(input.revision, channel.revision)
          if (input.action === 'save') {
            channel.configured = input.webhook !== null
            channel.open = input.open
            channel.close = input.close
            channel.revision++
          }
        }
        return route.fulfill({ json: hooks })
      }
      if (path === '/api/syfra/power') {
        if (req.method() === 'POST') {
          const action = req.postDataJSON()
          assert.deepEqual(action, { action: action.action, revision: String(revision).padStart(64, '0'), confirmed: true })
          writes.push(action.action)
          if (refuse) return route.fulfill({ status: 409, json: { error: 'Estado mudou. Atualize.' } })
          on = action.action !== 'stop'
          revision++
        }
        return route.fulfill({ json: { on, revision: String(revision).padStart(64, '0'),
          targets: { control: 2, monitor: 2, factory: 1, execution: 1, timer: 1, catalog: 0 },
          jobs: 0, services: on ? 7 : 0, incomplete: false } })
      }
      if (req.method() !== 'GET') errors.push(path)
      if (path === '/api/execution') return route.fulfill({ json: { live: null, paper: null } })
      if (path === '/api/diagnostics') return route.fulfill({ json: { entries: [] } })
      if (path.startsWith('/api/')) return route.fulfill({ json: { unavailable: true } })
      const file = resolve(dist, path === '/' ? 'index.html' : '.' + path)
      if (!file.startsWith(dist + '/')) return route.abort()
      return route.fulfill({ path: file }).catch(() => route.abort())
    })
    await page.goto('http://localhost/')
    const button = name => page.getByRole('button', { name, exact: true })
    const power = page.locator('.top-actions > .power-trigger').first()
    const reset = page.locator('.top-actions > .power-trigger').last()
    await button('Desligar Syfra').waitFor()
    const bell = button('Notificações')
    for (const el of [bell, button('Settings'), power, reset, button('Logs')]) {
      const box = await el.boundingBox()
      assert.ok(box && box.x >= 0 && box.x + box.width <= width)
    }
    assert.equal(await page.locator('.notifications-trigger + .settings-trigger').count(), 1)
    await bell.click()
    const panel = page.getByRole('dialog', { name: 'Notificações' })
    const hook = panel.getByLabel('Webhook do Discord')
    const opened = panel.getByRole('switch', { name: 'Abertura de posição' })
    const closed = panel.getByRole('switch', { name: 'Fechamento de posição' })
    await hook.waitFor()
    assert.match(await panel.innerText(), /estratégia, entrada, quantidade, margem e alavancagem/)
    assert.doesNotMatch(await panel.innerText(), /saldo|PnL realizado bruto/i)
    assert.equal(await hook.getAttribute('type'), 'password')
    assert.ok(await button('Enviar teste').isDisabled())
    await opened.click()
    assert.ok(await button('Salvar').isDisabled())
    const fixture = 'https://discord.com/api/webhooks/123/' + 'a'.repeat(32)
    await hook.fill(fixture)
    await closed.click()
    await button('Bybit').click()
    assert.equal(await hook.inputValue(), '')
    assert.ok(!await opened.isChecked())
    await button('BingX').click()
    assert.ok(!await closed.isChecked())
    await button('Paper').click()
    await button('Salvar').click()
    await panel.getByText('Configuração de Paper salva.').waitFor()
    assert.equal(await hook.inputValue(), '')
    assert.ok(await panel.evaluate(el => el.scrollWidth <= el.clientWidth))
    await page.screenshot({ path: output + '/notifications-' + width + '.png' })
    await button('Enviar teste').click()
    await panel.getByText('O Discord confirmou o teste.').waitFor()
    assert.deepEqual(messages, [
      { action: 'save', venue: 'paper', revision: 0, webhook: fixture, open: true, close: true },
      { action: 'test', venue: 'paper', revision: 1 },
    ])
    await page.keyboard.press('Escape')
    await panel.waitFor({ state: 'detached' })
    assert.ok(await bell.evaluate(el => document.activeElement === el))
    await bell.click()
    await button('Remover').click()
    await button('Salvar').click()
    await panel.getByText('Configuração de Paper salva.').waitFor()
    assert.deepEqual(messages[2], { action: 'save', venue: 'paper', revision: 1, webhook: null, open: false, close: false })
    await page.keyboard.press('Escape')
    assert.equal(await page.locator('.settings-trigger + [data-power=stop] + [data-power=restart]').count(), 1)
    await page.mouse.move(0, 500)
    assert.equal(await power.evaluate(el => getComputedStyle(el).color), 'rgb(255, 119, 124)')
    await power.click()
    const dialog = page.getByRole('dialog')
    await dialog.waitFor()
    assert.match(await dialog.innerText(), /podem continuar abertas/)
    const bounds = await dialog.boundingBox()
    assert.ok(bounds && bounds.x >= 0 && bounds.x + bounds.width <= width)
    await page.screenshot({ path: output + '/confirm-' + width + '.png' })
    await button('Cancelar').click()
    await reset.click()
    await page.keyboard.press('Escape')
    await dialog.waitFor({ state: 'detached' })
    assert.deepEqual(writes, [])
    async function confirm(trigger, label) {
      await trigger.click()
      assert.equal(await dialog.getByRole('button', { name: label, exact: true }).count(), 1)
      await dialog.getByRole('button', { name: label, exact: true }).click()
      await dialog.waitFor({ state: 'detached' })
    }
    await confirm(power, 'Desligar Syfra')
    await button('Ligar Syfra').waitFor()
    assert.ok(await reset.isDisabled())
    await page.mouse.move(0, 500)
    assert.equal(await power.evaluate(el => getComputedStyle(el).color), 'rgb(102, 228, 162)')
    await page.reload()
    await button('Ligar Syfra').waitFor()
    await power.click()
    await page.keyboard.press('Escape')
    await confirm(power, 'Ligar Syfra')
    await button('Desligar Syfra').waitFor()
    await confirm(reset, 'Reiniciar Syfra')
    await page.getByText('Serviços do Syfra reiniciados.').waitFor()
    refuse = true
    await confirm(power, 'Desligar Syfra')
    await page.getByText('Estado mudou. Atualize.').waitFor()
    await button('Desligar Syfra').waitFor()
    assert.deepEqual(writes, ['stop', 'start', 'restart', 'stop'])
    assert.deepEqual(errors, [])
    console.log('OK', width, writes)
    await page.close()
  }
} finally {
  await browser.close()
}
