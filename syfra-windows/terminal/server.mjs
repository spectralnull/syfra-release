import { createServer } from 'node:http'
import { lstat, readFile, readdir } from 'node:fs/promises'
import { extname, join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { parseArgs } from 'node:util'

const contentTypes = new Map([
  ['.html', 'text/html; charset=utf-8'], ['.css', 'text/css; charset=utf-8'],
  ['.js', 'text/javascript; charset=utf-8'], ['.ttf', 'font/ttf'], ['.png', 'image/png'],
  ['', 'text/plain; charset=utf-8'],
])
async function publicAssets(dist) {
  // Serve a fixed in-memory catalog. A URL never becomes a filesystem path.
  for (const dir of [dist, join(dist, 'fonts'), join(dist, 'assets')]) {
    if (!(await lstat(dir)).isDirectory()) throw Error('Diretório de assets inválido.')
  }
  const files = new Map()
  async function add(name) {
    const file = join(dist, name)
    if (!(await lstat(file)).isFile()) throw Error('Asset inválido: ' + name)
    files.set('/' + name, { type: contentTypes.get(extname(name)), body: await readFile(file) })
  }
  for (const name of ['index.html', 'windows.css', 'Silver serpent emblem on transparent background.png',
    'fonts/FiraCode-Regular.ttf', 'fonts/FiraCode-SemiBold.ttf', 'fonts/LICENSE']) await add(name)
  for (const name of await readdir(join(dist, 'assets'))) {
    if (/^[a-z0-9_-]+\.(?:js|css)$/i.test(name)) await add('assets/' + name)
  }
  files.set('/', files.get('/index.html'))
  return files
}

export async function createTerminal(bundle, { desktopMode = 'installed' } = {}) {
  const { createBridges, localRequestAllowed, status } = await import(pathToFileURL(join(resolve(bundle), 'bridges.mjs')).href)
  const bridge = createBridges()
  const assets = await publicAssets(join(bundle, 'dist'))
  const index = assets.get('/index.html')
  const marker = desktopMode === 'installed' ? 'installed' : 'portable'
  index.body = Buffer.from(index.body.toString('utf8').replace('</head>',
    '<meta name="syfra-windows-research" content="' + marker + '"></head>'))
  return createServer({ requestTimeout: 15_000, headersTimeout: 10_000 }, async (req, res) => {
    res.setHeader('X-Content-Type-Options', 'nosniff')
    res.setHeader('X-Frame-Options', 'DENY')
    res.setHeader('Referrer-Policy', 'no-referrer')
    res.setHeader('Cache-Control', 'no-store')
    res.setHeader('Content-Type', 'application/json; charset=utf-8')
    res.setHeader('Content-Security-Policy', "default-src 'self'; connect-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
    const fail = (code, error) => {
      res.statusCode = code
      return res.end(JSON.stringify({ error }))
    }
    try {
      const port = req.socket.localPort
      const host = req.headers.host
      const suffix = port === 80 ? '' : ':' + port
      if (!localRequestAllowed(req, false) || req.headers.forwarded || req.headers['x-forwarded-for']
        || req.headers['sec-fetch-site'] === 'cross-site'
        || (host !== '127.0.0.1' + suffix && host !== 'localhost' + suffix))
        return fail(403, 'Use o terminal local aberto pelo launcher.')
      // No privileged actions or local state are exposed prior to Windows operator authentication.
      if (req.method !== 'GET' && req.method !== 'HEAD') {
        res.setHeader('Allow', 'GET, HEAD')
        return fail(405, status.reason)
      }
      const path = req.url?.split('?')[0] ?? ''
      if (path.startsWith('/api/')) {
        if (req.method !== 'GET') {
          res.setHeader('Allow', 'GET')
          return fail(405, 'Consulta via GET.')
        }
        if (path === '/api/windows/status') return res.end(JSON.stringify(status))
        return await bridge(req, res, () => fail(404, 'Recurso desconhecido.'))
      }
      let asset
      try { asset = assets.get(decodeURIComponent(path)) } catch { return fail(400, 'URL inválida.') }
      if (!asset) return fail(404, 'Arquivo indisponível.')
      res.setHeader('Content-Type', asset.type)
      res.setHeader('Content-Length', asset.body.length)
      res.end(req.method === 'HEAD' ? undefined : asset.body)
    } catch {
      if (!res.headersSent) return fail(500, 'O terminal não conseguiu concluir a consulta.')
      res.destroy()
    }
  })
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const { values } = parseArgs({ options: { bundle: { type: 'string' }, port: { type: 'string', default: '17831' } } })
  const port = Number(values.port)
  if (!values.bundle || !/^\d+$/.test(values.port) || !Number.isInteger(port) || port < 1 || port > 65535)
    throw Error('Uso: node terminal/server.mjs --bundle <bundle> --port <1-65535>')
  const server = await createTerminal(resolve(values.bundle))
  server.listen(port, '127.0.0.1', () => console.log('syfra-windows · observação · http://127.0.0.1:' + port))
}
