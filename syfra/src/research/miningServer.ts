import { createHash } from 'node:crypto'
import { readFile, realpath } from 'node:fs/promises'
import { resolve } from 'node:path'
import { promisify } from 'node:util'
import { gunzip } from 'node:zlib'

const decompress = promisify(gunzip)

export async function miningEvidence(root: string, query: URLSearchParams) {
  const campaign = query.get('campaign') ?? ''
  const symbol = query.get('symbol')
  const whatIf = query.get('whatIf') === '1'
  if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,254}$/.test(campaign) ||
      (symbol !== null && !/^[A-Z0-9][A-Z0-9-]{0,51}USDT$/.test(symbol)) ||
      query.size !== (symbol === null ? 1 : 2) + Number(whatIf)) return { status: 400, body: { error: 'Consulta inválida.' } }
  const folder = resolve(root, 'campaigns', campaign)
  async function read(path: string) {
    if (await realpath(path) !== path) throw Error()
    const data = await readFile(path)
    return JSON.parse((path.endsWith('.gz') ? await decompress(data, { maxOutputLength: 32 << 20 }) : data).toString())
  }
  try {
    let report = await read(resolve(root, 'factory.json')).catch(() => null)
    if (report?.campaign_id !== campaign) report = await read(resolve(folder, 'factory.json'))
    if (whatIf) {
      const summary = report.whatIf
      if (report.campaign_id !== campaign || summary?.campaign !== campaign || summary.version !== 'whatif@1' ||
        !Array.isArray(summary.contracts) || !Array.isArray(summary.tests)) throw Error()
      if (!symbol) return { status: 200, body: { ...summary, status: report.status,
        ...(report.destinationReplay && { destinationReplay:report.destinationReplay }) } }
      const contract = summary.contracts.find((r: { symbol: string }) => r.symbol === symbol)
      if (!contract) throw Error()
      const row = await read(resolve(folder, 'results', symbol + '.json'))
      if (row.campaign_id !== campaign || row.symbol !== symbol || !Array.isArray(row.strategies)) throw Error()
      const strategies = []
      for (const s of row.strategies) {
        if (s.campaign_id !== campaign || s.symbol !== symbol) throw Error()
        if (s.whatIf) strategies.push({ strategyId:s.strategy_id, symbol, outcome:s.outcome,
          netProfitFactor:s.profit_factor, whatIf:s.whatIf })
      }
      if (row.whatIf) strategies.push({ strategyId:'Validações internas', symbol, whatIf:row.whatIf })
      const hashes = strategies.map(s => s.whatIf.resultHash)
      const checksum = createHash('sha256').update(JSON.stringify(hashes)).digest('hex')
      if (contract.proofsHash !== checksum || contract.evaluated !== strategies.length || strategies.some(s => s.whatIf.sourceHash !== summary.sourceHash ||
        s.whatIf.version !== summary.version || s.whatIf.tests.length !== summary.tests.length)) throw Error()
      return { status:200, body:{ campaign, symbol, strategies } }
    }
    const summary = report.mining
    if (report.campaign_id !== campaign || summary?.plan?.campaign !== campaign ||
        summary.plan.version !== 'parametric@1' || !Array.isArray(summary.contracts)) throw Error()
    if (!symbol) return { status: 200, body: { ...summary, status: report.status } }
    const row = summary.contracts.find((r: { symbol: string }) => r.symbol === symbol)
    if (!row) throw Error()
    const data = await read(resolve(folder, 'mining', symbol + '.json.gz'))
    if (data.symbol !== symbol || data.planHash !== summary.planHash || data.freeze?.hash !== (row.freeze ?? undefined))
      throw Error()
    return { status: 200, body: data }
  } catch {
    return { status: 404, body: { error: 'Evidência da campanha indisponível.' } }
  }
}
