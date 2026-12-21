import { createServer } from 'node:http'
import { randomBytes, timingSafeEqual } from 'node:crypto'
import { execFile } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { join, resolve, isAbsolute } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { parseArgs } from 'node:util'

// These are projections of the worker's state. Actions live on the separate Monitor control route.
const flowOperations = new Map([
  ['/api/strategies/portfolio', 'portfolio'],
  ['/api/execution', 'execution'],
  ['/api/strategies/signals', 'signals'],
  ['/api/strategies/signals/detail', 'signal-detail'],
])
const controls = new Set(['pause-monitor', 'configure-monitor', 'resume-monitor'])
const scopePattern = /^(?:paper|(?:bybit\/(?:mainnet|testnet)|bingx\/(?:mainnet|vst))\/[a-zA-Z0-9_-]{1,64})$/
const secret = () => randomBytes(32).toString('hex')
function matches(value, expected) {
  return typeof value === 'string' && /^[a-f0-9]{64}$/.test(value) && expected !== null &&
    timingSafeEqual(Buffer.from(value, 'ascii'), Buffer.from(expected, 'ascii'))
}

async function jsonBody(req) {
  let size = 0
  const parts = []
  for await (const part of req) {
    size += part.length
    if (size > 1024) throw new RangeError()
    parts.push(part)
  }
  return JSON.parse(Buffer.concat(parts).toString('utf8'))
}

// This process serves one interactive Windows user and one account or Paper wallet.
// Its process arguments and HTTP requests never select an executable on behalf of a browser.
export function nativeController(python, release, state, scope) {
  if (!isAbsolute(python) || !isAbsolute(state) || !scopePattern.test(scope)) throw Error('Invalid native controller configuration.')
  const script = join(release, 'engine', 'monitor_control.py')
  return (command, operation = command ? 'command' : 'status') => new Promise((done, reject) => {
    const child = execFile(python, ['-I','-B',script,'--state-dir',state,'--scope',scope,operation],
      { cwd: release, windowsHide: true, timeout: 10000, maxBuffer: operation === 'command' || operation === 'status' ? 256 * 1024 : 8 * 1024 * 1024, encoding: 'utf8' }, (error, stdout) => {
        if (error) return reject(error)
        try {
          const result = JSON.parse(stdout)
          if (![200,202,400,403,404,409,413,503].includes(result.status) || !result.body || typeof result.body !== 'object')
            throw Error('Invalid native controller response.')
          done(result)
        } catch (reason) { reject(reason) }
      })
    child.stdin.on('error', () => {})
    child.stdin.end(command ? JSON.stringify(command) : undefined)
  })
}

export async function operatorTerminal({bundle, scope, control, now = Date.now}) {
  if (!scopePattern.test(scope)) throw Error('Invalid Windows Monitor scope.')
  const { createSignalTapeReader, signalListQuery, signalDetailQuery } =
    await import(pathToFileURL(join(resolve(bundle), 'bridges.mjs')).href)
  // A reader (including the incremental head and archive pages) belongs to this one account session.
  const readTape = createSignalTapeReader(async query => {
    const result = await control(query, 'signals')
    if (result.status !== 200 && result.body.status !== 'unavailable') throw Error('Fonte de sinais indisponível.')
    return result.body
  })
  const [venue, , account] = scope.split('/')
  const assets = new Map()
  for (const [url, file, type] of [
    ['/', 'monitor/index.html', 'text/html; charset=utf-8'],
    ['/monitor.js', 'monitor/monitor.js', 'text/javascript; charset=utf-8'],
    ['/monitor.css', 'monitor/monitor.css', 'text/css; charset=utf-8'],
    [encodeURI('/Silver serpent emblem on transparent background.png'),
      'dist/Silver serpent emblem on transparent background.png', 'image/png'],
    ['/fonts/FiraCode-Regular.ttf','dist/fonts/FiraCode-Regular.ttf','font/ttf'],
    ['/fonts/FiraCode-SemiBold.ttf','dist/fonts/FiraCode-SemiBold.ttf','font/ttf'],
  ]) assets.set(url, {body:await readFile(join(bundle,file)), type})
  const opened = now()
  let ticket = secret()
  let session = null
  let lastUse = opened
  const expired = () => session === null ? now()-opened >= 60_000 :
    now()-opened >= 12*3600_000 || now()-lastUse >= 30*60_000
  const server = createServer({requestTimeout:12_000,headersTimeout:10_000}, async (req,res) => {
    res.setHeader('Cache-Control','no-store')
    res.setHeader('X-Content-Type-Options','nosniff')
    res.setHeader('Referrer-Policy','no-referrer')
    res.setHeader('X-Frame-Options','DENY')
    res.setHeader('Content-Security-Policy',"default-src 'none'; connect-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
    const reply = (code, body) => {
      res.writeHead(code, {'Content-Type':'application/json; charset=utf-8'})
      res.end(JSON.stringify(body))
    }
    const host = '127.0.0.1:'+req.socket.localPort
    if (req.socket.remoteAddress !== '127.0.0.1' || req.headers.host !== host ||
        req.headers.forwarded !== undefined || req.headers['x-forwarded-for'] !== undefined ||
        (req.headers['sec-fetch-site'] === 'cross-site' && req.headers['sec-fetch-mode'] !== 'navigate') ||
        (req.headers.origin !== undefined && req.headers.origin !== 'http://'+host))
      return reply(403,{error:'Origem inválida.'})
    const asset = assets.get(req.url)
    if (asset && req.method === 'GET') {
      res.writeHead(200,{'Content-Type':asset.type})
      res.end(asset.body)
      return
    }
    if (!req.url?.startsWith('/') || req.url.startsWith('//') || req.url.includes('\\'))
      return reply(400,{error:'URL inválida.'})
    const url = new URL(req.url, 'http://' + host)
    const operation = flowOperations.get(url.pathname)
    const login = req.url === '/api/session'
    const actions = req.url === '/api/strategies/control'
    if ((!operation && !actions && !login) || (operation === 'portfolio' && scope !== 'paper') ||
        (operation === 'execution' && scope === 'paper')) return reply(404,{error:'Recurso desconhecido.'})
    if (operation && req.method !== 'GET' || login && req.method !== 'POST' ||
        actions && req.method !== 'GET' && req.method !== 'POST')
      return reply(405,{error:'Método indisponível.'})
    if (req.method === 'POST' && (req.headers.origin !== 'http://'+host ||
        req.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json'))
      return reply(403,{error:'A confirmação requer a sessão local.'})
    if (expired()) {
      res.setHeader('X-Syfra-Session-State','expired')
      return reply(403,{error:'Sessão expirada. Use Abrir 3:flow no syfra.exe.'})
    }
    try {
      if (login) {
        const body = await jsonBody(req)
        if (!matches(body?.ticket,ticket) || expired()) return reply(403,{error:'Convite inválido ou já utilizado.'})
        ticket = null
        session = secret()
        lastUse = now()
        return reply(200,{scope,session})
      }
      if (!matches(req.headers['x-syfra-session'],session)) {
        res.setHeader('X-Syfra-Session-State','expired')
        return reply(403,{error:'Sessão inválida. Use Abrir 3:flow no syfra.exe.'})
      }
      if (req.headers['x-syfra-campaign-scope'] !== scope)
        return reply(403,{error:'Sessão ou destino inválido.'})
      lastUse = now()
      if (operation === 'signals') {
        const query = signalListQuery(url.searchParams)
        if (!query) return reply(400,{error:'Consulta de sinais inválida.'})
        const page = await readTape(query)
        const campaign = url.searchParams.get('campaign')
        if (campaign && page.campaignId && campaign !== page.campaignId)
          return reply(200,{status:'ready',campaignId:page.campaignId,heartbeatAt:page.heartbeatAt,
            events:[],nextCursor:null,cursorExpired:true})
        return reply(page.status === 'unavailable' ? 503 : 200, page)
      }
      if (operation === 'signal-detail') {
        const query = signalDetailQuery(url.searchParams)
        if (!query) return reply(400,{error:'Consulta de avaliação inválida.'})
        if (query.venue !== venue || (scope !== 'paper' && query.account !== account))
          return reply(409,{error:'A avaliação pertence a outro destino.'})
        const result = await control(query, operation)
        return reply(result.status,result.body)
      }
      if (url.search && !(operation === 'execution' && url.search === '?scope=live'))
        return reply(400,{error:'Consulta inválida para este recurso.'})
      const command = req.method === 'POST' ? await jsonBody(req) : undefined
      if (req.method === 'POST' && !controls.has(command?.action))
        return reply(400,{error:'Selecione uma ação do Monitor.'})
      const result = await control(command, operation ?? (command ? 'command' : 'status'))
      return reply(result.status,result.body)
    } catch (err) {
      if (err instanceof RangeError) return reply(413,{error:'Solicitação muito grande.'})
      if (err instanceof SyntaxError) return reply(400,{error:'JSON inválido.'})
      return reply(503,{error:'Controlador nativo indisponível.'})
    }
  })
  // A closed browser eventually releases its short-lived loopback listener.
  const timer = setInterval(()=>{ if(expired()) { server.close(); server.closeIdleConnections() } }, 15_000).unref()
  server.on('close',()=>{ clearInterval(timer); ticket=null; session=null })
  return {server,ticket}
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const {values} = parseArgs({options:{scope:{type:'string'},state:{type:'string'},python:{type:'string'}}})
  if(process.platform !== 'win32' || !values.state || !values.python || !scopePattern.test(values.scope))
    throw Error('Inicie com Open-Syfra.ps1 na sessão do operador Windows.')
  const release = fileURLToPath(new URL('../',import.meta.url))
  const session = await operatorTerminal({bundle:join(release,'bundle'),scope:values.scope,
    control:nativeController(values.python,release,values.state,values.scope)})
  session.server.listen(0,'127.0.0.1', () => {
    // Read by Open-Syfra.ps1 over its private stdout pipe.
    console.log('http://127.0.0.1:'+session.server.address().port+'/#ticket='+session.ticket)
  })
}
