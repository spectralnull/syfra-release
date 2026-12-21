import { campaignFetch } from './campaignScope'
import type { ResearchSubmission } from './contract'

const endpoint = '/api/strategies/research'
export interface ActiveCampaign {
  venue: 'bybit' | 'bingx'
  accountId: string
  environment: string
  cores: number | null
}
export interface CpuWarning {
  campaigns: ActiveCampaign[]
  decide: (proceed: boolean) => void
}

function isActiveCampaign(value: unknown): value is ActiveCampaign {
  if (!value || typeof value !== 'object') return false
  const item = value as ActiveCampaign
  return (item.venue === 'bybit' || item.venue === 'bingx') && typeof item.accountId === 'string' &&
    typeof item.environment === 'string' &&
    (item.cores === null || (Number.isSafeInteger(item.cores) && item.cores > 0))
}

/** An acknowledgement applies to this exact submission (including its revision and destination). */
export async function submitResearch(
  scope: string, op: ResearchSubmission, signal: AbortSignal,
  confirm: (campaigns: ActiveCampaign[]) => Promise<boolean>,
) {
  const saved = op.saved
  const url = saved ? endpoint + '/campaigns/start' : endpoint
  const body = JSON.stringify(saved ? { ...saved, requestId: op.requestId, expectedRevision: op.expectedRevision } : op)
  async function send(confirmed: boolean) {
    const response = await campaignFetch(scope, url, {
      method: 'POST',
      credentials: 'same-origin',
      signal: AbortSignal.any([signal, AbortSignal.timeout(15_000)]),
      headers: { 'Content-Type': 'application/json', ...(confirmed && { 'X-Syfra-Confirm-Cpu': op.requestId }) },
      body,
    })
    return { res: response, data: await response.json() }
  }
  const first = await send(false)
  if (first.res.status !== 409 || first.data?.code !== 'cpu_confirmation_required') return first
  if (!Array.isArray(first.data.campaigns) || !first.data.campaigns.every(isActiveCampaign)) return first
  signal.throwIfAborted()
  const proceed = await confirm(first.data.campaigns)
  if (!proceed || signal.aborted) return null
  return send(true)
}
