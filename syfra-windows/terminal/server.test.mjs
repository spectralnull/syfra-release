import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { request } from 'node:http'
import { createTerminal } from './server.mjs'

const bundle = process.env.SYFRA_TEST_BUNDLE || fileURLToPath(new URL('../bundle', import.meta.url))
let server, origin
before(async () => {
  server = await createTerminal(bundle)
  await new Promise((resolve, reject) => server.once('error', reject).listen(0, '127.0.0.1', resolve))
  origin = 'http://127.0.0.1:' + server.address().port
})
after(async () => {
  if (!server?.listening) return
  await new Promise(resolve => server.close(resolve))
})
test('serves the existing terminal, compiled assets, font and logo locally', async () => {
  const page = await fetch(origin)
  const html = await page.text()
  assert.equal(page.status, 200)
  assert.match(html, /Windows · Observação/)
  assert.match(html, /<div id="root">/)
  assert.match(html, /<meta name="syfra-windows-research" content="installed">/)
  const assets = Array.from(html.matchAll(/(?:href|src)="([^"]+)"/g), match => match[1])
  assert.ok(assets.some(asset => asset.endsWith('.js')))
  assets.push('/fonts/FiraCode-Regular.ttf', '/fonts/FiraCode-SemiBold.ttf')
  for (const asset of assets) {
    assert.ok(asset.startsWith('/'))
    const response = await fetch(origin + asset, { method: 'HEAD' })
    assert.equal(response.status, 200, asset)
    assert.ok(Number(response.headers.get('content-length')) > 0)
  }
  for (const path of ['/bridges.mjs', '/accounts.json', '/.env', '/api/no-such-endpoint'])
    assert.equal((await fetch(origin + path)).status, 404)
})
test('reports observation on all read-only projections and no connected wallets', async () => {
  async function get(path) {
    const response = await fetch(origin + path)
    assert.equal(response.status, 200, path)
    return response.json()
  }
  const status = await get('/api/windows/status')
  assert.equal(status.product, 'syfra-windows')
  assert.equal(status.mode, 'observation')
  assert.equal(status.tradingEnabled, false)
  assert.equal((await get('/api/account/bybit')).wallet, null)
  const exec = await get('/api/execution')
  assert.equal(exec.paper, null)
  assert.equal(exec.live, null)
  assert.equal((await get('/api/strategies/status')).unavailable, true)
  assert.equal((await get('/api/strategies/control')).available, false)
  assert.equal((await get('/api/strategies/signals?view=detected')).status, 'unavailable')
  assert.deepEqual((await get('/api/diagnostics')).entries, [])
  assert.equal((await fetch(origin + '/api/strategies/research/campaigns')).status, 503)
})
test('all changes remain blocked, even with a confirmation header and the right Origin', async () => {
  for (const [method, path] of [
    ['POST', '/api/execution'], ['POST', '/api/execution/accounts/bybit'],
    ['POST', '/api/strategies/control'], ['POST', '/api/account/bybit'],
    ['POST', '/api/strategies/research'], ['PATCH', '/api/strategies/research/settings'],
    ['DELETE', '/api/strategies/research/campaigns/example'], ['POST', '/api/strategies/research/databanks/license'],
  ]) {
    const response = await fetch(origin + path, {
      method, headers: { Origin: origin, 'Content-Type': 'application/json', 'X-Syfra-Confirm': 'example' }, body: '{}',
    })
    assert.equal(response.status, 405, method + ' ' + path)
  }
})
test('requires matching loopback Host and Origin and declines forwarded requests', async () => {
  for (const headers of [
    { Origin: 'https://example.org' }, { Host: 'example.org' }, { Host: 'localhost:1' },
    { 'X-Forwarded-For': '127.0.0.1' }, { 'Sec-Fetch-Site': 'cross-site' },
  ]) {
    const status = await new Promise((resolve, reject) => {
      request(origin + '/api/windows/status', { headers }, response => {
        response.resume()
        resolve(response.statusCode)
      }).on('error', reject).end()
    })
    assert.equal(status, 403)
  }
})
