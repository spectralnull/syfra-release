import { createServer } from 'node:http'
import { createHash, timingSafeEqual } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { resolve, extname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { authenticated } from './peer.mjs'
import { localRequestAllowed } from 'syfra/server/loopback'
import { strategyBridge } from 'syfra/strategies/data/bridge'
import { executionMiddleware, executionRunner, readJsonBody, workerJson, RequestError } from 'syfra/execution/bridge'
import { diagnosticsBridge } from 'syfra/diagnostics/bridge'
import { powerBlocked } from 'syfra/server/power'

const types = { '.html':'text/html; charset=utf-8', '.js':'text/javascript', '.css':'text/css',
  '.png':'image/png', '.svg':'image/svg+xml', '.ttf':'font/ttf', '.woff2':'font/woff2' }
const read = async path => JSON.parse(await readFile(path, 'utf8'))

function plugin(bridge) {
  let run
  bridge.configureServer({middlewares:{use(fn) {run = fn}}})
  if (!run) throw Error('Missing middleware')
  return run
}

export function terminal(root, runtime, home, release, verifier) {
  const live = resolve(root, 'live')
  const python = process.env.ALGOMAKER_PYTHON
  const execute = executionRunner(root, runtime, live, python)
  const enabled = async () => (await read(join(home,'installation.json'))).bingx === true
  const call = async (operation,data) => {
    if (!await enabled()) throw new RequestError(403,'BingX desativada.')
    return workerJson(python,['-B','-m','windows_exchange',operation],process.cwd(),90000,
      'Não foi possível confirmar a resposta do executor. Confira a conta antes de repetir.',data)
  }
  const verify = async token => {
    if (typeof token!=='string' || token.length<32 || token.length>512 || !await enabled()) return false
    const expected = (await readFile(join(home,'config/execution.sha256'),'ascii')).trim()
    const hash = createHash('sha256').update(token).digest('hex')
    return /^[a-f0-9]{64}$/.test(expected) && timingSafeEqual(Buffer.from(expected),Buffer.from(hash))
  }
  const stack = [
    plugin(strategyBridge(root, runtime, {executionDir:live,executionPython:python})),
    executionMiddleware(async (scope, command) => {
      if (scope==='paper') return execute(scope,command)
      if (!await enabled()) throw new RequestError(403,'Live bloqueado.')
      if (!command) return {...await execute('live'),windowsBingx:true}
      const result = await call('command',command)
      if (result?.signalVenue!=='bybit' || !Array.isArray(result.accounts) ||
          !Number.isSafeInteger(result.revision)) throw new RequestError(503,'Resposta do executor inválida.')
      return {...result,windowsBingx:true}
    }, verify, q => call('manual-quote',q), q => call('chase-quote',q),
       undefined, undefined, () => powerBlocked(root)),
    plugin(diagnosticsBridge(root, live, runtime)),
  ]
  const server = createServer(async (req, res) => {
    const send = (code, value) => {
      if (res.writableEnded) return
      res.writeHead(code, {'Content-Type':'application/json; charset=utf-8'})
      res.end(JSON.stringify(value))
    }
    res.setHeader('Cache-Control','no-store')
    res.setHeader('X-Content-Type-Options','nosniff')
    res.setHeader('X-Frame-Options','DENY')
    res.setHeader('Referrer-Policy','no-referrer')
    try {
      const path = req.url.split('?')[0]
      if (!localRequestAllowed(req, req.method !== 'GET') ||
          !['127.0.0.1','localhost'].some(host => req.headers.host === host + ':' + req.socket.localPort) ||
          req.headers.forwarded !== undefined || req.headers['x-forwarded-for'] !== undefined ||
          !['none','same-origin',undefined].includes(req.headers['sec-fetch-site']))
        return send(403, {error:'Use a origem local do Syfra.'})
      const current = await read(join(home, 'installation.json'))
      if (path === '/healthz' && req.method === 'GET') {
        const state = await read(join(root,'windows-status.json'))
        const healthy = Math.abs(Date.now()/1000-state.at) < 30 && current.backend === release.releaseId
        return send(healthy ? 200 : 503, {healthy, backend:release.releaseId, frontend:current.frontend, mode:'paper', bingx:current.bingx===true})
      }
      const hash = createHash('sha256').update(req.headers.authorization || '').digest('hex')
      if (!timingSafeEqual(Buffer.from(verifier), Buffer.from(hash))) {
        res.setHeader('WWW-Authenticate','Basic realm="Syfra Windows", charset="UTF-8"')
        return send(401, {error:'Entre com o operador Windows do Syfra.'})
      }
      authenticated(req)
      if (path.startsWith('/api/')) {
        const scope = req.headers['x-syfra-campaign-scope'] ?? 'paper'
        const broker = current.bingx===true
        if (scope !== 'paper') {
          const match = /^bingx\/(mainnet|vst)\/(bx[0-9a-f]{24})$/.exec(scope)
          if (!broker || !match) return send(403,{error:'Destino indisponível.'})
          const accounts = await read(join(live,'accounts.json')).catch(()=>[])
          if (!accounts.some(a=>a.venue==='bingx' && a.environment===match[1] && a.id===match[2]))
            return send(403,{error:'Conta BingX não cadastrada.'})
        }
        if (path.startsWith('/api/account') || (path.startsWith('/api/execution/') &&
             (!broker || !['/api/execution/accounts/bingx','/api/execution/manual-quote','/api/execution/manual-chase-quote'].includes(path))) ||
             (req.headers['x-syfra-authorization']!==undefined && (!broker || path!=='/api/execution' || req.method!=='POST')))
          return send(403,{error:'Operação indisponível nesta instalação.'})
        if (path === '/api/windows' && req.method === 'GET')
          return send(200,{backend:release.releaseId,frontend:current.frontend,version:release.version,
                           status:await read(join(root,'windows-status.json')),runtime:release.runtime,
                           sources:Object.fromEntries(Object.entries(release.sources).map(([k,v]) => [k,v.revision]))})
        if (req.method !== 'GET' && req.headers['sec-fetch-site'] !== 'same-origin')
          return send(403,{error:'Use o navegador local.'})
        if (req.method !== 'GET' && current.maintenance) return send(409,{error:'Atualização em andamento.'})
        if (path==='/api/execution/accounts/bingx') {
          if (req.method!=='POST') return send(405,{error:'Use o formulário de cadastro.'})
          if (req.url!==path || await powerBlocked(root)) return send(409,{error:'Confira o controle geral e o formulário.'})
          try {
            const payload = await readJsonBody(req,4096)
            const receipt = await call('register',payload)
            if (!/^bx[a-f0-9]{24}$/.test(receipt?.accountId)) return send(503,{error:'Cadastro não confirmado.'})
            return send(200,{accountId:receipt.accountId})
          } catch (err) {
            if (err instanceof RequestError) return send(err.status,{error:err.message})
            return send(503,{error:'Falha ao cadastrar a conta.'})
          }
        }
        let index = 0
        const next = () => {
          if (index === stack.length) return send(404,{error:'Rota indisponível.'})
          return Promise.resolve(stack[index++](req,res,next)).catch(() => send(503,{error:'Falha no serviço local.'}))
        }
        return await next()
      }
      if (req.method !== 'GET') return send(405,{})
      const asset = path === '/' ? 'index.html' : decodeURIComponent(path.slice(1))
      if (!/^[A-Za-z0-9_ @+./-]+$/.test(asset) || asset.split('/').some(p=>!p || p.startsWith('.') || /[. ]$/.test(p))
          || !Object.hasOwn(types,extname(asset)) || !/^[0-9]{14}-[a-f0-9]{12}$/.test(current.frontend))
        return send(404,{})
      const dist = resolve(fileURLToPath(import.meta.url),'../../../',current.frontend,'bundle/dist')
      let body
      try { body = await readFile(join(dist,asset)) } catch { return send(404,{}) }
      res.writeHead(200, {'Content-Type':types[extname(asset)]})
      res.end(body)
    } catch { send(503,{error:'Serviço local indisponível.'}) }
  })
  server.requestTimeout = 90000
  return server
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const home = process.env.SYFRA_HOME
  const release = await read(new URL('../manifest.json',import.meta.url))
  const verifier = (await readFile(join(home,'config/operator.sha256'),'ascii')).trim()
  if (!/^[a-f0-9]{64}$/.test(verifier)) throw Error('Operador indisponível')
  terminal(process.env.SYFRA_STATE,process.env.SYFRA_RUNTIME,home,release,verifier).listen(17831,'127.0.0.1')
}
