import assert from 'node:assert/strict'
import { createHmac, randomBytes } from 'node:crypto'
import { chmod, mkdir, mkdtemp, rm, symlink, utimes, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { createGateway } from './guest-gateway.mjs'

const reportId = '3a30ebd2-e994-4983-aea2-c53d75b19075'
const studyReport = '/api/strategies/research/' + reportId + '/report'

async function listen(t, server) {
  await new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  t.after(() => new Promise(resolve => {
    server.close(resolve)
    server.closeAllConnections()
  }))
  return server.address().port
}

async function setup(t) {
  const directory = await mkdtemp(join(tmpdir(), 'syfra-gateway-'))
  t.after(() => rm(directory, { recursive: true, force: true }))
  const dist = join(directory, 'dist')
  await mkdir(join(dist, 'assets'), { recursive: true })
  await writeFile(join(dist, 'index.html'), 'syfra frontend')
  await writeFile(join(dist, 'assets', 'app-1.js'), 'frontend module')
  await writeFile(join(directory, 'instance-id'), 'b'.repeat(64), { mode: 0o600 })
  const ticketFile = join(directory, 'ticket')
  const ticket = randomBytes(32).toString('hex')
  await writeFile(ticketFile, ticket + '\n', { mode: 0o600 })
  const seen = []
  const upstream = createServer(async (req, res) => {
    const chunks = []
    for await (const chunk of req) chunks.push(chunk)
    seen.push({ url: req.url, method: req.method, headers: req.headers, body: Buffer.concat(chunks).toString() })
    res.setHeader('content-type', 'application/json')
    res.setHeader('set-cookie', 'upstream-cookie=hidden')
    if (req.url === studyReport)
      res.setHeader('content-disposition', `attachment; filename="syfra-omex-study-${reportId}.json"`)
    if (req.url === '/api/execution') {
      res.end(JSON.stringify({ paper: { wallets: ['wallet'] }, live: { accounts: ['private'] }, liveError: 'private' }))
    } else res.end(JSON.stringify({ ok: true }))
  })
  const upstreamPort = await listen(t, upstream)
  const port = await listen(t, createGateway({ dist, ticketFile, upstreamPort }))
  const origin = 'http://127.0.0.1:' + port
  const read = (path, headers = {}) => fetch(origin + path, { headers })
  const post = (path, data, extra = {}, method = 'POST') => fetch(origin + path, {
    method, headers: { origin, 'sec-fetch-site': 'same-origin', 'content-type': 'application/json', ...extra },
    body: JSON.stringify(data),
  })
  async function login() {
    const response = await post('/session', { ticket })
    assert.equal(response.status, 200)
    assert.match(response.headers.get('set-cookie'), /HttpOnly; SameSite=Strict/)
    return { cookie: response.headers.get('set-cookie').split(';')[0] }
  }
  return { directory, dist, read, post, seen, login, origin, ticket, ticketFile, upstreamPort }
}

test('somente o iniciador e a prova da instância são públicos; ticket é de uso único', async t => {
  const g = await setup(t)
  assert.equal((await g.read('/')).status, 401)
  assert.equal((await g.read('/api/strategies/status')).status, 401)
  assert.equal((await g.read('/assets/app-1.js')).status, 401)
  const page = await g.read('/connect')
  assert.equal(page.status, 200)
  assert.ok(!(await page.text()).includes(g.ticket))
  assert.equal((await g.read('/healthz')).status, 400)
  const nonce = 'c'.repeat(64)
  const proof = await g.read('/healthz?nonce=' + nonce)
  assert.equal(await proof.text(), createHmac('sha256', 'b'.repeat(64)).update(nonce).digest('hex') + '\n')
  assert.equal((await g.post('/session', { ticket: 'c'.repeat(64) })).status, 403)
  const parallel = await Promise.all([g.post('/session', { ticket: g.ticket }), g.post('/session', { ticket: g.ticket })])
  assert.deepEqual(parallel.map(r => r.status).sort(), [200, 403])
  assert.deepEqual(g.seen, [])
})

test('ticket deve ser recente, privado e recebido da origem exata', async t => {
  const g = await setup(t)
  assert.equal((await g.post('/session', { ticket: g.ticket }, { 'sec-fetch-site': 'same-site' })).status, 403)
  assert.equal((await g.post('/session', { ticket: g.ticket }, { origin: 'http://localhost:18473' })).status, 403)
  await chmod(g.ticketFile, 0o644)
  assert.equal((await g.post('/session', { ticket: g.ticket })).status, 403)
  await chmod(g.ticketFile, 0o600)
  await utimes(g.ticketFile, new Date(0), new Date(0))
  assert.equal((await g.post('/session', { ticket: g.ticket })).status, 403)
})

test('serve apenas o build e encaminha chamadas Paper com cabeçalhos próprios', async t => {
  const g = await setup(t)
  const session = await g.login()
  assert.equal(await (await g.read('/', session)).text(), 'syfra frontend')
  assert.equal(await (await g.read('/assets/app-1.js', session)).text(), 'frontend module')
  await symlink(join(g.directory, 'instance-id'), join(g.dist, 'assets', 'leak.js'))
  for (const path of ['/@fs/etc/passwd', '/@vite/client', '/assets/leak.js', '/assets/app-1.js.map', '/.env']) {
    assert.equal((await g.read(path, session)).status, 404, path)
  }
  const body = { action: 'paper-create', initialCapitalUsdt: '1000', walletId: 'demo' }
  const created = await g.post('/api/execution', body, {
    ...session, authorization: 'secret', 'x-syfra-authorization': 'private', 'x-forwarded-for': '192.0.2.1',
  })
  assert.deepEqual(await created.json(), { paper: { wallets: ['wallet'] }, live: null })
  assert.equal(created.headers.get('set-cookie'), null)
  const record = g.seen[0]
  for (const header of ['cookie', 'authorization', 'x-syfra-authorization', 'x-forwarded-for']) assert.equal(record.headers[header], undefined)
  assert.equal(record.headers.origin, 'http://127.0.0.1:' + g.upstreamPort)
  assert.equal(record.headers['sec-fetch-site'], 'same-origin')
  assert.equal(record.headers['x-syfra-campaign-scope'], 'paper')
  assert.deepEqual(JSON.parse(record.body), body)
  for (const [url, data] of [
    ['/api/strategies/control', { action: 'start' }],
    ['/api/strategies/research', { text: 'Paper', target: { venue: 'paper', accountId: 'demo' } }],
    ['/api/strategies/research/databanks/portfolio', { op:'preview', bankId:'lab', recordId:'unit', policy:{} }],
    ['/api/strategies/research/databanks/license', { licenseKey: 'fixture' }],
  ]) assert.equal((await g.post(url, data, session)).status, 200, url)
  assert.equal((await g.post('/api/strategies/research/settings', { provider: 'claude' }, session, 'PATCH')).status, 200)
  assert.equal((await g.read('/api/strategies/signals?view=detected', session)).status, 200)
  assert.equal(g.seen.at(-1).url, '/api/strategies/signals?view=detected')
})

test('restringe o controle geral à sessão autenticada do ambiente Paper', async t => {
  const g = await setup(t)
  const route = '/api/syfra/power'
  const cmd = { action: 'restart', revision: 'b'.repeat(64), confirmed: true }
  assert.equal((await g.post(route, cmd)).status, 401)
  const session = await g.login()
  assert.equal((await g.post(route, cmd, { ...session, 'x-syfra-campaign-scope': 'bybit/testnet/x' })).status, 403)
  assert.equal((await g.read(route, session)).status, 200)
  assert.equal((await g.post(route, cmd, session)).status, 200)
  assert.equal(g.seen.length, 2)
  assert.equal(g.seen[1].headers['x-syfra-campaign-scope'], 'paper')
  assert.deepEqual(JSON.parse(g.seen[1].body), cmd)
})

test('encaminha o relatório OMEX somente para leitura autenticada', async t => {
  const g = await setup(t)
  assert.equal((await g.read(studyReport)).status, 401)
  const session = await g.login()
  assert.equal((await g.post(studyReport, {}, session)).status, 404)
  const report = await g.read(studyReport, session)
  assert.equal(report.status, 200)
  assert.equal(report.headers.get('content-disposition'), `attachment; filename="syfra-omex-study-${reportId}.json"`)
  assert.equal(g.seen.length, 1)
  assert.equal(g.seen[0].method, 'GET')
  assert.equal(g.seen[0].url, studyReport)
})

test('recusa ações e escopos live antes de acessar o backend', async t => {
  const g = await setup(t)
  const session = await g.login()
  for (const [path, data, status] of [
    ['/api/execution/accounts/bybit', {}, 404],
    ['/api/account/bybit', {}, 404],
    ['/api/execution', { action: 'manual-open' }, 403],
    ['/api/execution', { action: 'arm' }, 403],
    ['/api/strategies/control', { action: 'start', executionTarget: { venue: 'bingx' } }, 403],
    ['/api/strategies/research', { target: { venue: 'bybit' } }, 403],
  ]) assert.equal((await g.post(path, data, session)).status, status, path)
  assert.equal((await g.read('/api/strategies/control', { ...session, 'x-syfra-campaign-scope': 'bybit/mainnet/other' })).status, 403)
  assert.deepEqual(await (await g.read('/api/execution?scope=live', session)).json(), { live: null, paper: null })
  assert.deepEqual(g.seen, [])
})

test('encaminha o fechamento Paper individual e em lote com a confirmação', async t => {
  const g = await setup(t)
  const session = await g.login()
  const requestId = 'a88af785-b3a1-4ace-976a-b55b1008ae9f'
  const base = { walletId: 'demo', expectedRevision: 2, requestId }
  for (const body of [
    { ...base, action: 'paper-close', symbol: 'BTCUSDT', openedMs: 1750000000001 },
    { ...base, action: 'paper-close-all' },
  ]) {
    const result = await g.post('/api/execution', body, { ...session, 'x-syfra-confirm': requestId })
    assert.deepEqual(await result.json(), { paper: { wallets: ['wallet'] }, live: null })
    const record = g.seen.at(-1)
    assert.equal(record.headers['x-syfra-confirm'], requestId)
    assert.deepEqual(JSON.parse(record.body), body)
  }
})
