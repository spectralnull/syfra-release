import { createHash, createHmac, randomBytes, timingSafeEqual } from 'node:crypto'
import { constants, closeSync, fstatSync, lstatSync, openSync, readFileSync, unlinkSync } from 'node:fs'
import { open, readFile, realpath } from 'node:fs/promises'
import { createServer } from 'node:http'
import { dirname, extname, resolve } from 'node:path'
import { Readable } from 'node:stream'
import { pipeline } from 'node:stream/promises'
import { pathToFileURL } from 'node:url'
import { parseArgs } from 'node:util'

const cookieName = 'syfra_mac_session'
const credential = /^[0-9a-f]{64}$/
const loginScript = `(async () => {
  const ticket = location.hash.slice(1);
  history.replaceState(null, '', '/connect');
  try {
    const response = await fetch('/session', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ticket }) });
    if (!response.ok) throw Error();
    location.replace('/#research/actions');
  } catch {
    document.getElementById('status').textContent = 'Abra novamente o iniciador do syfra no Mac para obter uma sessão.';
  }
})();`
const loginPage = `<!doctype html><html lang="pt-BR"><meta charset="utf-8"><title>syfra</title><body><p id="status">Abrindo o syfra…</p><script>${loginScript}</script></body></html>`
const loginHash = createHash('sha256').update(loginScript).digest('base64')
const uuid = '[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}'
const bankId = '[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}'
const research = '/api/strategies/research'
const banks = research + '/databanks'
const execution = '/api/execution'
const paperActions = new Set(['paper-create', 'paper-resume', 'paper-close', 'paper-close-all'])
const routes = [
  ['GET', /^\/api\/syfra\/power$/],
  ['POST', /^\/api\/syfra\/power$/],
  ['GET', /^\/api\/(?:execution|diagnostics|strategies\/(?:status|replay|portfolio|control|system|mining|signals(?:\/detail)?))$/],
  ['POST', /^\/api\/(?:execution|strategies\/(?:control|period))$/],
  ['POST', new RegExp('^' + research + '(?:/campaigns/start)?$')],
  ['GET', new RegExp('^' + research + '/(?:settings|campaigns|' + uuid + '(?:/report)?|campaigns/' + uuid + '/export)$')],
  ['PATCH', new RegExp('^' + research + '/(?:settings|campaigns/' + uuid + ')$')],
  ['DELETE', new RegExp('^' + research + '/campaigns/' + uuid + '$')],
  ['GET', new RegExp('^' + banks + '(?:/license|/tests/' + uuid + '|/' + bankId + '/records(?:/' + bankId + '/export)?)?$')],
  ['POST', new RegExp('^' + banks + '/(?:license|portfolio|' + bankId + '/(?:import|records/' + bankId + '/tests))$')],
]
const assetTypes = {
  '.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript',
  '.ttf': 'font/ttf', '.woff2': 'font/woff2', '.png': 'image/png', '.svg': 'image/svg+xml',
}
const assets = /^\/(?:index\.html|assets\/[\w.-]+\.(?:css|js)|fonts\/[\w.-]+\.(?:ttf|woff2)|syfra\.svg|Silver serpent (?:emblem on|syfra logo with) transparent background\.png)$/

function fail(status, message) {
  throw Object.assign(new Error(message), { status })
}

function json(res, status, value) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' })
  res.end(JSON.stringify(value))
}

// Single synchronous claim so two requests cannot redeem the same launch ticket.
function claimTicket(file, candidate) {
  if (typeof candidate !== 'string' || !credential.test(candidate)) return false
  let fd
  try {
    const parent = lstatSync(dirname(file))
    if (!parent.isDirectory() || parent.uid !== process.getuid() || (parent.mode & 0o077)) return false
    fd = openSync(file, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK)
    const info = fstatSync(fd)
    if (!info.isFile() || info.uid !== parent.uid || (info.mode & 0o077) || info.size > 65 ||
        Date.now() - info.mtimeMs > 5 * 60_000) return false
    const ticket = readFileSync(fd, 'utf8').trimEnd()
    if (!credential.test(ticket) || !timingSafeEqual(Buffer.from(ticket), Buffer.from(candidate))) return false
    unlinkSync(file)
    return true
  } catch {
    return false
  } finally {
    if (fd !== undefined) closeSync(fd)
  }
}

async function bodyBytes(req, limit) {
  if (Number(req.headers['content-length']) > limit) {
    req.resume()
    fail(413, 'Pedido muito grande.')
  }
  const chunks = []
  let length = 0
  for await (const chunk of req.iterator({ destroyOnReturn: false })) {
    length += chunk.length
    if (length > limit) {
      req.resume()
      fail(413, 'Pedido muito grande.')
    }
    chunks.push(chunk)
  }
  return Buffer.concat(chunks)
}

function parseObject(bytes) {
  let data
  try { data = JSON.parse(bytes.toString('utf8')) } catch { /* handled below */ }
  if (!data || typeof data !== 'object' || Array.isArray(data)) fail(400, 'Objeto JSON inválido.')
  return data
}

async function requestBody(req, path) {
  if (!['POST', 'PATCH'].includes(req.method)) {
    if (req.headers['transfer-encoding'] || Number(req.headers['content-length'])) fail(400, 'Corpo inesperado.')
    return
  }
  const binary = path.startsWith(banks + '/') && path.endsWith('/import')
  const type = req.headers['content-type']?.split(';')[0]?.trim().toLowerCase()
  if (type !== (binary ? 'application/octet-stream' : 'application/json')) fail(415, 'Formato inválido.')
  const bytes = await bodyBytes(req, binary ? 32 * 1024 * 1024 : 32768)
  if (!binary) {
    const data = parseObject(bytes)
    if (path === execution && !paperActions.has(data.action) ||
        path === '/api/strategies/control' && Object.hasOwn(data, 'executionTarget') ||
        path === research && Object.hasOwn(data, 'target') && data.target?.venue !== 'paper')
      fail(403, 'Esta instalação executa campanhas Paper.')
  }
  return bytes
}

async function serveApi(req, res, url, upstreamPort) {
  const path = url.pathname
  if (!routes.some(([method, pattern]) => req.method === method && pattern.test(path))) fail(404, 'Recurso indisponível.')
  const scope = req.headers['x-syfra-campaign-scope']
  if (scope !== undefined && scope !== 'paper') fail(403, 'Selecione uma carteira Paper.')
  // A client browsing a live tab can poll its status without contacting a live worker.
  if (path === execution && url.search) {
    if (req.method === 'GET' && url.search === '?scope=live') return json(res, 200, { live: null, paper: null })
    fail(403, 'Selecione uma carteira Paper.')
  }
  const body = await requestBody(req, path)
  const origin = 'http://127.0.0.1:' + upstreamPort
  const headers = { Origin: origin, 'Sec-Fetch-Site': 'same-origin', 'X-Syfra-Campaign-Scope': 'paper' }
  for (const key of ['content-type', 'x-syfra-request-id', 'x-syfra-confirm-cpu']) {
    if (req.headers[key] !== undefined) headers[key] = req.headers[key]
  }
  if (path === execution && req.headers['x-syfra-confirm'] !== undefined)
    headers['x-syfra-confirm'] = req.headers['x-syfra-confirm']
  const controller = new AbortController()
  const onClose = () => controller.abort()
  res.once('close', onClose)
  try {
    const response = await fetch(origin + path + url.search, {
      method: req.method, headers, body, redirect: 'error',
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(320_000)]),
    })
    if (path === execution && response.ok) {
      const { paper, paperError } = await response.json()
      return json(res, 200, { paper: paper ?? null, live: null, ...(paperError && { paperError }) })
    }
    const type = response.headers.get('content-type') || ''
    // The .alg export middleware sets the payload type inconsistently; the route identifies the download.
    const algExport = path.startsWith(banks + '/') && path.endsWith('/export') && response.ok
    if (!algExport && !type.startsWith('application/json')) {
      await response.body?.cancel()
      fail(502, 'Resposta inesperada do serviço local.')
    }
    res.setHeader('Content-Type', algExport ? 'application/octet-stream' : 'application/json; charset=utf-8')
    const disposition = response.headers.get('content-disposition')
    if (disposition && (path.endsWith('/export') || path.startsWith(research + '/') && path.endsWith('/report')))
      res.setHeader('Content-Disposition', disposition)
    res.statusCode = response.status
    if (response.body) await pipeline(Readable.fromWeb(response.body), res)
    else res.end()
  } finally {
    res.off('close', onClose)
  }
}

export function createGateway({ dist, ticketFile, upstreamPort = 5173 }) {
  const root = resolve(dist)
  const sessions = new Set()
  return createServer({ headersTimeout: 12_000, requestTimeout: 90_000 }, async (req, res) => {
    const host = '127.0.0.1:' + req.socket.localPort
    const sameOrigin = 'http://' + host
    res.setHeader('Cache-Control', 'no-store')
    res.setHeader('Referrer-Policy', 'no-referrer')
    res.setHeader('X-Content-Type-Options', 'nosniff')
    res.setHeader('X-Frame-Options', 'DENY')
    res.setHeader('Cross-Origin-Resource-Policy', 'same-origin')
    res.setHeader('Content-Security-Policy', "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:")
    try {
      if (req.socket.remoteAddress !== '127.0.0.1' || req.headers.host !== host ||
          (req.headers.origin !== undefined && req.headers.origin !== sameOrigin)) fail(403, 'Origem inválida.')
      const writable = req.method !== 'GET' && req.method !== 'HEAD'
      if (writable && (req.headers.origin !== sameOrigin || req.headers['sec-fetch-site'] !== 'same-origin'))
        fail(403, 'Use o navegador aberto pelo syfra.')
      if (!req.url?.startsWith('/') || req.url.startsWith('//') || req.url.includes('\\')) fail(400, 'Caminho inválido.')
      const url = new URL(req.url, sameOrigin)
      if (url.pathname === '/healthz' && req.method === 'GET') {
        const nonce = url.searchParams.get('nonce')
        if (url.searchParams.size !== 1 || !credential.test(nonce ?? '')) fail(400, 'Desafio inválido.')
        const idFile = await open(resolve(dirname(ticketFile), 'instance-id'), constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK)
        try {
          const info = await idFile.stat()
          if (!info.isFile() || info.size > 65 || info.uid !== process.getuid() || (info.mode & 0o077))
            fail(503, 'Identidade da instalação indisponível.')
          const id = (await idFile.readFile('utf8')).trimEnd()
          if (!credential.test(id)) fail(503, 'Identidade da instalação indisponível.')
          res.writeHead(200, { 'Content-Type': 'text/plain' })
          return res.end(createHmac('sha256', id).update(nonce).digest('hex') + '\n')
        } finally {
          await idFile.close()
        }
      }
      if (url.pathname === '/connect' && req.method === 'GET' && !url.search) {
        res.setHeader('Content-Security-Policy', `default-src 'none'; script-src 'sha256-${loginHash}'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'`)
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' })
        return res.end(loginPage)
      }
      if (url.pathname === '/session' && req.method === 'POST' && !url.search) {
        if (req.headers['content-type'] !== 'application/json') fail(415, 'Formato inválido.')
        const data = parseObject(await bodyBytes(req, 128))
        if (!claimTicket(ticketFile, data.ticket)) fail(403, 'O link de abertura expirou.')
        const token = randomBytes(32).toString('hex')
        if (sessions.size >= 16) sessions.delete(sessions.values().next().value)
        sessions.add(token)
        res.setHeader('Set-Cookie', cookieName + '=' + token + '; HttpOnly; SameSite=Strict; Path=/')
        return json(res, 200, { ok: true })
      }
      const cookie = req.headers.cookie?.split(/;\s*/).find(c => c.startsWith(cookieName + '='))?.slice(cookieName.length + 1)
      if (!sessions.has(cookie)) fail(401, 'Abra o iniciador do syfra no Mac para acessar o terminal.')
      if (url.pathname.startsWith('/api/')) return await serveApi(req, res, url, upstreamPort)
      if (!['GET', 'HEAD'].includes(req.method)) fail(405, 'Método inválido.')
      let file
      try { file = url.pathname === '/' ? '/index.html' : decodeURIComponent(url.pathname) } catch { fail(400, 'Caminho inválido.') }
      if (!assets.test(file)) fail(404, 'Arquivo indisponível.')
      const candidate = resolve(root, '.' + file)
      if (await realpath(candidate).catch(() => '') !== candidate) fail(404, 'Arquivo indisponível.')
      const bytes = await readFile(candidate)
      res.writeHead(200, { 'Content-Type': assetTypes[extname(file)], 'Content-Length': bytes.length })
      res.end(req.method === 'HEAD' ? undefined : bytes)
    } catch (error) {
      if (!res.headersSent && !res.destroyed) json(res, error.status ?? 502, { error: error.status ? error.message : 'Serviço local indisponível.' })
      else if (!res.destroyed) res.destroy()
    }
  })
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const { values } = parseArgs({ options: { dist: { type: 'string' }, 'ticket-file': { type: 'string' } } })
  if (!values.dist || !values['ticket-file']) throw Error('Informe --dist e --ticket-file.')
  const dist = await realpath(values.dist)
  await readFile(resolve(dist, 'index.html'))
  createGateway({ dist, ticketFile: resolve(values['ticket-file']) }).listen(18473, '127.0.0.1')
}
