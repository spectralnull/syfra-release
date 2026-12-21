import { execFile } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { Connect } from 'vite'
import { localRequestAllowed } from './loopback'
import { localOwnerBrowser } from './localPeer'

const api = '/api/syfra/power'
const unavailable = 'Controle geral indisponível. Confira o servidor local.'
const limit = 512
type Command = { action: 'start' | 'stop' | 'restart'; confirmed: true; revision: string }
type Runner = (command?: Command) => Promise<{ status: number; body: unknown }>

function valid(value: unknown): value is Command {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const data = value as Partial<Command>
  return Object.keys(data).length === 3 && data.confirmed === true &&
    (data.action === 'start' || data.action === 'stop' || data.action === 'restart') &&
    typeof data.revision === 'string' && /^[0-9a-f]{64}$/.test(data.revision)
}

export function powerRunner(root: string, live: string, runtime: string): Runner {
  return command => new Promise((done, reject) => {
    const child = execFile('python3', ['-B', '-m', 'research.power', '--state-dir', root,
      '--live-dir', live, '--runtime', runtime],
    { timeout: command ? 300_000 : 12_000, encoding: 'utf8', maxBuffer: 8192 }, (error, stdout) => {
      if (!error) {
        try {
          const reply = JSON.parse(stdout)
          if ([200, 409, 503].includes(reply.status) && reply.body) return done(reply)
        } catch { /* Never relay subprocess output. */ }
      }
      reject(Error(unavailable))
    })
    child.stdin?.on('error', () => {})
    child.stdin?.end(command ? JSON.stringify(command) : undefined)
  })
}

export async function powerBlocked(root: string) {
  try {
    const receipt = JSON.parse(await readFile(resolve(root, 'syfra-power.json'), 'utf8'))
    return receipt.phase !== 'on'
  } catch (error) {
    return (error as NodeJS.ErrnoException).code !== 'ENOENT'
  }
}

function canLaunch(path: string, method?: string) {
  // A research receipt can re-dispatch work after an interrupted handoff.
  if (method === 'GET') return /^\/api\/strategies\/research\/[a-f0-9-]{36}$/i.test(path)
  return path === '/api/strategies/control' || path === '/api/strategies/period' ||
    path === '/api/strategies/research' || path === '/api/strategies/research/campaigns/start' ||
    (path.startsWith('/api/strategies/research/databanks/') && path.endsWith('/tests'))
}

export function powerMiddleware(run: Runner, blocked: () => Promise<boolean>,
  owner = localOwnerBrowser): Connect.NextHandleFunction {
  let changing = false
  let inflight = 0
  return async (req, res, next) => {
    const path = req.url?.split('?')[0] ?? ''
    function reply(status: number, body: unknown) {
      res.statusCode = status
      res.setHeader('Content-Type', 'application/json; charset=utf-8')
      res.setHeader('Cache-Control', 'no-store')
      res.end(JSON.stringify(body))
    }
    if (path !== api) {
      // Execution validates the parsed action itself so that disarming remains possible offline.
      const execution = req.method === 'POST' && path === '/api/execution'
      if (!execution && !canLaunch(path, req.method)) return next()
      if ((!execution && await blocked()) || changing)
        return reply(409, { error: 'Serviços desligados ou em transição. Use o botão geral do Syfra.' })
      inflight++
      let open = true
      const release = () => {
        if (open) inflight--
        open = false
      }
      res.once('finish', release)
      res.once('close', release)
      return next()
    }
    const post = req.method === 'POST'
    const scope = req.headers['x-syfra-campaign-scope']
    if (!localRequestAllowed(req, post) || (scope !== undefined &&
        (scope !== 'paper' || process.env.SYFRA_CAMPAIGN_SCOPE !== 'paper')))
      return reply(403, { error: 'Use o controle geral na origem local do Syfra.' })
    if (req.url !== api) return reply(400, { error: 'Parâmetros inválidos.' })
    if (!post && req.method !== 'GET') {
      res.setHeader('Allow', 'GET, POST')
      return reply(405, { error: 'Método indisponível.' })
    }
    let command: Command | undefined
    if (post) {
      if (!(await owner(req))) return reply(403, { error: 'Confirme no navegador do usuário local do Syfra.' })
      if (req.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json')
        return reply(415, { error: 'Envie JSON.' })
      try {
        let bytes = 0
        const parts: Buffer[] = []
        for await (const part of req.iterator({ destroyOnReturn: false })) {
          const chunk = Buffer.from(part)
          bytes += chunk.length
          if (bytes > limit) {
            req.resume()
            return reply(413, { error: 'Comando muito grande.' })
          }
          parts.push(chunk)
        }
        const input = JSON.parse(Buffer.concat(parts).toString('utf8'))
        if (!valid(input)) return reply(400, { error: 'Confirmação inválida.' })
        command = input
      } catch {
        return reply(400, { error: 'Comando inválido.' })
      }
      if (changing || inflight) return reply(409, { error: 'Há outro comando em andamento. Aguarde e confirme novamente.' })
      changing = true
    } else if (changing) return reply(200, { busy: true })
    try {
      const result = await run(command)
      reply(result.status, result.body)
    } catch {
      reply(503, { error: unavailable })
    } finally {
      if (post) changing = false
    }
  }
}
