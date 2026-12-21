import { execFile } from 'node:child_process'
import type { IncomingMessage, ServerResponse } from 'node:http'
import type { Connect } from 'vite'
import { localRequestAllowed } from '../server/loopback'

const route = '/api/strategies/research'
const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/
const maxBody = 32768

type Reply = { status: number; body: Record<string, unknown> }
type Operation = 'read' | 'submit' | 'settings' | 'save-settings' | 'campaigns' | 'restore' | 'rename' | 'delete' | 'export' | 'study-report'
type Run = (operation: Operation, id?: string, body?: string, confirmation?: string) => Promise<Reply>

// A complete TradFi selection with both listings is ~3.8 MB. A preview
// can return two independent selections. This bounds child output only.
export const maxProfileOutput = 16 * 1024 * 1024
export function researchOutputLimit(operation: Operation) {
  if (operation === 'settings' || operation === 'save-settings') return 96 * 1024
  if (operation === 'study-report') return 32 * 1024 * 1024
  if (['submit', 'read', 'restore', 'export'].includes(operation)) return maxProfileOutput
  return 4 * 1024 * 1024
}

export interface ResearchOptions {
  campaignBase?: string
  campaignScope?: string
  codexHome?: string
  codexApiKey?: string
  claudeHome?: string
  claudeApiKey?: string
  claudeOauthToken?: string
  mcpUrl?: string
  mcpToken?: string
  executionDir?: string
  omexUrl?: string
}

export function researchRunner(root: string, runtime: string, options: ResearchOptions = {}): Run {
  return (operation, id, body, confirmation) =>
    new Promise((resolve, reject) => {
      const args = [
        '-B',
        '-m',
        'research.service',
        '--state-dir',
        root,
        '--runtime',
        runtime,
        operation,
      ]
      if (id) args.push(id)
      const child = execFile(
        'python3',
        args,
        {
          cwd: process.cwd(),
          env: {
            ...process.env,
            ...(options.campaignBase && { SYFRA_CAMPAIGN_BASE: options.campaignBase, SYFRA_CAMPAIGN_SCOPE: options.campaignScope }),
            SYFRA_CPU_CONFIRMATION: confirmation ?? '',
            ...(options.codexHome && { SYFRA_RESEARCH_CODEX_HOME: options.codexHome }),
            ...(options.codexApiKey && { SYFRA_RESEARCH_CODEX_API_KEY: options.codexApiKey }),
            ...(options.claudeHome && { SYFRA_RESEARCH_CLAUDE_HOME: options.claudeHome }),
            ...(options.claudeApiKey && { SYFRA_RESEARCH_CLAUDE_API_KEY: options.claudeApiKey }),
            ...(options.claudeOauthToken && { SYFRA_RESEARCH_CLAUDE_OAUTH_TOKEN: options.claudeOauthToken }),
            ...(options.mcpUrl && { SYFRA_RESEARCH_MCP_URL: options.mcpUrl }),
            ...(options.mcpToken && { SYFRA_RESEARCH_MCP_TOKEN: options.mcpToken }),
            ...(options.executionDir && { SYFRA_EXECUTION_DIR: options.executionDir }),
            ...(options.omexUrl && { SYFRA_OMEX_URL: options.omexUrl }),
          },
          timeout: 25000,
          maxBuffer: researchOutputLimit(operation),
          encoding: 'utf8',
        },
        (error, output) => {
          try {
            if (error) throw error
            const result = JSON.parse(output)
            if (![200, 202, 400, 404, 409, 413, 503].includes(result.status) || !result.body)
              throw Error()
            resolve(result)
          } catch {
            reject(Error('O serviço de pesquisa local está indisponível.'))
          }
        },
      )
      child.stdin?.on('error', () => {})
      child.stdin?.end(body)
    })
}

export function researchMiddleware(run: Run): Connect.NextHandleFunction {
  return async (req: IncomingMessage, res: ServerResponse, next) => {
    const path = req.url?.split('?')[0]
    if (path !== route && !path?.startsWith(route + '/')) return next()
    res.setHeader('Content-Type', 'application/json; charset=utf-8')
    res.setHeader('Cache-Control', 'no-store')
    res.setHeader('X-Content-Type-Options', 'nosniff')
    function reply(status: number, body: unknown) {
      res.statusCode = status
      res.end(JSON.stringify(body))
    }
    if (!localRequestAllowed(req, req.method !== 'GET'))
      return reply(403, { error: 'Use a origem local do syfra.' })
    const suffix = path.slice(route.length + 1)
    const segments = suffix.split('/')
    let id: string | undefined
    let methods: Record<string, Operation>
    if (path === route) methods = { POST: 'submit' }
    else if (suffix === 'settings') methods = { GET: 'settings', PATCH: 'save-settings' }
    else if (suffix === 'campaigns') methods = { GET: 'campaigns' }
    else if (suffix === 'campaigns/start') methods = { POST: 'restore' }
    else if (uuid.test(suffix)) {
      id = suffix
      methods = { GET: 'read' }
    } else if (segments.length === 2 && uuid.test(segments[0]) && segments[1] === 'report') {
      id = segments[0]
      methods = { GET: 'study-report' }
    } else if (segments[0] === 'campaigns' && uuid.test(segments[1] ?? '') &&
        (segments.length === 2 || (segments.length === 3 && segments[2] === 'export'))) {
      id = segments[1]
      methods = segments.length === 2 ? { PATCH: 'rename', DELETE: 'delete' } : { GET: 'export' }
    } else return reply(404, { error: 'Pedido desconhecido.' })
    if (!req.method || !Object.hasOwn(methods, req.method)) {
      res.setHeader('Allow', Object.keys(methods).join(', '))
      return reply(405, { error: 'Método de pesquisa inválido.' })
    }
    const operation = methods[req.method]
    try {
      let body: string | undefined
      if (operation === 'delete' && (req.headers['transfer-encoding'] ||
          Number(req.headers['content-length'] ?? 0) !== 0)) {
        req.resume()
        return reply(400, { error: 'A exclusão usa o identificador da campanha na URL.' })
      }
      if (req.method === 'POST' || req.method === 'PATCH') {
        if (req.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json')
          return reply(415, { error: 'Envie o pedido em JSON.' })
        const chunks: Buffer[] = []
        let bytes = 0
        for await (const chunk of req.iterator({ destroyOnReturn: false })) {
          bytes += Buffer.byteLength(chunk)
          if (bytes > maxBody) {
            req.resume()
            return reply(413, { error: 'Pedido de pesquisa muito longo.' })
          }
          chunks.push(Buffer.from(chunk))
        }
        body = Buffer.concat(chunks).toString('utf8')
      }
      const confirmation = req.headers['x-syfra-confirm-cpu']
      if (confirmation !== undefined && (typeof confirmation !== 'string' || !uuid.test(confirmation)
          || !['submit', 'restore'].includes(operation)))
        return reply(400, { error: 'Confirmação de CPU inválida.' })
      const result = confirmation ? await run(operation, id, body, confirmation) : await run(operation, id, body)
      if (operation === 'export' && result.status === 200)
        res.setHeader('Content-Disposition', `attachment; filename="syfra-campaign-${id}.json"`)
      if (operation === 'study-report' && result.status === 200)
        res.setHeader('Content-Disposition', `attachment; filename="syfra-omex-study-${id}.json"`)
      return reply(result.status, result.body)
    } catch {
      return reply(503, { error: 'O serviço de pesquisa local está indisponível.' })
    }
  }
}
