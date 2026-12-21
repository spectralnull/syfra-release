import { execFile } from 'node:child_process'
import { stat } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { Connect } from 'vite'
import { localRequestAllowed } from './loopback'
import { localOwnerBrowser } from './localPeer'

const path = '/api/syfra/notifications'
type Reply = { status: number; body: unknown }
type Runner = (input?: string) => Promise<Reply>

export function notifications(state: string, live: string, signal: AbortSignal) {
  const args = ['-B', '-m', 'execution.notifications', state, live]
  const run: Runner = input => new Promise((done, reject) => {
    const child = execFile('python3', [...args, 'settings'], {
      encoding: 'utf8', signal, timeout: 12000, maxBuffer: 8192,
    }, (failure, stdout) => {
      if (!failure) {
        try {
          const data = JSON.parse(stdout)
          if ([200, 400, 409, 502, 503].includes(data.status) && data.body) return done(data)
        } catch { /* Never surface process output. */ }
      }
      reject(Error('Notificações indisponíveis.'))
    })
    child.stdin?.on('error', () => {})
    child.stdin?.end(input)
  })
  let polling = false
  let inactive: number | undefined
  async function poll() {
    if (polling || signal.aborted) return
    polling = true
    try {
      const file = await stat(resolve(state, 'notifications/discord.sqlite3'))
      if (inactive === file.mtimeMs || signal.aborted) return
      inactive = await new Promise<number | undefined>(done => {
        execFile('python3', [...args, 'poll'], { signal, timeout: 30000, maxBuffer: 8192 },
          (error, stdout) => done(!error && stdout.trim() === 'inactive' ? file.mtimeMs : undefined))
      })
    } catch { /* No settings yet. Try again at the next tick. */ }
    finally { polling = false }
  }
  return { poll, middleware: notificationMiddleware(run) }
}

export function notificationMiddleware(run: Runner, owner = localOwnerBrowser): Connect.NextHandleFunction {
  return async (req, res, next) => {
    if (req.url?.split('?')[0] !== path) return next()
    res.setHeader('Cache-Control', 'no-store')
    res.setHeader('Content-Type', 'application/json; charset=utf-8')
    res.setHeader('X-Content-Type-Options', 'nosniff')
    const reply = (status: number, body: unknown) => {
      res.statusCode = status
      res.end(JSON.stringify(body))
    }
    const post = req.method === 'POST'
    if (!post && req.method !== 'GET') return reply(405, { error: 'Método inválido.' })
    if (!localRequestAllowed(req, post) || !(await owner(req)))
      return reply(403, { error: 'Configure as notificações no navegador local do operador.' })
    if (req.url !== path) return reply(400, { error: 'Use apenas o formulário de notificações.' })
    let input: string | undefined
    if (post) {
      if (req.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json')
        return reply(415, { error: 'Envie JSON.' })
      try {
        const parts: Buffer[] = []
        let size = 0
        for await (const part of req.iterator({ destroyOnReturn: false })) {
          size += Buffer.byteLength(part)
          if (size > 4096) {
            req.resume()
            return reply(413, { error: 'Configuração muito grande.' })
          }
          parts.push(Buffer.from(part))
        }
        input = Buffer.concat(parts).toString('utf8')
        const data = JSON.parse(input)
        if (!data || typeof data !== 'object' || Array.isArray(data)) throw Error()
      } catch {
        return reply(400, { error: 'Configuração inválida.' })
      }
    }
    try {
      const result = await run(input)
      reply(result.status, result.body)
    } catch {
      reply(503, { error: 'Notificações indisponíveis neste servidor.' })
    }
  }
}
