import { createServer } from 'node:http'
import { readFile, rename, writeFile, mkdir } from 'node:fs/promises'
import { dirname, extname, join, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import { session } from './session.mjs'
import { accountBridge } from 'syfra/account/bridge'
import { strategyBridge } from 'syfra/strategies/data/bridge'
import { executionBridge } from 'syfra/execution/bridge'
import { diagnosticsBridge } from 'syfra/diagnostics/bridge'

const bundle = dirname(fileURLToPath(import.meta.url))
const web = join(bundle, 'web')
const state = resolve(process.env.SYFRA_STRATEGY_STATE_DIR)
const live = resolve(process.env.SYFRA_EXECUTION_DIR)
const runtime = resolve(process.env.SYFRA_STRATEGY_RUNTIME_DIR)
const python = process.env.SYFRA_EXECUTION_PYTHON
const port = 18474
const types = { '.html':'text/html; charset=utf-8', '.js':'text/javascript', '.css':'text/css',
  '.ttf':'font/ttf', '.svg':'image/svg+xml', '.png':'image/png', '.woff2':'font/woff2', '.webp':'image/webp' }
const auth = session(port)
const stack = []
async function asset(req, res) {
  const raw = req.url.split('?')[0]
  if (!raw.startsWith('/') || raw.includes('\\')) { res.writeHead(404); return res.end() }
  const name = raw === '/' ? '/index.html' : decodeURIComponent(raw)
  const file = resolve(web, '.' + name)
  const type = types[extname(file)]
  if (!['GET','HEAD'].includes(req.method) || !type || !file.startsWith(web + sep) || name.includes('..')) {
    res.writeHead(404); return res.end()
  }
  try {
    const bytes = await readFile(file)
    res.setHeader('Content-Type', type)
    res.end(bytes)
  } catch { res.writeHead(404); res.end() }
}
const server = createServer((req, res) => {
  res.setHeader('X-Frame-Options', 'DENY')
  res.setHeader('X-Content-Type-Options', 'nosniff')
  res.setHeader('Cache-Control', 'no-store')
  res.setHeader('Referrer-Policy', 'no-referrer')
  res.setHeader('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
  let index = 0
  function next(err) {
    if (err) { if (!res.headersSent) res.writeHead(500); return res.end() }
    const handler = stack[index++] || asset
    Promise.resolve().then(() => handler(req, res, next)).catch(next)
  }
  auth.authorize(req, res, next)
})
process.umask(0o077)
await mkdir(state, {recursive:true, mode:0o700})
await new Promise((ok, fail) => server.once('error', fail).listen(port, '127.0.0.1', ok))
const options = {executionDir:live, executionPython:python,
  codexHome:process.env.SYFRA_RESEARCH_CODEX_HOME, claudeHome:process.env.SYFRA_RESEARCH_CLAUDE_HOME,
  omexUrl:process.env.SYFRA_OMEX_URL}
for (const plugin of [diagnosticsBridge(state,live,runtime), accountBridge(),
    strategyBridge(state,runtime,options),executionBridge(state,runtime,live,undefined,python)]) {
  plugin.configureServer({httpServer:server, middlewares:{use(fn) {stack.push(fn)}}})
}
const receipt = join(state, 'mac-session.json')
const temp = receipt + '.' + process.pid
await writeFile(temp, JSON.stringify({proof:auth.proof,secret:auth.secret,pid:process.pid,port}), {mode:0o600, flag:'wx'})
await rename(temp,receipt)
process.on('SIGTERM', () => server.close(() => process.exit(0)))
