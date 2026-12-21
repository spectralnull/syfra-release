// Server-only: the collector reads operational stores and maintains its own local diagnostic journal.
import { execFile } from 'node:child_process'
import { resolve } from 'node:path'
import type { Connect, Plugin, PreviewServer, ViteDevServer } from 'vite'
import { localRequestAllowed } from '../server/loopback'
import { powerBlocked } from '../server/power'
import { notifications } from '../server/notifications'
import type { RuntimeDiagnostics } from './types'

type LogQuery = { before?: string; q?: string; source?: string; level?: 'warning' | 'error' | 'info' }

function collect(
  state: string,
  live: string,
  runtime: string,
  signal: AbortSignal,
  query?: LogQuery,
): Promise<RuntimeDiagnostics> {
  return new Promise((done, reject) => {
    const child = execFile(
      'python3',
      ['-B', '-m', 'diagnostics.collect', state, live, query ? 'history' : 'collect', runtime],
      {
        cwd: process.cwd(),
        encoding: 'utf8',
        signal,
        timeout: query ? 90_000 : 30_000,
        maxBuffer: 2 * 1024 * 1024,
      },
      (error, stdout) => {
        if (error) return reject(new Error('Diagnostic journal unavailable.'))
        try {
          const result: RuntimeDiagnostics = JSON.parse(stdout)
          if (!Array.isArray(result.entries)) throw new Error()
          done(result)
        } catch {
          reject(new Error('Invalid diagnostic journal.'))
        }
      },
    )
    child.stdin?.on('error', () => {})
    child.stdin?.end(query ? JSON.stringify(query) : undefined)
  })
}

function parseHistory(params: URLSearchParams): LogQuery | null {
  const query: LogQuery = {}
  for (const [field, value] of params) {
    if (field === 'history') continue
    if (field === 'before') {
      if (
        !/^[A-Za-z0-9_-]{119}$/.test(value) ||
        !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z\|[0-9a-f]{64}$/.test(
          Buffer.from(value, 'base64url').toString('utf8'),
        )
      )
        return null
      query.before = value
    } else if (field === 'level') {
      if (value !== 'warning' && value !== 'error' && value !== 'info') return null
      query.level = value
    } else if (field === 'source' || field === 'q') {
      if (value.length > (field === 'source' ? 64 : 256) || /[\u0000-\u001f\u007f]/.test(value))
        return null
      query[field] = value.trim()
    } else return null
  }
  return query
}

export function diagnosticMiddleware(
  read: (query?: LogQuery, signal?: AbortSignal) => Promise<RuntimeDiagnostics>,
): Connect.NextHandleFunction {
  return async (req, res, next) => {
    if (req.url?.split('?')[0] !== '/api/diagnostics') return next()
    res.setHeader('Content-Type', 'application/json; charset=utf-8')
    res.setHeader('Cache-Control', 'no-store')
    res.setHeader('X-Content-Type-Options', 'nosniff')
    if (!localRequestAllowed(req, false)) {
      res.statusCode = 403
      return res.end(JSON.stringify({ error: 'Use the local syfra origin.' }))
    }
    if (req.method !== 'GET') {
      res.statusCode = 405
      res.setHeader('Allow', 'GET')
      return res.end(JSON.stringify({ error: 'Read-only endpoint.' }))
    }
    const params = new URL(req.url, 'http://localhost').searchParams
    const query = params.get('history') === '1' ? parseHistory(params) : undefined
    if (query === null || (query === undefined && params.size !== 0)) {
      res.statusCode = 400
      return res.end(JSON.stringify({ error: 'Invalid diagnostic query.' }))
    }
    const request = new AbortController()
    const abort = () => request.abort()
    res.once('close', abort)
    try {
      res.end(JSON.stringify(await read(query, request.signal)))
    } catch {
      if (request.signal.aborted) return
      res.statusCode = 503
      res.end(JSON.stringify({ error: 'Diagnostic history unavailable.' }))
    } finally {
      res.off('close', abort)
    }
  }
}

export function diagnosticsBridge(state: string, live: string, runtime: string): Plugin {
  function install(server: ViteDevServer | PreviewServer) {
    const controller = new AbortController()
    const discord = notifications(state, live, controller.signal)
    let cached: RuntimeDiagnostics | undefined
    let pending: Promise<RuntimeDiagnostics> | undefined
    const refresh = () => {
      pending ??= collect(resolve(state), resolve(live), runtime, controller.signal)
        .catch(() => ({
          ...(cached ?? { entries: [] }),
          unavailableSources: ['Diagnostics collector'],
        }))
        .then((result) => (cached = result))
        .finally(() => {
          pending = undefined
        })
      return pending
    }
    const tick = async () => {
      if (!(await powerBlocked(state)) && !controller.signal.aborted) {
        void discord.poll()
        await refresh()
      }
    }
    const timer = setInterval(() => { void tick() }, 5_000)
    timer.unref()
    server.httpServer?.once('close', () => {
      clearInterval(timer)
      controller.abort()
    })
    void tick()
    const diagnostics = diagnosticMiddleware(async (query, requestSignal) => {
      const current = cached ?? (await refresh())
      if (!query) return current
      const signal = requestSignal
        ? AbortSignal.any([requestSignal, controller.signal])
        : controller.signal
      const archive = await collect(state, live, runtime, signal, query)
      return { ...archive, unavailableSources: current.unavailableSources }
    })
    server.middlewares.use((req, res, next) => discord.middleware(req, res, () => diagnostics(req, res, next)))
  }
  return { name: 'syfra-diagnostics', configureServer: install, configurePreviewServer: install }
}
