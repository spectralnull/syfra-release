import { downloadResearchFile } from './campaignCatalog'
import { maxAlgBytes } from './databankLimits'

const path = '/api/strategies/research/databanks'
export const recordPageSize = 50

export interface Databank { id: string; name: string; count: number }
export interface DatabankRecord {
  id: string
  name: string
  kind: 'portfolio' | 'strategy'
  memberCount: number | null
  symbol: string | null
  interval: string | null
}
export type ImportResult = { bankId: string; record: DatabankRecord; verifiedMembers: number; sha256?: string }

function hasIdentity(row: unknown): row is { id: string; name: string } {
  return !!row && typeof row === 'object' && 'id' in row && typeof row.id === 'string' && !!row.id &&
    'name' in row && typeof row.name === 'string'
}
function isBank(row: unknown): row is Databank {
  return hasIdentity(row) && 'count' in row && Number.isSafeInteger(row.count)
}
export function isDatabankRecord(row: unknown): row is DatabankRecord {
  if (!hasIdentity(row)) return false
  const record = row as DatabankRecord
  return (record.kind === 'portfolio' || record.kind === 'strategy') &&
    (record.memberCount === null || Number.isSafeInteger(record.memberCount)) &&
    (record.symbol == null || typeof record.symbol === 'string') &&
    (record.interval == null || typeof record.interval === 'string')
}

export class DatabankRequestError extends Error {
  constructor(message: string, readonly status: number) { super(message) }
}
async function request(url: string, signal: AbortSignal, init?: RequestInit) {
  const response = await fetch(url, { cache: 'no-store', credentials: 'same-origin', signal, ...init })
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    throw new DatabankRequestError(typeof data?.error === 'string' ? data.error : 'O serviço do Databank está indisponível.', response.status)
  }
  return response
}
function recordsPath(bankId: string) {
  return path + '/' + encodeURIComponent(bankId) + '/records'
}

export async function listDatabanks(signal: AbortSignal): Promise<{ banks: Databank[]; activeBankId: string | null }> {
  const data = await (await request(path, signal)).json()
  if (!Array.isArray(data?.banks) || !data.banks.every(isBank) ||
      (data.activeBankId != null && typeof data.activeBankId !== 'string')) throw Error('A lista de Databanks recebida é inválida.')
  return data
}
export async function listRecords(bankId: string, offset: number, signal: AbortSignal): Promise<{ records: DatabankRecord[]; total: number; offset: number }> {
  const url = recordsPath(bankId) + '?offset=' + offset + '&limit=' + recordPageSize
  const data = await (await request(url, signal)).json()
  if (!Array.isArray(data?.records) || !data.records.every(isDatabankRecord) ||
      !Number.isSafeInteger(data.total) || data.total < 0 || data.offset !== offset) throw Error('A lista de registros recebida é inválida.')
  return data
}
export function checkAlgFile(file: File) {
  if (!file.name.toLowerCase().endsWith('.alg') || !file.size)
    throw Error('Selecione um arquivo .alg de carteira ou estratégia exportado pelo AlgoMaker.')
  if (file.size > maxAlgBytes) throw Error('O limite por arquivo .alg é de ' + maxAlgBytes / 1024 / 1024 + ' MiB.')
}
export async function importAlg(bankId: string, file: File, requestId: string, fileHash: string, signal: AbortSignal): Promise<ImportResult> {
  checkAlgFile(file)
  const response = await request(path + '/' + encodeURIComponent(bankId) + '/import', signal, {
    method: 'POST', headers: { 'Content-Type': 'application/octet-stream', 'X-Syfra-Request-Id': requestId }, body: file,
  })
  const result = await response.json()
  if (result?.bankId !== bankId || !isDatabankRecord(result.record) ||
      !Number.isSafeInteger(result.verifiedMembers) || result.verifiedMembers < 0 ||
      (result.record.kind === 'portfolio' && result.verifiedMembers !== result.record.memberCount))
    throw Error('O Databank não confirmou a integridade de todos os registros importados.')
  if (typeof result.sha256 !== 'string' || !/^[a-f0-9]{64}$/i.test(result.sha256) ||
      result.sha256.toLowerCase() !== fileHash)
    throw Error('O SHA-256 do recibo não corresponde ao arquivo selecionado.')
  return { ...result, sha256: fileHash }
}
export async function exportAlg(bankId: string, record: DatabankRecord, signal: AbortSignal) {
  const response = await request(recordsPath(bankId) + '/' + encodeURIComponent(record.id) + '/export', signal)
  const file = await response.blob()
  if (!file.size || !['application/json', 'application/octet-stream'].includes(file.type.split(';')[0]))
    throw Error('O arquivo .alg recebido é inválido.')
  signal.throwIfAborted()
  const disposition = response.headers.get('content-disposition') ?? ''
  const suggested = /filename="([^"]+)"/i.exec(disposition)?.[1] || record.name
  const name = suggested.replace(/\.alg$/i, '').replace(/[^\p{L}\p{N}_ -]+/gu, '-').trim() || 'estrategia'
  downloadResearchFile(file, name + '.alg')
}

export type BacktestRange = { startMs: number; endMs: number }
export interface SetupResult {
  id: string; name: string; symbol: string | null; interval: string | null
  status: 'completed' | 'partial' | 'failed'; error?: string; monitorIssues?: string[]
  metrics?: { trades?: number | null; netProfit?: number | null; profitFactor?: number | null; drawdownPct?: number | null }
  coverage?: { firstMs?: number; lastMs?: number; bars?: number; partial?: boolean; requestedStartMs?: number; requestedEndMs?: number }
}
export interface DatabankJob {
  requestId: string; bankId: string; recordId: string; name: string
  status: 'queued' | 'running' | 'completed' | 'partial' | 'failed'
  total: number; processed: number; passed: number; failed: number; partial?: number; results: SetupResult[]; error?: string
}
async function jobResponse(response: Response, id: string): Promise<DatabankJob> {
  const job = await response.json()
  if (job?.requestId !== id || typeof job.bankId !== 'string' || typeof job.recordId !== 'string' ||
      !['queued', 'running', 'completed', 'partial', 'failed'].includes(job.status) ||
      ![job.total, job.processed, job.passed, job.failed].every(n => Number.isSafeInteger(n) && n >= 0) ||
      !Array.isArray(job.results) || !job.results.every((r: SetupResult) => hasIdentity(r) &&
        ['completed', 'partial', 'failed'].includes(r.status) &&
        (r.monitorIssues === undefined || (Array.isArray(r.monitorIssues) && r.monitorIssues.every(issue => typeof issue === 'string')))))
    throw Error('O Factory devolveu um resultado de teste inválido.')
  return job
}
export async function startDatabankTest(bankId: string, id: string, requestId: string, dates: BacktestRange | undefined, signal: AbortSignal) {
  const response = await request(recordsPath(bankId) + '/' + encodeURIComponent(id) + '/tests', signal, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ requestId, ...dates }),
  })
  return jobResponse(response, requestId)
}
export async function readDatabankTest(requestId: string, signal: AbortSignal) {
  return jobResponse(await request(path + '/tests/' + encodeURIComponent(requestId), signal), requestId)
}
