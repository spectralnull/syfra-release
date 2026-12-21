import type { Connect, Plugin } from 'vite'
import { localRequestAllowed } from '../server/loopback'
import { AccountError, createAccountSession, parseAccountCommand } from './bybit'

export function accountBridge(): Plugin {
  const session = createAccountSession()
  const middleware: Connect.NextHandleFunction = async (req, res, next) => {
    if (req.url?.split('?')[0] !== '/api/account/bybit') return next()
    res.setHeader('Content-Type', 'application/json; charset=utf-8')
    res.setHeader('Cache-Control', 'no-store')
    res.setHeader('X-Content-Type-Options', 'nosniff')
    try {
      if (!localRequestAllowed(req, req.method !== 'GET'))
        throw new AccountError(403, 'Use the local syfra server.')
      if (req.method === 'GET') {
        res.end(JSON.stringify(session.status()))
        return
      }
      if (req.method !== 'POST') {
        res.setHeader('Allow', 'GET, POST')
        throw new AccountError(405, 'Unsupported account request.')
      }
      if (req.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json')
        throw new AccountError(415, 'JSON required.')
      const chunks: Buffer[] = []
      let bytes = 0
      for await (const chunk of req.iterator({ destroyOnReturn: false })) {
        bytes += chunk.length
        if (bytes > 4096) {
          req.resume()
          throw new AccountError(413, 'Account request is too large.')
        }
        chunks.push(Buffer.from(chunk))
      }
      let body: unknown
      try {
        body = JSON.parse(Buffer.concat(chunks).toString('utf8'))
      } catch {
        throw new AccountError(400, 'Invalid JSON.')
      }
      const status = await session.apply(parseAccountCommand(body))
      res.end(JSON.stringify(status))
    } catch (error) {
      res.statusCode = error instanceof AccountError ? error.status : 500
      res.end(
        JSON.stringify({
          error: error instanceof AccountError ? error.message : 'Account service unavailable.',
        }),
      )
    }
  }
  return {
    name: 'syfra-bybit-account',
    configureServer(server) {
      server.middlewares.use(middleware)
    },
    configurePreviewServer(server) {
      server.middlewares.use(middleware)
    },
  }
}
