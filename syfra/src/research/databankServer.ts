import { execFile } from 'node:child_process'
import type { IncomingMessage } from 'node:http'
import type { Connect } from 'vite'
import { localRequestAllowed } from '../server/loopback'
import { localOwnerBrowser, localPeerIsOwner } from '../server/localPeer'
import { maxAlgBytes } from './databankLimits'

export const databankPath = '/api/strategies/research/databanks'
const nativeId = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$/
const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/
type Action = 'portfolio' | 'banks' | 'records' | 'import' | 'export' | 'start-test' | 'read-test' | 'license-status' | 'license-activate'
type Params = { bankId?: string; recordId?: string; requestId?: string; offset?: number; limit?: number }
type Response = { status: number; payload: Buffer; filename?: string }
type Run = (action: Action, params: Params, input?: Buffer) => Promise<Response>

export function databankRunner(root: string): Run {
  return (action, params, input) => new Promise((resolve, reject) => {
    const child = execFile('python3', ['-B', '-m', 'research.databank_service', root, action, JSON.stringify(params)], {
      cwd: process.cwd(), timeout: action === 'import' || action === 'portfolio' ? 300_000 : 100_000,
      maxBuffer: (action === 'export' ? maxAlgBytes : 4 * 1024 * 1024) + 8192,
      encoding: 'buffer',
    }, (error, output) => {
      if (error) return reject(error)
      try {
        const newline = output.indexOf(10)
        if (newline < 0 || newline > 8192) throw Error()
        const header = JSON.parse(output.toString('utf8', 0, newline))
        if (!Number.isInteger(header.status) || header.status < 200 || header.status > 599) throw Error()
        resolve({ status: header.status, filename: header.filename, payload: output.subarray(newline + 1) })
      } catch { reject(Error('Resposta inválida do Databank.')) }
    })
    child.stdin?.on('error', () => {})
    child.stdin?.end(input)
  })
}

async function readInput(req: IncomingMessage, limit: number) {
  if (Number(req.headers['content-length']) > limit) { req.resume(); return null }
  const chunks: Buffer[] = []
  let size = 0
  for await (const chunk of req.iterator({ destroyOnReturn: false })) {
    size += Buffer.byteLength(chunk)
    if (size > limit) { req.resume(); return null }
    chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk))
  }
  return Buffer.concat(chunks, size)
}

function disposition(name?: string) {
  const clean = (name ?? 'AlgoMaker').replace(/\.alg$/i, '').replace(/[\u0000-\u001f\u007f/\\]/g, '-').trim()
  const base = Array.from(clean).slice(0, 120).join('')
  const ascii = base.normalize('NFKD').replace(/\p{M}/gu, '').replace(/[^\w.-]+/g, '-').replace(/^-+|-+$/g, '')
  const utf8 = encodeURIComponent((base || 'AlgoMaker') + '.alg').replace(/['()*]/g, c => '%' + c.charCodeAt(0).toString(16))
  return `attachment; filename="${ascii || 'AlgoMaker'}.alg"; filename*=UTF-8''${utf8}`
}

export function databankMiddleware(run: Run, verifyLocalPeer = localPeerIsOwner): Connect.NextHandleFunction {
  return async (req, res, next) => {
    const [path, query] = (req.url ?? '').split('?', 2)
    if (path !== databankPath && !path.startsWith(databankPath + '/')) return next()
    res.setHeader('Content-Type', 'application/json; charset=utf-8')
    res.setHeader('Cache-Control', 'no-store')
    res.setHeader('X-Content-Type-Options', 'nosniff')
    const fail = (status: number, error: string) => { res.statusCode = status; res.end(JSON.stringify({ error })) }
    if (!localRequestAllowed(req, req.method !== 'GET')) return fail(403, 'Use a origem local do syfra.')
    const segments = path === databankPath ? [] : path.slice(databankPath.length + 1).split('/')
    const [bank, resource, record, operation] = segments
    const params: Params = {}
    let action: Action
    if (!segments.length) action = 'banks'
    else if (bank === 'portfolio' && segments.length === 1) action = 'portfolio'
    else if (bank === 'license' && segments.length === 1) {
      if (query) return fail(400, 'Use o formulário de licença em Settings.')
      if (req.method !== 'GET' && req.method !== 'POST') {
        res.setHeader('Allow', 'GET, POST')
        return fail(405, 'Método inválido.')
      }
      action = req.method === 'POST' ? 'license-activate' : 'license-status'
    }
    else if (bank === 'tests' && segments.length === 2 && uuid.test(resource)) {
      params.requestId = resource
      action = 'read-test'
    } else if (nativeId.test(bank)) {
      params.bankId = bank
      if (segments.length === 2 && resource === 'import') action = 'import'
      else if (segments.length === 2 && resource === 'records') {
        action = 'records'
        const search = new URLSearchParams(query)
        const offset = search.get('offset') ?? '0', limit = search.get('limit') ?? '50'
        if (!/^\d{1,9}$/.test(offset) || !/^\d{1,3}$/.test(limit) || +limit < 1 || +limit > 200)
          return fail(400, 'Paginação inválida.')
        params.limit = Number(limit)
        params.offset = Number(offset)
      } else if (segments.length === 4 && resource === 'records' && nativeId.test(record) && ['export', 'tests'].includes(operation)) {
        params.recordId = record
        action = operation === 'export' ? 'export' : 'start-test'
      } else return fail(404, 'Recurso do Databank desconhecido.')
    } else return fail(404, 'Recurso do Databank desconhecido.')

    const activate = action === 'license-activate'
    const method = action === 'import' || action === 'start-test' || action === 'portfolio' || activate ? 'POST' : 'GET'
    if (req.method !== method) { res.setHeader('Allow', method); return fail(405, 'Método inválido.') }
    try {
      let input: Buffer | undefined
      if (method === 'POST') {
        if (activate && !(await localOwnerBrowser(req, verifyLocalPeer)))
          return fail(403, 'Ative a licença pelo navegador local do usuário que executa o syfra.')
        const upload = action === 'import'
        const mime = req.headers['content-type']?.split(';')[0].trim().toLowerCase()
        if (mime !== (upload ? 'application/octet-stream' : 'application/json'))
          return fail(415, upload ? 'Envie o arquivo .alg.' : 'Envie o pedido em JSON.')
        if (upload) {
          const id = req.headers['x-syfra-request-id']
          if (typeof id !== 'string' || !uuid.test(id)) return fail(400, 'Identificador de importação inválido.')
          params.requestId = id
        }
        const data = await readInput(req, upload ? maxAlgBytes : action === 'portfolio' ? 32768 : activate ? 16 * 1024 : 1024)
        if (!data) return fail(413, upload ? 'O arquivo .alg excede 32 MiB.' : 'O pedido excede o tamanho permitido.')
        if (!data.length) return fail(400, 'O pedido está vazio.')
        input = data
      }
      const result = await run(action, params, input)
      if (action === 'export' && result.status === 200)
        res.setHeader('Content-Disposition', disposition(result.filename))
      res.statusCode = result.status
      res.end(result.payload)
    } catch { fail(503, 'O serviço local do Databank está indisponível.') }
  }
}
